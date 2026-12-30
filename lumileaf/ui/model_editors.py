"""Configure and test a complete model in one draft, or maintain a shared connection."""
from PySide6.QtCore import Qt, QSize, QSignalBlocker
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QDialog, QFrame, QHBoxLayout, QLineEdit, QScrollArea,
    QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from lumileaf.services.model_settings import read_key
from lumileaf.services.profiles import named_connection, new_profile, new_connection, validate_endpoint
from lumileaf.ui.model_controls import (
    ConnectionTest, CONTEXT_FIELDS, button, context_limit, label,
    picker, provider_icon, rule,
)
from lumileaf.ui.typography import pixels
from lumileaf.ui.work_rail import menu_symbol_icon


class Editor(QDialog):
    """Modal sheet with scrollable content on small displays or at large font sizes."""

    def __init__(self, page, title, action, icon, *, width=456):
        super().__init__(page, Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.page = page
        self.setWindowTitle(title)
        self.setModal(True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setGeometry(page.host.geometry())
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setObjectName("ModelOverlay")
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)
        surface = QWidget()
        surface.setObjectName("ModelShade")
        center = QVBoxLayout(surface)
        center.setContentsMargins(12, 16, 12, 16)
        scroll.setWidget(surface)
        card = QFrame()
        card.setObjectName("ModelSheet")
        card.setFixedWidth(min(pixels(width), max(300, self.width() - 42)))
        card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Maximum)
        center.addWidget(card, 0, Qt.AlignmentFlag.AlignCenter)
        stack = QVBoxLayout(card)
        roomy = width > 456 and card.width() >= 500
        side, edge = (32, 28) if roomy else (26, 21)
        stack.setContentsMargins(side, edge, side, edge)
        stack.setSpacing(18 if roomy else 17)
        header = QHBoxLayout()
        header.setSpacing(10)
        mark = label("", "ModelSheetIcon")
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setFixedSize(32, 32)
        mark.setPixmap(menu_symbol_icon(icon, color="#66ddda", size=36).pixmap(QSize(18, 18)))
        header.addWidget(mark)
        header.addWidget(label(title, "ModelHeading"), 1)
        close = button("×", "ModelClose", self.reject)
        close.setAccessibleName("关闭")
        header.addWidget(close)
        stack.addLayout(header)
        self.fields = QVBoxLayout()
        self.fields.setSpacing(16 if roomy else 15)
        stack.addLayout(self.fields)
        self.error = label("", "ModelTestError", wrap=True)
        self.error.hide()
        stack.addWidget(self.error)
        stack.addWidget(rule())
        self.footer = QHBoxLayout()
        self.footer.setSpacing(10)
        self.footer.addStretch()
        self.footer.addWidget(button("取消", "CancelModelEdit", self.reject))
        self.save_button = button(action, "SettingsSaveButton", self.save)
        self.save_button.setDefault(True)
        self.footer.addWidget(self.save_button)
        stack.addLayout(self.footer)

    def field(self, title, widget, action=None, *, parent=None):
        box = QVBoxLayout()
        box.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(label(title, "ModelFieldTitle"), 1)
        if action:
            row.addWidget(action)
        box.addLayout(row)
        widget.setAccessibleName(title)
        box.addWidget(widget)
        (parent if parent is not None else self.fields).addLayout(box)

    @staticmethod
    def entry(name, value, placeholder):
        edit = QLineEdit(value)
        edit.setObjectName(name)
        edit.setMaxLength(2048)
        edit.setPlaceholderText(placeholder)
        return edit

    def save(self):
        try:
            self.commit()
        except ValueError as exc:
            self.error.setText(str(exc))
            self.error.show()
            return
        self.accept()


def entered_key(field, no_key):
    if no_key.isChecked():
        return ""
    key = field.text().strip()
    if not key:
        if no_key.isHidden():
            raise ValueError("请填写服务商提供的 API Key。")
        raise ValueError("请填写 API Key，或勾选无需密钥。")
    return key


