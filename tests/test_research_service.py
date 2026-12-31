"""Regression coverage for research migration, checkpoint reuse and event ownership."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from lumileaf.research_agent.service import execute_run, prepare_run
from lumileaf.research_agent.storage import ResearchStore, identify_evidence
from lumileaf.ui.research import ResearchWorkspace


class ResearchServiceTests(unittest.TestCase):
    def setUp(self):
        self.space = {"id": "project", "sources": [], "runs": []}
        self.sources = [{"id": "source", "kind": "text", "text": "original"}]
        self.config = {"model": "test", "id": "profile"}

    def prepare(self, **kwargs):
        return prepare_run(self.space, self.sources, "question", self.config, **kwargs)

    def test_turn_modes_are_checked_and_kept_out_of_skill_prompts(self):
        modes = ["research_mode", "deep_search"]
        old = self.prepare(requested_skills=modes + ["game"], mention_text="@Research Mode @Deep Search @Game Studies question")
        self.assertTrue(old["force_research"] and old["web_search"] and old["paper_search"])
        self.assertEqual(old["requested_skills"], ["game"])
        self.assertEqual(old["scope"]["requested_modes"], modes)
        retry = self.prepare(old=old)
        self.assertEqual(retry["requested_modes"], modes)
        self.assertTrue(retry["paper_search"] and retry["web_search"])
        self.assertEqual(retry["mention_text"], old["mention_text"])
        with self.assertRaisesRegex(ValueError, "停用"):
            self.prepare(old=old, policy={"skills": ["game"]})
        with self.assertRaisesRegex(ValueError, "没有可用"):
            self.prepare(requested_skills=["deep_search"], policy={"tools": ["library"]})

    def test_explicit_search_in_current_request_uses_the_same_mode_and_policy_as_a_mention(self):
        for question in ("请帮我使用深度搜索查找相关论文", "结合本地数据库，并采用深度搜索查证",
                         "请结合本地数据库使用深度搜索核查", "帮我深度搜索一下 ACE",
                         "请用 Deep Search 核对结论", "Please use deep search for ACE"):
            with self.subTest(question=question):
                run = prepare_run(self.space, self.sources, question, self.config, policy={"tools": ["library", "web"]})
                self.assertEqual(run["requested_modes"], ["deep_search"])
                self.assertTrue(run["web_search"])
                self.assertFalse(run["paper_search"])
                self.assertEqual(run["question"], question)
                self.assertEqual(run["scope"]["requested_modes"], run["requested_modes"])
        with self.assertRaisesRegex(ValueError, "没有可用"):
            prepare_run(self.space, [], "采用深度搜索查证", self.config, policy={"tools": ["library"]})

    def test_search_discussion_and_local_constraints_do_not_enable_network(self):
        for question in ("深度搜索是什么？", "如何使用深度搜索？", "不要采用深度搜索，分析 ACE",
                         "请采用深度搜索，但不要联网", "使用深度搜索，只用本地资料", "请解释“使用深度搜索”",
                         "请翻译以下示例：“你好，采用深度搜索查资料”", "采用深度搜索有什么好处？",
                         "采用深度搜索需要哪些条件？", "使用深度搜索，但仅限本地", "不用再进行深度搜索",
                         "Do not use deep search", "/mindmap 采用深度搜索"):
            with self.subTest(question=question):
                run = prepare_run(self.space, self.sources, question, self.config, history="请使用深度搜索")
                self.assertNotIn("requested_modes", run)
                self.assertFalse(run["academic"] or run["deep_search_enabled"])

    def test_legacy_switches_do_not_override_new_capability_restrictions(self):
        old = self.prepare(force_research=True, web_search=True, policy=dict(skills=["game"]))
        policy = dict(skills=["research_mode", "deep_search", "game"])
        resumed = self.prepare(old=old, web_search=True, policy=policy, capability_version="updated")
        self.assertTrue(resumed["force_research"] and resumed["web_search"])
        self.assertFalse(resumed["paper_search"])
        self.assertEqual(old["policy"]["skills"], ["game"])
        with self.assertRaisesRegex(ValueError, "研究模式已停用"):
            self.prepare(old=old, policy=dict(skills=["game"]), capability_version="updated")
        with self.assertRaisesRegex(ValueError, "深度搜索已停用"):
            self.prepare(old=old, web_search=True, policy=dict(skills=["research_mode"]), capability_version="updated")

    def test_resume_reuses_only_matching_content_and_configuration(self):
        old = self.prepare()
        old["evidence"] = [{"id": "source", "text": "original", "line": 1}]
        old["scanned"] = 1
        continued = self.prepare(old=old)
        self.assertEqual(continued["evidence"], old["evidence"])
        self.assertEqual(continued["task_id"], old["task_id"])
        self.assertNotEqual(continued["id"], old["id"])
        self.sources[0]["text"] = "changed"
        self.assertEqual(self.prepare(old=old)["evidence"], [])
        self.sources[0]["text"] = "original"
        self.config["model"] = "other"
        self.assertEqual(self.prepare(old=old)["scanned"], 0)
        self.assertEqual(self.prepare(old=old, web_search=True)["evidence"], [])

    def test_pdf_version_uses_content_and_missing_file_prevents_reuse(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.pdf"
            path.write_bytes(b"old")
            self.sources = [{"id": "pdf", "kind": "paper", "path": str(path)}]
            old = self.prepare()
            old["scanned"] = 1
            path.write_bytes(b"new")
            self.assertEqual(self.prepare(old=old)["scanned"], 0)
            path.unlink()
            missing = self.prepare()
            missing["scanned"] = 1
            self.assertEqual(self.prepare(old=missing)["scanned"], 0)

    def test_migration_backs_up_once_and_preserves_citation_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "research-spaces.json"
            run = dict(id="old", status="运行中", answer="【E2】",
                       evidence=[{"id": "a", "text": "first"}, {"id": "b", "text": "second"}])
            self.space["runs"] = [run]
            original = json.dumps([self.space])
            path.write_text(original)
            store = ResearchStore(path)
            migrated = store.load()
            result = migrated[0]["runs"][0]
            self.assertEqual(result["status"], "已中断")
            self.assertEqual(result["answer"], "【E2】")
            self.assertEqual(result["citation_map"]["2"], result["evidence"][1]["evidence_id"])
            self.assertEqual(store.load(), migrated)
            self.assertEqual(path.with_suffix(".v1.bak").read_text(), original)

    def test_checkpoints_freeze_the_active_run_and_cannot_overwrite_newer_saves(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spaces.json"
            store = ResearchStore(path)
            run = dict(id="r", status="运行中", trace=[])
            spaces = [dict(id="topic", runs=[dict(id="old", status="已完成"), run]),
                      dict(id="other", runs=[])]
            store.save(spaces)
            run["trace"].append("开始")
            stale = store.checkpoint(run)
            run["trace"].append("取证")
            with patch.object(json, "dumps", wraps=json.dumps) as dumps:
                newest = store.checkpoint(run)
                self.assertIs(dumps.call_args.args[0], run)
            frozen = json.loads(json.dumps(spaces))
            run["trace"].append("审查")
            newest()
            stale()
            self.assertEqual(json.loads(path.read_text()), frozen)
            pending = store.checkpoint(run)
            run["status"] = "已完成"
            store.save(spaces)
            pending()
            self.assertEqual(json.loads(path.read_text()), spaces)

    def test_selection_survives_queued_checkpoint_and_full_save_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "spaces.json"
            store = ResearchStore(path)
            run = dict(id="r", status="运行中", trace=[])
            sessions = [dict(id=i, name=i) for i in ("first", "second")]
            space = dict(id="topic", sessions=sessions, runs=[run], session_id="first")
            store.save([space])
            run["trace"].append("新事件")
            pending = store.checkpoint(run)
            original = path.read_bytes()
            space["session_id"] = "second"
            store.save_selection([space])
            self.assertEqual(path.read_bytes(), original)
            pending()
            loaded = ResearchStore(path).load()
            self.assertEqual(loaded[0]["session_id"], "second")
            self.assertEqual(loaded[0]["runs"][0]["trace"], ["新事件"])
            store.save_selection(loaded)
            loaded[0]["session_id"] = "first"
            store.save(loaded)
            self.assertEqual(store.load()[0]["session_id"], "first")
            for stale in ("{", "[]", '{"topic": "deleted"}'):
                store.selection_path.write_text(stale)
                self.assertEqual(store.load()[0]["session_id"], "first")

    def test_failed_save_preserves_previous_file_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "research-spaces.json"
            path.write_text("[]")
            with patch("lumileaf.research_agent.storage.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    ResearchStore(path).save([self.space])
            self.assertEqual(path.read_text(), "[]")
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])

    def test_evidence_ids_stable_across_runs_with_same_source_version(self):
        run = self.prepare()
        run["evidence"] = [{"id": "source", "text": "original", "line": 1}]
        identify_evidence(run)
        other = self.prepare()
        other["evidence"] = [{"id": "source", "text": "original", "line": 1}]
        identify_evidence(other)
        self.assertEqual(run["citation_map"], other["citation_map"])
        other.pop("citation_map")
        with patch("lumileaf.research_agent.storage.content_id", side_effect=AssertionError("重复计算证据标识")):
            identify_evidence(other)
        self.assertEqual(run["citation_map"], other["citation_map"])

    def test_worker_events_are_independent_sequenced_and_omit_request_bodies(self):
        run = self.prepare()
        evidence = [{"id": "source", "text": "original"}]

        def workflow(*args):
            emit = args[-1]
            emit("checkpoint", evidence)
            emit("trace_model", {"messages": ["private"], "response": "private"})
            evidence.clear()
            return "已完成", "answer"

        events = []
        with patch("lumileaf.research_agent.service.execute", side_effect=workflow):
            execute_run(run, [], self.config, "", "", None,
                        lambda kind, value: events.append((kind, value)))
        self.assertEqual([value["sequence"] for _, value in events], [1, 2])
        self.assertEqual(events[0][1]["project_id"], "project")
        self.assertEqual(events[0][1]["value"][0]["text"], "original")
        self.assertEqual(events[-1][1]["kind"], "done")
        self.assertNotIn("private", json.dumps(events))

    def test_ui_ignores_stale_and_duplicate_events(self):
        class Workspace:
            active = ({"id": "project"}, {"id": "run", "event_sequence": 2}, None)
        workspace = Workspace()
        for project, run, sequence in [("other", "run", 3), ("project", "old", 3),
                                        ("project", "run", 2)]:
            ResearchWorkspace.on_event(workspace, "run_event",
                                       dict(project_id=project, run_id=run, sequence=sequence))
        self.assertEqual(workspace.active[1]["event_sequence"], 2)
        workspace.active = None
        ResearchWorkspace.on_event(workspace, "run_event", {})


if __name__ == "__main__":
    unittest.main()


class ResearchStreamingTests(unittest.TestCase):
    def test_chunks_append_and_schedule_throttled_refresh(self):
        class Timer:
            running = False
            def isActive(self):
                return self.running
            def start(self):
                self.running = True

        class Workspace:
            active = ({"id": "project"}, {"id": "run"}, None)
            active_here = Mock(return_value=True)
            follow_turn = Mock()
            trace_refresh = Timer()
            trace_save = Timer()

        workspace = Workspace()
        ResearchWorkspace.on_event(workspace, "chunk", "第一段")
        ResearchWorkspace.on_event(workspace, "chunk", "第二段")
        workspace.follow_turn.assert_called_once_with(workspace.active[1], bottom=True)
        self.assertEqual(workspace.active[1]["stream_answer"], "第一段第二段")
        self.assertTrue(workspace.active[1]["stream_dirty"])
        self.assertTrue(workspace.trace_refresh.running)
        self.assertTrue(workspace.trace_save.running)
