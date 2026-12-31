"""The native composer uses real capability scopes and offline, intercepted jobs."""
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QListWidget, QPushButton

from lumileaf.research_agent import capabilities
from lumileaf.services import research_engines
from lumileaf.services.profiles import active_profile, new_profile, normalize_profiles
from tests.ui.base import WindowTestCase


class ComposerTests(WindowTestCase):
    def setUp(self):
        super().setUp()
        flash = dict(new_profile(), name="快速阅读", model="deepseek-flash", endpoint="https://api.deepseek.com",
                     stage_reasoning={"audit": "low"})
        gpt = dict(new_profile(), name="通用", model="gpt-4.1")
        self.window.profile_config.update(normalize_profiles(dict(profiles=[flash, gpt])))
        self.window.config = active_profile(self.window.profile_config)
        self.window.resize(1280, 800)
        self.window.show()
        self.window.toggle_research()
        self.w = w = self.window.research_workspace
        self.space = dict(id="topic", name="对比", runs=[], sources=[])
        w.spaces.append(self.space)
        w.add_space_item("对比")
        w.space_list.setCurrentRow(0)
        self.editor = w.composer
        self.editor.setFocus()
        self.app.processEvents()

    def options(self):
        items = self.w.skill_picker.list
        return [items.item(i).text() for i in range(items.count())]

    def test_input_grows_upward_and_scrollbar_stays_above_send(self):
        editor, send = self.editor, self.w.send
        bar = editor.verticalScrollBar()
        QTest.qWait(20)
        initial = editor.height()
        send_pos = send.mapTo(self.w, QPoint())
        heights = []
        for row in range(1, 6):
            editor.insertPlainText(("\n" if row > 1 else "") + f"第{row}行")
            QTest.qWait(20)
            heights.append(editor.height())
            self.assertEqual(send.mapTo(self.w, QPoint()), send_pos)
            self.assertEqual(bar.isVisible(), row > 4)
            self.assertTrue(editor.viewport().rect().contains(editor.cursorRect()))
        self.assertEqual(heights[:2], [initial, initial])
        self.assertLess(heights[1], heights[2])
        self.assertLess(heights[2], heights[3])
        self.assertEqual(heights[3], heights[4])
        self.assertLess(bar.mapTo(self.w, bar.rect().bottomRight()).y(), send_pos.y())
        self.assertIs(self.w.childAt(send.mapTo(self.w, QPoint(send.width()-2, send.height()//2))), send)

        editor.setPlainText("\n".join(f"第{i}行" for i in range(20)))
        QTest.qWait(20)
        self.assertEqual(editor.height(), heights[3])
        bar.setValue(0)
        top = QPoint(bar.width()//2, 8)
        bottom = QPoint(top.x(), bar.height()-2)
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=top)
        QTest.mouseMove(bar, bottom)
        self.assertEqual(bar.value(), bar.maximum())
        QTest.mouseMove(bar, top)
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=top)
        self.assertEqual(bar.value(), 0)
        editor.clear()
        QTest.qWait(20)
        self.assertEqual(editor.height(), initial)
        self.assertFalse(bar.isVisible())

    def test_wrapped_text_refits_after_resize_and_send(self):
        editor = self.editor
        editor.setStyleSheet("QTextEdit { font-size: 16px; }")
        QTest.qWait(20)
        initial = editor.height()
        editor.setPlainText("第一行\n第二行")
        QTest.qWait(20)
        self.assertEqual(editor.height(), initial)
        per_line = editor.viewport().width() // editor.fontMetrics().horizontalAdvance("文")
        editor.setPlainText("文" * (per_line * 5 // 2))
        QTest.qWait(20)
        self.assertGreater(editor.height(), initial)
        self.assertFalse(editor.verticalScrollBar().isVisible())
        self.window.resize(self.window.width() + editor.width(), self.window.height())
        QTest.qWait(20)
        self.assertEqual(editor.height(), initial)
        editor.setPlainText("论文" * (per_line * 8))
        QTest.qWait(20)
        self.assertGreater(editor.height(), initial)
        self.assertTrue(editor.verticalScrollBar().isVisible())
        with patch.object(self.window.pool, "start"):
            self.w.send.click()
        QTest.qWait(20)
        self.assertFalse(editor.toPlainText())
        self.assertEqual(editor.height(), initial)
        self.assertFalse(editor.verticalScrollBar().isVisible())
        self.w.on_event("done", ("已停止", ""))

    def test_skill_picker_tracks_top_of_growing_input(self):
        self.editor.insertPlainText("第一行\n第二行\n第三行\n@")
        QTest.qWait(30)
        picker = self.w.skill_picker
        self.assertTrue(picker.isVisible())
        self.assertLess(picker.geometry().bottom(), self.w.composer_panel.mapTo(self.w, QPoint()).y())

    def test_bilingual_modes_share_the_picker_and_dispatch_together(self):
        w = self.w
        self.assertFalse(w.send.isEnabled())
        self.editor.insertPlainText("🌱 请用@")
        self.assertEqual(self.options()[:2], ["Research Mode", "Deep Search"])
        self.assertIn("Game Studies", self.options())
        self.editor.insertPlainText("研究模式")
        QTest.keyClick(self.editor, Qt.Key.Key_Return)
        self.editor.insertPlainText("＠")
        self.assertNotIn("Research Mode", self.options())
        self.editor.insertPlainText("深度模式")
        QTest.keyClick(self.editor, Qt.Key.Key_Tab)
        self.editor.insertPlainText("核对三篇论文")
        self.assertEqual(self.editor.toPlainText(), "🌱 请用@Research Mode @Deep Search 核对三篇论文")
        self.assertEqual(len(self.editor.extraSelections()), 2)
        with patch.object(self.window.pool, "start"):
            w.send.click()
        run = w.active[1]
        self.assertTrue(run["force_research"] and run["web_search"] and run["paper_search"])
        self.assertEqual(run["question"], "🌱 请用核对三篇论文")
        self.assertEqual(run["requested_modes"], ["research_mode", "deep_search"])
        self.assertNotIn("requested_skills", run)
        self.assertIn("@Deep Search", run["mention_text"])
        self.assertNotIn("stage_reasoning", w._active_model[0])
        self.assertNotIn("reasoning_effort", w._active_model[0])
        w.on_event("done", ("已停止", ""))
        self.assertEqual(w.store.load()[0]["runs"][0]["requested_modes"], run["requested_modes"])
        self.assertEqual(w.skill_picker.extract("user@Deep Search"), ("user@Deep Search", []))
        self.assertEqual(w.skill_picker.extract("请@深度模式 复查"), ("请复查", ["deep_search"]))

    def test_plain_search_request_enables_search_before_authorization_for_one_turn(self):
        w = self.w
        question = "采用深度搜索，并且结合本地数据库，如何实现Agent记忆自进化？"
        self.editor.setPlainText(question)
        with patch.object(capabilities, "authorize_run", wraps=capabilities.authorize_run) as authorize, \
                patch.object(self.window.pool, "start"):
            w.start()
        self.assertEqual(authorize.call_args.args[3:5], (True, True))
        run = w.active[1]
        self.assertEqual(run["question"], question)
        self.assertEqual(run["mention_text"], question)
        self.assertEqual(run["requested_modes"], ["deep_search"])
        self.assertTrue(run["web_search"] and run["paper_search"])
        w.on_event("done", ("已停止", ""))
        self.editor.setPlainText("如何使用深度搜索？")
        with patch.object(self.window.pool, "start"):
            w.start()
        self.assertFalse(w.active[1]["academic"])
        w.on_event("done", ("已停止", ""))

    def test_early_failure_from_before_automatic_search_retries_the_original_request(self):
        from lumileaf.research_agent.service import prepare_run

        w = self.w
        question = "采用深度搜索，结合本地数据库分析 Agent 记忆"
        old = prepare_run(self.space, [], "旧版提问", self.window.config,
                          policy={"tools": ["library", "crossref"]})
        old.update(question=question, status="失败", answer="未能识别请求，未调用外部检索。")
        self.space["runs"].append(old)
        self.editor.setPlainText("保留原有草稿")
        with patch.object(self.window.pool, "start"):
            w.open_detail(QUrl("research-resume:0"))
        run = w.active[1]
        self.assertEqual(run["requested_modes"], ["deep_search"])
        self.assertEqual(run["question"], question)
        self.assertTrue(run["paper_search"])
        self.assertFalse(run["web_search"] or old["academic"])
        self.assertEqual(self.editor.toPlainText(), "保留原有草稿")
        w.on_event("done", ("已停止", ""))

    def test_manage_returns_to_draft_and_disabled_mode_cannot_be_sent(self):
        self.editor.insertPlainText("保留草稿 @")
        picker = self.w.skill_picker
        QTest.mouseClick(picker.manage, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        library = self.window.skill_library
        self.assertTrue(library.isVisible())
        self.assertEqual(library.current_key, ("entry", "research_mode"))
        library.search.setText("深度模式")
        self.assertEqual(library.current_key, ("entry", "deep_search"))
        library._toggle_entry(library.items["deep_search"], False)
        library.back_to_chat.click()
        self.app.processEvents()
        self.assertTrue(self.editor.hasFocus())
        self.assertEqual(self.editor.toPlainText(), "保留草稿 @")
        self.assertTrue(picker.isVisible())
        self.assertNotIn("Deep Search", self.options())
        self.editor.insertPlainText("Deep Search 查证")
        with patch.object(self.window.pool, "start") as start:
            self.w.start()
            start.assert_not_called()
        self.assertIn("已停用", self.window.statusBar().currentMessage())
        self.assertIn("查证", self.editor.toPlainText())
        self.assertFalse(self.space["runs"])
        self.editor.setPlainText("请采用深度搜索查证")
        with patch.object(self.window.pool, "start") as start:
            self.w.start()
            start.assert_not_called()
        self.assertIn("已停用", self.window.statusBar().currentMessage())

    def test_model_slider_engine_and_request_config(self):
        w = self.w
        self.assertEqual(w.engines.currentData(), "native")
        research_engines.save(self.library.root, "native", "/mock/codex")
        with patch.object(research_engines, "executable", return_value="/mock/codex"):
            QTest.mouseClick(w.engines, Qt.MouseButton.LeftButton)
            popup = w.engines.popup
            self.assertIsNotNone(popup)
            popup.choose(popup.choices.item(1))
            self.assertEqual(research_engines.load(self.library.root), ("codex", "/mock/codex"))
            self.assertEqual(w.engines.currentData(), "codex")
            QTest.mouseClick(w.models, Qt.MouseButton.LeftButton)
            menu = w.models.popup
            menu.search.setText("deepseek")
            menu.choose_first()
            self.assertTrue(menu.slider.isEnabled())
            track = menu.slider
            QTest.mousePress(track, Qt.MouseButton.LeftButton, pos=QPoint(1, 15))
            QTest.mouseMove(track, QPoint(track.width()-2, 15))
            QTest.mouseRelease(track, Qt.MouseButton.LeftButton, pos=QPoint(track.width()-2, 15))
            self.assertEqual(w.models.level(), 4)
            menu.search.setText("OpenAI")
            menu.choose_first()
            self.assertFalse(track.isEnabled())
            self.assertEqual(w.models.level(), 0)
            menu.search.setText("快速阅读")
            menu.choose_first()
            self.assertEqual(track.value(), 4)
            self.assertTrue(menu.ticks[4].isChecked())
            menu.close()
            self.editor.setPlainText("你好")
            with patch.object(self.window.pool, "start"):
                w.start()
            config = w._active_model[0]
            self.assertEqual(config["reasoning_effort"], "max")
            self.assertEqual(config["research_engine"], "codex")
            self.assertEqual(config["model"], "deepseek-flash")
            self.assertNotIn("stage_reasoning", config)
            self.assertEqual(self.window.config["stage_reasoning"], {"audit": "low"})
            w.on_event("done", ("已停止", ""))

    def test_manage_links_open_existing_settings_pages(self):
        for picker, row in ((self.w.engines, 3), (self.w.models, 1)):
            picker.showPopup()
            picker.popup.manage.click()
            self.app.processEvents()
            page = self.window.settings_page
            self.assertEqual(page.findChild(QListWidget, "SettingsNavigation").currentRow(), row)
            page.back.click()
            self.assertTrue(self.w.isVisible())

    def test_provider_groups_keep_model_accounts_and_effort_independent(self):
        flash, gpt = self.window.profile_config["profiles"]
        pro = dict(new_profile(), model="deepseek-v4-pro", name="深度分析", endpoint="https://api.deepseek.com/v1/")
        other = dict(pro, id="office-flash", model=flash["model"], name="工作阅读")
        data = normalize_profiles(dict(profiles=[flash, gpt, pro, other]))
        data["api_connections"][0]["name"] = "个人"
        data["api_connections"][2]["name"] = "工作"
        self.window.profile_config.update(data)
        self.window.refresh_models()
        picker = self.w.models
        picker.showPopup()
        menu = picker.popup

        def rows():
            return [menu.choices.item(i).text().strip() for i in range(menu.choices.count())]

        self.assertEqual(rows(), ["DeepSeek 官方", "deepseek-flash · 个人", "deepseek-v4-pro",
                                  "deepseek-flash · 工作", "OpenAI 官方", "gpt-4.1"])
        menu.set_level(4)
        menu.search.setText("工作")
        self.assertEqual(rows(), ["DeepSeek 官方", "deepseek-v4-pro", "deepseek-flash · 工作"])
        menu.search.setText("工作阅读")
        menu.choose_first()
        self.assertEqual(picker.currentData(), other["id"])
        self.assertEqual(picker.level(), 0)
        menu.search.setText("deepseek 官方")
        self.assertEqual(len(rows()), 4)
        menu.close()
        self.editor.setPlainText("你好")
        self.mock_get_password.reset_mock()
        with patch.object(self.window.pool, "start"):
            self.w.start()
        self.assertEqual(self.w._active_model[0]["key_account"], other["key_account"])
        self.assertEqual(self.mock_get_password.call_args.args[1], other["key_account"])
        self.assertEqual(self.window.profile_config["active_id"], flash["id"])
        self.w.on_event("done", ("已停止", ""))

    def test_scope_and_revocation_are_checked_after_selection(self):
        w = self.w
        self.window.toggle_skills()
        panel = self.window.skill_library
        self.window.toggle_research()
        self.editor.setFocus()
        self.app.processEvents()
        self.editor.insertPlainText("@Research Mode 提问")
        target = self.space["id"], self.space["session_id"]
        panel.turns[target] = {"research_mode": {"enabled": False}}
        w.start()
        self.assertIsNone(w.active)
        self.assertTrue(self.editor.toPlainText())
        self.assertNotIn("research_mode", {entry.id for entry in w.available_skills()})
        self.assertIn("deep_search", {entry.id for entry in w.available_skills()})
        self.assertFalse(self.editor.findChildren(QPushButton, "ResearchSearchToggle"))
        self.assertNotIn("research_mode", capabilities.runtime_settings(panel.config, "topic")["methods"])