class ModelEditor(Editor):
    PRESETS = (("自定义", ""), ("DeepSeek", "https://api.deepseek.com"),
               ("OpenAI", "https://api.openai.com/v1"))

    def __init__(self, page, profile=None, connection=None):
        super().__init__(page, "编辑模型" if profile else "添加模型",
                         "保存更改" if profile else "添加模型", "layers", width=664)
        self.setObjectName("ModelEditor")
        self.original = profile or {}
        self.new_mode = button("新建连接", "ModelMode")
        self.reuse_mode = button("使用已有", "ModelMode")
        self.modes = QButtonGroup(self)
        switch = QFrame()
        switch.setObjectName("ModelModeSwitch")
        choices = QHBoxLayout(switch)
        choices.setContentsMargins(3, 3, 3, 3)
        choices.setSpacing(2)
        for choice in (self.new_mode, self.reuse_mode):
            choice.setCheckable(True)
            self.modes.addButton(choice)
            choices.addWidget(choice)
        switch.setVisible(bool(page.connections))
        self.section("API 连接", switch)
        self.connection = picker("ModelConnection", "已有连接")
        self.provider = picker("ModelProvider", "服务商")
        for name, url in self.PRESETS:
            self.provider.addItem(provider_icon({"endpoint": url}), name, url)
        for conn in page.connections:
            self.connection.addItem(provider_icon(conn), conn["name"], conn["key_account"])
            self.connection.setItemData(self.connection.count() - 1, conn["endpoint"], Qt.ItemDataRole.ToolTipRole)
        selected = self.original.get("key_account", connection)
        if page.connections:
            self.connection.setCurrentIndex(max(0, self.connection.findData(selected)))
        self.source_title = label("服务商", "ModelFieldTitle")
        sources = QVBoxLayout()
        sources.setSpacing(6)
        sources.addWidget(self.source_title)
        sources.addWidget(self.provider)
        sources.addWidget(self.connection)
        api_row = QHBoxLayout()
        api_row.setSpacing(16)
        api_row.addLayout(sources, 2)
        self.endpoint = self.entry("ModelEndpoint", "", "https://api.example.com/v1")
        self.endpoint.setToolTip("填写服务商的基础地址，应用将自动追加 /chat/completions。")
        self.saved_endpoint = self.entry("SavedModelEndpoint", "", "")
        self.saved_endpoint.setReadOnly(True)
        self.saved_endpoint.setAccessibleName("已保存的 API 基础地址")
        address = QVBoxLayout()
        address.setSpacing(6)
        address.addWidget(label("API 基础地址", "ModelFieldTitle"))
        self.endpoint.setAccessibleName("API 基础地址")
        address.addWidget(self.endpoint)
        address.addWidget(self.saved_endpoint)
        api_row.addLayout(address, 4)
        self.fields.addLayout(api_row)
        self.key = self.entry("ModelKey", "", "输入服务商提供的 API Key")
        self.key.setMaxLength(16384)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.no_key = QCheckBox("此服务无需密钥")
        self.no_key.setObjectName("ModelWithoutKey")
        self.key_form = QWidget()
        key_layout = QVBoxLayout(self.key_form)
        key_layout.setContentsMargins(0, 0, 0, 0)
        self.field("API Key", self.key, self.no_key, parent=key_layout)
        self.fields.addWidget(self.key_form)
        self.key_hint = label("", "ModelHint", wrap=True)
        self.fields.addWidget(self.key_hint)
        self.fields.addWidget(rule())

        self.default = QCheckBox("设为默认模型")
        self.default.setObjectName("ModelDefault")
        self.default.setChecked(not page.models or bool(profile and profile["id"] == page.data["active_id"]))
        self.default.setVisible(not self.default.isChecked())
        self.section("模型信息", self.default)
        self.model = self.entry("ModelName", self.original.get("model", ""), "例如 deepseek-flash")
        self.name = self.entry("ProfileName", self.original.get("name", ""), "留空时使用模型 ID")
        row = QHBoxLayout()
        row.setSpacing(16)
        self.field("模型 ID", self.model, parent=row)
        self.field("显示名称（选填）", self.name, parent=row)
        self.fields.addLayout(row)
        self.expand = button("›  高级设置", "ModelAdvanced", self.toggle_advanced)
        self.expand.setCheckable(True)
        self.fields.addWidget(self.expand, 0, Qt.AlignmentFlag.AlignLeft)
        self.advanced = QWidget()
        grid = QVBoxLayout(self.advanced)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(7)
        self.context = QSpinBox()
        self.context.setObjectName("ModelContextWindow")
        self.context.setAccessibleName("上下文窗口（tokens）")
        self.context.setRange(0, 2147483647)
        self.context.setValue(min(context_limit(self.original), self.context.maximum()))
        self.context.setSpecialValueText("自动")
        self.context.setToolTip("按模型的上下文总量填写。填 0 表示自动，研究时会预留输出空间。")
        grid.addWidget(label("上下文窗口（tokens）"))
        grid.addWidget(self.context)
        self.advanced.hide()
        self.fields.addWidget(self.advanced)
        self.probe = ConnectionTest(page, self.value, draft_key=self.credential)
        self.fields.addWidget(self.probe.status)
        self.footer.insertWidget(0, self.probe)

        self.provider.currentIndexChanged.connect(self.preset)
        self.endpoint.textEdited.connect(self.custom_address)
        self.no_key.toggled.connect(self.key.setDisabled)
        self.connection.currentIndexChanged.connect(self.display_connection)
        self.reuse_mode.toggled.connect(self.display_connection)
        for field in (self.model, self.key, self.endpoint):
            field.textChanged.connect(self.changed)
        self.no_key.toggled.connect(self.changed)
        if selected:
            self.reuse_mode.setChecked(True)
        else:
            self.new_mode.setChecked(True)
            self.display_connection()
        (self.model if selected else self.endpoint).setFocus()

    def section(self, title, control):
        row = QHBoxLayout()
        row.addWidget(label(title, "ModelSection"), 1)
        row.addWidget(control)
        self.fields.addLayout(row)

    def changed(self):
        self.error.hide()
        self.probe.clear()
        # Never reuse a test result for a different key or address.
        self.pending = None

    def preset(self):
        self.key.clear()
        self.no_key.setChecked(False)
        self.no_key.setVisible(not self.provider.currentData())
        self.endpoint.setText(self.provider.currentData())
        (self.key if self.endpoint.text() else self.endpoint).setFocus()

    def custom_address(self):
        if self.provider.currentIndex() and self.endpoint.text() != self.provider.currentData():
            with QSignalBlocker(self.provider):
                self.provider.setCurrentIndex(0)
            self.no_key.show()
        if self.key.text():
            self.key.clear()

    def display_connection(self):
        reuse = self.reuse_mode.isChecked()
        self.source_title.setText("已有连接" if reuse else "服务商")
        self.connection.setVisible(reuse)
        self.provider.setVisible(not reuse)
        self.endpoint.setVisible(not reuse)
        self.saved_endpoint.setVisible(reuse)
        self.key_form.setVisible(not reuse)
        if reuse:
            account = self.connection.currentData()
            conn = self.page.connection(account)
            self.saved_endpoint.setText(conn["endpoint"])
            self.saved_endpoint.setCursorPosition(0)
            self.saved_endpoint.setToolTip(conn["endpoint"])
            try:
                hint = ("API Key   ••••••••••••    使用系统密钥库中的密钥" if read_key(account)
                        else "此连接未保存密钥。若服务需要鉴权，请选择「新建连接」填写密钥。")
            except ValueError as exc:
                hint = str(exc)
        else:
            hint = "密钥仅保存在系统密钥库中。连接保存后可供其他模型复用。"
        self.key_hint.setText(hint)
        self.changed()

    def toggle_advanced(self, checked):
        self.advanced.setVisible(checked)
        self.expand.setText(("⌄" if checked else "›") + "  高级设置")

    def credential(self):
        if self.reuse_mode.isChecked():
            return read_key(self.connection.currentData())
        return entered_key(self.key, self.no_key)

    def value(self):
        if self.pending is None:
            self.pending = new_profile()
        if self.reuse_mode.isChecked():
            account = self.connection.currentData()
            endpoint = self.page.connection(account)["endpoint"]
        else:
            account = self.pending["key_account"]
            endpoint = self.endpoint.text().strip().rstrip("/")
            validate_endpoint(endpoint)
        model = self.model.text().strip()
        if not model:
            raise ValueError("请填写模型 ID。")
        result = dict(self.original or self.pending)
        result.update(name=self.name.text().strip() or model, model=model,
                      key_account=account, endpoint=endpoint)
        for key in CONTEXT_FIELDS:
            result.pop(key, None)
        if self.context.value():
            result["context_window"] = self.context.value()
        return result

    def commit(self):
        profile = self.value()
        data = self.page.draft()
        rows = data["profiles"]
        if any(m["key_account"] == profile["key_account"] and m["model"] == profile["model"]
               and m["id"] != profile["id"] for m in rows):
            raise ValueError("此 API 连接中已存在相同的模型 ID。")
        if self.original:
            rows[rows.index(self.original)] = profile
        else:
            rows.append(profile)
        if self.default.isChecked() or len(rows) == 1:
            data["active_id"] = profile["id"]
        keys = {}
        if self.new_mode.isChecked():
            conn = named_connection(profile, data["api_connections"])
            data["api_connections"].append(conn)
            keys[conn["key_account"]] = self.credential()
        self.page.commit(data, keys, selected=profile["id"])
        self.key.clear()


