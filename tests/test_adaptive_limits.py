"""Offline coverage for adaptive research budgets, staged reading and delivery."""
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from lumileaf.research_agent.context_capacity import RunProfile, input_capacity, request_with_evidence
from lumileaf.research_agent.decisions import supplement_budget, valid_plan
from lumileaf.research_agent.local_tools import column_summary
from lumileaf.research_agent.nodes.plan import domain_error
from lumileaf.research_agent.nodes.review import draft_key
from lumileaf.research_agent.nodes.summarize import independent_edits, summarize_node
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.policy import resolve
from lumileaf.research_agent.report_design import _checked_outline, design_report
from lumileaf.research_agent.report_tools import selected_chart
from lumileaf.research_agent.review_read import return_to_source
from lumileaf.research_agent.revisions import patch_draft
from lumileaf.research_agent.service import prepare_run
from lumileaf.research_agent.storage import identify_evidence
from lumileaf.research_agent.text_tools import similar_titles
from lumileaf.research_agent.workflow import stage_config
from lumileaf.services.analysis import ModelContextLimitError, adaptive_chunks, quick_context, run_analysis
from lumileaf.services.retrieval import Passage, PassageIndex


class AdaptiveTests(TestCase):
    def test_default_task_count_independent_of_model_calls(self):
        policy = resolve(dict(max_model_calls=2))
        plan = dict(tasks=[dict(title=str(i), question="lookup", depends_on=[]) for i in range(80)])
        self.assertTrue(valid_plan(plan, [], resolve(policy)["max_tasks"]))
        self.assertFalse(valid_plan(plan, [], resolve(policy, dict(max_tasks=45))["max_tasks"]))
        self.assertEqual(resolve(dict(max_tasks=10), policy)["max_tasks"], 10)
        limits = {"a": dict(max_tasks=1), "b": {}}
        self.assertFalse(domain_error([dict(domain=k) for k in "abb"], limits))
        self.assertTrue(domain_error([dict(domain=k) for k in "aab"], limits))
        self.assertTrue(domain_error([{}], limits))

    def test_extend_requires_opt_in_and_never_reopens_a_stopped_run(self):
        limit = RunLimit()
        end = limit.deadline
        self.assertFalse(limit.extend(10))
        limit.can_extend = True
        self.assertTrue(limit.extend(10))
        self.assertEqual(limit.deadline, end + 10)
        limit.stop.set()
        self.assertFalse(limit.extend(10))

    def test_workers_slow_down_after_failures(self):
        limit = RunLimit()
        self.assertEqual(limit.worker_count(4), 4)
        limit.record_call(limit.started, None, False, False, True)
        self.assertEqual(limit.worker_count(4), 2)
        for _ in range(4):
            limit.record_call(limit.started, None, False, False, False)
        self.assertEqual(limit.worker_count(4), 4)

    def test_provider_feedback_and_stage_budgets(self):
        config = dict(endpoint="https://example.invalid/provider-a", model="m")
        error = ModelContextLimitError()
        error.context_window = 8192
        RunProfile(config).observe([], {}, error)
        self.assertLess(input_capacity(config, stage="writing"), input_capacity(config, stage="plan"))
        self.assertIsNone(input_capacity(dict(config, model="other")))
        self.assertIsNone(input_capacity(dict(config, endpoint="https://example.invalid/provider-b")))
        self.assertEqual(input_capacity(dict(config, max_input_tokens=100, count_tokens=len), sample="en"), 68)
        flash = dict(endpoint="https://api.deepseek.com", model="deepseek-flash", stage_reasoning={"audit": "high"})
        self.assertEqual(stage_config(flash, {}, "audit")["reasoning_effort"], "high")

    def test_full_reading_overflow_teaches_segmented_reading_the_window(self):
        config = dict(endpoint="https://example.invalid/reading", model="full")
        error = ModelContextLimitError()
        error.context_window = 8192
        with self.assertRaises(ModelContextLimitError):
            run_analysis([(0, "text")], config, "", "full", Mock(side_effect=error), Mock())
        self.assertEqual(input_capacity(config), input_capacity(dict(context_window=8192)))
        self.assertNotIn("context_window", config)

    def test_rebuild_prefers_reported_capacity_to_halving(self):
        cfg = RunProfile({})
        sizes = []
        def send(system, text):
            sizes.append(len(text))
            if len(sizes) == 1:
                error = ModelContextLimitError()
                error.context_window = 1000
                cfg.observe([], {}, error)
                raise error
            return "ok"
        def prepare(room):
            return "prompt", "", "x" * (room or 3000), dict(visible=[1], skipped=[])
        request_with_evidence(cfg, prepare, send, Mock())
        self.assertEqual(sizes, [3000, input_capacity(cfg) - len("prompt")])

    def test_resume_only_reuses_verified_unpublished_draft(self):
        space = dict(id="p", runs=[])
        sources = [dict(kind="text", id="a", text="abc")]
        def prepare(old=None):
            return prepare_run(space, sources, "abc", {}, old=old)
        old = prepare()
        old["evidence"] = [dict(id="a", level="原文", text="abc")]
        state = old["workflow"]
        state.update(tasks=[dict(status="已完成")], draft="abc【E1】", draft_blocks=["abc【E1】"],
                     delivery_view=dict(visible=[1]), contract={}, requirements=[dict(text="abc")])
        state["draft_key"] = draft_key(state, old["evidence"], state["draft"])
        identify_evidence(old)
        self.assertIn("resume_draft", prepare(old)["workflow"])
        state["requirements"][0]["text"] = "different"
        self.assertNotIn("resume_draft", prepare(old)["workflow"])
        state["requirements"][0]["text"] = "abc"
        sources[0]["text"] = "xyz"
        self.assertNotIn("resume_draft", prepare(old)["workflow"])

    def test_multi_source_read_is_one_pass_and_does_not_spend_a_search(self):
        limit = RunLimit()
        sources = [dict(id=i, kind="text", title=i, text="new "+i) for i in "ab"]
        evidence = [dict(s, text="prior "+s["id"], level="原文") for s in sources]
        state = dict(questions=[dict(id=1, required=True, goal=1)], final_reviews=[{}], plan_version=1,
                     issue_ledger=[dict(goal=1, status="待修订")], supplement_count=1)
        run = dict(policy=resolve())
        read = dict(question=1, ref="E1", refs=["E2"], query="new", mode="search", criterion="new")
        def check(obj):
            return return_to_source(obj, state, run, limit, sources, evidence, {1, 2}, Mock())
        self.assertTrue(check(dict(read, refs=[True])))
        self.assertTrue(check(dict(read, refs=["E3"])))
        self.assertFalse(check(read))
        self.assertEqual(len(state["review_read"]["refs"]), 2)
        self.assertTrue(check(read))
        self.assertEqual(supplement_budget(state, run), 1)

    def test_independent_edits_commit_once_with_per_batch_citations(self):
        issues = [dict(id=f"I{i}", block=i, goal=i, status="待修订", reason=f"fix {i}") for i in (1, 2)]
        state = dict(tasks=[], contract={}, final_reviews=[{}], issue_ledger=issues,
                     draft_blocks=["甲【E1】", "乙【E2】"])
        evidence = [dict(kind="paper", text=letter*13000) for letter in "ab"]
        batches, view = independent_edits(state, evidence, issues, dict(max_input_tokens=6000), RunLimit(), Mock())
        self.assertEqual([refs for _, _, refs in batches], [{1}, {2}])
        def edit(_, prompt, progress):
            block, = json.loads(prompt)["editable"]
            return json.dumps(dict(patches=[dict(block=block, text=f"修正【E{block[1:]}】")]))
        result = patch_draft(state, "", set(view["visible"]), edit, evidence=evidence, batches=batches)
        self.assertEqual(result, "修正【E1】\n\n修正【E2】")
        self.assertEqual(len(state["revision_history"]), 1)
        issues[1]["goal"] = 1
        self.assertFalse(independent_edits(state, evidence, issues, {}, RunLimit(), Mock())[0])

    def test_outline_keeps_valid_chapters_and_multiple_visuals(self):
        chapter = dict(heading="时间", focus="延迟", refs=[1], visuals=["bars", "trend", "unknown"])
        plan = json.dumps(dict(chapters=[None, dict(chapter, refs=[True]), chapter]))
        self.assertEqual(_checked_outline(plan, ["bars", "trend"], {1}), [dict(
            heading="时间", focus="延迟", refs=[1], visual="bars", visuals=["bars", "trend"])])

    def test_long_report_is_written_in_sections_and_routed_to_one_review(self):
        tasks = [dict(status="已完成", refs=[1, 2], answer="对比【E1】【E2】", title="对比")]
        outline = [dict(heading=str(i), focus="对比", refs=[i], visual="prose") for i in (1, 2)]
        state = dict(tasks=tasks, goal="对比", visual_outline=outline)
        evidence = [dict(id=c, title=c, text=c*14000, level="原文", kind="text") for c in "ab"]
        call = Mock(side_effect=["甲【E1】", "乙【E2】"])
        result = summarize_node({}, run=dict(question="对比"), state=state, evidence=evidence, emit=Mock(),
                                publish=Mock(), call=call, limit=RunLimit(), model_config=dict(max_input_tokens=8000))
        self.assertEqual(result["route"], "review")
        self.assertEqual(result["summary"], "甲【E1】\n\n乙【E2】")
        self.assertNotIn("bbbb", call.call_args_list[0].args[1])
        self.assertNotIn("aaaa", call.call_args_list[1].args[1])

    def test_chapter_layout_never_renumbers_originals(self):
        answer = "## 甲\n\n" + "a"*4000 + "\n\n## 乙\n\n" + "b"*4000
        def design(prompt, text):
            section, = json.loads(text)["sections"]
            return json.dumps(dict(groups=[dict(start=section["blocks"][0]["id"], style="note")]))
        with patch("lumileaf.research_agent.report_design.design_prompt", return_value="plan"):
            data = design_report(answer, dict(question="?", policy={}), [], RunLimit(), Mock(), design,
                                 dict(max_input_tokens=2000))
        self.assertEqual([g["start"] for g in data["plan"]["groups"]], [1, 2])

    def test_dynamic_reading_and_unicode_splitting(self):
        text = "正文🙂\n"*550
        pieces = list(adaptive_chunks([(4, text)], 129))
        self.assertTrue(all(len(p.encode()) <= 129 for p in pieces))
        self.assertEqual("".join(p.split("]\n", 1)[1] for p in pieces), text)
        scope, sample = quick_context([(0, "a"*4000 + "\nResults\nImportant finding\n" + "b"*5000)], 800)
        self.assertIn("Important finding", sample)
        self.assertIn("节选", scope)
        pages = [(i, f"word {i}") for i in range(60)]
        model = Mock(return_value="报告")
        report = run_analysis(pages, dict(context_window=32000), "", "deep", model, Mock())
        self.assertEqual(report["segments"], 1)
        self.assertIn("word 59", model.call_args_list[0].args[2][-1]["content"])

    def test_followup_more_than_thirty_sources_and_utf8_budget(self):
        index = PassageIndex([])
        passages = [Passage(i, "结论", ()) for i in range(60)]
        with patch.object(index, "ranked", return_value=passages):
            body, refs = index.context("结论", 1600, byte_limit=True)
        self.assertGreater(len(refs), 30)
        self.assertLessEqual(len(body.encode()), 1600)

    def test_large_local_data_and_precise_values(self):
        source = dict(title="data.csv", text="id,value\n" + "long_row_name,2.5\n"*30000)
        self.assertIn("30000 行", column_summary(source, "统计"))
        self.assertEqual(len(similar_titles(["x"*520]*8)), 28)
        chart = selected_chart("|名称|差值|\n|---|---|\n|甲|-1.0200300e-4 ms|\n|乙|0.3 ms|", dict(kind="bars", column=2))
        self.assertEqual(chart["rows"][0][1], "-1.0200300e-4")
        self.assertIsNone(selected_chart("|名称|差值|\n|---|---|\n|甲|1 ms|\n|乙|2 s|", dict(kind="bars", column=2)))
