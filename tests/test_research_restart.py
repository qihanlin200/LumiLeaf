"""Conversation-level node replay, model fallback and source isolation."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import Mock

from lumileaf.research_agent.execution_path import execution_path
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.restart import resolve_restart
from lumileaf.research_agent.service import prepare_run
from lumileaf.research_agent.storage import identify_evidence
from lumileaf.research_agent.workflow import execute


def actor(calls, *, repair=False):
    def model(config, key, messages, on_chunk, cancel, **kwargs):
        system = messages[0]["content"]
        if "仅定位用户" in system:
            stage, result = "scope", dict(source="library", purpose="general")
        elif "制定研究计划" in system:
            stage, result = "plan", dict(tasks=[
                dict(title="检查机制", question="Alpha", query="Alpha", documents=[1], depends_on=[],
                     independent_check=True)])
        elif "你是研究与通用对话助手" in system:
            stage, result = "task", "增量更新【E1】"
        elif "评估关键主张" in system:
            stage, result = "check", dict(action="finish", updates=[
                dict(id=1, finding="增量更新", status="足够", refs=[1])])
        elif "综合子任务结果" in system:
            stage, result = "draft", "增量更新【E1】"
        elif "独立审查最终草稿" in system and repair:
            stage, result = "audit", dict(verdict="REWORK", issues=[
                dict(goal=1, block="B1", reason="补充 E1 所述的主体")])
        elif "局部修订" in system:
            stage, result = "edit", dict(patches=[dict(block="B1", text="Alpha 使用增量更新【E1】")])
        elif "独立审查最终草稿" in system:
            stage, result = "audit", dict(verdict="PASS", covers_request=True,
                                         checks=[dict(goal=1, status="met", blocks=["B1"])])
        elif "未开启深度搜索" in system:
            stage, result = "model", "根据通用知识解释。"
        elif "判断用户当前的意图" in system:
            stage, result = "intent", "@ACT lookup"
        elif "Answer Layout" in system:
            stage, result = "layout", dict(engine="native", groups=[])
        else:
            raise AssertionError(system[:80])
        calls.append(stage)
        response = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        if isinstance(result, str):
            on_chunk(result)
        return response
    return model


class RestartTests(TestCase):
    def setUp(self):
        self.config = dict(model="fake")
        self.space = dict(id="topic", runs=[])
        self.docs = [dict(id="d", kind="text", title="Alpha", text="Alpha 增量更新。")]

    def turn(self, command="", *, forced=True, question="Alpha 怎么更新？", repair=False):
        old, node = None, None
        if command:
            index, node = resolve_restart(self.space, command)
            old = self.space["runs"][index]
            question = old["question"]
        run = prepare_run(self.space, self.docs, question, self.config, old=old, force_research=forced,
                          restart_node=node, command=command, policy=dict(skills=[]))
        self.initial = deepcopy(run)
        self.space["runs"].append(run)
        calls, frames = [], []
        def event(kind, value):
            if kind == "trace":
                run["trace"].append(["2026-01-01", value])
            if kind == "workflow":
                frames.append(value)
        network = Mock(side_effect=AssertionError("no network"))
        result = execute(run, self.docs, self.config, "", "dark", RunLimit(), event,
                         model=actor(calls, repair=repair), academic=network)
        network.assert_not_called()
        run.update(status=result[0], answer=result[1], workflow=frames[-1][0], evidence=frames[-1][1])
        identify_evidence(run)
        self.calls = calls
        self.assertEqual(run["status"], "已完成", (run["answer"], calls, run["trace"][-3:]))
        return run

    def test_restart_resolves_research_task_in_current_session(self):
        self.space["runs"] = [
            dict(id="a123abcd", question="Alpha", workflow=dict(tasks=[{}, {}])),
            dict(id="other", session_id="other", question="Alpha", workflow=dict(tasks=[{}])),
            dict(id="two", question="Beta", workflow=dict(mode="research")),
            dict(id="three", question="chat", workflow=dict(mode="chat")),
            dict(id="four", question="miss", workflow=dict(mode="chat", tasks=[{}], model_fallback=True))]
        for text, expected in (("从第一个任务的独立审查重新执行", (0, "audit")),
                               ("重新生成报告", (2, "draft")),
                               ("从任务一的“独立审查”开始重新执行", (0, "audit")),
                               ("重新生成第一个任务的报告", (0, "draft")),
                               ("关于Alpha的任务从第二个子任务开始重跑", (0, "task-2")),
                               ("把Alpha任务从独立审查开始重跑", (0, "audit")),
                               ("从任务 a123abcd 的子任务 B 开始重跑", (0, "task-2")),
                               ("重跑《Alpha》的汇合评估", (0, "check-1")),
                               ("从独立审查开始重新生成报告", (2, "audit")),
                               ("为什么要从独立审查重新执行？", None),
                               ("不要重新生成报告", None), ("重新研究", None)):
            self.assertEqual(resolve_restart(self.space, text), expected, text)
        with self.assertRaises(ValueError):
            resolve_restart(self.space, "第九个任务重新生成报告")

    def test_restart_review_then_regenerate_uses_only_downstream_calls(self):
        old = self.turn()
        saved = deepcopy(old)
        reviewed = self.turn("从独立审查重新执行")
        self.assertEqual(self.calls, ["audit"])
        self.assertEqual(old, saved)
        self.assertEqual(reviewed["task_id"], old["task_id"])
        self.assertEqual(reviewed["trace"][:len(old["trace"])], old["trace"])
        self.assertNotIn("publication", self.initial["workflow"])
        self.assertEqual(reviewed["workflow"]["publication"]["run_id"], reviewed["id"])
        statuses = {n["id"]: n["status"] for layer in execution_path(self.initial) for n in layer}
        self.assertEqual(statuses["audit"], "执行中")
        self.assertEqual(statuses["result"], "待执行")
        regenerated = self.turn("重新生成报告")
        self.assertEqual(self.calls, ["draft", "audit"])
        self.assertEqual(regenerated["parent"], reviewed["id"])
        self.assertEqual(regenerated["epoch"], 3)
        self.assertNotIn("draft", self.initial["workflow"])
        self.assertEqual(regenerated["trace"][:len(reviewed["trace"])], reviewed["trace"])

    def test_replay_plan_task_and_check(self):
        self.turn()
        self.turn("从汇合评估重新执行")
        self.assertEqual(self.calls, ["check", "draft", "audit"])
        self.turn("重跑子任务 A")
        self.assertEqual(self.calls, ["task", "check", "draft", "audit"])
        self.turn("从制定计划重新执行")
        self.assertEqual(self.calls, ["plan", "task", "check", "draft", "audit"])

    def test_replay_frozen_edit_and_approved_delivery(self):
        original = self.turn(repair=True)
        self.assertIn("edit", original["restart_points"])
        self.space = json.loads(json.dumps(self.space))
        edited = self.turn("从局部修订开始重跑")
        self.assertEqual(self.calls, ["edit"])
        self.assertIn("Alpha 使用增量更新", edited["answer"])
        self.assertEqual(edited["workflow"]["publication"]["verdict"], "REVISED")
        self.space = json.loads(json.dumps(self.space))
        rendered = self.turn("重新排版")
        self.assertEqual(self.calls, [])
        self.assertEqual(rendered["answer"], edited["answer"])
        self.assertEqual(rendered["workflow"]["publication"]["reviewed_in"], edited["id"])
        rendered["restart_points"]["result"]["summary"] = "未审查文本"
        with self.assertRaisesRegex(ValueError, "待发布内容"):
            self.turn("从发布成果重新执行")

    def test_replay_isolated_branch_preserves_sibling_and_remaps_its_references(self):
        old = self.turn()
        state = old["workflow"]
        state["tasks"] = [dict(state["tasks"][0], title=t, refs=[i], cited=[i], answer=f"材料【E{i}】",
                               material_view=dict(visible=[i]), depends_on=([1] if i == 3 else []))
                          for i, t in enumerate(("a", "b", "c"), 1)]
        old["evidence"] = [dict(old["evidence"][0], text=t) for t in "abc"]
        old.pop("restart_points")
        run = prepare_run(self.space, self.docs, old["question"], self.config, old=old, restart_node="task-1")
        a, b, c = run["workflow"]["tasks"]
        self.assertEqual([a["status"], b["status"], c["status"]], ["待执行", "已完成", "待执行"])
        self.assertEqual(b["answer"], "材料【E1】")
        self.assertEqual([row["text"] for row in run["evidence"]], ["b"])
        self.assertEqual(b["material_view"]["visible"], [1])
        state["tasks"][1]["answer"] = "缺失原文【E99】"
        with self.assertRaisesRegex(ValueError, "缺少对应原文"):
            prepare_run(self.space, self.docs, old["question"], self.config, old=old, restart_node="task-1")

    def test_refuse_changed_scope_before_dispatch(self):
        self.turn()
        self.docs[0]["text"] += "changed"
        with self.assertRaisesRegex(ValueError, "资料版本"):
            self.turn("从独立审查重新执行")

    def test_model_fallback_respects_evidence_only_and_requested_search(self):
        from lumileaf.research_agent.model_fallback import available
        self.assertFalse(available(dict(question="只依据原文说明 Alpha。")))
        self.assertFalse(available(dict(question="找不到就直说，不要使用模型知识。")))
        run = prepare_run(self.space, [], "Alpha？", self.config, web_search=True, policy={"tools": []})
        self.assertFalse(run["web_search"])
        self.assertFalse(available(run))

    def test_empty_library_and_offline_miss_use_one_model_answer(self):
        self.docs = []
        for forced in (True, False):
            result = self.turn(forced=forced)
            self.assertEqual(self.calls, ["model"])
            self.assertEqual(result["answer"].count("没有可检索"), 1)
            self.assertTrue(result["workflow"]["model_fallback"])
        self.docs = [dict(id="d", kind="text", title="Other", text="unrelated")]
        for forced in (True, False):
            result = self.turn(forced=forced)
            self.assertEqual(self.calls.count("model"), 1)
            self.assertNotIn("audit", self.calls)
            self.assertTrue(result["workflow"]["model_fallback"])
            self.assertIn("未开启深度搜索", result["answer"])
            self.assertIn("根据通用知识解释", result["answer"])
            self.assertNotIn("publication", result["workflow"])
            self.assertEqual(result["evidence"], [])