class ApiEditor(Editor):
    """Only changes to an existing shared connection use a separate editor."""

    def __init__(self, page, connection):
        super().__init__(page, "编辑 API 连接", "保存更改", "link")
        self.setObjectName("ApiEditor")
        self.original = connection
        self.account = connection["key_account"]
        self.name = self.entry("ApiName", self.original.get("name", ""), "例如 DeepSeek 官方")
        self.field("连接名称", self.name)
        self.endpoint = self.entry("ModelEndpoint", self.original.get("endpoint", ""), "https://api.deepseek.com")
        self.field("API 基础地址", self.endpoint)
        self.key = self.entry("ModelKey", "", "输入 API Key")
        self.key.setMaxLength(16384)
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.replace = button("更换密钥", "ModelLink", self.toggle_replace)
        self.replace.setCheckable(True)
        self.field("API Key", self.key, self.replace)
        self.no_key = QCheckBox("此连接无需 API Key")
        self.no_key.setObjectName("ModelWithoutKey")
        self.no_key.toggled.connect(self.key.setDisabled)
        self.fields.addWidget(self.no_key)
        self.toggle_replace(False)
        self.fields.addWidget(label("密钥保存在系统密钥库中。", "ModelHint"))
        linked = page.linked(self.account)
        if linked:
            names = "、".join(m["name"] for m in linked)
            self.fields.addWidget(label(f"更改将影响 {len(linked)} 个模型\n{names}", "ModelHint", wrap=True))
        self.name.setFocus()

    def toggle_replace(self, checked):
        self.replace.setText("保留原密钥" if checked else "更换密钥")
        self.key.clear()
        self.no_key.setChecked(False)
        self.no_key.setVisible(checked)
        self.key.setReadOnly(not checked)
        self.key.setPlaceholderText("输入 API Key" if checked else "保留当前密钥设置")
        if checked and self.isVisible():
            self.key.setFocus()

    def commit(self):
        name = self.name.text().strip()
        endpoint = self.endpoint.text().strip().rstrip("/")
        if not name:
            raise ValueError("请填写连接名称。")
        validate_endpoint(endpoint)
        data = self.page.draft()
        connections = data["api_connections"]
        if any(c["key_account"] != self.account and c["name"] == name for c in connections):
            raise ValueError("连接名称已存在，请换一个名称。")
        secrets = {}
        if not self.replace.isChecked():
            if endpoint != self.original["endpoint"].rstrip("/"):
                raise ValueError("基础地址已更改。请点击「更换密钥」重新填写，或选择无需密钥。")
            updated = dict(self.original, name=name)
        else:
            secret = entered_key(self.key, self.no_key)
            updated = new_connection(name, endpoint)
            if secret:
                secrets[updated["key_account"]] = secret
        connections[connections.index(self.original)] = updated
        for profile in data["profiles"]:
            if profile["key_account"] == self.account:
                profile["key_account"] = updated["key_account"]
        self.page.commit(data, secrets, selected=updated["key_account"], api=True)
        self.account = updated["key_account"]
        self.key.clear()
