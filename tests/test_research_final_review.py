"""Final review replays on immutable drafts. All model replies are local fixtures."""
from copy import deepcopy
import json
from unittest import TestCase

from lumileaf.services.analysis import ModelContextLimitError
from lumileaf.research_agent.materials import segment
from lumileaf.research_agent.nodes.review import review_node
from lumileaf.research_agent.nodes.summarize import summarize_node
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.policy import Allowance, resolve
from lumileaf.research_agent.review_materials import review_plan, review_sources
from lumileaf.research_agent.workflow import deliver_node


def paper(text, **fields):
    return dict(id="doc", kind="paper", page=2, text=text, **fields)


class FinalReviewTests(TestCase):
    def setUp(self):
        self.calls = []
        self.blocks = ["先收集轨迹【E1】，再写入【E2】。"]
        self.rows = [paper("alpha " * 1600), paper("beta " * 1900)]
        self.state = dict(goal_version=1, plan_version=1, tasks=[], purpose="apply",
                          requirements=[dict(id=1, kind="implementation", text="实现", verify="流程完整",
                                             status="待完善")], delivery_view={}, conflicts=[])
        self.run = dict(question="如何实现？", policy=resolve({}))
        self.limit = RunLimit()
        self.config = {}
        self.common = dict(state=self.state, run=self.run, limit=self.limit, evidence=self.rows,
                           publish=lambda phase: None, emit=lambda *a: None)

    def assess(self, system, text):
        data = json.loads(text)
        self.calls.append((system, data))
        if "batch" in data:
            return json.dumps(dict(verdict="PASS", checked=data["batch"]))
        return json.dumps(dict(verdict="PASS", covers_request=True, coverage=[[1]]))

    def review(self, assess=None):
        result = review_node(dict(summary="\n\n".join(self.blocks)), **self.common,
                             model_config=self.config, assess=assess or self.assess)
        self.audit = self.state["final_reviews"][-1]
        return result

    def test_all_citations_past_legacy_cutoff_reach_one_request_and_publish(self):
        self.rows.extend([paper("gamma " * 1600), paper("delta " * 1600)])
        self.blocks.extend(["实现条件【E3】。", "失败后回退【E4】。"])
        self.state["delivery_view"]["excerpts"] = [dict(ref=1, spans=[[0, 100]])]
        before = deepcopy(self.rows)
        result = self.review()
        self.assertEqual(result["route"], "deliver")
        self.assertEqual(len(self.calls), 1)
        actual = self.calls[0][1]["evidence"]
        self.assertGreater(len(actual), 24000)
        self.assertEqual(actual, "".join(segment(i, row, "原文") for i, row in enumerate(self.rows, 1)))
        self.assertEqual(self.audit["skipped"], [])
        self.assertEqual(self.audit["coverage"], [[1]])
        self.assertEqual(self.rows, before)
        status, text = deliver_node(result, **self.common)["result"]
        self.assertEqual((status, text), ("已完成", "\n\n".join(self.blocks)))

    def test_fragmented_article_is_rewritten_once_then_delivered(self):
        self.state.update(tasks=[dict(answer="已有发现", goals=[1])], contract={})
        self.blocks = ["材料清单【E1】。", "篇目二【E2】。"]
        def reject(system, text):
            self.assertIn("rewrite_article", system)
            return json.dumps(dict(verdict="REWORK", rewrite_article=True, remaining_checked=True,
                                   reason="没有解题主线", issues=[dict(block=2, goal=1, reason="没有说明衔接",
                                                                     suggestion="解释前一步的结果如何使用")]))
        self.assertEqual(self.review(reject)["route"], "summarize")
        self.assertNotIn("baseline_id", self.audit)
        def write(system, text, progress):
            self.assertIn("解释前一步的结果如何使用", text)
            self.assertIn(self.blocks[0], text)
            return "先收集轨迹【E1】，再按轨迹中的位置写入【E2】。"
        result = summarize_node({}, state=self.state, run=self.run, evidence=self.rows, publish=lambda *_: None,
                                emit=lambda *_: None, call=write)
        self.assertEqual(result["route"], "deliver")
        self.blocks = self.state["draft_blocks"]
        self.assertEqual(len(self.blocks), 1)
        self.assertEqual(len(self.state["final_reviews"]), 1)
        self.assertEqual(self.state["approval"]["verdict"], "REVISED")
        self.assertEqual(self.state["issue_ledger"][0]["status"], "已修改，未复审")

    def test_scope_uses_existing_purpose_and_keeps_counterevidence(self):
        self.rows.extend([paper("negative"), paper("baseline")])
        self.state["claims"] = [dict(refs=[3], support="冲突"), dict(refs=[4], support="直接支持")]
        for mode, expected, guide in (("apply", [1, 2, 3], "工程推演"),
                                      ("paper_review", [1, 2, 3, 4], "基线可比性"),
                                      ("general", [1, 2, 3], "解释是否清楚")):
            with self.subTest(mode=mode):
                self.state.pop("final_reviews", None)
                self.state["purpose"] = mode
                self.assertEqual(self.review()["route"], "deliver")
                self.assertEqual(self.audit["visible"], expected)
                system, data = self.calls[-1]
                self.assertIn(guide, system)
                self.assertEqual(data["purpose"], mode)
                self.assertIn("negative", data["evidence"])
        self.assertEqual(len(self.calls), 3)

    def test_uncited_ratio_counterevidence_reaches_the_same_review_and_editor(self):
        self.run["question"] = "20% 的分母是什么？"
        self.blocks = ["没有查到相关占比【E1】。"]
        self.rows.append(paper("20% of evaluated pairs", level="原文",
                               ratio_role="比例原文", ratio_score=5))

        def assess(system, text):
            data = json.loads(text)
            self.calls.append((system, data))
            return json.dumps(dict(verdict="REWORK", issues=[dict(
                block="B1", goal=1, reason="E3 直接报告了分母", suggestion="核对评估组合",
                requires_source=True)]))

        self.assertEqual(self.review(assess)["route"], "summarize")
        self.assertEqual(len(self.calls), 1)
        system, data = self.calls[0]
        self.assertIn("分母", system)
        self.assertEqual(data["ratio_sources"], {"E3": "比例原文"})
        self.assertIn("20% of evaluated pairs", data["evidence"])
        self.assertEqual(self.audit["requested"], [1])
        self.assertEqual(self.audit["visible"], [1, 3])
        self.assertIn(3, self.state["issue_ledger"][0]["refs"])

    def test_purpose_change_invalidates_approval(self):
        result = self.review()
        self.state["purpose"] = "paper_review"
        self.assertEqual(deliver_node(result, **self.common)["result"][0], "未发布")
        self.assertNotIn("publication", self.state)

    def test_no_original_or_missing_id_stops_before_model(self):
        self.rows[0]["kind"] = "academic"
        self.rows[1]["text"] = " "
        self.blocks.append("缺失【E33】")
        self.assertEqual(self.review()["route"], "end")
        self.assertEqual(self.audit["invalid_blocks"], [1, 2])
        self.assertEqual(self.calls, [])

    def test_smaller_window_preserves_all_uses_of_a_single_source(self):
        first = "The scheduler uses an alpha gate for writes."
        last = "The controller uses a beta gate to restore."
        self.rows[:] = [paper(first + "\n\n" + "filler " * 5000 + ".\n\n" + last)]
        self.blocks = ["alpha【E1】", "beta【E1】"]
        self.config.update(context_window=4800, max_output_tokens=800)
        self.assertEqual(self.review()["route"], "deliver")
        self.assertEqual(len(self.calls), 1)
        body = self.calls[0][1]["evidence"]
        self.assertIn(first, body)
        self.assertIn(last, body)
        self.assertNotIn("filler", body)
        self.assertEqual(len(self.audit["excerpts"][0]["spans"]), 2)

    def test_overflow_does_not_dispatch_more_reviews(self):
        def reject_once(system, text):
            self.assess(system, text)
            raise ModelContextLimitError("overflow")
        self.assertEqual(self.review(reject_once)["route"], "end")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.audit["visible"], [])
        self.assertEqual(self.audit["skipped"], [1, 2])

    def test_section_title_cannot_displace_cited_numbers(self):
        intro = "Limitations\nThe alpha procedure prevents repeated updates to prior knowledge."
        body = "AppWorld fell from 18,282 tokens at 66.7 to 122 tokens at 57.1."
        self.rows[:] = [paper(intro + "\n\n" + body + "\n\n" + "filler " * 5000 + ".",
                              heading="Limitations")]
        self.blocks = ["alpha 由 18282、66.7 降至 122、57.1【E1】"]
        self.state["delivery_view"]["excerpts"] = [dict(ref=1, spans=[[0, len(intro)]])]
        self.config.update(context_window=4600)
        self.assertEqual(self.review()["route"], "deliver")
        actual = self.calls[0][1]["evidence"]
        self.assertIn(body, actual)
        self.assertIn(intro, actual)
        self.assertNotIn("filler", actual)

    def test_known_overflow_batches_all_originals_on_one_snapshot(self):
        self.config.update(max_input_tokens=5800)
        self.assertEqual(self.review()["route"], "deliver")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0][1]["batch"], self.calls[1][1]["prechecked"])
        self.assertEqual(self.calls[0][1]["blocks"], self.calls[1][1]["blocks"])
        self.assertCountEqual(self.audit["visible"], [1, 2])
        self.assertEqual(self.audit["skipped"], [])
        self.assertEqual(len(self.state["final_reviews"]), 1)

    def test_provider_window_repartitions_only_before_any_review_output(self):
        def reject_large(system, text):
            if not self.calls:
                self.calls.append((system, json.loads(text)))
                exc = ModelContextLimitError("overflow")
                exc.context_window = 6600
                raise exc
            return self.assess(system, text)

        self.assertEqual(self.review(reject_large)["route"], "deliver")
        self.assertEqual(len(self.audit["batches"]), 2)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.config, {})

    def test_incomplete_batch_cannot_publish(self):
        self.config.update(max_input_tokens=5800)
        self.assertEqual(self.review(lambda *_: '{"verdict":"PASS","checked":[]}')["route"], "end")
        self.assertEqual(self.audit["skipped"], [1, 2])
        self.assertNotIn("approval", self.state)

    def test_batch_objection_survives_final_pass(self):
        self.config.update(max_input_tokens=5800)

        def reject(system, text):
            response = self.assess(system, text)
            if "batch" in json.loads(text):
                return json.dumps(dict(verdict="REWORK", issues=[dict(block=1, goal=1, reason="参数缺少原文支持")]))
            return response

        self.assertEqual(self.review(reject)["route"], "summarize")
        self.assertEqual([b["verdict"] for b in self.audit["batches"]], ["REWORK", "PASS"])
        self.assertEqual(self.audit["verdict"], "REWORK")
        self.assertNotIn("approval", self.state)

    def test_rejection_covers_all_originals_in_one_call(self):
        def rework(system, text):
            self.assess(system, text)
            return json.dumps(dict(verdict="REWORK", issues=[
                dict(block=1, goal=1, reason="草稿中的参数值与原文不符。")]))
        self.assertEqual(self.review(rework)["route"], "summarize")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.audit["batches"][0]["verdict"], "REWORK")
        self.assertEqual(self.audit["skipped"], [])
        self.assertNotIn("approval", self.state)

    def test_all_blocks_contain_invalid_references(self):
        self.blocks = ["alpha【E1】【E999】"]
        self.assertEqual(self.review()["route"], "end")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.audit["invalid_blocks"], [1])

    def test_invalid_record_does_not_request_repair(self):
        def incomplete(system, text):
            self.assess(system, text)
            return '{"verdict":"PASS","checked":[]}'
        self.assertEqual(self.review(incomplete)["route"], "end")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.audit["failure"], "记录校验")
        self.assertNotIn("approval", self.state)

    def test_trailing_commas_only_no_additional_review(self):
        def respond(system, text):
            self.assess(system, text)
            return '{"verdict":"PASS","covers_request":true,"coverage":[[1,]],"reason":"保留,}",}'
        self.assertEqual(self.review(respond)["route"], "deliver")
        self.assertEqual(self.audit["reason"], "保留,}")
        self.assertEqual(self.audit["local_corrections"], ["JSON 尾逗号"])
        self.assertEqual(len(self.calls), 1)

    def test_unlocated_issue_corrects_position_only_before_edit(self):
        self.blocks.append("下一步调用【E1】。")
        responses = iter([dict(verdict="REWORK", issues=[dict(goal=1, reason="缺恢复步骤", requires_source=True)]),
                          dict(blocks=["B2"])])
        result = self.review(lambda *_: json.dumps(next(responses)))
        self.assertEqual(result["route"], "summarize")
        self.assertEqual(self.state["revision_count"], 1)
        item, = self.state["issue_ledger"]
        self.assertEqual((item["block"], item["reason"], item["requires_source"]), (2, "缺恢复步骤", True))
        self.assertNotIn("approval", self.state)

    def test_location_cannot_drop_issue_or_escalate_decision(self):
        self.blocks.append("第二段【E2】")
        responses = iter([dict(verdict="REWORK", issues=[dict(goal=1, reason="缺恢复步骤")]),
                          dict(blocks=[2], verdict="PASS")])
        self.assertEqual(self.review(lambda *_: json.dumps(next(responses)))["route"], "end")
        self.assertEqual(self.audit["failure"], "问题定位")
        self.assertEqual(self.audit["correction"]["status"], "未通过")
        self.assertNotIn("revision_count", self.state)

    def test_location_requires_budget_for_both_correction_and_edit(self):
        self.blocks.append("第二段【E2】")
        self.limit.allowance = Allowance(dict(max_model_calls=1), {})
        def respond(system, text):
            self.assess(system, text)
            return json.dumps(dict(verdict="REWORK", issues=[dict(goal=1, reason="缺步骤")]))
        self.assertEqual(self.review(respond)["route"], "end")
        self.assertEqual(len(self.calls), 1)
        self.assertIn("额度", self.state["withheld"])

    def test_bad_correction_rejected_without_third_call(self):
        for reply in (dict(coverage=[[2]]), dict(coverage=[[1]], verdict="PASS"),
                      dict(coverage=[[1]], approved_blocks=[1]), dict(coverage=[[1]], resolutions=[])):
            with self.subTest(reply=reply):
                self.setUp()
                responses = iter([dict(verdict="PASS", covers_request=True, coverage=[["E1"]]), reply])
                result = self.review(lambda *_: json.dumps(next(responses)))
                self.assertEqual(result["route"], "end")
                self.assertEqual(self.audit["correction"]["status"], "未通过")
                self.assertNotIn("approval", self.state)

    def test_snapshot_change_during_mapping_repair_invalidates_result(self):
        def respond(system, text):
            if "仅补正" in system:
                self.rows[0]["text"] = "changed"
                return '{"coverage":[[1]]}'
            return '{"verdict":"PASS","covers_request":true,"coverage":[["E1"]]}'
        self.assertEqual(self.review(respond)["route"], "end")
        self.assertIn("依据发生变化", self.state["withheld"])
        self.assertNotIn("approval", self.state)

    def test_all_location_decisions_required_before_mutating_any_issue(self):
        self.blocks.append("准备动作【E2】。")
        responses = iter([dict(verdict="REWORK", issues=[dict(reason="缺少恢复步骤"),
                                                        dict(reason="没有说何时写回")]),
                          dict(blocks=[1, None])])
        result = self.review(lambda *_: json.dumps(next(responses)))
        self.assertEqual(result["route"], "end")
        self.assertEqual([i["block"] for i in self.state["issue_ledger"]], [None, None])
        self.assertNotIn("revision_count", self.state)

    def test_missing_primary_evidence_stays_unpublished_without_support(self):
        self.blocks.append("无引用结论。")
        self.state["requirements"][0]["kind"] = "mechanism"
        def respond(system, text):
            self.assess(system, text)
            if "只核对已有草稿" in system:
                return '{"support":[null]}'
            return json.dumps(dict(verdict="PASS", covers_request=True, coverage=[[2]]))
        self.assertEqual(self.review(respond)["route"], "end")
        self.assertIn("缺少原文依据", self.state["withheld"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.audit["correction"]["status"], "未通过")

    def test_omitted_support_links_original_cited_paragraph_only(self):
        self.rows[0]["text"] = "Checkpoint progress and faithfully resume after handoffs."
        self.blocks = ["持久化检查点允许跨上下文恢复【E1】。", "因此重启后先恢复最近一次检查点。"]
        self.state["requirements"][0].update(id=5, text="重启时如何恢复", kind="mechanism")
        support = dict(block=1, ref="E1", quote="Checkpoint progress and faithfully resume",
                       reason="第一段给出第二段恢复操作所依赖的检查点机制。")
        responses = iter([dict(verdict="PASS", covers_request=True, coverage=[[2]]), dict(support=[support])])
        result = self.review(lambda *_: json.dumps(next(responses)))
        self.assertEqual(result["route"], "deliver")
        self.assertEqual(result["summary"], "\n\n".join(self.blocks))
        self.assertEqual(self.audit["unsupported_goals"], [5])
        self.assertEqual(self.audit["checks"][0]["blocks"], ["B2", "B1"])
        self.assertEqual(self.audit["correction"]["support"], {5: dict(block=1, ref="E1")})
        status, text = deliver_node(result, **self.common)["result"]
        self.assertEqual((status, text), ("已完成", result["summary"]))

    def test_support_must_be_verbatim_visible_and_already_cited_by_selected_block(self):
        support = dict(block=1, ref="E1", quote="alpha alpha alpha", reason="来源已有原文")
        for delta in (dict(quote="not in this source"), dict(block=2), dict(ref="E99"),
                      dict(reason=""), dict(ref="E2"), dict(verdict="PASS")):
            with self.subTest(delta=delta):
                self.setUp()
                self.blocks = ["机制【E1】。", "缺依据。", "另一处【E2】。"]
                self.state["requirements"][0]["kind"] = "mechanism"
                responses = iter([dict(verdict="PASS", covers_request=True, coverage=[[2]]),
                                  dict(support=[dict(support, **delta)])])
                self.assertEqual(self.review(lambda *_: json.dumps(next(responses)))["route"], "end")
                self.assertNotIn("approval", self.state)
                self.assertEqual(self.audit["correction"]["status"], "未通过")

    def test_limited_approval_cannot_expand_during_correction(self):
        self.blocks.append("未批准【E2】。")
        responses = iter([dict(verdict="LIMITED", approved_blocks=[1], coverage=[["E1"]]),
                          dict(coverage=[[1, 2]])])
        result = self.review(lambda *_: json.dumps(next(responses)))
        self.assertEqual(result["route"], "deliver")
        self.assertNotIn("未批准", result["summary"])
        self.assertEqual(self.state["approval"]["verdict"], "LIMITED")

    def test_unaffordable_batches_fail_before_any_model_call(self):
        self.config.update(max_input_tokens=5800)
        self.limit.allowance = Allowance(dict(max_model_calls=1), {})
        self.assertEqual(self.review()["route"], "end")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.audit["skipped"], [1, 2])
        self.assertIn("一次审核", self.audit["error"])

    def test_context_uses_serialized_payload_and_preserves_indivisible_evidence(self):
        self.config.update(context_window=4096)
        self.rows[:] = [paper('value "x" \n' * 1400, reading="algorithm")]
        self.blocks = ["value【E1】"]
        self.assertEqual(self.review()["route"], "end")
        self.assertIn("E1", self.audit["error"])
        self.assertEqual(self.calls, [])

    def test_counterexample_and_supplement_stay_in_final_batch(self):
        self.state.update(draft_blocks=self.blocks, review_read=dict(refs=[3]),
                          questions=[dict(against=[2])])
        self.rows.append(paper("counterexample"))
        order, protected = review_sources(self.state, self.rows, [1, 2])
        batches, estimate = review_plan(self.state, self.rows, order, protected, "audit",
                                        dict(blocks=self.blocks), dict(max_input_tokens=5000))
        self.assertEqual([b[0] for b in batches], [[1], [2, 3]])
        self.assertLess(estimate["available"], estimate["capacity"])
