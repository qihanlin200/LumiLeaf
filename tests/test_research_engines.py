import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from lumileaf.research_agent import RunLimit
from lumileaf.research_agent.execution_path import execution_path
from lumileaf.research_agent.service import prepare_run, execute_run
from lumileaf.services import codex_runtime, research_engines


class ResearchEngineTests(unittest.TestCase):
    def setUp(self):
        self.space = dict(id="topic", runs=[])
        self.sources = [dict(id="visible", title="Alpha", text="research evidence", kind="text"),
                        dict(id="hidden", title="Secret", text="research confidential", kind="text")]
        self.config = dict(research_engine="codex", model="deepseek-flash", endpoint="https://api.deepseek.com")
        self.events = []
        self.limit = RunLimit()

    def execute(self, agent, question="research", **options):
        self.run_state = prepare_run(self.space, self.sources, question, self.config, defer_versions=True,
                                     policy=dict(sources=["visible"], skills=[]), **options)
        with patch.object(codex_runtime, "run_turn", side_effect=agent) as turn:
            execute_run(self.run_state, self.sources, self.config, "test", None, self.limit,
                        lambda _, event: self.events.append(event))
        self.turn = turn
        return self.events[-1]["value"]

    def test_default_persists_and_resume_retains_original_engine(self):
        with TemporaryDirectory() as root:
            self.assertEqual(research_engines.load(root), ("native", ""))
            binary = Path(root) / "codex"
            binary.touch(mode=0o700)
            research_engines.save(root, "codex", str(binary))
            profile = {"model": "deepseek-flash"}
            research_engines.configure(root, profile)
            self.assertEqual(profile["research_engine"], "codex")
            self.assertEqual(profile["model"], "deepseek-flash")
            research_engines.configure(root, profile, {"id": "old"})
            self.assertNotIn("research_engine", profile)
            self.assertNotIn("codex_executable", profile)
            binary.unlink()
            with self.assertRaisesRegex(ValueError, "未找到"):
                research_engines.configure(root, profile)

    def test_agent_directs_evidence_review_and_release(self):
        def agent(config, key, instructions, prompt, tools, invoke, limit, emit):
            self.assertEqual(key, "test")
            self.assertEqual(config["model"], "deepseek-flash")
            self.assertNotIn("Secret", prompt)
            self.assertEqual([tool["name"] for tool in tools], ["library"])
            self.assertFalse(invoke("library", {"document": 2, "query": "research"})[0])
            self.assertFalse(invoke("search", {"query": "research"})[0])
            self.assertFalse(invoke("library", {"query": "research", "page": 1})[0])
            self.assertFalse(invoke("shell", {"query": "research"})[0])
            for _ in range(2):
                success, text = invoke("library", {"query": "research"})
                self.assertTrue(success)
                self.assertIn("【E1】", text)
                self.assertNotIn("confidential", text)
            return "研究证据【E1】。"

        async def audit(url, headers, payload, consume, *args):
            self.assertEqual(url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(headers["Authorization"], "Bearer test")
            self.assertIn("research evidence", payload["messages"][-1]["content"])
            verdict = json.dumps(dict(verdict="PASS", covers_request=True, coverage=[[1]]))
            consume("data: " + json.dumps(dict(choices=[dict(delta=dict(content=verdict), finish_reason="stop")])))

        with patch("lumileaf.services.network.cancellable_stream", audit):
            status, text = self.execute(agent, force_research=True)
        self.assertEqual((status, text), ("已完成", "研究证据【E1】。"))
        self.assertEqual(len(self.run_state["evidence"]), 1)
        self.assertEqual(self.run_state["workflow"]["publication"]["verdict"], "PASS")
        self.assertTrue(execution_path(self.run_state))
        self.assertNotIn("confidential", str(self.events))

    def test_no_fallback_on_unavailable_engine(self):
        status, text = self.execute(codex_runtime.EngineError("Codex 未启动"))
        self.assertEqual((status, text), ("失败", "Codex 未启动"))
        self.assertNotIn("publication", self.run_state["workflow"])

    def test_disabled_research_allows_codex_lookup_without_a_research_report(self):
        def agent(config, key, instructions, prompt, tools, invoke, limit, emit):
            self.assertIn("研究模式已停用", instructions)
            self.assertTrue(invoke("library", {"query": "research"})[0])
            return "研究证据【E1】。"
        status, answer = self.execute(agent, capability_version="snapshot")
        self.assertEqual((status, answer), ("已完成", "研究证据【E1】。"))
        self.assertEqual(self.run_state["workflow"]["mode"], "lookup")
        self.assertFalse(self.run_state["workflow"]["tasks"])
        self.assertNotIn("publication", self.run_state["workflow"])

    def test_restarting_at_plan_preserves_restart_metadata_and_runs_codex(self):
        self.execute(codex_runtime.EngineError("未启动"), force_research=True)
        old = self.run_state
        old["status"] = "失败"
        self.space["runs"].append(old)
        retry = prepare_run(self.space, self.sources, old["question"], self.config, old=old,
                            restart_node="plan", command="重新规划", policy=old["policy"])
        self.assertEqual(retry["restart"]["node"], "plan")
        self.assertEqual(retry["research_engine"], "codex")
        with patch.object(codex_runtime, "run_turn", side_effect=codex_runtime.EngineError("重新启动")) as turn:
            execute_run(retry, self.sources, self.config, "test", None, RunLimit(),
                        lambda _, event: self.events.append(event))
        turn.assert_called_once()
        self.assertEqual(self.events[-1]["value"], ("失败", "重新启动"))

    def test_pdf_tool_is_page_specific_and_supplies_no_path(self):
        import fitz
        with TemporaryDirectory() as root:
            path = Path(root) / "fixture.pdf"
            with fitz.open() as pdf:
                pdf.new_page().insert_text((72, 72), "Unrelated page")
                pdf.new_page().insert_text((72, 72), "Evidence from the second page")
                pdf.save(path)
            self.sources[0] = dict(id="visible", title="Study", kind="paper", path=str(path))

            def agent(config, key, instructions, prompt, tools, invoke, limit, emit):
                ok, text = invoke("library", {"query": "evidence", "document": 1, "page": 2})
                self.assertTrue(ok)
                self.assertIn("second page", text)
                self.assertIn("p.2", text)
                self.assertNotIn("Unrelated", text)
                self.assertNotIn(str(path), prompt + text)
                return "错误引用【E99】"

            self.assertEqual(self.execute(agent)[0], "未发布")
            self.assertEqual(self.run_state["evidence"][0]["page"], 1)
            self.assertNotIn("publication", self.run_state["workflow"])

    def test_no_private_query_forwarding(self):
        def agent(config, key, instructions, prompt, tools, invoke, limit, emit):
            self.assertIn("search", {t["name"] for t in tools})
            self.assertFalse(invoke("search", {"query": "private text from a paper"})[0])
            return "未查到"
        self.assertEqual(self.execute(agent, "research", web_search=True)[0], "未发布")
        self.assertEqual(self.limit.allowance.snapshot()["searches"], 0)

    def test_stop_and_revocation_prevent_reading(self):
        def revoke(config, key, instructions, prompt, tools, invoke, limit, emit):
            limit.authorized = lambda: False
            invoke("library", {"query": "research"})
            self.fail("revocation ignored")
        self.assertEqual(self.execute(revoke)[0], "已停止")
        self.assertTrue(self.limit.revoked)
        self.assertFalse(self.run_state["evidence"])

    def test_uncited_or_invented_evidence_cannot_be_published(self):
        self.assertEqual(self.execute(lambda *args: "研究证据【E999】", force_research=True)[0], "未发布")
        self.assertNotIn("publication", self.run_state["workflow"])

    def test_offline_and_query_restrictions(self):
        def agent(config, key, instructions, prompt, tools, invoke, limit, emit):
            self.assertNotIn("search", {t["name"] for t in tools})
            self.assertFalse(invoke("search", {"query": "research"})[0])
            return "无法确认"
        self.assertEqual(self.execute(agent, "仅用本地资料 research", web_search=True)[0], "未发布")

    def test_catalog_stays_local(self):
        status, result = self.execute(AssertionError, "知识库有哪些资料？")
        self.assertEqual(status, "已完成")
        self.assertIn("Alpha", result)
        self.turn.assert_not_called()
