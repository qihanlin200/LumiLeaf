"""Offline checks for request-specific inference and selective draft revisions."""
import json
from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from lumileaf.research_agent import capabilities
from lumileaf.research_agent.nodes.summarize import writing_context
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.policy import Allowance, resolve
from lumileaf.research_agent.report_design import design_report, plan_report
from lumileaf.research_agent.revisions import issue_context, patch_draft, review_issues
from lumileaf.research_agent.service import prepare_run
from lumileaf.research_agent.workflow import execute, writing_config
from lumileaf.services.network import complete


FLASH = dict(model="deepseek-flash", endpoint="https://api.deepseek.com/v1")


class WritingTests(TestCase):
    def test_effort_is_scoped_and_preserves_user_options(self):
        state = dict(purpose="apply")
        for config in (dict(FLASH, endpoint="https://api.deepseek.com.example.com"),
                       dict(FLASH, model="custom"), dict(FLASH, thinking={"type": "disabled"}),
                       dict(FLASH, reasoning_effort="max")):
            self.assertIs(writing_config(config, state), config)
        for contested in (dict(conflicts=[{}]), dict(questions=[dict(status="冲突")])):
            self.assertIs(writing_config(FLASH, dict(state, **contested)), FLASH)
        self.assertIs(writing_config(FLASH, dict(purpose="paper_review"), audit=True), FLASH)
        self.assertEqual(writing_config(FLASH, state, audit=True)["reasoning_effort"], "low")
        self.assertNotIn("reasoning_effort", FLASH)

    def test_network_payload_only_uses_supported_effort(self):
        payloads = []
        async def respond(url, headers, payload, consume, cancel, request_id):
            payloads.append(payload)
            consume('data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}')

        with patch("lumileaf.services.network.cancellable_stream", respond):
            for config in (writing_config(FLASH, dict(purpose="apply")), FLASH,
                           dict(FLASH, endpoint="https://example.com", reasoning_effort="low")):
                self.assertEqual(complete(config, "", [], lambda _:None, cancel=RunLimit()), "ok")
        self.assertEqual([p.get("reasoning_effort") for p in payloads], ["low", None, None])

    def test_report_uses_existing_method_steps_and_preserves_templates(self):
        method = capabilities.method_profile(capabilities.CATALOG["method.mem"])
        self.assertGreater(len(method.instructions["plan"]), len(method.instructions["report"]))
        self.assertIn("召回", method.instructions["report"])
        creator = capabilities.method_profile(capabilities.CATALOG["method.creator"])
        self.assertNotIn("report", creator.instructions)

    def test_context_deduplicates_but_preserves_explicit_focus_and_unknowns(self):
        state = dict(frame=dict(documents=["opaque-doc"], decision="排序"), focus="保留回滚",
                     subject="怎么更新", goal="怎么更新",
                     requirements=[dict(id=1, text="方案", kind="implementation", verify="可恢复")],
                     questions=[dict(id=1, goal=1, question="方案", version=7, required=True,
                                     unknown="没有重试上限", finding="细节【E2】")])
        original = deepcopy(state)
        body = writing_context(state, dict(question="怎么更新"), {1})
        self.assertEqual(state, original)
        self.assertEqual(body.count("怎么更新"), 1)
        self.assertEqual(body.count("方案"), 1)
        for field in ("没有重试上限", "保留回滚", "可恢复", "〔引用待验证〕"):
            self.assertIn(field, body)
        self.assertNotIn("opaque-doc", body)


