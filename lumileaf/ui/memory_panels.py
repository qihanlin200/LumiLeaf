"""Research memory inspector and the cross-topic personal preference editor."""
from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from lumileaf.research_agent.storage import atomic_write
from .close_button import CloseButton
from .memory_graph import COLORS, SYMBOLS
from .research_cards import position
from .research_overview import label
from .theme import theme_color
from .work_rail import menu_symbol_icon


def location(source):
    if "page" in source or "line" in source or source.get("kind") in ("web", "academic"):
        return position(source)
    return "原文"


def icon(symbol, tint="#a6b8ce", size=17):
    image = QLabel()
    image.setPixmap(menu_symbol_icon(symbol, color=tint, size=size*2).pixmap(size, size))
    return image


def paragraph(text, style="MemoryText"):
    box = QLabel()
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    box.setWordWrap(True)
    box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
    box.setObjectName(style)
    box.setText(text)
    return box


def rule():
    line = QFrame()
    line.setObjectName("MemoryRule")
    line.setFixedHeight(1)
    return line


class MemoryDetail(QWidget):
    anchorClicked = Signal(QUrl)

    def __init__(self):
        super().__init__()
        self.setObjectName("MemoryInspector")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QHBoxLayout()
        header.setContentsMargins(20, 10, 12, 10)
        header.setSpacing(9)
        header.addWidget(icon("layers"))
        header.addWidget(label("记忆详情", "SettingsFieldLabel"), 1)
        self.close_button = CloseButton("收起记忆详情")
        header.addWidget(self.close_button)
        layout.addLayout(header)
        layout.addWidget(rule())
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setObjectName("MemoryScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.scroll, 1)
        self.clear()

    def reset(self):
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(14)
        old = self.scroll.takeWidget()
        if old is not None:
            old.deleteLater()
        self.scroll.setWidget(content)
        self.scroll.verticalScrollBar().setValue(0)
        return layout

    def clear(self):
        self.reset().addWidget(label("暂无选中的记忆", "SettingsFieldDetail"), 0, Qt.AlignmentFlag.AlignCenter)

    def action(self, text, address):
        button = QPushButton(text)
        button.setObjectName("MemoryLink")
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self.anchorClicked.emit(QUrl(address)))
        return button

    def display(self, rid, title, text, record, session, refs, evidence, related):
        body = self.reset()
        top = QHBoxLayout()
        tint = COLORS.get(title, "#66ddda")
        top.addWidget(icon(SYMBOLS[title], tint, 19))
        heading = label(title, "SettingsCardTitle")
        heading.setStyleSheet(f"color: {theme_color(tint)}")
        top.addWidget(heading)
        top.addStretch()
        review = record["review"]
        badge = label("✓  已审核" if review == "已审核" else review, "ConnectorState")
        badge.setProperty("active", review == "已审核")
        top.addWidget(badge)
        body.addLayout(top)
        body.addWidget(paragraph(text))
        body.addWidget(self.action("打开原研究 ↗", f"memory:{rid}"), 0, Qt.AlignmentFlag.AlignLeft)
        body.addSpacing(2)
        body.addWidget(rule())
        body.addWidget(label("来源会话", "SettingsFieldLabel"))
        origin = QHBoxLayout()
        origin.setSpacing(10)
        origin.addWidget(icon("discussion", size=19))
        names = QVBoxLayout()
        names.setSpacing(4)
        names.addWidget(paragraph(session or record["title"], "SettingsFieldLabel"))
        if session and session != record["title"]:
            names.addWidget(paragraph(record["title"], "SettingsFieldDetail"))
        names.addWidget(label(record["date"][:16].replace("T", " "), "SettingsFieldDetail"))
        origin.addLayout(names, 1)
        body.addLayout(origin)
        if related:
            body.addWidget(rule())
            body.addWidget(label("同一来源的其他研究", "SettingsFieldLabel"))
            for other, name in related:
                button = self.action(name, f"related:{other}")
                button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                button.setToolTip(name)
                body.addWidget(button)
        if refs:
            body.addWidget(rule())
            body.addWidget(label(f"引用证据   {len(refs)}", "SettingsFieldLabel"))
        for n in refs:
            source = evidence[n-1]
            card = QFrame()
            card.setObjectName("MemoryEvidence")
            info = QVBoxLayout(card)
            info.setContentsMargins(14, 13, 14, 13)
            info.setSpacing(9)
            meta = QHBoxLayout()
            meta.addWidget(label(f"E{n}", "MemoryReference"))
            meta.addWidget(label(location(source), "SettingsFieldDetail"), 1)
            info.addLayout(meta)
            name = source.get("title", "").strip()
            if name and name != text:
                info.addWidget(paragraph(name, "SettingsFieldLabel"))
            quote = source.get("text", "").strip()
            if name and quote.startswith(name + "\n"):
                quote = quote[len(name):].lstrip()
            if quote:
                info.addWidget(paragraph(quote[:155] + ("…" if len(quote) > 155 else ""), "MemoryQuote"))
            info.addWidget(self.action("查看完整证据 ↗", f"memory:{rid}/{n}"), 0, Qt.AlignmentFlag.AlignLeft)
            body.addWidget(card)
        body.addStretch()


