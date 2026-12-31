"""Navigation interacts with real, lazily mounted discussion rows."""
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSlider

from lumileaf.research_agent.storage import current_session
from lumileaf.ui.research import DiscussionQuestion
from tests.ui.base import WindowTestCase


class TurnNavigationTests(WindowTestCase):
    def setUp(self):
        super().setUp()
        self.window.resize(1440, 900)
        self.window.show()
        self.window.toggle_research()
        self.w = w = self.window.research_workspace
        self.space = dict(id="topic", name="课题", sources=[], session_id="a", runs=[],
                          sessions=[dict(id="a", name="验证规则"), dict(id="b", name="另一会话")])
        for i in range(32):
            self.space["runs"].append(dict(id=str(i), question=f"第 {i} 个问题",
                                           answer=f"**第 {i} 个回答**，核对原始证据。\n\n"*24,
                                           session_id="a", status="已完成", workflow={}, trace=[], evidence=[]))
        self.space["runs"].insert(3, dict(id="other", session_id="b", question="其他提问", answer="其他回答",
                                          status="已完成", workflow={}, trace=[], evidence=[]))
        w.spaces.append(self.space)
        w.add_space_item("课题")
        self.topic = w.space_list.topLevelItem(0)
        w.space_list.setCurrentItem(self.topic.child(0))
        self.nav = w.turn_navigation
        self.area = w.discussion_space
        self.bar = self.area.verticalScrollBar()
        QTest.qWait(50)

    def point(self, index):
        return QPoint(9, self.nav.STEP*index + self.nav.STEP//2 - self.nav.offset)

    def wheel(self, pixels, angle=0):
        position = QPointF(9, 105)
        event = QWheelEvent(position, self.nav.mapToGlobal(position), QPoint(0, pixels), QPoint(0, angle),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.ScrollUpdate, False)
        self.app.sendEvent(self.nav, event)
        self.assertTrue(event.isAccepted())

    def test_wheel_hover_and_preview_leave_the_feed_alone(self):
        nav = self.nav
        self.assertEqual(nav.height(), 280)
        self.assertEqual(nav.offset, 12*14)
        self.assertEqual(nav.current, 31)
        self.assertNotIn("other", nav.indices)
        mounted = set(self.w.turn_rows)
        before = self.bar.value()
        self.wheel(56)
        self.assertEqual(nav.offset, 8*14)
        self.assertEqual(nav.hovered, 15)
        self.wheel(0, 120)
        self.assertLess(nav.offset, 8*14)
        self.wheel(900)
        self.assertEqual(nav.offset, 0)
        QTest.mouseMove(nav, self.point(10))
        QTest.qWait(220)
        self.assertEqual(nav.hovered, 10)
        self.assertTrue(nav.preview.isVisible())
        self.assertEqual(nav.preview.question, "第 10 个问题")
        self.assertIn("第 10 个回答", nav.preview.answer)
        self.assertNotIn("**", nav.preview.answer)
        self.assertGreater(nav.lengths[10], nav.lengths[11])
        self.assertGreater(nav.lengths[11], nav.lengths[12])
        self.assertEqual(nav.lengths[11], nav.lengths[9])
        self.assertTrue(self.area.viewport().rect().contains(nav.preview.geometry()))
        self.assertEqual(self.bar.value(), before)
        self.assertEqual(mounted, set(self.w.turn_rows))
        QTest.mouseMove(nav.preview.bookmark)
        QTest.qWait(190)
        self.assertTrue(nav.preview.isVisible())
        QTest.mouseMove(self.w.composer)
        QTest.qWait(190)
        self.assertFalse(nav.preview.isVisible())

    def test_jump_mounts_nearby_rows_then_scroll_loads_in_both_directions(self):
        self.wheel(1000)
        self.w.composer.setPlainText("草稿")
        QTest.mouseClick(self.nav, Qt.MouseButton.LeftButton, pos=self.point(4))
        QTest.qWait(60)
        self.assertEqual(self.nav.current, 4)
        self.assertNotIn("31", self.w.turn_rows)
        self.assertLessEqual(len(self.w.turn_rows), 5)
        self.assertEqual(self.w.detail_run[0]["id"], "4")
        row = self.w.turn_rows["4"][0]
        self.assertAlmostEqual(row.mapTo(self.area.viewport(), QPoint()).y(), 12, delta=2)
        self.assertTrue(row.findChild(DiscussionQuestion).flash.isActive())
        self.w.sidebar_toggle.setChecked(True)
        QTest.qWait(60)
        self.assertAlmostEqual(row.mapTo(self.area.viewport(), QPoint()).y(), 12, delta=2)
        self.bar.triggerAction(QAbstractSlider.SliderAction.SliderToMinimum)
        first = self.w.turn_layout.itemAt(0).widget()
        before = first.mapTo(self.area.viewport(), QPoint()).y()
        QTest.qWait(60)
        self.assertIn("1", self.w.turn_rows)
        self.assertAlmostEqual(first.mapTo(self.area.viewport(), QPoint()).y(), before, delta=2)
        self.bar.triggerAction(QAbstractSlider.SliderAction.SliderToMaximum)
        QTest.qWait(60)
        self.assertIn("8", self.w.turn_rows)
        self.assertLess(self.bar.value(), self.bar.maximum())
        self.assertEqual([self.w.turn_layout.itemAt(i).widget() for i in range(8)],
                         [self.w.turn_rows[str(i)][0] for i in range(1, 9)])
        self.w.reveal_clicked_session(self.topic.child(0))
        QTest.qWait(50)
        self.assertEqual(self.nav.current, 31)
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.assertEqual(self.w.composer.toPlainText(), "草稿")

    def test_bookmark_persists_per_session_and_preview_click_reveals_the_question(self):
        nav = self.nav
        self.wheel(1000)
        QTest.mouseMove(nav, self.point(6))
        QTest.mouseClick(nav.preview.bookmark, Qt.MouseButton.LeftButton)
        self.assertTrue(nav.preview.isVisible())
        self.assertTrue(nav.preview.bookmark.isChecked())
        self.assertEqual(nav.current, 31)
        self.assertEqual(current_session(self.w.store.load()[0])["bookmarked_runs"], ["6"])
        QTest.mouseClick(nav.preview, Qt.MouseButton.LeftButton)
        QTest.qWait(50)
        self.assertFalse(nav.preview.isVisible())
        self.assertEqual(nav.current, 6)
        self.w.space_list.setCurrentItem(self.topic.child(1))
        QTest.qWait(40)
        self.assertEqual(nav.height(), 14)
        self.assertEqual(nav.bookmarks, set())
        self.assertEqual(list(nav.indices), ["other"])
        self.w.space_list.setCurrentItem(self.topic.child(0))
        self.assertEqual(nav.bookmarks, {"6"})
        nav.setFocus()
        QTest.keyClick(nav, Qt.Key.Key_Home)
        for _ in range(6):
            QTest.keyClick(nav, Qt.Key.Key_Down)
        self.assertEqual(nav.hovered, 6)
        with patch.object(self.w.store, "save", side_effect=OSError):
            QTest.keyClick(nav, Qt.Key.Key_B)
        self.assertTrue(nav.preview.bookmark.isChecked())
        QTest.keyClick(nav, Qt.Key.Key_B)
        self.assertFalse(nav.preview.bookmark.isChecked())
        self.assertFalse(current_session(self.w.store.load()[0]).get("bookmarked_runs"))
        QTest.keyClick(nav, Qt.Key.Key_Return)
        QTest.qWait(50)
        self.assertEqual(nav.current, 6)
        self.w.work_tabs.setCurrentIndex(3)
        self.assertFalse(nav.isVisible())
        self.assertFalse(nav.preview.isVisible())

    def test_live_preview_has_no_private_drafts_and_clears_on_empty_session(self):
        nav = self.nav
        run = self.space["runs"][-1]
        run.update(mention_text="@文献检索 查询", status="运行中", stream_answer="正在核对版本")
        self.w.render()
        nav.show_turn(31)
        self.assertEqual(nav.preview.question, run["mention_text"])
        self.assertEqual(nav.preview.answer, run["stream_answer"])
        run["workflow"] = dict(mode="research", requirements=[dict(text="核对")])
        self.w.render()
        self.assertEqual(nav.preview.answer, "运行中")
        run.update(status="未发布", answer="未审查草稿")
        self.w.render()
        self.assertNotIn("草稿", nav.preview.answer)
        self.w.create_session(self.space)
        QTest.qWait(50)
        self.assertFalse(nav.isVisible())
        self.assertFalse(nav.preview.isVisible())
        self.assertFalse(nav.runs)

    def test_short_last_turn_aligns_without_permanent_blank_space(self):
        self.space["runs"][-1]["answer"] = "简短回复。"
        self.w.render()
        QTest.qWait(50)
        natural_end = self.bar.maximum()
        QTest.mouseClick(self.nav, Qt.MouseButton.LeftButton, pos=self.point(31))
        QTest.qWait(80)
        last = self.w.turn_rows["31"][0]
        self.assertAlmostEqual(last.mapTo(self.area.viewport(), QPoint()).y(), 12, delta=2)
        self.assertGreater(self.bar.maximum(), natural_end)
        self.w.reveal_clicked_session(self.topic.child(0))
        QTest.qWait(60)
        self.assertEqual(self.bar.maximum(), natural_end)
        self.assertEqual(self.bar.value(), natural_end)

    def test_new_message_from_an_older_slice_restores_the_tail(self):
        self.w.jump_to_turn("2")
        QTest.qWait(40)
        self.assertNotIn("31", self.w.turn_rows)
        new = dict(self.space["runs"][-1], id="new", question="最新问题", answer="", status="运行中")
        self.space["runs"].append(new)
        self.w.show_sent_message(new)
        QTest.qWait(60)
        self.assertIsNone(self.w.discussion_end)
        self.assertEqual(self.nav.current, 32)
        self.assertEqual(self.nav.offset, self.nav.maximum())
        self.assertIn("new", self.w.turn_rows)
        self.assertIn("31", self.w.turn_rows)
        self.assertNotIn("2", self.w.turn_rows)
        self.assertIs(self.area.anchor[0], self.w.turn_rows["new"][0])
