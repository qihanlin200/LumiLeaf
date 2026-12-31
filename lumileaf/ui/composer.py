"""Plain text question editors for reading and research."""
import sys
from math import ceil

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QTextEdit, QVBoxLayout, QWidget

MACOS = sys.platform == 'darwin'


class _QuestionText(QTextEdit):
    submitRequested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptRichText(False)
        self.setToolTip('回车发送；Option（⌥）+回车换行' if MACOS else '回车发送；Ctrl+回车换行')

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            newline_modifier = Qt.KeyboardModifier.AltModifier if MACOS else Qt.KeyboardModifier.ControlModifier
            if event.modifiers() == newline_modifier:
                self.insertPlainText('\n')
            elif not event.isAutoRepeat():
                self.submitRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class QuestionEdit(_QuestionText):
    """Reading mode reserves an inset footer in its resizable pane."""

    def __init__(self, parent=None, *, footer_height=40):
        super().__init__(parent)
        self.footer_height = footer_height
        self.setViewportMargins(0, 0, 0, footer_height + 8)
        self.footer = QWidget(self)
        self.footer.setObjectName('ComposerFooter')
        self.footer_layout = QHBoxLayout(self.footer)
        self.footer_layout.setContentsMargins(4, 4, 4, 4)
        self.footer_layout.setSpacing(8)
        self.setMinimumHeight(140)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'footer'):
            self.footer.setGeometry(8, self.height()-self.footer_height-8, max(0, self.width()-16), self.footer_height)


class ResearchComposer(QFrame):
    """The editor and its scrollbar grow together above a fixed row of controls."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("ResearchComposer")
        box = QVBoxLayout(self)
        box.setContentsMargins(12, 12, 12, 10)
        box.setSpacing(12)
        self.editor = _QuestionText()
        self.editor.setProperty("keepScrollbarsVisible", True)
        self.editor.document().setDocumentMargin(0)
        self.editor.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        box.addWidget(self.editor)
        self.setFocusProxy(self.editor)
        self.footer_layout = QHBoxLayout()
        self.footer_layout.setSpacing(8)
        self.footer_layout.addStretch()
        box.addLayout(self.footer_layout)

        self._fit_timer = QTimer(self, singleShot=True, interval=0)
        self._fit_timer.timeout.connect(self._fit_editor)
        self.editor.document().documentLayout().documentSizeChanged.connect(self._schedule_fit)
        self.editor.textChanged.connect(self._schedule_fit)
        self.editor.installEventFilter(self)
        self._fit_editor()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.FontChange:
            # Apply the theme font before the conversation anchors to its last turn.
            self._fit_editor()
        elif event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.update()
        return super().eventFilter(obj, event)

    def _schedule_fit(self, *_):
        self._fit_timer.start()

    def _fit_editor(self):
        # Measure only the first four visual lines, including soft wraps and
        # font fallback (e.g. Chinese text can be taller than the default font).
        doc = self.editor.document()
        metrics = self.editor.fontMetrics()
        line_height = max(metrics.lineSpacing(), metrics.size(Qt.TextFlag.TextSingleLine, "中").height())
        height = 2 * line_height
        block = doc.begin()
        remaining = 4
        while remaining and block.isValid():
            layout = block.layout()
            count = min(remaining, layout.lineCount())
            if not count:
                break
            bottom = layout.position().y() + layout.lineAt(count - 1).rect().bottom()
            height = max(height, bottom)
            remaining -= count
            block = block.next()
        if self.editor.height() != ceil(height):
            self.editor.setFixedHeight(ceil(height))
        if self.editor.hasFocus():
            self.editor.ensureCursorVisible()
