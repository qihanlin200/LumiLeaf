"""Run-local search facts, grounded follow-ups, and bounded external evidence."""
import unittest
from unittest.mock import Mock

from lumileaf.research_agent.evidence_context import evidence_view
from lumileaf.research_agent.execution_path import trace_payload
from lumileaf.research_agent.materials import assemble
from lumileaf.research_agent.nodes.summarize import summarize_node
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.policy import Allowance, resolve
from lumileaf.research_agent.search_provenance import (asks_about_search, check_search_disclosure, details_text,
                                                       run_receipt, UNKNOWN)
from lumileaf.research_agent.service import prepare_run, execute_run
from lumileaf.research_agent.workflow import execute


def evidence():
    return [dict(kind="paper", id="p", title="Alpha", page=0, text="local memory", level="原文"),
            dict(kind="web", id="https://example.net/source?key=private", title="MemoryDojo",
                 text="agent memory validation", level="原文"),
            dict(kind="academic", id="10.1010/1234", title="Memory metadata", text="2026", level="题录")]


class SearchProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.space = dict(id="space", runs=[])
        self.sources = [dict(id="p", title="Alpha", kind="text", text="local memory")]
        self.config = dict(model="test")
        prior = self.prior = prepare_run(self.space, self.sources, "使用深度搜索核实 Alpha", self.config)
        prior.update(status="已完成", answer="未执行外部网页检索【E1】【E2】【E2】", evidence=evidence())
        prior["workflow"].update(mode="research", search_usage=dict(web=2, crossref=1),
                                 search_responses=dict(web=dict(received=10, failed=1)))
        self.space["runs"].append(prior)

    def ask(self, question, **opts):
        run = prepare_run(self.space, self.sources, question, self.config, defer_versions=True, **opts)
        events = []
        execute_run(run, self.sources, self.config, "", "dark", RunLimit(), lambda _, event: events.append(event))
        self.assertEqual(events[-1]["kind"], "done")
        status, answer = events[-1]["value"]
        self.assertEqual(status, "已完成")
        self.assertEqual(run["workflow"]["usage"], dict(searches=0, model_calls=0))
        run.update(status=status, answer=answer)
        self.space["runs"].append(run)
        return answer

    def test_repeated_followups_use_published_refs_not_model_denials(self):
        for question in ("你引用了哪些外部数据？", "为什么没有调用深度搜索工具、", "上一轮的回答为什么没有使用外部检索工具"):
            answer = self.ask(question)
            self.assertIn(self.prior["id"][:8], answer)
            self.assertIn("网页检索 2 次", answer)
            self.assertIn("筛选前返回 10 条，失败 1 次", answer)
            self.assertIn("引用了 1 条外部证据和 1 条本地证据", answer)
            self.assertIn("E2", answer)
            self.assertIn("MemoryDojo", answer)
            self.assertNotIn("private", answer)
            self.assertNotIn("E3", answer)
            self.assertNotIn("【E", answer)
        self.assertIn("E3", details_text(self.prior))

    def test_legacy_chat_denial_does_not_hide_the_underlying_run(self):
        self.space["runs"].append(dict(id="denial", session_id=self.prior["session_id"],
                                       question="你引用了哪些外部数据？", answer="完全未检索", workflow=dict(mode="chat")))
        self.assertIn("MemoryDojo", self.ask("为什么没使用深度搜索？"))

    def test_no_access_to_another_session_or_a_stale_source(self):
        self.prior["session_id"] = "other"
        self.assertEqual(self.ask("上一轮使用了深度搜索吗？"), UNKNOWN)
        self.space["runs"].pop()
        self.prior["session_id"] = self.space["session_id"]
        self.sources[0]["text"] = "changed"
        self.assertEqual(self.ask("上一轮使用了深度搜索吗？"), UNKNOWN)

    def test_withdrawn_source_blocks_the_previous_record(self):
        self.assertEqual(self.ask("上次联网了吗？", policy={"sources": []}), UNKNOWN)

    def test_no_inferences_from_enabled_skills_or_raw_answer(self):
        self.prior["workflow"] = {}
        self.assertIn("无法确认是否重新联网", details_text(self.prior))
        self.prior["evidence"] = []
        self.assertIn("无法确认", details_text(self.prior))
        self.prior["workflow"] = dict(mode="chat", search_usage={})
        self.assertIn("作为对话处理", details_text(self.prior))
        self.prior["workflow"] = dict(mode="research", search_usage={"web": 1},
                                      search_responses=dict(web=dict(received=0, failed=1)))
        self.assertIn("失败 1 次", details_text(self.prior))
        self.assertIn("没有保存外部结果", details_text(self.prior))

    def test_last_counter_excludes_inherited_trace_and_does_not_add_cumulative_counts(self):
        self.prior["workflow"] = {}
        self.prior["trace"] = [["", "本次外部查询累计 · web 1 次"], ["", "本次外部查询累计 · web 2 次 · crossref 1 次"]]
        self.assertEqual(run_receipt(self.prior)["calls"], dict(web=2, crossref=1))
        self.prior["restart"] = {"offset": 2}
        self.assertEqual(run_receipt(self.prior)["calls"], {})

    def test_methods_and_new_requests_are_not_provenance_questions(self):
        for question in ("你用到了哪些外部来源？", "上一轮有没有用到深度搜索", "上次有联网吗",
                         "你能告诉我上次联网了吗？", "Did you search the web?"):
            self.assertTrue(asks_about_search(question), question)
        for question in ("如何使用深度搜索？", "深度搜索是什么？", "你可以联网吗？",
                         "为什么要使用深度搜索？", "你能解释为什么要使用深度搜索吗？", "是否需要联网？", "Could you search the web?",
                         "请重新联网核实上次的外部数据", "如果使用了深度搜索会怎么样？",
                         "采用深度搜索，并且结合本地数据库，如何实现Agent记忆自进化？"):
            self.assertFalse(asks_about_search(question), question)

    def test_receipt_and_trace_exclude_draft_citations_and_raw_material(self):
        record = run_receipt(self.prior)
        self.assertEqual(record["refs"], [2, 3])
        self.assertEqual(record["cited"], [2])
        self.assertEqual(record["originals"], 1)
        self.assertEqual(trace_payload(self.prior)["external_search"], record)
        self.assertNotIn("private", str(record))
        self.prior["status"] = "未发布"
        self.assertEqual(run_receipt(self.prior)["cited"], [])

    def test_direct_search_exposes_real_calls_and_counts_without_promoting_metadata(self):
        config = self.config
        run = prepare_run(self.space, [], "请使用深度搜索核实 Alpha", config,
                          policy={"tools": ["library", "crossref"]})
        prompts = []
        def model(config, key, messages, **opts):
            prompts.append(messages[0]["content"])
            if "仅定位用户" in prompts[-1]:
                return '{"source":"academic"}'
            return "仅有题录"
        academic = Mock(return_value=[evidence()[2]])
        status, _ = execute(run, [], config, "", "dark", RunLimit(), lambda *_: None,
                            model=model, academic=academic)
        self.assertEqual(status, "已完成")
        academic.assert_called_once()
        self.assertEqual(run["workflow"]["search_usage"], {"crossref": 1})
        self.assertIn("Crossref 1 次", prompts[-1])
        self.assertIn("0 条取得原文片段", prompts[-1])

    def test_uncached_calls_count_provider_returns_empty_hits_and_failures_separately(self):
        allowance = Allowance(resolve(), {})
        def retrieve():
            allowance.charge("searches", channel="web")
            return allowance.observe_search("web", lambda: evidence())
        for _ in range(2):
            allowance.search("same", ["web"], retrieve)
        self.assertEqual(allowance.channel_usage(), {"web": 1})
        self.assertEqual(allowance.search_responses()["web"], {"received": 3, "failed": 0})
        allowance.observe_search("web", lambda: [])
        self.assertEqual(allowance.search_responses()["web"]["failed"], 0)
        with self.assertRaises(ValueError):
            allowance.observe_search("web", Mock(side_effect=ValueError("error")))
        self.assertEqual(allowance.search_responses()["web"], {"received": 3, "failed": 1})

    def test_budget_keeps_external_original_alongside_local_and_never_widens_audit(self):
        rows = [dict(id="local", title="Local", kind="paper", page=i, text="agent memory " * 8 + str(i),
                     level="原文") for i in range(30)]
        rows += [evidence()[2], dict(evidence()[1], id="noise", title="Other", text="unrelated"), evidence()[1]]
        task = dict(title="Agent", answer="本地【E1】", status="已完成", external_query="agent memory",
                    query="memory", material_view=dict(visible=list(range(1, 31))))
        state = dict(tasks=[task])
        body, view = assemble(rows, 275, "memory", external_query="agent memory")
        self.assertIn(33, view["visible"])
        self.assertIn(1, view["visible"])
        self.assertIn("外部网页", body)
        self.assertLessEqual(len(body.encode()), 275)
        _, view = evidence_view(state, rows, lambda *_: None, budget=275, byte_limit=True, first=[1, 2, 3])
        self.assertIn(1, view["visible"])
        self.assertIn(33, view["visible"])
        self.assertEqual(view["visible"][:2], [1, 33])
        _, narrow = evidence_view(state, rows, lambda *_: None, restrict={1}, budget=275)
        self.assertEqual(narrow["visible"], [1])

    def test_writer_receives_execution_facts_and_visible_external_source(self):
        state = dict(goal="核实记忆机制", tasks=[dict(title="检索", status="已完成", answer="核实【E2】")],
                     search_usage={"web": 2, "crossref": 1})
        calls = []
        result = summarize_node(None, run=self.prior, state=state, evidence=evidence(),
                                publish=lambda _: None, emit=lambda *_: None,
                                call=lambda system, user, *_: calls.append((system, user)) or
                                "已核对【E2】\n\n本轮未执行外部网页检索、代码审查或实验复现，以上是设计建议。")
        self.assertEqual(result["route"], "review")
        self.assertIn("本轮已发起网页检索，未执行代码审查或实验复现", result["summary"])
        self.assertEqual(state["delivery_view"]["cited"], [2])
        system, user = calls[0]
        self.assertIn("网页检索 2 次", system)
        self.assertIn("其中 1 条取得原文片段", system)
        self.assertIn("外部网页", user)
        self.assertIn("题录", user)

    def test_denial_correction_does_not_infer_web_from_crossref_or_change_quoted_examples(self):
        example = "本轮未执行网页检索。"
        self.assertEqual(check_search_disclosure(example, {"search_usage": {"crossref": 1}}, Mock()), example)
        block = "~~~\n" + example + "\n~~~\n> " + example + "\n本轮未执行网页检索的解释。"
        self.assertEqual(check_search_disclosure(block, self.prior["workflow"], Mock()), block)
