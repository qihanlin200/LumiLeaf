import json
import os
import time
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QLineEdit, QListWidget, QPushButton

from lumileaf.research_agent import capabilities as cap
from lumileaf.services import agent_connectors, codex_bridge, research_engines
from lumileaf.services.external_access import AccessStore
from lumileaf.ui.agent_connectors import AgentDialog
from tests.test_codex_skills import write_skill
from tests.ui.base import WindowTestCase


class ConnectorTests(WindowTestCase):
    def setUp(self):
        super().setUp()
        self.source = Path(self.temp.name) / "codex" / "skills"
        self.folder = write_skill(self.source, "compare-results")
        default = patch("lumileaf.research_agent.codex_skills.default_folder", return_value=self.source)
        default.start()
        self.addCleanup(default.stop)
        env = patch.dict(os.environ, CODEX_HOME=str(self.source.parent),
                         CLAUDE_CONFIG_DIR=str(Path(self.temp.name) / "Claude Home"))
        env.start()
        self.addCleanup(env.stop)
        self.window.show()
        self.panel = self.window.settings()
        self.panel.findChild(QListWidget, "SettingsNavigation").setCurrentRow(3)
        self.app.processEvents()

    def click(self, text):
        next(button for button in self.panel.findChildren(QPushButton)
             if button.text() == text and button.isVisible()).click()
        self.app.processEvents()

    def test_connect_enable_read_and_disconnect(self):
        self.assertTrue(self.window.skill_row.isHidden())
        self.click("连接")
        self.click("管理技能")
        library = self.window.skill_library
        self.assertEqual(library.catalog.count(), 1)
        self.assertEqual(library.search.text(), "Codex")
        item = library.items[library.current_key[1]]
        self.assertEqual(item.source, "Codex")
        self.assertFalse(library.options(item)["enabled"])
        library.search.setText("compare-results")
        self.assertEqual(library.catalog.count(), 1)
        library.catalog.itemWidget(library.catalog.item(0)).toggle.click()
        self.window.toggle_skills()
        picker = self.window.reading_skill
        self.assertTrue(picker.isVisible())
        self.assertEqual(picker.currentData(), "")
        picker.setCurrentIndex(picker.findData(item.id))
        calls = []

        def model(config, key, messages, **kwargs):
            calls.append(messages)
            kwargs["on_chunk"]("回答")
            return "回答"

        with patch("lumileaf.ui.window.complete", side_effect=model):
            for mode in ("quick", "full", "deep"):
                before = len(calls)
                self.window.analyze(mode=mode)
                self.wait()
                self.assertGreater(len(calls), before)
            self.window.ask(question="说明数据来源")
            self.wait()
            for call in calls:
                self.assertNotIn("逐项核对基线差异", call[0]["content"])
                self.assertIn("逐项核对基线差异", call[-1]["content"])
            self.assertNotIn("逐项核对基线差异", str(self.window.paper["messages"]))
            self.window.settings()
            write_skill(self.source, "added")
            self.click("刷新")
            self.assertEqual(sum(a.source == "Codex" for a in library.items.values()), 2)
            self.click("断开连接")
            self.panel.back.click()
            self.assertTrue(self.window.skill_row.isHidden())
            self.assertNotIn(item.id, library.items)
            self.assertNotIn(item.id, str(cap.load_profiles(self.library.root)))
            self.assertTrue((self.folder / "SKILL.md").is_file())
            self.window.ask(question="再解释一下")
            self.wait()
            self.assertNotIn("逐项核对基线差异", str(calls[-1]))
        self.assertFalse(self.errors)

    def test_invalid_then_custom_folder(self):
        custom = Path(self.temp.name) / "empty"
        custom.mkdir()
        with patch("lumileaf.ui.connectors.QFileDialog.getExistingDirectory", return_value=str(custom)):
            self.click("选择目录")
        self.assertEqual(self.panel.findChild(QLineEdit, "CodexSkillsPath").text(), str(custom))
        self.click("连接")
        self.assertNotIn("codex_skills", cap.load_profiles(self.library.root))
        write_skill(custom, "custom")
        self.click("连接")
        self.assertEqual(cap.load_profiles(self.library.root)["codex_skills"], str(custom))

    def agent_click(self, action):
        next(button for button in self.panel.findChildren(QPushButton)
             if button.accessibleName() == action and button.isVisible()).click()
        self.app.processEvents()

    def test_reverse_bridge_has_independent_lifecycle(self):
        self.agent_click("Codex 安装技能")
        self.assertEqual(codex_bridge.status(), "installed")
        self.click("连接")
        self.assertEqual(len(cap.connected_skills(cap.load_profiles(self.library.root))), 1)
        self.agent_click("Codex 移除技能")
        self.assertEqual(codex_bridge.status(), "absent")
        self.assertTrue((self.folder / "SKILL.md").exists())
        self.assertEqual(cap.load_profiles(self.library.root)["codex_skills"], str(self.source))

    def test_engine_selection_reaches_research_without_a_skill_install(self):
        self.window.config.update(model="deepseek-flash", endpoint="https://api.deepseek.com")
        with patch.object(research_engines, "executable", return_value="/mock/codex"):
            self.panel.refresh_connectors()
            self.app.processEvents()
            self.agent_click("切换到 Codex")
            self.assertEqual(research_engines.load(self.library.root), ("codex", ""))
            self.assertEqual(codex_bridge.status(), "absent")
            self.assertNotIn("codex_skills", cap.load_profiles(self.library.root))
            self.panel.back.click()
            self.window.toggle_research()
            w = self.window.research_workspace
            self.app.processEvents()
            self.assertTrue(w.engines.isVisible())
            self.assertEqual(w.engines.currentData(), "codex")
            w.composer.setPlainText("你好")
            with patch("lumileaf.services.codex_runtime.run_turn", return_value="你好，欢迎提问。") as turn:
                w.start()
                deadline = time.monotonic() + 6
                while w.active and time.monotonic() < deadline:
                    self.app.processEvents()
                    time.sleep(.01)
            self.assertIsNone(w.active)
            self.assertFalse(self.errors)
            turn.assert_called_once()
            config, key = turn.call_args.args[:2]
            self.assertEqual((config["model"], key), ("deepseek-flash", "test"))
            self.assertEqual(config["codex_executable"], "/mock/codex")
            run = w.selected()["runs"][-1]
            self.assertEqual(run["research_engine"], "codex")
            self.assertEqual(run["answer"], "你好，欢迎提问。")
            self.window.settings()
            self.app.processEvents()
            self.agent_click("切换到 LumiLeaf")
            self.assertEqual(research_engines.load(self.library.root), ("native", ""))
            self.assertEqual(w.engines.currentData(), "native")
            self.assertNotIn("Codex", w.composer.placeholderText())

    def test_custom_and_claude_are_independent(self):
        directory = Path(self.temp.name) / "My Agent" / "skills"

        def enter_agent():
            dialog = QApplication.activeModalWidget()
            dialog.name.setText("My Agent")
            dialog.path.setText(str(directory))
            dialog.submit.click()
            if dialog.isVisible():
                dialog.reject()

        QTimer.singleShot(0, enter_agent)
        self.agent_click("添加 Agent")
        self.agent_click("My Agent 安装技能")
        self.agent_click("Claude Code 安装技能")
        claude = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "skills"
        self.assertEqual(codex_bridge.status(claude), "installed")
        self.assertEqual(codex_bridge.status(directory), "installed")
        self.assertEqual(codex_bridge.status(), "absent")
        self.assertNotIn("Codex", codex_bridge.skill_path(claude).read_text())
        store = AccessStore(self.library.root)
        agent = agent_connectors.agents(store)[-1]
        with self.assertRaises(ValueError):
            agent_connectors.forget_agent(store, agent)
        self.panel.refresh_connectors()
        self.app.processEvents()
        self.agent_click("My Agent 移除技能")
        agent_connectors.forget_agent(store, agent)
        self.assertEqual(len(agent_connectors.agents(store)), 2)
        self.assertFalse(codex_bridge.skill_path(directory).exists())
        self.assertEqual(codex_bridge.status(claude), "installed")
        self.assertFalse(store.clients())

    def test_custom_conflict_and_duplicate_paths(self):
        store = AccessStore(self.library.root)
        directory = self.source.parent / "another"
        for name, path in [(" ", directory), ("CODEX", directory), ("Other", self.source),
                           ("Agent", "relative/path")]:
            with self.assertRaises(ValueError):
                agent_connectors.save_agent(store, name, str(path))
        agent_connectors.save_agent(store, "Test", str(directory))
        agent = agent_connectors.agents(store)[-1]
        agent_connectors.save_agent(store, "Renamed", str(directory), agent)
        renamed = agent_connectors.agents(store)[-1]
        self.assertEqual(renamed.id, agent.id)
        self.assertEqual(renamed.name, "Renamed")
        path = codex_bridge.install(directory)
        path.write_text("personal notes")
        for operation in (codex_bridge.install, codex_bridge.uninstall):
            with self.assertRaises(ValueError):
                operation(directory)
        agent_connectors.forget_agent(store, renamed)
        self.assertEqual(path.read_text(), "personal notes")

    def test_mcp_pairing_copies_config_without_granting_permissions(self):
        store = AccessStore(self.library.root)
        dialog = AgentDialog(store, self.window)
        dialog.name.setText("Other client")
        dialog.mode.setCurrentIndex(1)
        self.assertTrue(dialog.path.isHidden())
        with patch("lumileaf.ui.external_access.QApplication.clipboard") as clipboard:
            dialog.submit.click()
            config = json.loads(clipboard.return_value.setText.call_args.args[0])["mcpServers"]["lumileaf"]
        client, = store.clients()
        self.assertEqual(client["name"], "Other client")
        self.assertEqual(client["rules"], {})
        self.assertEqual(config["args"][-1], "mcp")
        self.assertEqual(config["env"], {"LUMILEAF_TOKEN_FILE": str(store.key_path(client["id"]))})
        self.assertEqual(len(agent_connectors.agents(store)), 2)
        store.revoke(client["id"])
        self.assertFalse(store.key_path(client["id"]).exists())