class VisualPlanningTests(TestCase):
    def setUp(self):
        self.run = dict(policy=resolve(), question="比较两种策略")
        self.state = dict(tasks=[dict(answer="甲比乙快【E1】", refs=[1])])
        self.evidence = [dict(title="测试", kind="text", text="甲与乙的测试数据")]
        self.chapter = dict(heading="耗时", focus="比较同口径耗时", refs=[1], visual="bars")
        self.call = Mock(return_value=json.dumps(dict(chapters=[self.chapter])))
        self.limit = RunLimit()

    def plan(self, **config):
        return plan_report(self.run, self.state, self.evidence, self.limit, Mock(), self.call, config)

    def test_plan_respects_permissions_stop_and_reserves_delivery_calls(self):
        self.run["policy"] = resolve(dict(skills=[]))
        self.assertEqual(self.plan(), [])
        self.run["policy"] = resolve(dict(local_tools=["local.mer"]))
        self.assertEqual(self.plan(max_input_tokens=36), [])
        self.limit.finish.set()
        self.assertEqual(self.plan(), [])
        self.limit.finish.clear()
        self.limit.allowance = Allowance(self.run["policy"], dict(model_calls=32))
        self.assertEqual(self.plan(), [])
        self.call.assert_not_called()
        self.limit.allowance = Allowance(self.run["policy"], dict(model_calls=31))
        self.assertEqual(self.plan()[0]["visual"], "prose")
        self.assertNotIn("bars", json.loads(self.call.call_args.args[1])["visuals"])

    def test_outline_uses_all_records_and_complete_text_when_they_fit(self):
        self.state["tasks"] = [dict(title=str(i), answer="发现" * 400 + "末尾") for i in range(15)]
        self.state["questions"] = [dict(finding="问题" * 200 + "末尾") for _ in range(17)]
        self.evidence *= 30
        self.evidence[-1] = dict(title="题" * 180, text="证据" * 500 + "末尾")
        chapter = dict(self.chapter, refs=list(range(1, 31)), focus="条件" * 80)
        self.call.return_value = json.dumps(dict(chapters=[chapter] * 11))
        self.assertEqual(len(self.plan(context_window=128000)), 11)
        data = json.loads(self.call.call_args.args[1])
        self.assertEqual([len(data[k]) for k in ("findings", "questions", "evidence")], [15, 17, 30])
        self.assertTrue(data["findings"][-1]["finding"].endswith("末尾"))
        self.assertTrue(data["questions"][-1]["finding"].endswith("末尾"))
        self.assertEqual(data["evidence"][-1]["excerpt"], self.evidence[-1]["text"])

    def test_outline_budget_counts_json_and_preserves_late_reference_numbers(self):
        self.evidence = [dict(title="图文", text='测"试' * 50) for _ in range(45)]
        self.state["questions"] = [dict(finding="优先核查", refs=[45])]
        self.call.return_value = json.dumps(dict(chapters=[dict(self.chapter, refs=[45])]))
        self.assertTrue(self.plan(max_input_tokens=1300))
        system, text = self.call.call_args.args
        self.assertLessEqual(len((system + text).encode()), (1300 - 32) * 3)
        entries = json.loads(text)["evidence"]
        self.assertEqual(entries[0]["ref"], 45)
        self.assertLess(len(entries), 45)
        self.call.return_value = json.dumps(dict(chapters=[dict(self.chapter, refs=[44])]))
        self.assertEqual(self.plan(max_input_tokens=1300), [])

    def test_long_task_does_not_displace_the_original_or_cut_an_answer(self):
        self.state["tasks"][0]["answer"] = "长任务" * 3000
        self.assertTrue(self.plan(max_input_tokens=1300))
        data = json.loads(self.call.call_args.args[1])
        self.assertEqual(data["findings"], [])
        self.assertEqual(data["evidence"][0]["excerpt"], self.evidence[0]["text"])

    def test_bad_outline_is_optional_and_never_supplies_unknown_sources(self):
        for item in [dict(refs=[2]), dict(refs=[True]), dict(focus="<script>"), dict(heading="【E1】")]:
            self.call.return_value = json.dumps(dict(chapters=[dict(self.chapter, **item)]))
            self.assertEqual(self.plan(), [])
        self.call.side_effect = TimeoutError
        self.assertEqual(self.plan(), [])
        self.state["final_reviews"] = [dict(verdict="REWORK")]
        self.call.reset_mock()
        self.assertEqual(self.plan(), [])
        self.call.assert_not_called()

    def test_delivery_only_shares_visual_intent_from_approved_chapters(self):
        answer = "结论【E1】\n\n## 耗时\n\n|对象|时延|\n|---|---|\n|甲|2 ms【E1】|\n|乙|4 ms【E1】|"
        layout = Mock(return_value=json.dumps(dict(figures=[dict(block=2, kind="bars", column=2)])))
        outline = self.plan() + [dict(self.chapter, heading="已移除的内容")]
        result = design_report(answer, self.run, self.evidence, self.limit, Mock(), layout, {},
                               cited=[1], outline=outline)
        sent = json.loads(layout.call_args.args[1])
        self.assertEqual(sent["outline"], [dict(heading="耗时", visual="bars")])
        self.assertEqual(sent["sections"][1]["blocks"][0]["text"], answer.split("\n\n")[-1])
        self.assertEqual(result["plan"]["figures"][0]["kind"], "bars")

    def test_changed_heading_uses_only_approved_block_ids_for_visual_suggestions(self):
        answer = "研究范围\n\n## 新标题\n\n同条件对比【E1】\n\n另有观察【E2】"
        layout = Mock(return_value='{"engine":"native"}')
        design_report(answer, self.run, self.evidence, self.limit, Mock(), layout, {},
                      cited=[1], outline=self.plan() + [dict(self.chapter, refs=[2], visual="compare")])
        sent = json.loads(layout.call_args.args[1])
        self.assertEqual(sent["candidates"], {"bars": [2]})
        self.assertNotIn("耗时", layout.call_args.args[1])

    def test_approved_table_supplies_verbatim_items_despite_invalid_layout_options(self):
        table = "|阶段|变化|\n|---|---|\n|准备|尚未开放【E1】|\n|试点|开放一周【E1】|"
        request = dict(groups=[dict(start=999)], figures=[dict(block=1, kind="timeline", from_table=True)])
        def design(text):
            return design_report(text, self.run, self.evidence, self.limit, Mock(),
                                 Mock(return_value=json.dumps(request)), {})["plan"]
        result = design(table)
        self.assertEqual(result["groups"], [])
        self.assertEqual(result["figures"][0]["items"], [
            dict(block=1, label="准备", detail="尚未开放"), dict(block=1, label="试点", detail="开放一周")])
        for invalid in (table.replace("阶段", "阶段|编号"), table.replace("尚未", "尚【E1】未"),
                        table.replace("试点", ""), "正文\n" + table):
            self.assertEqual(design(invalid)["figures"], [])


