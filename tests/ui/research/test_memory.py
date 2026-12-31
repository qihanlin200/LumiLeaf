"""Desktop memory lifecycle with a temporary library and a stub model."""
from unittest.mock import patch
from PySide6.QtCore import Qt, QUrl, QPoint, QPointF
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
        thinking = w.turn_rows[saved["id"]][-1].thinking
        thinking.toggle.click()
        row = next(r for r in thinking.rows if r.title.text() == "记忆召回")
        self.assertEqual(row.tag.text(), f"{len(saved['recalled'])} 条")
        self.assertFalse(row.body.text())
        self.assertTrue(row.arrow.isHidden())
        w.sidebar_toggle.setChecked(True)
        row.link.click()
        QTest.qWait(60)
        self.assertIs(w.tabs.currentWidget(), w.trace)
        self.assertTrue(w.trace.isVisible())
        self.assertEqual(w.detail_run[0]["id"], saved["id"])
        index = row.key[1]
        self.assertIn((saved["id"], index), w.expanded_trace)
        labels = [label.text() for label in w.trace.rows[index].findChildren(QLabel)]
        self.assertIn("召回明细", labels)
        self.assertIn(old["id"][:8], " ".join(labels))
        self.assertIn("固定样本", " ".join(labels))
        self.assertNotIn("历史研究摘录", " ".join(labels))

    def test_search_followup_reads_local_record_without_model_setup(self):
        w = self.w
        old = self.finish()
        old["workflow"]["search_usage"] = {"web": 1}
        old["evidence"].append(dict(id="https://example.org/paper", kind="web", title="Alpha source",
                                    level="搜索摘要", text="Test content"))
        old["answer"] += "外部线索【E2】"
        self.window.config["model"] = ""
        w.composer.setPlainText("你引用了哪些外部数据？")
        with patch("lumileaf.ui.research.research_engines.configure") as configure:
            w.start()
            for _ in range(300):
                if not w.active:
                    break
                QTest.qWait(10)
        configure.assert_not_called()
        self.assertIsNone(w.active)
        saved = w.store.load()[0]["runs"][-1]
        self.assertNotIn("_search_record", saved)
        self.assertEqual(saved["workflow"]["search_record_id"], old["id"])
        self.assertIn("Alpha source", saved["answer"])
        self.assertEqual(saved["workflow"]["usage"]["model_calls"], 0)
        self.assertEqual(saved["workflow"]["usage"]["searches"], 0)

    def test_long_recall_opens_exact_trace_event_in_time_and_branch_views(self):
        labels = [f"关键发现（{i:08x}）" for i in range(120)]
        self.check_memory_event("记忆召回", "、".join(labels), "120 条")

    def test_project_memory_only_shows_locations_in_the_expanded_trace(self):
        locations = [f"#{i % 18 + 1} p.{i + 1}" for i in range(150)]
        self.check_memory_event("课题记忆", "原文定位 " + "、".join(locations), "原文定位 150 处")

    def check_memory_event(self, title, details, summary):
        w = self.w
        run = prepare_run(self.space, self.space["sources"], "核对记忆", {})
        run["workflow"] = dict(mode="research", path_step="tasks",
                               tasks=[dict(title="阅读", status="执行中", question="问题", refs=[])])
        self.space["runs"].append(run)
        w.active = self.space, run, RunLimit()
        for _ in range(15):
            w.append_trace(run, "任务规划 · 准备工作", "plan")
        index = len(run["trace"])
        labels = details.split("、")
        original = title + " · " + details
        w.append_trace(run, original, "plan")
        w.append_trace(run, "执行子任务 · 阅读", "task-1")
        w.show_sent_message(run)
        QTest.qWait(50)
        thinking = w.turn_rows[run["id"]][-1].thinking
        row = next(r for r in thinking.rows if r.title.text() == title)
        self.assertEqual(row.tag.text(), summary)
        self.assertEqual(row.link.text(), "查看明细 ›")
        self.assertFalse(row.body.text())
        self.assertTrue(row.arrow.isHidden())
        self.assertTrue(row.body.isHidden())
        self.assertLess(row.height(), 50)
        self.assertNotIn(labels[0], " ".join(l.text() for l in row.findChildren(QLabel)))
        for mode in (w.trace.by_time, w.trace.by_branch):
            mode.click()
            w.show_detail((run, None, None), w.workflow_panel)
            row.link.click()
            QTest.qWait(90)
            self.assertTrue(mode.isChecked())
            self.assertIs(w.tabs.currentWidget(), w.trace)
            self.assertIn((run["id"], index), w.expanded_trace)
            event = w.trace.rows[index]
            self.assertTrue(event.isVisible())
            self.assertAlmostEqual(event.mapTo(w.trace.scroll.viewport(), QPoint()).y(), 8, delta=3)
            rendered = " ".join(l.text() for l in event.findChildren(QLabel))
            self.assertIn(labels[0], rendered)
            self.assertIn(labels[-1], rendered)
            self.assertEqual(run["trace"][index][1], original)
            event.tile.clicked.emit()
            QTest.qWait(30)
            self.assertNotIn((run["id"], index), w.expanded_trace)
            collapsed = " ".join(l.text() for l in w.trace.rows[index].findChildren(QLabel))
            self.assertIn(summary, collapsed)
            self.assertNotIn(labels[0], collapsed)
        row.toggle.click()
        self.assertIn((run["id"], index), w.expanded_trace)

    def test_recall_excerpts_require_the_same_session_and_matching_event(self):
        source = self.finish()
        record = self.w.notebook.records(self.space)[source["id"]]
        entry = record["items"][-1]
        item = dict(run=source["id"], kind=entry["kind"], id=entry["id"])
        run = dict(session_id=record["session"], recalled=[item], restart=dict(offset=1))
        label = f"{item['kind']}（{source['id'][:8]}）"
        self.assertIn(entry["text"], self.w.recall_text(run, 1, label))
        self.assertEqual(self.w.recall_text(run, 0, label), label)
        self.assertEqual(self.w.recall_text(run, 1, "旧事件"), "旧事件")
        other = dict(run, session_id="another-session")
        self.assertNotIn(entry["text"], self.w.recall_text(other, 1, label))
        del item["id"]
        self.assertIn(label, self.w.recall_text(run, 1, label))
        self.assertNotIn(entry["text"], self.w.recall_text(run, 1, label))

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
