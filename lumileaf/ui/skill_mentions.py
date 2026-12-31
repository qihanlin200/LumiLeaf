"""Caret-anchored skill picker for the main conversation."""
import re

from PySide6.QtCore import QEvent, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QTextCursor
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QLabel, QListWidget, QPushButton,
                               QListWidgetItem, QStyledItemDelegate, QStyle, QTextEdit, QVBoxLayout)

from lumileaf.research_agent import capabilities
from lumileaf.research_agent.policy import read_policy, resolve, skill_enabled
from .capability_icons import catalog_artwork
from .capability_labels import display_entry, matches, search_key, subtitle
from .theme import theme_color, theme_css
from .work_rail import menu_symbol_icon


# Permit Chinese prose immediately before a mention, but leave email addresses alone.
_START = r"(?<![a-zA-Z0-9_@＠.+%/-])[@＠]"
_TRIGGER = re.compile(_START + r"([^@＠\n，。！？、：；,!?;:]*)$")
_ROLE = Qt.ItemDataRole.UserRole
_MODES = {capabilities.CATALOG[k].name: k for k in capabilities.TURN_MODES}
_MODES.update({display_entry(capabilities.CATALOG[k]).name: k for k in capabilities.TURN_MODES})
_MODES["深度模式"] = "deep_search"


def skill_choices(root, space, turn):
    """Resolve the same global, project and one-turn restrictions as dispatch."""
    project = space.get("id", "")
    policy = resolve(read_policy(root, project), space.get("research_policy", {}))
    settings = capabilities.runtime_settings(capabilities.load_profiles(root), project, turn)
    domains = capabilities.discover_domain_skills()
    entries = dict(settings["methods"])
    for key in (*capabilities.TURN_MODES, "library_qa", "literature_compare", "mindmap"):
        entries[key] = capabilities.CATALOG[key]
    for key, meta in domains.items():
        origin = "builtin" if key in capabilities.DOMAIN_NAMES else "user"
        entries[key] = capabilities.domain_entry(dict(meta, origin=origin))
    enabled = [display_entry(e) for key, e in entries.items()
               if key in settings["skills"] and skill_enabled(policy, key)]
    rank = {key: index for index, key in enumerate(capabilities.TURN_MODES)}
    return sorted(enabled, key=lambda e: (rank.get(e.id, len(rank)), e.id not in settings["preferred"], e.name.casefold()))


def _length(text):
    # QTextCursor positions count UTF-16 code units, including both halves of an emoji.
    return len(text.encode("utf-16-le")) // 2


class _SkillRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, max(60, option.fontMetrics.height() * 2 + 18))

    def paint(self, painter, option, index):
        entry = index.data(_ROLE)
        painter.save()
        rect = option.rect.adjusted(2, 1, -2, -1)
        selected = option.state & QStyle.StateFlag.State_Selected
        if selected:
            painter.setPen(QColor(theme_color("#3c7180")))
            painter.setBrush(QColor(theme_color("#172c38")))
            painter.drawRoundedRect(rect, 8, 8)
        icon, tint = catalog_artwork(entry)
        tile = QRect(rect.left()+10, rect.center().y()-16, 33, 33)
        fill = QColor(tint)
        fill.setAlpha(35)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(tile, 8, 8)
        painter.drawPixmap(tile.adjusted(6, 6, -6, -6), icon)
        font = QFont(option.font)
        font.setPixelSize(max(11, option.fontMetrics.height()-5))
        painter.setFont(font)
        painter.setPen(QColor(theme_color("#9eb5c9")))
        source = "本地技能" if isinstance(entry, capabilities.CodexEntry) else (
            "自定义" if entry.custom or entry.source == "用户" else "内置")
        extra = QFontMetrics(font).horizontalAdvance(source) + 15 if rect.width() >= 334 else 0
        if extra:
            painter.drawText(rect.adjusted(0, 0, -10, 0), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, source)
        for top, text, color in ((True, entry.name, "#66ddda" if selected else "#e4ebf5"),
                                 (False, subtitle(entry), "#9eb5c9")):
            font = QFont(option.font)
            if not top:
                font.setPixelSize(max(12, option.fontMetrics.height()-4))
            font.setBold(top)
            painter.setFont(font)
            painter.setPen(QColor(theme_color(color)))
            height = QFontMetrics(font).height()
            y = rect.center().y() - height if top else rect.center().y() + 2
            line = QRect(rect.left()+54, y, rect.width()-64-extra, height)
            painter.drawText(line, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             QFontMetrics(font).elidedText(" ".join(text.split()),
                                                         Qt.TextElideMode.ElideRight, line.width()))
        painter.restore()


