"""Engine and model pickers for the research composer."""
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QSignalBlocker
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget)

from lumileaf.services import research_engines
from lumileaf.services.network import supports_reasoning
from .model_controls import model_groups, provider_icon
from .theme import theme_color, theme_css
from .work_rail import menu_symbol_icon

LEVELS = ("Auto", "低", "中", "高", "极高")
EFFORTS = ("", "low", "medium", "high", "max")
ASSETS = Path(__file__).resolve().parents[1] / "assets"


def engine_icon(engine):
    return QIcon(str(ASSETS / ("codex-engine.svg" if engine == "codex" else "brand-diamond.svg")))


class ChatPicker(QComboBox):
    """Keep the normal combo model and selection signals, with a richer popup."""

    def __init__(self, workspace, *, engine=False):
        super().__init__(workspace)
        self.workspace = workspace
        self.engine = engine
        self.popup = None
        self.levels = {}
        self.setObjectName("ResearchEnginePicker" if engine else "ResearchModelPicker")
        self.setAccessibleName("执行引擎" if engine else "模型与推理强度")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMaximumWidth(160 if engine else 290)
        self.setFixedHeight(35)
        self.currentIndexChanged.connect(self.refresh_label)

    def profile(self):
        return next((item for item in self.workspace.window.profile_config["profiles"]
                     if item["id"] == self.currentData()), {})

    def set_profiles(self, data):
        self.clear()
        self.groups = model_groups(data)
        for options in self.groups.values():
            for option in options:
                profile = option.profile
                if profile["model"].strip():
                    self.addItem(provider_icon(profile), option.label, profile["id"])
                    hint = profile["name"] if option.qualifier else profile["name"] + " · " + option.connection
                    self.setItemData(self.count() - 1, hint, Qt.ItemDataRole.ToolTipRole)

    def level(self):
        return self.levels.get(self.currentData(), 0) if supports_reasoning(self.profile()) else 0

    def refresh_label(self):
        text = self.currentText() or self.placeholderText()
        if not self.engine:
            name = self.currentData(Qt.ItemDataRole.ToolTipRole) or ""
            text = f"{name} · {text} · 推理强度 {LEVELS[self.level()]}"
        self.setToolTip(text)
        self.setAccessibleDescription(text)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        text = self.currentText() or self.placeholderText()
        return QSize(self.fontMetrics().horizontalAdvance(text) + (61 if self.engine else 109), 35)

    def minimumSizeHint(self):
        return QSize(70 if self.engine else 110, 35)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        active = self.popup is not None and self.popup.isVisible()
        if not self.isEnabled():
            p.setOpacity(.6)
        if active or self.underMouse() or self.hasFocus():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme_color("#172c38" if active else "#20364a")))
            p.drawRoundedRect(self.rect(), 8, 8)
        y = self.height() // 2
        compact = self.width() < self.sizeHint().width()
        x = 2 if compact else 7
        if self.currentIndex() >= 0 and not compact:
            self.itemIcon(self.currentIndex()).paint(p, QRect(x, y-10, 20, 20))
            x += 26
        edge = self.width()-(7 if compact else 13)
        p.setPen(QPen(QColor(theme_color("#66ddda" if active else "#a6b8ce")), 1.6))
        dy = -2 if active else 2
        p.drawPolyline([QPoint(edge-4, y-dy), QPoint(edge, y+dy), QPoint(edge+4, y-dy)])
        edge -= 10
        if not self.engine and self.count():
            p.save()
            font = self.font()
            font.setPixelSize(max(11, self.fontMetrics().height()-5))
            font.setBold(True)
            p.setFont(font)
            label = LEVELS[self.level()]
            width = QFontMetrics(font).horizontalAdvance(label)+(7 if compact else 12)
            badge = QRect(edge-width, y-11, width, 22)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme_color("#20494f")))
            p.drawRoundedRect(badge, 5, 5)
            p.setPen(QColor(theme_color("#66ddda")))
            p.drawText(badge, Qt.AlignmentFlag.AlignCenter, label)
            p.restore()
            edge -= width+6
        p.setPen(QColor(theme_color("#66ddda" if active else "#e4ebf5")))
        text = self.currentText() or self.placeholderText()
        p.drawText(QRect(x, 0, edge-x, self.height()), Qt.AlignmentFlag.AlignVCenter,
                   self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, edge-x))

    def wheelEvent(self, event):
        event.ignore()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space,
                           Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_F4):
            self.showPopup()
        else:
            event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.showPopup()

    def showPopup(self):
        if not self.popup:
            self.popup = PickerPopup(self)
            self.popup.present()
        else:
            self.popup.close()

    def hidePopup(self):
        if self.popup:
            self.popup.close()


