"""Offline checks for the first-party adapter, including a real workflow with a fixed actor."""
from copy import deepcopy
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from lumileaf.research_agent.policy import resolve
from lumileaf.research_agent.storage import content_id
from lumileaf.research_agent.workflow import execute
from scripts.research_eval.context50 import native, load, save, sha
from scripts.research_eval.fixtures import CASES, CONFIG, Tape, build_sources


class NativeTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root/"results"

    def test_page_credit_requires_bound_evidence_not_typed_pages(self):
        answer = "改善 24/56=42.86%，54/596=9.06%。1,350 到 1,103，降幅 18.30%。【E3】 [P10:1]"
        meta = dict(issues=[], status="已完成", verdict="PASS", answer_hash=content_id(answer),
                    pages={"3": "[P10:2]"})
        self.assertEqual(native.grade("C2", meta, answer)["coverage"], 80)
        meta["pages"]["3"] = "[P10:1]"
        self.assertEqual(native.grade("C2", meta, answer)["coverage"], 100)
        for changes in (dict(status="未发布"), dict(pages={}), dict(pages={"3": "[P10:999]"}),
                        dict(answer_hash="changed"), dict(issues=["scope"])):
            with self.assertRaises(ValueError):
                native.grade("C2", dict(meta, **changes), answer)

    def test_live_guard_and_manifest(self):
        with patch.object(native, "runtime") as runtime, patch("sys.stderr"), self.assertRaises(SystemExit):
            native.main(["run", str(self.root), "--out", str(self.out)])
        runtime.assert_not_called()
        with patch.object(native, "validate", return_value={"cases": ["A1"]}):
            with self.assertRaises(ValueError):
                native.preflight(self.root, ["A1", "A1"])
            with self.assertRaises(ValueError):
                native.preflight(self.root, ["B2"])

    def test_unpublished_review_cause_survives_scoring_without_draft(self):
        doc = dict(build_sources(self.root)[0], id="P01")
        docs = [doc]
        actor = Tape("implementation", docs, "merged")
        data = (CONFIG, "unused-test-secret", {}, resolve(dict(tools=["library"], max_searches=0)), lambda: True)

        def invalid(config, key, messages, **kwargs):
            if "独立审查最终草稿" in messages[0]["content"]:
                return '{"verdict":"PASS","coverage":[],"reason":"private reviewer text"}'
            return actor(config, key, messages, **kwargs)

        with patch.object(native, "VERSIONS", {"P01": sha(Path(doc["path"]))}), \
                patch.object(native, "runtime", return_value=data), \
                patch.dict(CASES, implementation=(CASES["implementation"][0], "P01", "Delta procedure")), \
                patch("socket.socket.connect", side_effect=AssertionError("network")), \
                patch("lumileaf.research_agent.service.execute", partial(execute, model=invalid)):
            native.run(self.out, ["A1"], docs)
            row, = native.score(self.out)["rows"]
        self.assertFalse(row["valid"])
        self.assertEqual(row["review"]["model_verdict"], "PASS")
        self.assertEqual(row["failure"]["category"], "记录校验")
        self.assertIn("目标覆盖", row["failure"]["reason"])
        self.assertIn("目标覆盖", (self.out/"report.md").read_text())
        self.assertFalse((self.out/"runs/A1/answer.md").exists())
        for path in self.out.rglob("*.json"):
            self.assertNotIn("private reviewer text", path.read_text())
            self.assertNotIn("追加可逆补丁", path.read_text())

    def test_multi_goal_support_receipt_round_trip(self):
        support = {3: dict(block=2, ref="E1"), 10: dict(block=1, ref="E9")}
        correction = dict(kind="原文依据核对", trigger="目标 3、10 缺少原文依据。", status="已通过", support=support)
        state = dict(final_reviews=[dict(model_verdict="PASS", correction=correction)])
        meta = native.diagnostics(dict(status="已完成", workflow=state))
        digest = content_id(meta)
        save(self.root/"review.json", meta)
        loaded = load(self.root/"review.json")
        self.assertEqual(digest, content_id(loaded))
        self.assertEqual(loaded["review"]["correction"]["support"]["10"], support[10])

    def test_end_to_end_no_reissue_and_tampered_answer(self):
        doc = dict(build_sources(self.root)[0], id="P01")
        docs = [doc]
        versions = {"P01": sha(Path(doc["path"]))}
        actor = Tape("implementation", docs, "merged")
        data = (CONFIG, "unused-test-secret", {}, resolve(dict(tools=["library"], max_searches=0)), lambda: True)
        with patch.object(native, "VERSIONS", versions), patch.object(native, "runtime", return_value=data), \
                patch.dict(CASES, implementation=(CASES["implementation"][0], "P01", "Delta procedure")), \
                patch("socket.socket.connect", side_effect=AssertionError("network")) as connect, \
                patch("lumileaf.research_agent.service.execute", partial(execute, model=actor)):
            native.run(self.out, ["A1"], docs)
            first = native.score(self.out)
            self.assertTrue(first["passed"], first["rows"])
            self.assertEqual(first["pilot"]["delivered"], 1)
            self.assertEqual(first["remaining"]["coverage"], dict(n=0, mean=None))
            self.assertEqual(first["rows"][0]["pages"], {"1": "[P01:2]"})
            self.assertEqual(first["rows"][0]["calls"], len(actor.turns))
            self.assertTrue(first["rows"][0]["layout"])
            requests = first["rows"][0]["requests"]
            self.assertEqual(len(requests), len(actor.turns))
            self.assertIsNotNone(first["rows"][0]["provider_wall_ms"])
            for entry in requests:
                self.assertLessEqual(entry.keys(), {"stage", "start_ms", "elapsed_ms", "first_ms",
                                                    "failed", "reasoning_effort", "prompt_tokens",
                                                    "completion_tokens", "reasoning_tokens", "cached_input_tokens"})
            self.assertEqual(sum(first["rows"][0]["stage_calls"].values()), len(actor.turns))
            self.assertEqual(native.score(self.out, min_coverage=100)["below_threshold"], ["A1"])
            calls = len(actor.turns)
            native.run(self.out, ["A1"], docs)
            self.assertEqual(calls, len(actor.turns))
            with self.assertRaises(ValueError):
                native.run(self.out, ["A1", "A2"], docs)
            connect.assert_not_called()
        for file in self.out.rglob("*.json"):
            self.assertNotIn("unused-test-secret", file.read_text(encoding="utf8"))
            self.assertNotIn("Append a reversible", file.read_text(encoding="utf8"))
        folder = self.out/"runs/A1"
        meta = load(folder/"result.json")
        save(folder/"result.json", dict(meta, pages={"1": "[P13:5]"}))
        self.assertFalse(native.score(self.out)["passed"])
        save(folder/"result.json", meta)
        (folder/"answer.md").write_text("tampered", encoding="utf8")
        self.assertFalse(native.score(self.out)["passed"])
        (folder/"result.json").unlink()
        with self.assertRaisesRegex(ValueError, "禁止自动重发"):
            native.run_one(self.out, "A1", docs, data)
        self.assertEqual(native.score(self.out)["pilot"]["delivered"], 0)

    def test_regression_detects_swapped_check_even_at_equal_coverage(self):
        row = dict(case="A1", status="已完成", valid=True, coverage=60, anchors=["13.5"],
                   checks=[dict(label="a", hit=True), dict(label="b", hit=False)])
        old = dict(conditions=dict(model="same"), rows=[row], regressions=[])
        current = deepcopy(old)
        current["rows"][0]["checks"].reverse()
        native.compare(current, old)
        self.assertEqual(current["regressions"], ["A1"])
        self.assertEqual(current["rows"][0]["lost"], ["a"])
        current["conditions"]["model"] = "changed"
        with self.assertRaises(ValueError):
            native.compare(current, old)
