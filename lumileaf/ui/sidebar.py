"""Shared navigation layout and painting for papers and research topics."""
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainterPath, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit

from lumileaf.ui.theme import theme_color
from lumileaf.ui.typography import font_pixels, pixels
from lumileaf.ui.work_rail import menu_symbol_icon


SIDEBAR_WIDTH = 260


def sidebar_header(layout, title, action, placeholder, search_name):
    layout.setContentsMargins(12, 14, 12, 10)
    layout.setSpacing(10)
    row = QHBoxLayout()
    heading = QLabel(title)
    heading.setObjectName("SidebarTitle")
    row.addWidget(heading, 1)
    action.setCursor(Qt.CursorShape.PointingHandCursor)
    row.addWidget(action)
    layout.addLayout(row)
    search = QLineEdit()
    search.setMinimumWidth(196)
    search.setObjectName(search_name)
    search.setPlaceholderText(placeholder)
    search.setAccessibleName(placeholder)
    search.setClearButtonEnabled(True)
    icon = search.addAction(menu_symbol_icon("search"), QLineEdit.ActionPosition.LeadingPosition)
    layout.addWidget(search)
    return search, icon


def row_height(folder):
    return pixels(42 if folder else 32)


def ink(text, opacity=1):
    color = QColor(theme_color(text))
    color.setAlphaF(opacity)
    return color


def paint_folder(painter, rect, name, count, *, expanded, active, hover, selected=False, trailing=0):
    y = rect.center().y()
    painter.setPen(Qt.PenStyle.NoPen)
    if hover or selected or (active and not expanded):
        painter.setBrush(ink("#172c38" if active else "#e4ebf5", .8 if active else .05))
        painter.drawRoundedRect(rect.adjusted(0, 4, 0, -4), 7, 7)
    painter.setPen(QPen(ink("#91aabd"), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.save()
    painter.translate(10, y)
    if expanded:
        painter.rotate(90)
    painter.drawPolyline([QPointF(-1.5, -3), QPointF(1.5, 0), QPointF(-1.5, 3)])
    painter.restore()

    painter.save()
    painter.translate(23, y - 8)
    folder = QPainterPath(QPointF(0, 4))
    folder.quadTo(0, 2, 2, 2)
    folder.lineTo(6, 2)
    folder.lineTo(8, 4)
    folder.lineTo(14, 4)
    folder.quadTo(16, 4, 16, 6)
    folder.lineTo(16, 13)
    folder.quadTo(16, 15, 14, 15)
    folder.lineTo(2, 15)
    folder.quadTo(0, 15, 0, 13)
    folder.closeSubpath()
    tone = "#66ddda" if active else "#91aabd"
    painter.setPen(QPen(ink(tone), 1.35))
    painter.setBrush(ink(tone, .25 if active else .06))
    painter.drawPath(folder)
    painter.restore()

    font = painter.font()
    font.setPixelSize(font_pixels(14))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(ink("#eaf4ff" if active else "#e4ebf5"))
    metrics = QFontMetrics(font)
    title_rect = rect.adjusted(48, 0, -trailing - 4, 0)
    title = metrics.elidedText(name, Qt.TextElideMode.ElideRight, int(title_rect.width()))
    painter.drawText(title_rect, Qt.AlignmentFlag.AlignVCenter, title)
    count = str(count)
    font.setPixelSize(font_pixels(12))
    font.setBold(False)
    painter.setFont(font)
    badge_width = QFontMetrics(font).horizontalAdvance(count) + 10
    badge_height = pixels(17)
    badge_left = title_rect.left() + metrics.horizontalAdvance(title) + 7
    if badge_left + badge_width <= title_rect.right():
        badge = QRectF(badge_left, y - badge_height / 2, badge_width, badge_height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(ink("#91aabd", .1))
        painter.drawRoundedRect(badge, 5, 5)
        painter.setPen(ink("#91aabd"))
        painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, count)


def paint_entry(painter, rect, name, *, selected, hover, trailing=0):
    painter.setPen(Qt.PenStyle.NoPen)
    line = QRectF(31, rect.y(), 1, rect.height())
    painter.fillRect(line, ink("#91aabd", .2))
    if selected or hover:
        painter.setBrush(ink("#172c38") if selected else ink("#e4ebf5", .05))
        painter.drawRoundedRect(rect.adjusted(39, 1, 0, -1), 6, 6)
    if selected:
        painter.setBrush(ink("#66ddda"))
        painter.drawRoundedRect(line.adjusted(-1, 6, 1, -6), 1.5, 1.5)
    font = painter.font()
    font.setPixelSize(font_pixels(13))
    font.setBold(selected)
    painter.setFont(font)
    painter.setPen(ink("#8ce9e6" if selected else "#e4ebf5", 1 if selected or hover else .78))
    text = rect.adjusted(49, 0, -8 - trailing, 0)
    title = QFontMetrics(font).elidedText(name, Qt.TextElideMode.ElideRight, int(text.width()))
    painter.drawText(text, Qt.AlignmentFlag.AlignVCenter, title)