class SkillMentions(QFrame):
    """A non-focusing overlay. The editor retains the caret and the input method."""

    manage_requested = Signal()

    def __init__(self, workspace, editor, choices):
        super().__init__(workspace)
        self.hide()
        self.setObjectName("SkillMentions")
        self.editor = editor
        self.choices = choices
        self.bindings = {}
        self._options = []
        self._composing = self._editing = False
        box = QVBoxLayout(self)
        box.setContentsMargins(6, 6, 6, 6)
        box.setSpacing(3)
        header = QHBoxLayout()
        header.setContentsMargins(11, 0, 4, 0)
        header.addWidget(QLabel("能力库"))
        header.addStretch()
        self.manage = QPushButton("管理")
        self.manage.setAccessibleName("管理能力库")
        self.manage.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.manage.setCursor(Qt.CursorShape.PointingHandCursor)
        self.manage.clicked.connect(self.manage_requested)
        header.addWidget(self.manage)
        box.addLayout(header)
        self.header = header
        self.empty = QLabel()
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setMinimumHeight(32)
        box.addWidget(self.empty)
        self.list = QListWidget()
        self.list.setObjectName("SkillSuggestions")
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setAccessibleName("可调用的能力")
        self.list.setItemDelegate(_SkillRow(self.list))
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.itemClicked.connect(self.choose)
        self.list.itemEntered.connect(self.list.setCurrentItem)
        box.addWidget(self.list)
        editor.installEventFilter(self)
        # The panel moves upward as the editor grows, after the editor's resize event.
        self.composer_panel = editor.parentWidget()
        self.composer_panel.installEventFilter(self)
        editor.textChanged.connect(self.refresh)
        editor.cursorPositionChanged.connect(self.cursor_moved)
        editor.verticalScrollBar().valueChanged.connect(self.reposition)
        workspace.installEventFilter(self)

    def active_mentions(self, text):
        # Only built-in invocation names and explicitly picked skills are commands.
        bindings = {**self.bindings, **_MODES}
        names = "|".join(re.escape(k) for k in sorted(bindings, key=len, reverse=True))
        for match in re.finditer(_START + "(" + names + r")(?![A-Za-z0-9_-])", text):
            yield match.start(), match.end(), bindings[match[1]]

    def extract(self, text):
        """Keep mention labels out of the retrieval query. Never infer an ID from free text."""
        ids, parts, pos = [], [], 0
        for start, end, key in self.active_mentions(text):
            ids.append(key)
            parts.append(text[pos:start])
            pos = end
            if text[pos:pos+1] == " ":
                pos += 1
        parts.append(text[pos:])
        return "".join(parts).strip(), list(dict.fromkeys(ids))

    def _highlight(self):
        text = self.editor.toPlainText()
        highlights = []
        for start, end, _ in self.active_mentions(text):
            mark = QTextEdit.ExtraSelection()
            mark.cursor = self.editor.textCursor()
            mark.cursor.setPosition(_length(text[:start]))
            mark.cursor.setPosition(_length(text[:end]), QTextCursor.MoveMode.KeepAnchor)
            mark.format.setForeground(QColor(theme_color("#66ddda")))
            mark.format.setBackground(QColor(theme_color("#20364a")))
            highlights.append(mark)
        self.editor.setExtraSelections(highlights)

    def trigger(self):
        cursor = self.editor.textCursor()
        if cursor.hasSelection():
            return None
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
        match = _TRIGGER.search(cursor.selectedText())
        if not match or match[1].startswith(" "):
            return None
        if any(match[1].startswith(name + " ") for name in self.bindings):
            return None
        if any(match[1].startswith(name) and match[1] != name for name in _MODES):
            return None
        return match[1]

    def cursor_moved(self):
        if self.isVisible() and not self._editing:
            self.refresh()

    def refresh(self):
        self._highlight()
        if self._editing:
            return
        query = self.trigger() if self.editor.hasFocus() else None
        if query is None:
            self.hide()
            return
        if self.isHidden():
            self.setStyleSheet(theme_css("""
                QFrame#SkillMentions { background: #162130; border: 1px solid #3c5369; border-radius: 12px; }
                QFrame#SkillMentions QLabel { color: #9eb5c9; background: transparent; border: none; }
                QFrame#SkillMentions QPushButton { color: #66ddda; background: transparent; padding: 5px 7px; border: none; }
                QFrame#SkillMentions QPushButton:hover { background: #20364a; }
                QListWidget#SkillSuggestions { background: transparent; border: none; padding: 0; outline: none; }
                QListWidget#SkillSuggestions::item { border: none; padding: 0; }
            """))
            self.manage.setIcon(menu_symbol_icon("filter", color="#66ddda"))
            try:
                self._options = self.choices()
                self._empty = "没有匹配的能力" if self._options else "暂无可用能力"
            except (ValueError, OSError):
                self._options = []
                self._empty = "无法读取能力库"
        term = search_key(query)
        text = self.editor.toPlainText()
        start = self.editor.textCursor().position()-_length(query)-1
        used = {key for pos, _, key in self.active_mentions(text) if _length(text[:pos]) != start}
        rows = [e for e in self._options if e.id not in used and (matches(e, term) or term in search_key(e.id))]
        if term:
            rows.sort(key=lambda e: (not search_key(e.name).startswith(term), term not in search_key(e.name)))
        self.list.clear()
        for entry in rows:
            item = QListWidgetItem(entry.name)
            item.setData(_ROLE, entry)
            item.setToolTip(f"{entry.name} · {entry.id}")
            self.list.addItem(item)
        self.empty.setText(self._empty)
        self.empty.setVisible(not rows)
        self.list.setVisible(bool(rows))
        if rows:
            self.list.setCurrentRow(0)
            self.list.scrollToTop()
        self.reposition()
        self.show()
        self.raise_()

    def reposition(self, *_):
        host = self.parentWidget()
        caret = self.editor.cursorRect()
        point = self.editor.viewport().mapTo(host, caret.topLeft())
        above, below = point.y()-12, host.height()-point.y()-caret.height()-12
        rows = min(5, self.list.count())
        height = 17 + self.header.sizeHint().height() + (rows * self.list.sizeHintForRow(0) if rows else self.empty.minimumHeight())
        height = min(height, max(above, below))
        width = min(max(384, self.fontMetrics().horizontalAdvance("汉")*23), host.width()-12)
        x = max(6, min(point.x(), host.width()-width-6))
        top = self.composer_panel.mapTo(host, self.composer_panel.rect().topLeft()).y()
        if top >= height+12:
            y = top-height-8
        else:
            y = point.y()-height-6 if above >= height else point.y()+caret.height()+6
        self.setGeometry(x, y, width, height)

    def choose(self, item):
        query = self.trigger()
        if query is None or item is None:
            self.hide()
            return
        entry = item.data(_ROLE)
        name = entry.name
        if (entry.id not in capabilities.TURN_MODES and
                (name in _MODES or sum(e.name == name for e in self._options) > 1
                 or self.bindings.get(name, entry.id) != entry.id)):
            name = f"{name} [{entry.id}]"
        self.bindings[name] = entry.id
        cursor = self.editor.textCursor()
        cursor.setPosition(cursor.position()-_length(query)-1, QTextCursor.MoveMode.KeepAnchor)
        self.hide()
        self._editing = True
        try:
            cursor.insertText("@" + name + " ")
            self.editor.setTextCursor(cursor)
        finally:
            self._editing = False
        self.editor.setFocus()

    def remove_previous(self):
        cursor = self.editor.textCursor()
        if cursor.hasSelection():
            return False
        text = self.editor.toPlainText()
        for start, end, _ in self.active_mentions(text):
            if _length(text[:end]) <= cursor.position() <= _length(text[:end]) + int(text[end:end+1] == " "):
                cursor.setPosition(_length(text[:start]), QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                return True
        return False

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.editor and kind == QEvent.Type.InputMethod:
            self._composing = bool(event.preeditString())
        if kind in (QEvent.Type.Hide, QEvent.Type.FocusOut):
            self._composing = False
            self.hide()
        if (obj is self.editor and kind == QEvent.Type.KeyPress and not self._composing
                and event.key() == Qt.Key.Key_Backspace and not event.modifiers() and self.remove_previous()):
            return True
        if not self.isVisible():
            return False
        if kind in (QEvent.Type.Resize, QEvent.Type.Move):
            self.reposition()
        if obj is not self.editor or kind != QEvent.Type.KeyPress or self._composing:
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.hide()
            return True
        if event.modifiers() not in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
            return False
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and self.list.count():
            delta = 1 if key == Qt.Key.Key_Down else -1
            self.list.setCurrentRow((self.list.currentRow()+delta) % self.list.count())
            return True
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab):
            if not event.isAutoRepeat():
                self.choose(self.list.currentItem())
            return True
        return False
