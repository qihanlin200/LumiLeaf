"""Topic navigation in the research workspace."""
from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QHeaderView, QStyledItemDelegate, QTreeWidget

from lumileaf.ui.sidebar import paint_entry, paint_folder, row_height


class TopicRowSize(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, row_height(not index.parent().isValid()))


class ResearchTopicTree(QTreeWidget):
    """Top-level rows index the project array even when a session is selected."""
    def __init__(self):
        super().__init__()
        self.setObjectName("ResearchTopicList")
        self.setAccessibleName("课题与会话")
        self.setHeaderHidden(True)
        self.setColumnCount(2)
        self.header().setStretchLastSection(False)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.setColumnWidth(1, 28)
        self.setIndentation(20)
        self.setItemDelegate(TopicRowSize(self))
        self.setMouseTracking(True)
        self.setExpandsOnDoubleClick(False)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        self._before_search = None

    def filter_titles(self, text):
        words = text.casefold().split()
        if not words and self._before_search is None:
            return self.topLevelItemCount() > 0
        if words and self._before_search is None:
            topics = (self.topLevelItem(i) for i in range(self.topLevelItemCount()))
            self._before_search = {t.data(0, Qt.ItemDataRole.UserRole) for t in topics if t.isExpanded()}
        found = False
        for i in range(self.topLevelItemCount()):
            topic = self.topLevelItem(i)
            title = topic.text(0).casefold()
            matches_topic = all(word in title for word in words)
            matches_session = False
            for j in range(topic.childCount()):
                child = topic.child(j)
                combined = title + " " + child.text(0).casefold()
                match = matches_topic or all(word in combined for word in words)
                child.setHidden(not match)
                matches_session |= match
            topic.setHidden(not (matches_topic or matches_session))
            found |= not topic.isHidden()
            if words and not matches_topic and matches_session:
                topic.setExpanded(True)
            elif not words and self._before_search is not None:
                was_expanded = topic.data(0, Qt.ItemDataRole.UserRole) in self._before_search
                topic.setExpanded(was_expanded or i == self.currentRow())
        if not words:
            self._before_search = None
        return found

    def mousePressEvent(self, event):
        # Context menus must not switch the selected conversation.
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        # A topic opens its remembered session. Do not let Qt subsequently select
        # the parent cell over the session selected by currentItemChanged.
        point = event.position().toPoint()
        item = self.itemAt(point)
        if (event.button() == Qt.MouseButton.LeftButton and item and not item.parent()
                and point.x() >= self.indentation()):
            current = self.currentItem()
            if current and current.parent() is item:
                item.setExpanded(True)
                self.scrollToItem(current)
            else:
                self.setCurrentItem(item)
            event.accept()
            return
        super().mousePressEvent(event)

    def currentRow(self):
        item = self.currentItem()
        return self.indexOfTopLevelItem(item.parent() or item) if item else -1

    def setCurrentRow(self, row):
        self.setCurrentItem(self.topLevelItem(row))

    def drawRow(self, painter, option, index):
        # Paint the full row once, across the branch, title and trailing action columns.
        item = self.itemFromIndex(index)
        rect = QRectF(option.rect)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        hover = self.viewport().underMouse() and rect.contains(
            self.viewport().mapFromGlobal(self.cursor().pos()))
        painter.setFont(self.font())
        if item.parent() is None:
            paint_folder(painter, rect, item.text(0), item.childCount(), expanded=item.isExpanded(),
                         active=self.indexOfTopLevelItem(item) == self.currentRow(), hover=hover,
                         selected=item.isSelected(), trailing=self.columnWidth(1))
        else:
            paint_entry(painter, rect, item.text(0), selected=item.isSelected(), hover=hover)
        painter.restore()
