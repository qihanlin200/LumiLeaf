"""Offline regression tests for context budgets and reference-preserving selection."""
from unittest import TestCase
from unittest.mock import Mock

from lumileaf.research_agent.catalog import catalog_window
from lumileaf.research_agent.context_capacity import RunProfile, input_capacity
from lumileaf.research_agent.decisions import valid_plan
from lumileaf.research_agent.dependencies import task_label
from lumileaf.research_agent.evidence_context import review_claims
from lumileaf.research_agent.policy import resolve
from lumileaf.research_agent.report_diagrams import checked_diagram
from lumileaf.research_agent.report_tools import selected_chart
from lumileaf.research_agent.revisions import review_issues
from lumileaf.services.network import api_response_error


class CapacityTests(TestCase):
    def test_provider_window_and_measured_token_density_are_run_local(self):
        original = {"model": "offline"}
        config = RunProfile(original)
        self.assertIsNone(input_capacity(config))
        response = Mock(status_code=400)
        response.json.return_value = {"error": {
            "message": "This model's maximum context length is 16,384 tokens. You requested 27000 tokens."}}
        config.observe([], {}, api_response_error(response))
        self.assertEqual(input_capacity(config), (16384 - 2048 - 32) * 3)
        config.observe([dict(content="a" * 1000)], dict(prompt_tokens=500))
        self.assertEqual(input_capacity(config), (16384 - 2048 - 32) * 2)
        self.assertEqual(dict(config), original)
        self.assertIsNone(input_capacity(RunProfile(original)))
        config["max_input_tokens"] = 4000
        self.assertEqual(input_capacity(config), (4000 - 32) * 2)

    def test_policy_allows_explicit_increases_but_keeps_narrower_limits(self):
        global_settings = dict(max_model_calls=80, max_supplements=5, max_tasks=38,
                               max_revisions=3, parallelism=6, max_seconds=5400)
        policy = resolve(global_settings, dict(parallelism=8), dict(max_tasks=29))
        self.assertEqual(policy["max_model_calls"], 80)
        self.assertEqual(policy["max_supplements"], 5)
        self.assertEqual(policy["max_tasks"], 29)
        self.assertEqual(policy["parallelism"], 6)
        self.assertEqual(policy["max_seconds"], 5400)
        self.assertEqual(policy["max_revisions"], 1)
        self.assertEqual(task_label(27), "AA")

    def test_large_catalog_and_plans_keep_scope_and_original_ids(self):
        docs = [dict(title=f"record {i}", id=str(i), kind="paper") for i in range(101)]
        docs[-1]["title"] = "waveguide"
        self.assertEqual(len(catalog_window(docs, "")), 101)
        window = catalog_window(docs, "waveguide", budget=20)
        self.assertEqual([i for i, _ in window], [101])
        goals = [dict(text=str(i), verify="原文") for i in range(13)]
        reads = [dict(document=101, mode="pages", start=i) for i in range(1, 14)]
        task = dict(title="test", question="test", documents=[101], reads=reads)
        plan = dict(goals=goals, tasks=[task])
        self.assertTrue(valid_plan(plan, docs, 1, window=window))
        task["documents"].append(1)
        self.assertFalse(valid_plan(plan, docs, 1, window=window))

    def test_all_claims_and_review_issues_survive_validation(self):
        claims = [dict(task=1, claim=str(i), refs=[1], support="直接支持") for i in range(55)]
        self.assertEqual(len(review_claims(claims, {1}, [dict(level="原文")], 1)), 55)
        state = dict(final_reviews=[{}], requirements=[dict(id=1, text="goal", kind="analysis", verify="v")])
        issues = [dict(goal=1, block=i, reason=f"缺少第 {i} 段的依据") for i in range(1, 41)]
        review_issues(state, dict(issues=issues), ["原文"] * 40, {1})
        self.assertEqual(len(state["issue_ledger"]), 40)

    def test_large_diagrams_and_charts_still_require_verifiable_data(self):
        text = "|阶段|值|\n|---|---|\n" + "".join(f"|阶段{i}|{i}|\n" for i in range(110))
        chart = selected_chart(text, dict(kind="trend", column=2))
        self.assertEqual(len(chart["rows"]), 110)
        self.assertIsNone(selected_chart(text, dict(kind="trend", column=3)))
        edges = [{"from": f"步骤{i}", "to": f"步骤{i+1}"} for i in range(15)]
        sources = {1: "".join(f"步骤{i}到步骤{i+1}。" for i in range(15))}
        diagram = dict(kind="flowchart", block=1, edges=edges)
        self.assertEqual(len(checked_diagram(diagram, sources)["edges"]), 15)
        edges[-1]["to"] = "不存在的步骤"
        with self.assertRaises(ValueError):
            checked_diagram(diagram, sources)
