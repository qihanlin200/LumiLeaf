"""Elided text shared by the reading and research workspaces."""
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QFontMetrics, QTextLayout, QTextOption
from PySide6.QtWidgets import QLabel, QSizePolicy


def draw_lines(p, text, x, y, width, count, spacing):
    """Wrap at word boundaries and elide only the final visible line."""
    lines = QTextLayout(text, p.font())
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    lines.setTextOption(option)
    lines.beginLayout()
    for i in range(count):
        line = lines.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        if i == count - 1:
            # QTextLine offsets are counted in UTF-16 units.
            rest = text.encode("utf-16-le")[line.textStart()*2:].decode("utf-16-le")
            fm = QFontMetrics(p.font())
            p.drawText(x, y + i*spacing + fm.ascent(), fm.elidedText(rest, Qt.TextElideMode.ElideRight, width))
        else:
            line.draw(p, QPointF(x, y + i*spacing))
    lines.endLayout()


class ElidedLabel(QLabel):
    """Keep the full paper title available while fitting the reader header."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def set_full_text(self, text):
        self.full_text = text
        self.setToolTip(text)
        self.update_elision()

    def update_elision(self):
        self.setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideRight,
                                                   max(0, self.contentsRect().width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_elision()
