"""System settings UI and model profile editing for the reader window."""

from PySide6.QtCore import Qt, QPointF, QRectF, QSignalBlocker, QSize
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QButtonGroup, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

from lumileaf.services.identity import KEYRING_SERVICE
from lumileaf.services.lazy import keyring
from lumileaf.logger import configure_logging, export_logs, limits
from lumileaf.services.themes import THEMES
from lumileaf.ui.dropdown import Dropdown
from lumileaf.ui.theme import theme_color
from lumileaf.ui.work_rail import menu_symbol_icon
from lumileaf.ui.typography import FONT_OPTIONS, SIZE_OPTIONS


class ThemeChoice(QAbstractButton):
    """A selectable preview using the installed theme's own artwork."""

    def __init__(self, pack):
        super().__init__()
        self.setObjectName("ThemeChoice")
        self.setProperty("theme", pack.identifier)
        self.setText(pack.name.removesuffix("主题"))
        self.setAccessibleName(pack.name)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        image = pack.preview or pack.workspace_background or pack.banner or pack.avatar
        self.art = QPixmap(str(image)) if image else QPixmap()
        self.crop_anchor = 0.76 if image in (pack.preview, pack.banner) else 0.5
        self.background = QColor(pack.banner_background)

    def sizeHint(self):
        return QSize(150, 116 + self.fontMetrics().height())

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        frame = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(frame, 11, 11)
        painter.setClipPath(path)
        painter.fillPath(path, QColor(theme_color("#162130")))
        cover = QRectF(frame.left(), frame.top(), frame.width(), 92)
        painter.fillRect(cover, self.background)
        if not self.art.isNull():
            source = QRectF(self.art.rect())
            scale = max(cover.width() / source.width(), cover.height() / source.height())
            crop = QRectF(0, 0, cover.width() / scale, cover.height() / scale)
            crop.moveCenter(source.center())
            crop.moveLeft((source.width() - crop.width()) * self.crop_anchor)
            painter.drawPixmap(cover, self.art, crop)
        painter.setClipping(False)
        accent = QColor(theme_color("#66ddda"))
        muted = QColor(theme_color("#8294ab"))
        border = muted if self.underMouse() or self.hasFocus() else QColor(theme_color("#344b62"))
        painter.setPen(QPen(accent if self.isChecked() else border, 2 if self.isChecked() else 1))
        painter.drawPath(path)
        caption = frame.adjusted(13, cover.height(), -36, 0)
        painter.setPen(accent if self.isChecked() else QColor(theme_color("#e4ebf5")))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, int(caption.width()))
        painter.drawText(caption, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        painter.translate(frame.right() - 20, caption.center().y())
        painter.setPen(muted if not self.isChecked() else accent)
        if self.isChecked():
            painter.setBrush(accent)
        painter.drawEllipse(QPointF(), 7, 7)
        if self.isChecked():
            painter.setPen(QPen(QColor(theme_color("#092426")), 1.7))
            painter.drawLine(-4, 0, -1, 3)
            painter.drawLine(-1, 3, 4, -3)
        painter.end()


def open_settings(window):
    stack = window.workspace_stack
    current = stack.currentWidget()
    if current is window.settings_page:
        return current
    if current is window.skill_library and not current.confirm_leave():
        return None
    if window.settings_page is None:
        window.settings_page = build_settings(window)
        stack.addWidget(window.settings_page)
    page = window.settings_page
    if page.findChild(QListWidget, "SettingsNavigation").currentRow() == 3:
        page.refresh_connectors()
    page.previous_workspace = current
    destination = ("能力库" if current is window.skill_library else
                   "研究空间" if current is window.research_workspace else "阅读")
    page.back.setText("←   返回" + destination)
    stack.setCurrentWidget(page)
    return page


def settings_page(title_text, description="", *, autosave=False):
    scroll = QScrollArea()
    scroll.setObjectName("SettingsScroll")
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidgetResizable(True)
    content = QWidget()
    content.setObjectName("SettingsScrollContent")
    row = QHBoxLayout(content)
    row.setContentsMargins(34, 26, 34, 24)
    cards = QWidget()
    cards.setMaximumWidth(920)
    layout = QVBoxLayout(cards)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(20)
    header = QHBoxLayout()
    title = QLabel(title_text)
    title.setObjectName("SettingsPageTitle")
    header.addWidget(title, 1)
    if autosave:
        hint = QLabel("✓  更改自动保存")
        hint.setObjectName("SettingsAutosave")
        header.addWidget(hint)
    layout.addLayout(header)
    if description:
        intro = QLabel(description)
        intro.setObjectName("SettingsPageSubtitle")
        intro.setWordWrap(True)
        layout.addWidget(intro)
    row.addWidget(cards)
    scroll.setWidget(content)
    return scroll, layout


def settings_section(layout, title_text, action=None):
    header = QHBoxLayout()
    heading = QLabel(title_text)
    heading.setObjectName("SettingsCardTitle")
    header.addWidget(heading, 1)
    if action:
        header.addWidget(action)
    layout.addLayout(header)
    grid = QGridLayout()
    grid.setHorizontalSpacing(18)
    grid.setVerticalSpacing(15)
    grid.setColumnStretch(0, 1)
    layout.addLayout(grid)
    return grid


def build_settings(window):
    panel = QWidget()
    panel.setObjectName("SettingsWorkspace")
    panel.setAccessibleName("系统设置")
    layout = QHBoxLayout(panel)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    sidebar = QWidget()
    sidebar.setObjectName("SettingsSidebar")
    sidebar.setFixedWidth(206)
    column = QVBoxLayout(sidebar)
    column.setContentsMargins(13, 26, 13, 18)
    column.setSpacing(18)
    heading = QLabel("系统设置")
    heading.setObjectName("SettingsPageTitle")
    heading.setIndent(12)
    column.addWidget(heading)
    navigation = QListWidget()
    navigation.setObjectName("SettingsNavigation")
    navigation.setIconSize(QSize(19, 19))
    navigation.addItems(["常规设置", "模型设置", "搜索 API", "连接器"])
    column.addWidget(navigation, 1)
    panel.back = QPushButton()
    panel.back.setObjectName("SettingsBack")
    panel.back.clicked.connect(lambda: window.workspace_stack.setCurrentWidget(panel.previous_workspace))
    column.addWidget(panel.back)
    layout.addWidget(sidebar)
    pages = QStackedWidget()
    layout.addWidget(pages, 1)

    def refresh_icons():
        for index, icon in enumerate(("code-monitor", "flow", "search", "link")):
            color = "#66ddda" if navigation.currentRow() == index else "#a6b8ce"
            navigation.item(index).setIcon(menu_symbol_icon(icon, color=color))
        export_button.setIcon(menu_symbol_icon("download", color="#e4ebf5"))

    def settings_row(grid, row, label_text, detail_text, control, width=226):
        labels = QWidget()
        labels_layout = QVBoxLayout(labels)
        labels_layout.setContentsMargins(0, 0, 0, 0)
        labels_layout.setSpacing(3)
        label = QLabel(label_text)
        label.setObjectName("SettingsFieldLabel")
        labels_layout.addWidget(label)
        detail = QLabel(detail_text)
        detail.setObjectName("SettingsFieldDetail")
        detail.setWordWrap(True)
        labels_layout.addWidget(detail)
        control.setMinimumWidth(width)
        control.setMaximumWidth(width + 100)
        grid.addWidget(labels, row, 0)
        grid.addWidget(control, row, 1, Qt.AlignmentFlag.AlignRight)

    general, card_layout = settings_page("常规设置", autosave=True)
    appearance = settings_section(card_layout, "界面主题")
    themes = QButtonGroup(panel)
    previews = QGridLayout()
    previews.setSpacing(14)
    priority = {"dark": 0, "naruto": 1, "cat": 2}
    for i, pack in enumerate(sorted(THEMES.values(), key=lambda p: priority.get(p.identifier, 3))):
        button = ThemeChoice(pack)
        button.setChecked(pack.identifier == window.profile_config["theme"])
        themes.addButton(button)
        previews.addWidget(button, i // 3, i % 3)
        previews.setColumnStretch(i % 3, 1)
    appearance.addLayout(previews, 0, 0, 1, 2)
    font_picker = Dropdown()
    font_picker.setObjectName("FontPicker")
    for key, label, _ in FONT_OPTIONS:
        font_picker.addItem(label, key)
    font_picker.setCurrentIndex(font_picker.findData(window.profile_config["font_family"]))
    settings_row(appearance, 1, "界面字体", "应用于界面和 AI 回答", font_picker)
    size_picker = QFrame()
    size_picker.setObjectName("FontSizePicker")
    size_row = QHBoxLayout(size_picker)
    size_row.setContentsMargins(4, 4, 4, 4)
    size_row.setSpacing(2)
    sizes = QButtonGroup(panel)
    for key, label, _ in SIZE_OPTIONS:
        button = QPushButton(label.split(" · ")[0])
        button.setObjectName("FontSizeChoice")
        button.setProperty("sizeKey", key)
        button.setToolTip(label)
        button.setCheckable(True)
        button.setChecked(key == window.profile_config["font_size"])
        sizes.addButton(button)
        size_row.addWidget(button, 1)
    settings_row(appearance, 3, "文字大小", "保留 PDF 原文排版", size_picker)

    def divider(grid, row):
        line = QFrame()
        line.setObjectName("SettingsDivider")
        line.setFixedHeight(1)
        grid.addWidget(line, row, 0, 1, 2)

    divider(appearance, 2)
    divider(appearance, 4)
    stored_logs = window.library.config()
    try:
        initial_size, initial_days = limits(stored_logs.get("log_size_mb", 10),
                                            stored_logs.get("log_retention_days", 14))
    except ValueError:
        initial_size, initial_days = 10, 14
    export_button = QPushButton("导出全部日志")
    export_button.setAutoDefault(False)
    log_form = settings_section(card_layout, "本地日志", export_button)
    log_size = QSpinBox()
    log_size.setObjectName("LogSizeMb")
    log_size.setRange(1, 100)
    log_size.setSuffix(" MB")
    log_size.setValue(initial_size)
    log_days = QSpinBox()
    log_days.setObjectName("LogRetentionDays")
    log_days.setRange(1, 90)
    log_days.setSuffix(" 天")
    log_days.setValue(initial_days)
    settings_row(log_form, 0, "存储上限", "超出后清理较早的记录", log_size)
    divider(log_form, 1)
    settings_row(log_form, 2, "保留时间", "到期后自动清理", log_days)

    saved_limits = applied_limits = (initial_size, initial_days)

    def apply_log_settings():
        nonlocal applied_limits
        if saved_limits == applied_limits:
            return
        try:
            size_mb, days = saved_limits
            configure_logging(window.library.root, size_mb=size_mb, retention_days=days)
            applied_limits = saved_limits
        except (OSError, ValueError) as exc:
            window.error("日志设置已保存，但应用失败：" + str(exc))

    def save_log_settings(control):
        nonlocal saved_limits
        values = log_size.value(), log_days.value()
        if values == saved_limits:
            return
        try:
            size_mb, days = limits(*values)
            changes = dict(log_size_mb=size_mb, log_retention_days=days)
            window.library.save_config(dict(window.library.config(), **changes))
        except (OSError, ValueError) as exc:
            with QSignalBlocker(log_size), QSignalBlocker(log_days):
                log_size.setValue(saved_limits[0])
                log_days.setValue(saved_limits[1])
            window.error("日志设置保存失败：" + str(exc))
            return
        saved_limits = values
        window.profile_config.update(changes)
        window.statusBar().showMessage("日志设置已保存", 3000)
        # Reconfiguring prunes files. Never prune on the first digit of a typed limit.
        if not control.findChild(QLineEdit).isModified():
            apply_log_settings()

    def export_all_logs():
        apply_log_settings()
        path, _ = QFileDialog.getSaveFileName(panel, "导出全部日志", "LumiLeaf-日志.zip", "ZIP 文件 (*.zip)")
        if not path:
            return
        try:
            count = export_logs(path)
            window.statusBar().showMessage(f"已导出 {count} 个日志文件", 5000)
        except (OSError, ValueError, RuntimeError) as exc:
            window.error("日志导出失败：" + str(exc))

    for control in (log_size, log_days):
        control.valueChanged.connect(lambda value, field=control: save_log_settings(field))
        control.editingFinished.connect(apply_log_settings)
    window.workspace_stack.currentChanged.connect(apply_log_settings)
    export_button.clicked.connect(export_all_logs)
    card_layout.addStretch()
    pages.addWidget(general)

    models, model_cards = settings_page("模型设置")
    pages.addWidget(models)

    from lumileaf.research_agent.search import (
        BRIGHTDATA_ZONE_ACCOUNT, SEARCH_ACCOUNTS, SEARCH_ENGINES, brightdata_zone, search_key,
    )

    search, search_cards = settings_page(
        "搜索 API", "为研究空间配置网页搜索。API Key 和 SERP Zone 需分别保存，搜索引擎更改后自动保存。")
    search_form = settings_section(search_cards, "Bright Data")
    search_fields = [(provider + " API Key", account, provider, True)
                     for provider, account in SEARCH_ACCOUNTS.items()]
    search_fields.insert(1, ("Bright Data SERP Zone", BRIGHTDATA_ZONE_ACCOUNT,
                             None, False))
    pending_search_fields = []
    for index, (label, account, provider, secret_field) in enumerate(search_fields):
        field = QLineEdit()
        pending_search_fields.append((field, provider))
        field.setObjectName("SearchKey" if secret_field else "SearchZone")
        if secret_field:
            field.setEchoMode(QLineEdit.EchoMode.Password)
        save_key = QPushButton("保存")
        save_key.setObjectName("SettingsInlineSave")
        control = QWidget()
        row = QHBoxLayout()
        control.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(field, 1)
        row.addWidget(save_key)
        settings_row(search_form, index, label,
                     "用于网页搜索" if secret_field else "在 Bright Data 控制台中查看区域名称", control, width=320)

        def save_search_key(checked=False, field=field, account=account):
            try:
                secret = field.text().strip()
                if secret:
                    keyring.set_password(KEYRING_SERVICE, account, secret)
                else:
                    try:
                        keyring.delete_password(KEYRING_SERVICE, account)
                    except keyring.errors.PasswordDeleteError:
                        pass
                window.statusBar().showMessage("搜索 API 设置已保存", 3000)
            except keyring.errors.KeyringError:
                window.error("无法保存搜索 API Key，请检查系统密钥环。")

        save_key.clicked.connect(save_search_key)
    engine_picker = Dropdown()
    engine_picker.setObjectName("BrightDataEnginePicker")
    for identifier, label in SEARCH_ENGINES.items():
        engine_picker.addItem(label, identifier)
    engine_picker.setCurrentIndex(engine_picker.findData(window.profile_config.get("brightdata_engine", "bing")))
    settings_row(search_form, len(search_fields), "搜索引擎", "选择 Bing 或 Google", engine_picker, width=320)

    def save_search_engine(index):
        engine = engine_picker.itemData(index)
        if engine not in SEARCH_ENGINES:
            return
        try:
            window.library.save_config(dict(window.library.config(), brightdata_engine=engine))
        except (OSError, ValueError) as exc:
            window.error("无法保存搜索引擎设置：" + str(exc))
            with QSignalBlocker(engine_picker):
                engine_picker.setCurrentIndex(engine_picker.findData(
                    window.profile_config.get("brightdata_engine", "bing")))
            return
        window.profile_config["brightdata_engine"] = engine
        window.statusBar().showMessage("搜索引擎设置已保存", 3000)

    engine_picker.currentIndexChanged.connect(save_search_engine)
    search_cards.addStretch()
    pages.addWidget(search)

    from lumileaf.ui.connectors import build_connectors
    connectors, connector_cards = settings_page("连接器")
    panel.refresh_connectors = build_connectors(window, connector_cards)
    pages.addWidget(connectors)
    model_page = None

    def show_page(index):
        nonlocal model_page
        if index == 1 and model_page is None:
            if window.busy:
                navigation.setCurrentRow(0)
                window.error("已有后台任务，请等待完成后设置模型。")
                return
            from lumileaf.ui.model_settings import ModelSettings

            model_page = ModelSettings(window, model_cards.itemAt(0).layout())
            model_cards.addWidget(model_page)
            model_cards.addStretch()
        if index == 2 and pending_search_fields:
            for field, provider in pending_search_fields:
                field.setText(search_key(provider) if provider else brightdata_zone())
            pending_search_fields.clear()
        if index == 3:
            panel.refresh_connectors()
        pages.setCurrentIndex(index)
        refresh_icons()

    def choose_theme(choice):
        if window.change_theme(choice.property("theme")):
            refresh_icons()
        else:
            for button in themes.buttons():
                if button.property("theme") == window.profile_config["theme"]:
                    button.setChecked(True)

    def choose_typography():
        size = sizes.checkedButton().property("sizeKey")
        if not window.change_typography(font_picker.currentData(), size):
            with QSignalBlocker(font_picker):
                font_picker.setCurrentIndex(font_picker.findData(window.profile_config["font_family"]))
            for button in sizes.buttons():
                if button.property("sizeKey") == window.profile_config["font_size"]:
                    button.setChecked(True)

    themes.buttonClicked.connect(choose_theme)
    font_picker.currentIndexChanged.connect(choose_typography)
    sizes.buttonClicked.connect(choose_typography)
    navigation.currentRowChanged.connect(show_page)
    navigation.setCurrentRow(0)
    return panel