class EffortSlider(QSlider):
    """Five equally spaced stops aligned to the centers of the five labels."""

    def __init__(self):
        super().__init__(Qt.Orientation.Horizontal)
        self.setRange(0, len(LEVELS)-1)
        self.setAccessibleName("推理强度")
        self.setFixedHeight(30)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        step = self.width()/len(LEVELS)
        y = self.height()//2
        x = round((self.value()+.5)*step)
        start = round(step/2)
        if not self.isEnabled():
            p.setOpacity(.45)
        p.setPen(QPen(QColor(theme_color("#30465b")), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(start, y, self.width()-start, y)
        color = QColor(theme_color("#66ddda"))
        p.setPen(QPen(color, 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(start, y, x, y)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme_color("#9eb5c9")))
        for i in range(self.value()+1, len(LEVELS)):
            p.drawEllipse(QPoint(round((i+.5)*step), y), 2, 2)
        if self.hasFocus():
            p.setBrush(QColor(theme_color("#3c7180")))
            p.drawEllipse(QPoint(x, y), 13, 13)
        p.setBrush(color)
        p.drawEllipse(QPoint(x, y), 9, 9)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(int(event.position().x()*len(LEVELS)/self.width()))

    def mouseMoveEvent(self, event):
        if self.isSliderDown():
            self.setValue(int(event.position().x()*len(LEVELS)/self.width()))

    def mouseReleaseEvent(self, event):
        self.setSliderDown(False)


class PickerPopup(QFrame):
    def __init__(self, picker):
        super().__init__(picker.workspace, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.picker = picker
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.setObjectName("ChatChoices")
        self.setStyleSheet(theme_css("""
            QFrame#ChatChoices {background:#162130; border:1px solid #3c5369; border-radius:12px;}
            QFrame#ChatChoices QLabel {background:transparent; color:#c1d2e3; border:0; padding:4px 8px;}
            QFrame#ChatChoices QLineEdit {background:#101824; padding:8px; border-radius:8px;}
            QFrame#ChatChoices QListWidget {background:transparent; border:0; outline:0; padding:0;}
            QFrame#ChatChoices QListWidget::item {border:1px solid transparent; border-radius:8px; padding:0 9px;}
            QFrame#ChatChoices QListWidget::item:hover {background:#20364a;}
            QFrame#ChatChoices QListWidget::item:selected {color:#66ddda; background:#172c38; border-color:#3c7180;}
            QFrame#ChatChoices QPushButton {border:0; padding:3px 0; color:#a6b8ce; background:transparent;}
            QFrame#ChatChoices QPushButton:hover {background:#20364a;}
            QFrame#ChatChoices QPushButton:checked {color:#66ddda; font-weight:bold;}
            QFrame#ChatChoices QPushButton:disabled {color:#677d92;}
            QFrame#ChatChoices QPushButton#Manage {border-top:1px solid #324b61; border-radius:0; padding:10px;
                text-align:left; color:#66ddda;}
            QFrame#ChatChoices QWidget#Reasoning {border-top:1px solid #324b61;background:transparent;}
        """))
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(10, 10, 10, 5)
        self.box.setSpacing(6)
        self.choices = QListWidget()
        self.choices.setIconSize(QSize(21, 21))
        self.choices.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.choices.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.choices.setAccessibleName(picker.accessibleName())
        self.choices.itemClicked.connect(self.choose)
        self.choices.itemActivated.connect(self.choose)
        if picker.engine:
            self.box.addWidget(QLabel("执行引擎"))
        else:
            self.search = QLineEdit()
            self.search.setPlaceholderText("搜索服务商或模型…")
            self.search.setAccessibleName("搜索服务商或模型")
            self.search.setClearButtonEnabled(True)
            self.search.textChanged.connect(self.populate)
            self.search.returnPressed.connect(self.choose_first)
            self.box.addWidget(self.search)
        self.box.addWidget(self.choices, 1)
        if not picker.engine:
            self.build_levels()
        self.manage = QPushButton("  管理执行引擎" if picker.engine else "  管理模型与 API")
        self.manage.setObjectName("Manage")
        self.manage.setIcon(menu_symbol_icon("filter", color="#66ddda"))
        self.manage.clicked.connect(self.settings)
        self.box.addWidget(self.manage)
        self.populate()

    def build_levels(self):
        area = QWidget()
        area.setObjectName("Reasoning")
        column = QVBoxLayout(area)
        column.setContentsMargins(0, 6, 0, 4)
        column.setSpacing(0)
        self.heading = QLabel()
        column.addWidget(self.heading)
        self.slider = EffortSlider()
        self.slider.valueChanged.connect(self.set_level)
        column.addWidget(self.slider)
        ticks = QHBoxLayout()
        ticks.setSpacing(0)
        self.ticks = []
        for i, text in enumerate(LEVELS):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.clicked.connect(lambda _, index=i: self.set_level(index))
            ticks.addWidget(btn, 1)
            self.ticks.append(btn)
        column.addLayout(ticks)
        self.box.addWidget(area)
        self.refresh_levels()

    def refresh_levels(self):
        enabled = supports_reasoning(self.picker.profile())
        value = self.picker.level()
        heading = "推理强度"
        if not enabled:
            heading += " · 当前模型仅支持自动"
        elif value in (2, 3):
            heading += " · 中、高两档均按 high 执行"
        self.heading.setText(heading)
        hint = "DeepSeek 将中、高两档均按 high 执行" if enabled else ""
        self.slider.setToolTip(hint)
        self.slider.setEnabled(enabled)
        with QSignalBlocker(self.slider):
            self.slider.setValue(value)
        self.slider.setAccessibleDescription(LEVELS[value])
        for index, tick in enumerate(self.ticks):
            tick.setEnabled(enabled or index == 0)
            tick.setChecked(index == value)
            tick.setToolTip(hint if index in (2, 3) else "")

    def set_level(self, index):
        self.picker.levels[self.picker.currentData()] = index
        self.refresh_levels()
        self.picker.refresh_label()

    def populate(self, query=""):
        picker = self.picker
        self.choices.clear()
        if picker.engine:
            try:
                path = research_engines.load(picker.workspace.window.library.root)[1]
                available = bool(research_engines.executable(path))
            except (OSError, ValueError):
                available = False
            for i in range(picker.count()):
                name = picker.itemText(i)
                missing = picker.itemData(i) == "codex" and not available
                row = self.add_row(name + ("   ·   未找到程序" if missing else ""), picker.itemIcon(i), i)
                if missing:
                    row.setFlags(Qt.ItemFlag.NoItemFlags)
                    row.setToolTip("请在管理执行引擎中选择 Codex CLI")
            return
        term = "".join(query.casefold().split())
        for provider, options in picker.groups.items():
            show_heading = True
            for option in options:
                profile = option.profile
                names = (provider, option.connection, profile["name"], profile["model"])
                if term and not any(term in "".join(name.casefold().split()) for name in names):
                    continue
                index = picker.findData(profile["id"])
                if index < 0:
                    continue
                if show_heading:
                    self.add_row(provider, provider_icon(profile))
                    show_heading = False
                row = self.add_row("      " + option.label, QIcon(), index)
                row.setToolTip(" · ".join((profile["name"], profile["model"], option.connection)))
        if not self.choices.count():
            self.add_row("没有匹配的模型" if picker.count() else "请先添加模型", QIcon())

    def add_row(self, text, icon, index=None):
        item = QListWidgetItem(icon, text)
        height = 46 if self.picker.engine else 37
        item.setSizeHint(QSize(0, max(height, self.fontMetrics().height()+12)))
        if index is None:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            font = item.font()
            font.setBold(True)
            item.setFont(font)
        else:
            item.setData(Qt.ItemDataRole.UserRole, index)
        self.choices.addItem(item)
        if index is not None and index == self.picker.currentIndex():
            self.choices.setCurrentItem(item)
        return item

    def choose_first(self):
        for i in range(self.choices.count()):
            row = self.choices.item(i)
            if row.data(Qt.ItemDataRole.UserRole) is not None:
                self.choose(row)
                break

    def choose(self, item):
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is None or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
            return
        if self.picker.engine:
            self.close()
            self.picker.workspace.switch_engine(self.picker.itemData(index))
        else:
            self.picker.setCurrentIndex(index)
            self.refresh_levels()

    def settings(self):
        self.close()
        page = self.picker.workspace.window.settings()
        if page:
            page.findChild(QListWidget, "SettingsNavigation").setCurrentRow(3 if self.picker.engine else 1)

    def present(self):
        anchor = self.picker
        screen = anchor.screen().availableGeometry()
        top = anchor.mapToGlobal(QPoint())
        width = min(screen.width()-12, 265 if anchor.engine else 370)
        height = 110 if anchor.engine else 215
        self.choices.setMinimumHeight(60)
        self.choices.setMaximumHeight(height)
        self.ensurePolished()
        desired = self.sizeHint().height() + max(0, height-self.choices.sizeHint().height())
        above = top.y()-screen.top()-10
        below = screen.bottom()-top.y()-anchor.height()-10
        self.resize(width, min(desired, max(above, below)))
        x = top.x() if anchor.engine else top.x()+anchor.width()-self.width()
        y = top.y()-self.height()-8 if above >= self.height() or above >= below else top.y()+anchor.height()+8
        self.move(max(screen.left()+4, min(x, screen.right()-self.width()-4)), max(screen.top(), y))
        self.show()
        (self.choices if anchor.engine else self.search).setFocus()
        if self.choices.currentItem():
            self.choices.scrollToItem(self.choices.currentItem())
        anchor.update()

    def hideEvent(self, event):
        self.picker.popup = None
        self.picker.update()
        super().hideEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)