class PersonalMemory(QWidget):
    """Edit the existing global instructions without touching session or topic data."""
    def __init__(self, path):
        super().__init__()
        self.path = path
        self.original = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 12)
        self.back = QPushButton("←  返回研究")
        self.back.setObjectName("Quiet")
        layout.addWidget(self.back, 0, Qt.AlignmentFlag.AlignLeft)
        page = QWidget()
        page.setMaximumWidth(760)
        form = QVBoxLayout(page)
        form.setContentsMargins(12, 12, 12, 12)
        form.setSpacing(16)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(icon("book", "#66ddda", 22))
        row.addWidget(label("个人记忆", "SettingsPageTitle"), 1)
        row.addWidget(label("所有课题共享", "SettingsAutosave"))
        form.addLayout(row)
        form.addWidget(paragraph("在这里记录你希望 AI 如何讲解论文和研究结果。研究结论和会话备忘保存在「研究记忆」中。", "SettingsFieldDetail"))
        box = QFrame()
        box.setObjectName("MemoryEvidence")
        content = QVBoxLayout(box)
        content.setContentsMargins(20, 18, 20, 18)
        content.setSpacing(14)
        content.addWidget(label("表达偏好", "SettingsFieldLabel"))
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("PersonalMemory")
        self.editor.setAccessibleName("个人记忆 · 表达偏好")
        self.editor.setPlaceholderText("例如，先给出核心结论，再解释实验设计。专业术语首次出现时保留英文原文。")
        self.editor.setMinimumHeight(155)
        self.editor.setMaximumHeight(300)
        self.editor.textChanged.connect(self.changed)
        content.addWidget(self.editor, 1)
        content.addWidget(paragraph("保存后从下一轮起随提问发送给模型，仅影响讲解方式。请勿填写密钥等敏感信息。清空并保存可移除偏好。",
                                    "SettingsFieldDetail"))
        actions = QHBoxLayout()
        self.note = label("", "SettingsFieldDetail", wrap=True)
        actions.addWidget(self.note, 1)
        self.cancel = QPushButton("撤销更改")
        self.cancel.clicked.connect(lambda: self.editor.setPlainText(self.original))
        actions.addWidget(self.cancel)
        self.save = QPushButton("保存记忆")
        self.save.setObjectName("Primary")
        self.save.clicked.connect(self.persist)
        actions.addWidget(self.save)
        content.addLayout(actions)
        form.addWidget(box)
        form.addStretch(1)
        form.setStretchFactor(box, 3)
        middle = QHBoxLayout()
        middle.addWidget(page)
        layout.addLayout(middle, 1)

    def load(self):
        if self.original is not None and self.editor.toPlainText() != self.original:
            return
        try:
            self.original = self.path.read_text("utf-8") if self.path.exists() else ""
        except (OSError, UnicodeError):
            self.original = None
        self.editor.setEnabled(self.original is not None)
        self.editor.setPlainText(self.original or "")
        self.changed()

    def changed(self):
        dirty = self.original is not None and self.editor.toPlainText() != self.original
        self.save.setEnabled(dirty)
        self.cancel.setEnabled(dirty)
        self.note.setText("读取失败，请检查文件后重新打开。" if self.original is None else
                          "有未保存的更改" if dirty else "已保存" if self.original else "尚未设置个人偏好")

    def persist(self):
        value = self.editor.toPlainText().strip()
        try:
            atomic_write(self.path, value)
        except OSError:
            self.note.setText("保存失败，请检查存储空间和权限。")
            return
        self.original = value
        self.editor.setPlainText(value)
        self.changed()
        self.note.setText("已保存" if value else "已清空")
