import json
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton

from lumileaf.services.identity import KEYRING_SERVICE
from lumileaf.services.profiles import active_profile, export_profiles, new_profile, normalize_profiles
from lumileaf.ui.model_editors import ApiEditor, ModelEditor
from lumileaf.ui.model_settings import ModelSettings
from tests.ui.base import WindowTestCase


class ModelPageTests(WindowTestCase):
    def flush(self):
        for _ in range(3):
            self.app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def open(self, models=True):
        if models:
            one = dict(new_profile(), name="DeepSeek Flash", model="flash", endpoint="https://api.deepseek.com")
            two = dict(one, id="second", model="pro", name="DeepSeek Pro")
            self.window.profile_config.update(normalize_profiles(dict(profiles=[one, two])))
            self.window.config = active_profile(self.window.profile_config)
            self.library.save_config(self.window.profile_config)
            self.window.refresh_models()
        self.window.show()
        self.panel = self.window.settings()
        self.nav = self.panel.findChild(QListWidget, "SettingsNavigation")
        self.nav.setCurrentRow(1)
        self.flush()
        self.page = self.panel.findChild(ModelSettings)
        return self.page

    def editor(self, kind=ModelEditor):
        self.flush()
        dialog = self.window.findChild(kind)
        self.assertIsNotNone(dialog)
        self.assertTrue(dialog.isVisible())
        return dialog

    def test_browsing_is_read_only_and_tracks_reader_selection(self):
        page = self.open()
        self.assertFalse(page.findChildren(QLineEdit))
        saved = self.library.config()
        page.findChildren(QPushButton, "ModelRow")[1].click()
        self.assertEqual(page.selected, "second")
        self.assertEqual(self.window.config["model"], "flash")
        self.assertEqual(self.library.config(), saved)
        self.mock_get_password.assert_not_called()
        self.panel.back.click()
        self.window.model_selector.setCurrentIndex(1)
        self.window.settings()
        self.assertEqual(page.selected, "second")
        self.assertEqual(page.data["active_id"], "second")
        self.assertFalse(self.errors)

    def test_provider_groups_match_across_settings_and_reader_without_merging_connections(self):
        first = dict(new_profile(), name="Flash", model="flash", endpoint="https://api.deepseek.com")
        second = dict(new_profile(), name="GPT", model="gpt-4.1")
        third = dict(new_profile(), name="Pro", model="pro", endpoint="https://api.deepseek.com/v1")
        data = normalize_profiles(dict(profiles=[first, second, third], active_id=second["id"]))
        self.window.profile_config.update(data)
        self.window.config = active_profile(data)
        self.window.refresh_models()
        page = self.open(False)
        headings = page.findChildren(QLabel, "ModelProviderHeading")
        self.assertEqual([h.text() for h in headings], ["DeepSeek 官方", "OpenAI 官方"])
        for combo in (page.combo, self.window.model_selector):
            self.assertEqual([combo.itemData(i) for i in range(combo.count())],
                             [None, first["id"], third["id"], None, second["id"]])
            self.assertFalse(combo.model().item(0).isEnabled())
            self.assertEqual(combo.currentData(), second["id"])
        page.findChildren(QPushButton, "ModelRow")[1].click()
        self.assertEqual(page.selected, third["id"])
        self.assertEqual(page.data, data)
        page.api_tab.click()
        self.assertEqual(len(page.findChildren(QPushButton, "ModelRow")), 3)
        self.assertEqual(page.combo.count(), 3)
        self.panel.back.click()
        self.window.model_selector.setCurrentIndex(2)
        self.assertEqual(self.window.config["key_account"], third["key_account"])
        self.assertEqual(self.library.config()["active_id"], third["id"])

    def test_add_and_save_multiple_profiles_with_inline_connection(self):
        page = self.open()
        self.nav.setCurrentRow(0)
        self.assertTrue(self.window.change_theme("naruto"))
        self.nav.setCurrentRow(1)
        page.add.click()
        edit = self.editor()
        self.assertTrue(edit.key.isVisible())
        self.assertTrue(edit.endpoint.isVisible())
        self.assertTrue(edit.new_mode.isChecked())
        self.assertEqual(edit.key.echoMode(), QLineEdit.EchoMode.Password)
        self.assertFalse(edit.advanced.isVisible())
        edit.model.setText("new-model")
        edit.name.setText("备用模型")
        edit.default.setChecked(True)
        edit.expand.click()
        edit.context.setValue(131072)
        self.assertFalse(any("推理强度" in label.text() for label in edit.findChildren(QLabel)))
        edit.endpoint.setText("https://example.org/v1/")
        edit.key.setText("new-secret")
        self.assertIsNone(page.findChild(ApiEditor))
        self.assertEqual(len(page.connections), 1)
        self.mock_set_password.assert_not_called()
        self.assertEqual(edit.model.text(), "new-model")
        self.assertEqual(edit.endpoint.text(), "https://example.org/v1/")
        self.assertTrue(edit.advanced.isVisible())
        self.assertEqual(len(page.models), 2)
        edit.save_button.click()
        self.flush()
        config = self.library.config()
        self.assertEqual(len(config["profiles"]), 3)
        self.assertEqual(len(config["api_connections"]), 2)
        self.assertEqual(config["api_connections"][-1]["name"], "example.org")
        self.assertEqual(config["theme"], "naruto")
        self.assertEqual(self.window.config["model"], "new-model")
        self.assertEqual(self.window.config["endpoint"], "https://example.org/v1")
        self.assertEqual(self.window.config["context_window"], 131072)
        self.assertNotIn("stage_reasoning", self.window.config)
        self.assertNotIn("context_window", config["profiles"][0])
        self.mock_set_password.assert_called_once_with(KEYRING_SERVICE, self.window.config["key_account"], "new-secret")
        self.assertNotIn("new-secret", str(config))
        self.assertFalse(self.errors)

    def test_first_model_local_no_key_and_empty_restart(self):
        page = self.open(models=False)
        self.assertFalse(page.models)
        page.add.click()
        edit = self.editor()
        self.assertFalse(edit.reuse_mode.isVisible())
        edit.endpoint.setText("http://localhost:8000/v1")
        edit.no_key.click()
        self.assertFalse(edit.key.isEnabled())
        edit.model.setText("local-model")
        edit.save_button.click()
        self.flush()
        self.assertEqual(self.window.config["name"], "local-model")
        self.assertEqual(self.window.model_selector.currentText(), "local-model")
        self.mock_set_password.assert_not_called()
        with patch("lumileaf.ui.model_settings._confirm", return_value=True):
            page.remove()
        self.assertFalse(page.models)
        self.assertFalse(active_profile(normalize_profiles(self.library.config()))["model"])
        self.mock_delete_password.assert_not_called()
        self.assertFalse(self.errors)

    def test_reuse_and_delete_protection(self):
        page = self.open()
        original = self.window.config
        page.api_tab.click()
        page.add_here()
        edit = self.editor()
        edit.model.setText("flash")
        edit.save_button.click()
        self.assertIn("已存在", edit.error.text())
        edit.model.setText("another")
        edit.save_button.click()
        self.flush()
        self.assertEqual(self.window.config, original)
        self.assertEqual(page.models[-1]["key_account"], original["key_account"])
        self.mock_set_password.assert_not_called()
        page.make_default()
        self.assertEqual(self.window.config["model"], "another")
        with patch("lumileaf.ui.model_settings._confirm", return_value=True):
            page.remove()
            self.assertEqual(self.window.config["model"], "flash")
            page.api_tab.click()
            page.remove()
        self.assertIn("关联模型", self.errors.pop())
        self.mock_delete_password.assert_not_called()
        self.assertEqual(len(page.connections), 1)

    def test_cancel_and_edit_preserve_hidden_settings(self):
        page = self.open()
        page.models[0].update(max_output_tokens=4096, stage_reasoning={"layout": "max"})
        page.edit()
        edit = self.editor()
        edit.model.setText("saved")
        edit.save_button.click()
        self.flush()
        page.edit()
        edit = self.editor()
        edit.model.setText("discard")
        edit.reject()
        self.flush()
        self.panel.back.click()
        self.window.settings()
        self.assertEqual(self.window.config["model"], "saved")
        self.assertEqual(self.library.config()["profiles"][0]["stage_reasoning"], {"layout": "max"})
        self.assertEqual(self.window.config["max_output_tokens"], 4096)
        self.mock_set_password.assert_not_called()
        self.assertFalse(self.errors)

    def test_edit_api_changes_both_models_and_requires_new_key_for_new_url(self):
        page = self.open()
        old = self.window.config["key_account"]
        page.api_tab.click()
        page.edit()
        api = self.editor(ApiEditor)
        self.assertTrue(api.key.isReadOnly())
        self.assertFalse(api.key.text())
        self.assertTrue(any("影响 2 个模型" in x.text() for x in api.findChildren(QLabel)))
        api.endpoint.setText("https://new.example/api")
        api.save_button.click()
        self.assertIn("更换密钥", api.error.text())
        self.mock_set_password.assert_not_called()
        api.replace.click()
        api.key.setText("replacement-key")
        api.save_button.click()
        self.flush()
        new = self.window.config["key_account"]
        self.assertNotEqual(new, old)
        config = self.library.config()
        for profile in config["profiles"]:
            self.assertEqual(profile["endpoint"], "https://new.example/api")
            self.assertEqual(profile["key_account"], new)
        self.mock_set_password.assert_called_once_with(KEYRING_SERVICE, new, "replacement-key")
        self.mock_delete_password.assert_called_once_with(KEYRING_SERVICE, old)
        self.assertNotIn("replacement-key", str(config))
        self.assertFalse(self.errors)

    def test_save_failure_keeps_previous_key_and_profiles(self):
        page = self.open()
        old = self.library.config()
        page.api_tab.click()
        page.edit()
        api = self.editor(ApiEditor)
        api.replace.click()
        api.key.setText("new-key")
        with patch.object(self.library, "save_config", side_effect=OSError("disk full")):
            api.save_button.click()
        self.assertTrue(api.isVisible())
        self.assertIn("无法保存", api.error.text())
        account = self.mock_set_password.call_args.args[1]
        self.mock_delete_password.assert_called_once_with(KEYRING_SERVICE, account)
        self.assertNotEqual(self.window.config["key_account"], account)
        self.assertEqual(self.library.config(), old)
        api.reject()

    def test_test_connection_uses_draft_without_saving(self):
        page = self.open()
        page.add.click()
        edit = self.editor()
        edit.provider.setCurrentIndex(edit.provider.findText("DeepSeek"))
        edit.key.setText("draft-key")
        edit.model.setText("new")
        with patch("lumileaf.ui.model_controls.complete", return_value="OK") as request:
            edit.probe.test.click()
            self.assertTrue(self.window.pool.waitForDone(3000))
            self.flush()
        self.assertEqual(request.call_args.args[0]["model"], "new")
        self.assertEqual(request.call_args.args[0]["endpoint"], "https://api.deepseek.com")
        self.assertEqual(request.call_args.args[1], "draft-key")
        self.assertNotIn("draft-key", str(request.call_args.args[0]))
        self.mock_get_password.assert_not_called()
        self.assertIn("连接正常", edit.probe.status.text())
        edit.model.setText("changed")
        self.assertFalse(edit.probe.status.isVisible())
        self.assertEqual(len(self.library.config()["profiles"]), 2)
        edit.reject()
        self.mock_set_password.assert_not_called()
        self.assertEqual(len(self.library.config()["api_connections"]), 1)

    def test_model_id_alone_does_not_start_a_request_or_save(self):
        page = self.open(models=False)
        original = self.library.config()
        page.add.click()
        edit = self.editor()
        edit.model.setText("deepseek-flash")
        with patch("lumileaf.ui.model_controls.complete") as request:
            edit.probe.test.click()
            self.assertIn("地址", edit.probe.status.text())
            edit.save_button.click()
            self.assertIn("地址", edit.error.text())
            edit.provider.setCurrentIndex(edit.provider.findText("DeepSeek"))
            self.assertFalse(edit.no_key.isVisible())
            edit.probe.test.click()
            self.assertIn("API Key", edit.probe.status.text())
            edit.save_button.click()
            self.assertIn("API Key", edit.error.text())
            request.assert_not_called()
        self.assertEqual(original, self.library.config())
        self.mock_set_password.assert_not_called()
        edit.reject()

    def test_draft_stream_request_and_single_save(self):
        import httpx
        from lumileaf.ui.model_controls import ConnectionTest

        page = self.open(models=False)
        page.add.click()
        edit = self.editor()
        edit.provider.setCurrentIndex(edit.provider.findText("OpenAI"))
        edit.key.setText("previous-provider")
        edit.provider.setCurrentIndex(edit.provider.findText("DeepSeek"))
        self.assertFalse(edit.key.text())
        edit.key.setText("test-credential")
        edit.model.setText("deepseek-flash")
        sent = []

        def respond(request):
            sent.append(request)
            return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')

        with patch("lumileaf.services.network.client_options", return_value={"transport": httpx.MockTransport(respond)}), \
             patch.object(self.library, "save_config", wraps=self.library.save_config) as save:
            edit.probe.test.click()
            self.assertTrue(self.window.pool.waitForDone(3000))
            self.flush()
            self.assertEqual(len(sent), 1)
            self.assertEqual(str(sent[0].url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(sent[0].headers["authorization"], "Bearer test-credential")
            self.assertTrue(json.loads(sent[0].content)["stream"])
            self.assertEqual(json.loads(sent[0].content)["model"], "deepseek-flash")
            self.assertIn("连接正常", edit.probe.status.text())
            self.mock_set_password.assert_not_called()
            save.assert_not_called()
            edit.save_button.click()
            self.flush()
            save.assert_called_once()
        self.assertEqual(len(page.connections), 1)
        self.assertIn("连接正常", page.findChild(ConnectionTest).status.text())
        self.assertEqual(page.connections[0]["key_account"], self.window.config["key_account"])
        self.assertNotIn("test-credential", str(self.library.config()))

    def test_switch_reuse_uses_only_saved_credentials(self):
        page = self.open()
        page.add.click()
        edit = self.editor()
        edit.endpoint.setText("https://other.example.org/v1")
        edit.key.setText("private-draft")
        edit.model.setText("new")
        edit.reuse_mode.click()
        self.assertTrue(edit.saved_endpoint.isReadOnly())
        self.assertFalse(edit.key.isVisible())
        self.assertEqual(edit.saved_endpoint.text(), "https://api.deepseek.com")
        with patch("lumileaf.ui.model_controls.complete", return_value="OK") as request:
            edit.probe.test.click()
            self.assertTrue(self.window.pool.waitForDone(3000))
            self.flush()
        self.assertEqual(request.call_args.args[0]["endpoint"], "https://api.deepseek.com")
        self.assertEqual(request.call_args.args[1], "test")
        edit.new_mode.click()
        self.assertEqual(edit.model.text(), "new")
        self.assertEqual(edit.key.text(), "private-draft")
        edit.reuse_mode.click()
        edit.save_button.click()
        self.assertEqual(len(page.connections), 1)
        self.assertEqual(page.models[-1]["key_account"], page.models[0]["key_account"])
        self.mock_set_password.assert_not_called()

    def test_model_settings_import_requires_confirmation(self):
        page = self.open()
        original = self.library.config()
        old = self.window.config["key_account"]
        profile = dict(new_profile(), model="local-model", name="导入模型", endpoint="http://localhost:8000/v1")
        path = Path(self.temp.name) / "models.json"
        path.write_text(json.dumps(export_profiles(dict(profiles=[profile]))))
        with patch("lumileaf.ui.model_settings.QFileDialog.getOpenFileName", return_value=(str(path), "")), \
             patch("lumileaf.ui.model_settings._confirm", side_effect=[False, True]):
            page.import_action.trigger()
            self.assertEqual(self.library.config(), original)
            self.mock_delete_password.assert_not_called()
            page.import_action.trigger()
        self.mock_delete_password.assert_called_once_with(KEYRING_SERVICE, old)
        self.assertEqual(self.library.config()["profiles"][0]["model"], "local-model")
        self.assertFalse(self.errors)

    def test_model_settings_export_defaults_to_no_api_key(self):
        page = self.open()
        path = Path(self.temp.name) / "models.json"
        with patch.object(QMessageBox, "exec", lambda prompt: prompt.defaultButton().click()), \
             patch("lumileaf.ui.model_settings.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            page.export_action.trigger()
        doc = json.loads(path.read_text())
        self.assertNotIn("api_key", str(doc))
        self.mock_get_password.assert_not_called()
        self.assertEqual(doc["profiles"][0]["model"], self.window.config["model"])
        self.assertEqual(len(doc["connections"]), 1)
        self.assertFalse(self.errors)


    def test_roomier_sheet_scrolls_in_short_window(self):
        from PySide6.QtWidgets import QFrame, QScrollArea

        page = self.open()
        self.window.resize(902, 510)
        self.flush()
        self.assertTrue(page.combo.isVisible())
        page.add.click()
        edit = self.editor()
        card = edit.findChild(QFrame, "ModelSheet")
        self.assertEqual(card.width(), 664)
        self.assertGreaterEqual(edit.model.height(), 45)
        edit.expand.click()
        self.flush()
        scroll = edit.findChild(QScrollArea, "ModelOverlay")
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        scroll.ensureWidgetVisible(edit.save_button)
        self.flush()
        bottom = edit.save_button.mapTo(scroll.viewport(), edit.save_button.rect().bottomRight())
        self.assertTrue(scroll.viewport().rect().contains(bottom))
        edit.reject()

    def test_renaming_api_keeps_credential_and_independent_unlinked_connection(self):
        page = self.open()
        page.api_tab.click()
        page.edit()
        api = self.editor(ApiEditor)
        api.name.setText("工作连接")
        api.save_button.click()
        self.flush()
        self.assertEqual(page.connections[0]["name"], "工作连接")
        self.mock_set_password.assert_not_called()
        self.mock_delete_password.assert_not_called()
        page.add.click()
        edit = self.editor()
        edit.endpoint.setText("https://alt.example.com/v1")
        edit.key.setText("test-key")
        edit.model.setText("additional-model")
        edit.save_button.click()
        self.flush()
        self.assertEqual(len(self.library.config()["api_connections"]), 2)
        account = page.models[-1]["key_account"]
        with patch("lumileaf.ui.model_settings._confirm", return_value=True):
            page.remove()
            page.select_tab(True, account)
            page.remove()
        self.mock_delete_password.assert_called_once_with(KEYRING_SERVICE, account)
        self.assertEqual(len(self.library.config()["api_connections"]), 1)
        self.assertEqual(len(self.library.config()["profiles"]), 2)


    def test_scrollable_index_keeps_selected_row_visible_and_results_scoped(self):
        from lumileaf.ui.model_controls import ConnectionTest

        page = self.open()
        draft = page.draft()
        for i in range(12):
            draft["profiles"].append(dict(draft["profiles"][0], name=f"其他 {i}", id=str(i), model=f"other-{i}"))
        page.commit(draft, selected="11")
        self.flush()
        self.assertGreater(page.index.verticalScrollBar().value(), 0)
        probe = page.findChild(ConnectionTest)
        with patch("lumileaf.ui.model_controls.complete", return_value="OK"):
            probe.test.click()
            self.assertTrue(self.window.pool.waitForDone(3000))
            self.flush()
        page.select_tab(False, "second")
        self.assertIn("尚未测试", page.findChild(ConnectionTest).status.text())
        page.select_tab(False, "11")
        self.assertIn("连接正常", page.findChild(ConnectionTest).status.text())

    def test_default_reaches_research_but_keeps_a_manual_selection(self):
        page = self.open()
        self.panel.back.click()
        self.window.toggle_research()
        research = self.window.research_workspace
        self.assertEqual(research.models.currentData(), self.window.config["id"])
        self.window.settings()
        page.select_tab(False, "second")
        page.make_default()
        self.assertEqual(research.models.currentData(), "second")
        research.models.setCurrentIndex(0)
        page.commit(page.draft())
        self.assertEqual(research.models.currentIndex(), 0)
