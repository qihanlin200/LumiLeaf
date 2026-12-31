"""Viewport-local navigation for the turns in one research conversation."""
from PySide6.QtCore import QEvent, QEasingCurve, QRect, QRectF, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget

from .elided_label import draw_lines
from .theme import theme_color
from .typography import font_pixels


def turn_question(run):
    return run.get("restart", {}).get("command") or run.get("mention_text") or run["question"]


class BookmarkButton(QAbstractButton):
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.isChecked()
        ink = QColor(theme_color("#66ddda" if active or self.underMouse() else "#a3bacd"))
        p.setPen(QPen(ink, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if active:
            p.setBrush(ink)
        mark = QPainterPath()
        mark.moveTo(9, 22)
        mark.lineTo(9, 10)
        mark.quadTo(9, 8, 11, 8)
        mark.lineTo(19, 8)
        mark.quadTo(21, 8, 21, 10)
        mark.lineTo(21, 22)
        mark.lineTo(15, 18.5)
        mark.closeSubpath()
        p.drawPath(mark)


class TurnPreview(QAbstractButton):
    """Paint plain text, including untrusted Markdown, in a bounded overlay."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bookmark = BookmarkButton(self)
        self.bookmark.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.bookmark.setFixedSize(30, 30)
        self.bookmark.setCheckable(True)
        self.hide()

    def display(self, question, answer, saved, center):
        self.question = " ".join(question[:512].split())
        self.answer = answer
        self.setAccessibleName("定位到提问 " + self.question)
        self.bookmark.setAccessibleName("取消书签" if saved else "添加书签")
        self.bookmark.setChecked(saved)
        self.heading = self.font()
        self.heading.setPixelSize(font_pixels(14))
        self.heading.setBold(True)
        self.body = self.font()
        self.body.setPixelSize(font_pixels(13))
        metrics = QFontMetrics(self.body)
        self.spacing = metrics.height() + 4
        self.body_top = 15 + QFontMetrics(self.heading).height()
        viewport = self.parentWidget()
        width = min(316, viewport.width() - 44)
        if width < 100 or self.body_top + 16 > viewport.height():
            self.hide()
            return
        bounds = metrics.boundingRect(QRect(0, 0, width-24, 1000),
                                      Qt.TextFlag.TextWordWrap | Qt.TextFlag.TextWrapAnywhere, answer)
        needed = max(1, round(bounds.height()/metrics.lineSpacing()))
        self.lines = min(3, needed, (viewport.height() - self.body_top - 16) // self.spacing)
        height = self.body_top + self.lines * self.spacing + 8
        top = max(4, min(center - height // 2, viewport.height() - height - 4))
        self.setGeometry(36, top, width, height)
        self.bookmark.move(width - 35, 5)
        self.raise_()
        self.show()
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor(theme_color("#405b70")))
        p.setBrush(QColor(theme_color("#213243")))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 12, 12)
        p.setPen(QColor(theme_color("#eaf4ff")))
        p.setFont(self.heading)
        draw_lines(p, self.question, 12, 10, self.width()-48, 1, self.spacing)
        p.setPen(QColor(theme_color("#a3bacd")))
        p.setFont(self.body)
        draw_lines(p, self.answer, 12, self.body_top, self.width()-24, self.lines, self.spacing)


class TurnNavigation(QWidget):
    """Only paint the visible marks. Neither hovering nor scrolling mounts any replies."""
    selected = Signal(str)
    bookmarkRequested = Signal(str)
    STEP = 14
    MAX_ROWS = 20
    LENGTHS = (26, 21, 16, 12, 9)

    def __init__(self, viewport, excerpt):
        super().__init__(viewport)
        self.setObjectName("ResearchTurnNavigation")
        self.setAccessibleName("会话内任务快速定位")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.excerpt = excerpt
        self.runs = []
        self.indices = {}
        self.bookmarks = set()
        self.current = self.hovered = -1
        self.offset = 0
        self.preview = TurnPreview(viewport)
        self.preview.clicked.connect(self.activate)
        self.preview.bookmark.clicked.connect(self.toggle_bookmark)
        self.delay = QTimer(self, singleShot=True, interval=160)
        self.delay.timeout.connect(self.dismiss)
        self.animation = QVariantAnimation(self)
        self.animation.setDuration(180)
        self.animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.animation.setStartValue(0.)
        self.animation.setEndValue(1.)
        self.animation.valueChanged.connect(self.advance)
        self.lengths = {}
        self.starts = {}
        viewport.installEventFilter(self)
        self.preview.installEventFilter(self)
        self.hide()

    def set_turns(self, runs, bookmarks):
        indices = {run["id"]: i for i, run in enumerate(runs)}
        if indices != self.indices:
            self.dismiss()
            self.current = len(runs)-1
            self.indices = indices
            self.offset = len(runs)*self.STEP
        self.runs = runs
        self.bookmarks = set(bookmarks)
        self.fit()

    def set_bookmarks(self, bookmarks):
        self.bookmarks = set(bookmarks)
        self.refresh_preview()
        self.update()

    def fit(self):
        height = self.parentWidget().height()
        count = min(self.MAX_ROWS, len(self.runs), max(0, (height-16)//self.STEP))
        self.setGeometry(0, (height-count*self.STEP)//2, 34, count*self.STEP)
        self.offset = min(self.offset, self.maximum())
        self.setVisible(count > 0)
        if count:
            self.raise_()
            self.refresh_preview()
            self.update()

    def maximum(self):
        return max(0, len(self.runs)*self.STEP-self.height())

    def set_current(self, identifier):
        index = self.indices.get(identifier, -1)
        if index == self.current or index < 0:
            return
        self.current = index
        if self.hovered < 0:
            self.reveal(index)
        self.update()

    def reveal(self, index):
        top = index*self.STEP
        if top < self.offset or top+self.STEP > self.offset+self.height():
            self.offset = min(self.maximum(), max(0, top-self.height()//(2*self.STEP)*self.STEP))

    def eventFilter(self, obj, event):
        if obj is self.preview:
            if event.type() == QEvent.Type.Enter:
                self.delay.stop()
            elif event.type() == QEvent.Type.Leave:
                self.delay.start()
        elif event.type() == QEvent.Type.Resize:
            self.fit()
            if self.hovered < 0:
                self.reveal(self.current)
        elif event.type() == QEvent.Type.Hide:
            self.dismiss()
        return super().eventFilter(obj, event)

    def leaveEvent(self, event):
        self.delay.start()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        self.hover_at(event.position().y())

    def hover_at(self, y):
        index = int((self.offset+y)//self.STEP)
        if 0 <= index < len(self.runs):
            self.show_turn(index)

    def wheelEvent(self, event):
        pixels = event.pixelDelta().y()
        if event.pixelDelta().isNull():
            pixels = round(event.angleDelta().y()*QApplication.wheelScrollLines()*self.STEP/120)
        self.offset = max(0, min(self.maximum(), self.offset-pixels))
        previous = self.hovered
        self.hover_at(event.position().y())
        if self.hovered == previous:
            self.refresh_preview()
        self.update()
        event.accept()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.hover_at(event.position().y())
            event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.hover_at(event.position().y())
            self.activate()

    def keyPressEvent(self, event):
        key = event.key()
        index = self.hovered if self.hovered >= 0 else self.current
        targets = {Qt.Key.Key_Up: index-1, Qt.Key.Key_Down: index+1,
                   Qt.Key.Key_Home: 0, Qt.Key.Key_End: len(self.runs)-1}
        if key in targets:
            target = max(0, min(len(self.runs)-1, targets[key]))
            self.reveal(target)
            self.show_turn(target)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.activate()
        elif key == Qt.Key.Key_B:
            self.toggle_bookmark()
        elif key == Qt.Key.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        if event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
            self.reveal(self.current)
            self.show_turn(self.current)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.dismiss()

    def activate(self):
        if self.hovered >= 0:
            identifier = self.runs[self.hovered]["id"]
            self.dismiss()
            self.selected.emit(identifier)

    def toggle_bookmark(self):
        if self.hovered >= 0:
            self.bookmarkRequested.emit(self.runs[self.hovered]["id"])

    def refresh_preview(self):
        if self.hovered < 0:
            return
        run = self.runs[self.hovered]
        question = turn_question(run)
        saved = run["id"] in self.bookmarks
        self.setAccessibleDescription(f"第 {self.hovered+1} 轮，共 {len(self.runs)} 轮，{question[:100]}"
                                      + ("，已加书签" if saved else ""))
        center = self.y() + self.hovered*self.STEP - self.offset + self.STEP//2
        self.preview.display(question, self.excerpt(run), saved, center)

    def show_turn(self, index):
        self.delay.stop()
        if index == self.hovered or not 0 <= index < len(self.runs):
            return
        self.hovered = index
        self.refresh_preview()
        self.animate()

    def dismiss(self):
        self.delay.stop()
        if self.hovered >= 0:
            self.hovered = -1
            self.preview.hide()
            self.animate()

    def animate(self):
        self.animation.stop()
        self.starts = self.lengths
        self.animation.start()
        self.update()

    def advance(self, progress):
        radius = len(self.LENGTHS) - 1
        targets = {} if self.hovered < 0 else {
            self.hovered+i: self.LENGTHS[abs(i)] for i in range(-radius, radius+1)}
        self.lengths = {}
        for i in self.starts.keys() | targets.keys():
            a, b = self.starts.get(i, 7), targets.get(i, 7)
            length = a + (b-a)*progress
            if length > 7.05:
                self.lengths[i] = length
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        accent = QColor(theme_color("#66ddda"))
        base = QColor(theme_color("#567089"))
        near = QColor(theme_color("#91aabd"))
        bright = QColor(theme_color("#eaf4ff"))
        start = self.offset//self.STEP
        for i in range(start, min(len(self.runs), start + self.height()//self.STEP + 1)):
            y = i*self.STEP - self.offset + self.STEP//2
            distance = abs(self.hovered-i) if self.hovered >= 0 else 99
            length = max(self.lengths.get(i, 7), 14 if i == self.current else 7)
            edge = min(y if self.offset else 40, self.height()-y if self.offset < self.maximum() else 40)
            p.setOpacity(1 if i == self.current or distance == 0 else min(.8, max(.3, edge/32)))
            p.setBrush(accent if i == self.current else bright if distance == 0 else near if distance < 3 else base)
            p.drawRoundedRect(QRectF(5, y-1, length, 2), 1, 1)
            if self.runs[i]["id"] in self.bookmarks:
                p.setOpacity(1)
                p.setBrush(accent)
                p.drawRoundedRect(QRectF(0, y-2.5, 2, 5), 1, 1)
