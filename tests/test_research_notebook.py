"""Memory indexing, incremental saves, retrieval and isolation without network access."""
from copy import deepcopy
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from lumileaf.research_agent.memory import navigation_leads
from lumileaf.research_agent.notebook import Notebook, rows, extract
from lumileaf.research_agent.nodes.plan import planning_history
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.service import prepare_run, execute_run


class NotebookTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.book = Notebook(temp.name)
        self.sources = [dict(id="s", kind="text", title="Alpha", text="Alpha updated.")]
        self.space = dict(id="p", sources=self.sources, runs=[], sessions=[dict(id="s1", name="one"),
                          dict(id="s2", name="two")], session_id="s1")
        self.old = prepare_run(self.space, self.sources, "Alpha 机制", {})
        self.old.update(status="已完成", answer="Alpha 采用固定验证集进行评估【E1】。\n\n新版本变化需要完整记录以便复查【E1】。",
                        evidence=[dict(id="s", page=2, text="original", level="原文")],
                        workflow=dict(mode="research", goal="Alpha 机制", gap="参数范围仍需核对", tasks=[],
                                      publication=dict(verdict="PASS", cited=[1])))
        self.space["runs"].append(self.old)
        self.book.sync([self.space])

    def prepare(self, question="Alpha 的验证步骤", **kwargs):
        return prepare_run(self.space, self.sources, question, {}, memory_records=self.book.records(self.space),
                           force_research=True, **kwargs)

    def test_published_only_and_incremental_pruning(self):
        for i, status in enumerate(["失败", "已停止", "未发布", "运行中", "等待补充"]):
            self.space["runs"].append(dict(self.old, id=str(i), status=status))
        for mode in ("chat", "research"):
            self.space["runs"].append(dict(self.old, id=mode, workflow=dict(mode=mode, requirements=[{}])))
        self.book.sync([self.space])
        self.assertEqual(len(self.book.records(self.space)), 1)
        with patch("lumileaf.research_agent.notebook.extract", wraps=extract) as build:
            self.book.sync([self.space])
            build.assert_not_called()
            self.space["runs"].append(dict(self.old, id="next"))
            self.book.sync([self.space])
            self.assertEqual(build.call_count, 1)
        records = Notebook(self.book.path.parent).records(self.space)
        self.assertEqual(len(records), 2)
        self.assertEqual(len(rows(records)), 4)
        self.assertTrue(all(len(row["origins"]) == 2 for row in rows(records)))
        self.space["runs"].clear()
        self.book.sync([self.space])
        self.assertNotIn("Alpha", self.book.path.read_text())

    def test_replacement_changes_and_rebuild(self):
        revised = deepcopy(self.old)
        revised.update(id="retry", parent=self.old["id"])
        revised["workflow"]["publication"]["verdict"] = "REVISED"
        self.space["runs"].append(revised)
        self.book.sync([self.space])
        self.assertEqual(list(self.book.records(self.space)), ["retry"])
        self.assertEqual(self.book.records(self.space)["retry"]["review"], "修订后未复审")
        self.book.path.write_text("broken")
        copy = Notebook(self.book.path.parent)
        copy.sync([self.space])
        self.assertEqual(self.book.projects, copy.projects)
        self.space["source_epochs"] = {"s": 1}
        copy.sync([self.space])
        self.assertFalse(copy.records(self.space))

    def test_matches_are_bounded_background_and_not_new_evidence(self):
        run = self.prepare()
        self.assertIn("固定验证集", planning_history(run))
        self.assertNotIn("【E1】", run["memory"])
        self.assertNotIn("【E1】", planning_history(run))
        self.assertEqual(len(run["recalled"]), 4)
        tiny = prepare_run(self.space, self.sources, "Alpha 的验证步骤", dict(max_input_tokens=80),
                           memory_records=self.book.records(self.space), force_research=True)
        self.assertFalse(tiny.get("recalled"))
        self.assertEqual(run["evidence"], [])
        self.assertEqual(run["scope"]["history_sources"], ["s"])
        self.assertFalse(self.prepare("火星表面温度变化").get("recalled"))
        self.assertFalse(self.prepare(policy=dict(sources=[])).get("recalled"))
        self.assertFalse(self.prepare(policy=dict(tools=[])).get("recalled"))

    def test_cross_session_only_verified_pointers(self):
        self.space["session_id"] = "s2"
        run = self.prepare()
        self.assertNotIn("固定验证集", str(run))
        self.assertNotIn("参数范围", str(run))
        self.assertEqual(navigation_leads(run, [(1, self.sources[0])]), ["#1 p.3"])
        self.old["workflow"]["publication"]["verdict"] = "REVISED"
        self.assertFalse(self.prepare()["project_leads"])

    def test_deferred_hash_precedes_prompt_and_trace(self):
        for changed in (False, True):
            run = self.prepare(defer_versions=True)
            self.assertNotIn("固定验证集", run["memory"])
            if changed:
                self.sources[0]["text"] = "new version"
            events = []
            with patch("lumileaf.research_agent.service.execute", return_value=("已完成", "")) as execute:
                execute_run(run, self.sources, {}, "", "dark", RunLimit(), lambda _, v: events.append(v))
            self.assertNotIn("_pending_recall", execute.call_args.args[0])
            self.assertEqual("固定验证集" in run["history"], not changed)
            self.assertEqual(any(e["kind"] == "memory_recall" for e in events), not changed)
            self.assertEqual(any(e["kind"] == "trace" and "记忆召回" in e["value"] for e in events), not changed)
            self.assertNotIn("固定验证集", str(events) if changed else str(events[-1]))