class GroupedReviewTests(TestCase):
    def setUp(self):
        self.state = dict(purpose="apply", requirements=[], contract={}, final_reviews=[{}],
                          draft_blocks=["失败保留旧版本【E1】", "处理失败则删除旧版本", "未修改"])
        self.issue = dict(reason="失败语义不一致", block=2,
                          reuse=dict(source=1, old="删除旧版本", quote="保留旧版本"))

    def add_issue(self, issue):
        reason = review_issues(self.state, dict(issues=[issue]), self.state["draft_blocks"], {1})
        self.assertEqual(reason, "")

    def test_grouped_edit_uses_one_call_only_for_authorized_targets(self):
        self.add_issue(dict(self.issue, related_blocks=["B3"]))
        call = Mock(return_value=json.dumps(dict(replacements=["处理失败则保留旧版本", "保留旧版本"])))
        summary = patch_draft(self.state, "材料", {1}, call)
        self.assertTrue(summary.startswith("失败保留旧版本【E1】"))
        call.assert_called_once()
        data = json.loads(call.call_args.args[1])
        self.assertEqual(data["editable"], ["B2", "B3"])
        self.assertNotIn("history", data["issues"][0])
        self.assertTrue(self.state["issue_ledger"][0]["history"])
        self.assertEqual(self.state["revision_history"][0]["blocks"], [2, 3])

    def test_out_of_range_related_blocks_never_expand_scope(self):
        self.add_issue(dict(self.issue, related_blocks=[3, 99]))
        self.assertEqual([i["block"] for i in issue_context(self.state)], [2])

    def test_ambiguous_or_generated_text_falls_back_to_editor(self):
        for change in (dict(source=2), dict(quote="保存旧版本"), dict(old="错处"),
                       dict(quote="保留旧版本【E1】"), dict(source=0)):
            with self.subTest(change=change):
                state = deepcopy(self.state)
                issue = dict(self.issue, reuse=dict(self.issue["reuse"], **change))
                review_issues(state, dict(issues=[issue]), state["draft_blocks"], {1})
                original = deepcopy(state)
                call = Mock(return_value="{}")
                self.assertIsNone(patch_draft(state, "", {1}, call))
                call.assert_called_once()
                receipt, = state.pop("revision_history")
                self.assertEqual(receipt["blocks"], [])
                self.assertEqual(set(receipt["failed"]), {"B2"})
                self.assertEqual(state, original)

    def test_local_copy_skips_editor_and_sends_revised_text_to_layout(self):
        calls, audits, designs = [], [], []
        outlines, writers = [], []
        def model(config, key, messages, **kwargs):
            system, prompt = (m["content"] for m in messages)
            calls.append(config.get("reasoning_effort"))
            if "综合子任务结果" in system:
                self.assertEqual(config.get("thinking"), {"type": "disabled"})
            if system.startswith("你是 Answer Layout"):
                data = json.loads(prompt)
                if "visuals" in data:
                    outlines.append(data)
                    return json.dumps(dict(chapters=[dict(heading="更新条件", focus="对比成功与失败",
                                                          refs=[1], visual="decision")]))
                designs.append(data)
                return json.dumps(dict(engine="native", groups=[dict(start=1, style="lead")]))
            if "仅定位用户" in system:
                return json.dumps(dict(source="library", purpose="apply"))
            if "制定研究计划" in system:
                return json.dumps(dict(tasks=[dict(title="规则", question="失败", documents=[1])]))
            if "评估关键主张" in system:
                return json.dumps(dict(action="finish", updates=[
                    dict(id=1, finding="保留旧版本", status="足够", refs=[1])]))
            if "综合子任务结果" in system:
                writers.append(prompt)
                return "\n\n".join(self.state["draft_blocks"])
            if "独立审查最终草稿" in system:
                audits.append(json.loads(prompt))
                if len(audits) == 1:
                    return json.dumps(dict(verdict="REWORK", issues=[self.issue]))
                return json.dumps(dict(verdict="PASS", covers_request=True, coverage=[[1,2]]))
            if "独立的文章编辑" in system:
                self.assertEqual(json.loads(prompt)["paragraphs"]["2"], "处理失败则保留旧版本")
                return json.dumps(dict(verdict="PASS", basis="处理失败", action="保留旧版本",
                                       result="旧版本", consistent=True, comparison="两处均在失败时保留旧版本"))
            self.fail(system[:80])
        sources = [dict(id="a", kind="text", title="更新", text="更新失败保留旧版本")]
        run = prepare_run(dict(id="local-copy"), sources, "失败时如何更新", FLASH, force_research=True)
        events = Mock()
        status, answer = execute(run, sources, FLASH, "", "dark", RunLimit(), events, model=model)
        self.assertEqual(status, "已完成", answer)
        self.assertEqual(calls, [None, "low", "low", None, None, "low", None])
        self.assertEqual(len(outlines), 1)
        self.assertIn("更新失败保留旧版本", outlines[0]["evidence"][0]["excerpt"])
        self.assertIn("对比成功与失败", writers[0])
        self.assertIn("decision", writers[0])
        self.assertNotIn("outline", designs[0])  # The revised text has no matching heading.
        self.assertNotIn("对比成功与失败", json.dumps(audits, ensure_ascii=False))
        self.assertEqual(len(designs), 1)
        self.assertEqual([b["text"] for part in designs[0]["sections"] for b in part["blocks"]],
                         answer.split("\n\n"))
        saved, = [args[1]["report_design"] for args, _ in events.call_args_list if args[0] == "answer_layout"]
        self.assertEqual(saved["answer_id"], run["workflow"]["publication"]["answer_id"])
        self.assertEqual(saved["plan"]["groups"][0]["style"], "lead")
        self.assertEqual(len(audits), 1)
        self.assertEqual(run["workflow"]["revision_history"][0]["blocks"], [2])
        self.assertEqual(answer.split("\n\n"), [audits[0]["blocks"]["B1"], "处理失败则保留旧版本",
                                                    audits[0]["blocks"]["B3"]])
        self.assertNotEqual(run["workflow"]["publication"]["snapshot"],
                            run["workflow"]["final_reviews"][0]["snapshot"])
        self.assertTrue(run["workflow"]["revision_history"][0]["local"])
        self.assertEqual(run["workflow"]["publication"]["verdict"], "REVISED")
