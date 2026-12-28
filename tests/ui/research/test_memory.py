"""Desktop memory lifecycle with a temporary library and a stub model."""
from unittest.mock import patch
from PySide6.QtCore import Qt, QUrl, QPointF
from PySide6.QtGui import QNativeGestureEvent, QPointingDevice
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QPushButton

from lumileaf.research_agent.notebook import Notebook
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.service import prepare_run
from tests.ui.base import WindowTestCase


class MemoryPageTests(WindowTestCase):
    def setUp(self):
        super().setUp()
        self.window.resize(1440, 900)
        self.window.show()
        self.window.toggle_research()
        w = self.w = self.window.research_workspace
        self.space = dict(id="topic", name="课题", runs=[], sources=[
            dict(id="doc", kind="text", title="Alpha", text="Alpha paper")])
        w.spaces.append(self.space)
        w.add_space_item("课题")
        w.space_list.setCurrentRow(0)
        self.window.config.update(model="test", endpoint="https://test.invalid")
        w.models.clear()
        self.app.processEvents()

    def finish(self):
        w = self.w
        run = prepare_run(self.space, self.space["sources"], "Alpha 的验证步骤", {})
        run.update(workflow=dict(mode="lookup", tasks=[], goal="验证 Alpha"),
                   evidence=[dict(id="doc", kind="text", line=2, title="Alpha", level="原文", text="Alpha paper")])
        self.space["runs"].append(run)
        w.active = self.space, run, RunLimit()
        w.on_event("done", ("已完成", "Alpha 的验证需要先固定样本再运行测试【E1】。"))
        self.app.processEvents()
        self.assertIn(run["id"], Notebook(self.library.root).records(self.space))
        return run

    def test_live_completion_graph_and_source(self):
        w = self.w
        self.assertEqual(w.work_tabs.tabText(w.memory_tab), "研究记忆")
        w.work_tabs.setCurrentIndex(w.memory_tab)
        w.memory_page.scope.setCurrentIndex(1)
        page = w.memory_page
        self.assertTrue(page.empty.isVisible())
        run = self.finish()
        self.assertTrue(page.graph.isVisible())
        self.assertEqual(page.selector.currentData(), run["id"])
        self.assertIn("2 条记忆", page.summary.text())
        node = page.graph.nodes["source-doc"]
        point = page.graph.mapFromScene(node.sceneBoundingRect().center())
        QTest.mouseClick(page.graph.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(page.graph.scene().focus_key, "source-doc")
        self.assertIn("Alpha paper", " ".join(x.text() for x in page.detail.scroll.widget().findChildren(QLabel)))
        page.views.setCurrentIndex(1)
        self.assertEqual(page.listing.count(), 2)
        page.views.setCurrentIndex(2)
        self.assertEqual(page.listing.count(), 3)
        page.search.setText("不存在的论文")
        self.assertTrue(page.empty.isVisible())
        page.search.clear()
        page.detail.anchorClicked.emit(QUrl("memory:" + run["id"] + "/1"))
        self.assertEqual(w.detail_run, (run, 1, None))
        self.assertIs(w.tabs.currentWidget(), w.content)

    def test_next_turn_uses_memory_after_validation(self):
        w = self.w
        old = self.finish()
        w.composer.setPlainText("Alpha 的样本怎么验证？")
        received = []
        def offline(run, *args):
            received.append(run["memory"])
            return "已完成", "回答"
        with patch("lumileaf.research_agent.service.execute", side_effect=offline):
            w.start()
            for _ in range(200):
                if not w.active:
                    break
                QTest.qWait(10)
        self.assertIsNone(w.active)
        self.assertIn("固定样本", received[0])
        saved = w.store.load()[0]["runs"][-1]
        self.assertEqual(saved["memory"], received[0])
        self.assertNotIn("_pending_recall", saved)
        self.assertEqual(saved["recalled"][0]["run"], old["id"])
        self.assertTrue(any(msg.startswith("记忆召回") for _, msg in saved["trace"]))

    def test_shared_source_navigates_to_another_record(self):
        first = self.finish()
        second = self.finish()
        self.w.open_memory("课题记忆")
        page = self.w.memory_page
        self.assertEqual(page.selector.currentData(), second["id"])
        page.choose("source-doc")
        self.assertIn("同一来源的其他研究", " ".join(x.text() for x in page.detail.scroll.widget().findChildren(QLabel)))
        page.detail.anchorClicked.emit(QUrl("related:" + first["id"]))
        self.assertEqual(page.selector.currentData(), first["id"])
        self.assertEqual(page.graph.scene().focus_key, "source-doc")

    def test_pinch_preserves_anchor_and_survives_sidebar_resize(self):
        self.finish()
        self.w.work_tabs.setCurrentIndex(self.w.memory_tab)
        self.app.processEvents()
        page = self.w.memory_page
        graph = page.graph
        self.assertFalse({"适配", "−", "＋"}.intersection(b.text() for b in page.findChildren(QPushButton)))
        point = QPointF(204, 180)
        anchor = graph.mapToScene(point.toPoint())
        initial = graph.transform().m11()
        event = QNativeGestureEvent(Qt.NativeGestureType.ZoomNativeGesture,
                                    QPointingDevice.primaryPointingDevice(), 2,
                                    point, point, point, .25, QPointF())
        self.app.sendEvent(graph.viewport(), event)
        self.assertTrue(event.isAccepted())
        self.assertAlmostEqual(graph.transform().m11(), initial*1.25)
        self.assertLessEqual((graph.mapFromScene(anchor)-point.toPoint()).manhattanLength(), 2)
        page.detail.close_button.click()
        self.app.processEvents()
        self.assertTrue(self.w.detail_slot.isHidden())
        self.assertAlmostEqual(graph.transform().m11(), initial*1.25)
        graph.chosen.emit("source-doc")
        self.app.processEvents()
        self.assertFalse(self.w.detail_slot.isHidden())
        self.assertAlmostEqual(graph.transform().m11(), initial*1.25)

    def test_personal_memory_is_independent_and_keeps_drafts(self):
        w = self.w
        w.preference_path.write_text("原有偏好", encoding="utf-8")
        self.space["memory"] = "课题备忘"
        w.composer.setPlainText("问题草稿")
        w.work_tabs.setCurrentIndex(w.memory_tab)
        w.sidebar_toggle.setChecked(True)
        w.memory.click()
        self.app.processEvents()
        panel = w.personal_memory
        self.assertTrue(panel.isVisible())
        self.assertFalse(w.work_tabs.isVisible())
        self.assertFalse(w.detail_slot.isVisible())
        self.assertEqual(panel.editor.toPlainText(), "原有偏好")
        panel.editor.setPlainText("先给结论")
        panel.back.click()
        self.assertTrue(w.memory_page.isVisible())
        self.assertTrue(w.detail_slot.isHidden())
        self.assertEqual(w.preferences(), "原有偏好")
        w.memory.click()
        self.assertEqual(panel.editor.toPlainText(), "先给结论")
        panel.save.click()
        self.assertEqual(w.preferences(), "先给结论")
        self.assertEqual(self.space["memory"], "课题备忘")
        panel.editor.clear()
        panel.cancel.click()
        self.assertEqual(panel.editor.toPlainText(), "先给结论")
        panel.editor.clear()
        panel.save.click()
        self.assertEqual(w.preferences(), "")
        w.reveal_clicked_session(w.space_list.currentItem())
        self.assertTrue(w.discussion_space.isVisible())
        self.assertEqual(w.composer.toPlainText(), "问题草稿")

    def test_personal_memory_available_without_project(self):
        w = self.w
        w.space_list.setCurrentItem(None)
        w.refresh_sessions()
        self.assertIsNone(w.selected())
        w.memory.click()
        self.assertTrue(w.personal_memory.isVisible())
        w.personal_memory.editor.setPlainText("解释术语")
        w.personal_memory.save.click()
        self.assertEqual(w.preferences(), "解释术语")
        w.personal_memory.back.click()
        self.assertFalse(w.personal_memory.isVisible())

    def test_scope_filters_and_edits_belong_to_active_session(self):
        self.finish()
        w = self.w
        w.create_session(self.space)
        page = w.memory_page
        w.work_tabs.setCurrentIndex(w.memory_tab)
        self.assertTrue(page.graph.isVisible())
        requested = []
        page.edit_requested.connect(requested.append)
        page.edit_requested.disconnect(w.edit_memory)
        page.edit.click()
        page.scope.setCurrentIndex(1)
        self.assertTrue(page.empty.isVisible())
        page.edit.click()
        self.assertEqual(requested, ["课题记忆", "会话记忆"])
        page.scope.setCurrentIndex(0)
        self.assertTrue(page.graph.isVisible())
