"""Browse models and API connections without editing the active reader profile."""
from copy import deepcopy

from PySide6.QtCore import Qt, QSize, QTimer
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QMenu, QMessageBox, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from lumileaf.services.model_settings import load_model_file, read_key, save_catalog, write_model_file
from lumileaf.services.profiles import active_profile, endpoint_host, normalize_profiles
from lumileaf.ui.model_controls import (
    BRANDS, ConnectionTest, button, compact_label, context_limit,
    fill_model_combo, label, model_groups, picker, provider_icon, rule,
)
from lumileaf.ui.model_editors import ApiEditor, ModelEditor
from lumileaf.ui.typography import pixels
from lumileaf.ui.work_rail import menu_symbol_icon


def _confirm(parent, title, detail, action):
    prompt = QMessageBox(parent)
    prompt.setWindowTitle(title)
    prompt.setTextFormat(Qt.TextFormat.PlainText)
    prompt.setText(title)
    prompt.setInformativeText(detail)
    yes = prompt.addButton(action, QMessageBox.ButtonRole.DestructiveRole)
    cancel = prompt.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    prompt.setDefaultButton(cancel)
    prompt.exec()
    return prompt.clickedButton() is yes


def _provider_heading(title, profile):
    layout = QHBoxLayout()
    layout.setContentsMargins(8, 7, 8, 2)
    layout.setSpacing(8)
    mark = label("")
    mark.setPixmap(provider_icon(profile).pixmap(QSize(22, 22), mark.devicePixelRatioF()))
    layout.addWidget(mark)
    layout.addWidget(compact_label(title, "ModelProviderHeading"), 1)
    return layout


def _row(item, conn, description, selected, default=False):
    row = button("", "ModelRow")
    info = list(dict.fromkeys(filter(None, (item["name"], description, conn["name"]))))
    row.setAccessibleName("，".join(info) + ("，默认模型" if default else ""))
    row.setToolTip("\n".join(info + [conn["endpoint"]]))
    row.setCheckable(True)
    row.setChecked(selected)
    row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    layout = QHBoxLayout(row)
    if "model" in item:
        row.setProperty("grouped", True)
        layout.setContentsMargins(37, 8, 10, 8)
    else:
        layout.setContentsMargins(13, 14, 13, 14)
        layout.setSpacing(11)
        mark = label("", "ModelBrand")
        mark.setProperty("brand", BRANDS.get(endpoint_host(conn["endpoint"]), "custom"))
        mark.setFixedSize(37, 37)
        mark.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark.setPixmap(provider_icon(conn).pixmap(QSize(26, 26), row.devicePixelRatioF()))
        layout.addWidget(mark)
    names = QVBoxLayout()
    names.setSpacing(4)
    names.addWidget(compact_label(item["name"], "ModelRowSelected" if selected else "ModelRowName"))
    if description:
        names.addWidget(compact_label(description, "ModelHint"))
    layout.addLayout(names, 1)
    if default:
        layout.addWidget(label("默认", "ModelDefaultBadge"), 0, Qt.AlignmentFlag.AlignVCenter)
    for child in row.findChildren(QWidget):
        child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    return row


class ModelSettings(QWidget):
    def __init__(self, host, header):
        super().__init__()
        self.host = host
        self.setObjectName("ModelSettings")
        self.api = False
        self.selected = None
        self.account = None
        self.data = {}
        self.test_results = {}
        self.transfer = button("导入 / 导出", "ModelTransfer", icon="download")
        menu = QMenu(self.transfer)
        self.import_action = menu.addAction("导入配置", self.import_file)
        self.export_action = menu.addAction("导出配置", self.export_file)
        self.transfer.setMenu(menu)
        header.addWidget(self.transfer)
        self.add = button("＋ 添加模型", "ModelAdd", self.create)
        header.addWidget(self.add)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        heading = QHBoxLayout()
        self.models_tab = button("←  返回模型列表", "ModelLink", lambda: self.select_tab(False))
        self.api_tab = button("管理 API 连接   ›", "ModelLink", lambda: self.select_tab(True))
        self.section = label("", "ModelSection")
        heading.addWidget(self.section, 1)
        heading.addWidget(self.models_tab)
        heading.addWidget(self.api_tab)
        root.addLayout(heading)
        root.addSpacing(12)
        root.addWidget(rule())
        root.addSpacing(22)
        self.combo = picker("ModelCompactSelector", "选择模型或 API 连接")
        self.combo.activated.connect(lambda i: self.select_tab(self.api, self.combo.itemData(i)))
        root.addWidget(self.combo)
        self.body = QHBoxLayout()
        self.body.setSpacing(24)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop)
        root.addLayout(self.body)
        self.load()

    def load(self):
        data = normalize_profiles(self.host.profile_config)
        # Old installations have one placeholder before the first model is added.
        if len(data["profiles"]) == 1 and data["profiles"][0]["id"] == "legacy" and not data["profiles"][0]["model"]:
            data["profiles"].clear()
            data["active_id"] = None
            if not (self.host.library.root / "config.json").exists():
                data["api_connections"].clear()
        if data.get("active_id") != self.data.get("active_id"):
            self.selected = data["active_id"]
        self.data = data
        self.render()

    @property
    def models(self):
        return self.data["profiles"]

    @property
    def connections(self):
        return self.data["api_connections"]

    def connection(self, account):
        return next(item for item in self.connections if item["key_account"] == account)

    def linked(self, account):
        return [model for model in self.models if model["key_account"] == account]

    def draft(self):
        return deepcopy(self.data)

    def showEvent(self, event):
        super().showEvent(event)
        self.load()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_width()

    def fit_width(self):
        compact = self.width() < pixels(640)
        self.index.setVisible(not compact and bool(self.combo.count()))
        self.combo.setVisible(compact and bool(self.combo.count()))
        self.body.setContentsMargins(0, 12 if compact and self.combo.count() else 0, 0, 0)
        self.index.setFixedWidth(max(pixels(213), int(self.width() * 0.30)))

    def select_tab(self, api, identifier=None):
        self.api = api
        if identifier:
            if api:
                self.account = identifier
            else:
                self.selected = identifier
        self.render()

    def render(self):
        while self.body.count():
            widget = self.body.takeAt(0).widget()
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
        self.models_tab.setVisible(self.api)
        self.api_tab.setVisible(not self.api and bool(self.connections))
        self.section.setText(f"API 连接  ·  {len(self.connections)}" if self.api else f"模型列表  ·  {len(self.models)}")
        rows = self.connections if self.api else self.models
        groups = {} if self.api else model_groups(self.data)
        contents = QWidget()
        items = QVBoxLayout(contents)
        items.setContentsMargins(0, 0, 0, 0)
        items.setSpacing(6)
        items.setAlignment(Qt.AlignmentFlag.AlignTop)
        if len(rows) > 5 or len(rows) + len(groups) > 7:
            self.index = QScrollArea()
            self.index.setObjectName("ModelIndex")
            self.index.setWidgetResizable(True)
            self.index.setFrameShape(QFrame.Shape.NoFrame)
            self.index.setFixedHeight(pixels(410))
            self.index.setWidget(contents)
            contents.setAutoFillBackground(False)
        else:
            self.index = contents
        self.body.addWidget(self.index, 0, Qt.AlignmentFlag.AlignTop)
        field = "key_account" if self.api else "id"
        current = self.account if self.api else self.selected
        chosen = next((r for r in rows if r[field] == current), rows[0] if rows else None)

        def add_row(item, description):
            default = not self.api and item["id"] == self.data["active_id"]
            row = _row(item, self.connection(item["key_account"]), description, item is chosen, default)
            row.clicked.connect(lambda checked, key=item[field]: self.select_tab(self.api, key))
            items.addWidget(row)
            if item is chosen and isinstance(self.index, QScrollArea):
                QTimer.singleShot(0, self.index, lambda area=self.index, child=row: area.ensureWidgetVisible(child))

        if self.api:
            self.combo.clear()
            for conn in rows:
                add_row(conn, f"关联 {len(self.linked(conn['key_account']))} 个模型")
                self.combo.addItem(provider_icon(conn), conn["name"], conn[field])
                if conn is chosen:
                    self.combo.setCurrentIndex(self.combo.count() - 1)
        else:
            fill_model_combo(self.combo, groups, chosen[field] if chosen else None, default=self.data["active_id"])
            for provider, options in groups.items():
                items.addLayout(_provider_heading(provider, options[0].profile))
                for option in options:
                    profile = option.profile
                    add_row(profile, option.qualifier if profile["name"] == profile["model"] else option.label)
        self.fit_width()
        if chosen is None:
            text = "点击「添加模型」，一起填写 API 基础地址、密钥和模型 ID。"
            hint = label(text, "ModelHint", wrap=True)
            hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hint.setMinimumHeight(160)
            self.body.addWidget(hint, 1)
            return
        if self.api:
            self.account = chosen[field]
        else:
            self.selected = chosen[field]
        self.body.addWidget(self.details(chosen), 1, Qt.AlignmentFlag.AlignTop)

    def details(self, item):
        panel = QFrame()
        panel.setObjectName("ModelDetails")
        stack = QVBoxLayout(panel)
        stack.setContentsMargins(26, 21, 26, 20)
        stack.setSpacing(20)
        head = QHBoxLayout()
        head.setSpacing(7)
        head.addWidget(compact_label(item["name"], "ModelHeading"), 1)
        head.addWidget(button("编辑 API" if self.api else "编辑模型", "ModelEdit", self.edit, "edit", "#e4ebf5"))
        more = button("•••", "ModelMore")
        more.setAccessibleName("更多操作")
        menu = QMenu(more)
        if not self.api and self.selected != self.data["active_id"]:
            menu.addAction("设为默认", self.make_default)
        menu.addAction("删除连接" if self.api else "删除模型", self.remove)
        more.setMenu(menu)
        head.addWidget(more)
        stack.addLayout(head)
        stack.addWidget(rule())
        props = QGridLayout()
        props.setColumnStretch(1, 1)
        props.setColumnStretch(2, 2)
        props.setHorizontalSpacing(10)
        props.setVerticalSpacing(17)
        props.setColumnMinimumWidth(1, pixels(82))
        stack.addLayout(props)

        def prop(i, icon, title, value):
            mark = label("")
            mark.setPixmap(menu_symbol_icon(icon, size=32).pixmap(QSize(16, 16), self.devicePixelRatioF()))
            props.addWidget(mark, i, 0)
            props.addWidget(label(title, "ModelProp"), i, 1)
            if isinstance(value, str):
                value = label(value, "ModelValue", wrap=True)
                value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            props.addWidget(value, i, 2)

        stack.addWidget(rule())
        if self.api:
            prop(0, "link", "基础地址", item["endpoint"])
            try:
                key_status = "••••••••••••" if read_key(self.account) else "未配置"
            except ValueError:
                key_status = "无法读取系统密钥库"
            prop(1, "shield", "API Key", key_status)
            prop(2, "clipboard", "密钥存储", "系统密钥库")
            models = self.linked(self.account)
            stack.addWidget(label(f"关联模型  {len(models)}", "ModelSection"))
            links = QVBoxLayout()
            links.setSpacing(3)
            for profile in models:
                link = button(profile["name"] + "    ›", "ModelLinked",
                              lambda checked, key=profile["id"]: self.select_tab(False, key))
                link.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
                link.setToolTip(profile["name"])
                links.addWidget(link)
            if not models:
                links.addWidget(label("尚未关联模型", "ModelHint"))
            stack.addLayout(links)
            stack.addWidget(rule())
            stack.addWidget(button("＋ 使用此连接添加模型", "ModelLink", self.add_here),
                            0, Qt.AlignmentFlag.AlignLeft)
        else:
            prop(0, "layers", "模型 ID", item["model"])
            account = item["key_account"]
            link = button(self.connection(account)["name"] + "  ›", "ModelLink",
                          lambda: self.select_tab(True, account))
            link.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            link.setToolTip(self.connection(account)["name"])
            prop(1, "link", "API 连接", link)
            limit = context_limit(item)
            prop(2, "code-monitor", "API 基础地址", item["endpoint"])
            prop(3, "expand", "上下文窗口", f"{limit:,} tokens" if limit else "自动")
            stack.addWidget(ConnectionTest(self, lambda: item))
        return panel

    def create(self):
        ModelEditor(self).show()

    def add_here(self):
        ModelEditor(self, connection=self.account).show()

    def edit(self):
        if self.api:
            ApiEditor(self, self.connection(self.account)).show()
        else:
            ModelEditor(self, next(m for m in self.models if m["id"] == self.selected)).show()

    def commit(self, draft, keys=None, *, selected=None, api=False):
        if self.host.busy:
            raise ValueError("请等待当前任务完成后再修改模型配置。")
        if len(draft["profiles"]) > 100 or len(draft["api_connections"]) > 100:
            raise ValueError("最多支持 100 个模型和 100 个 API 连接。")
        try:
            data, cleanup_failed = save_catalog(self.host.library, self.data, draft, keys)
        except Exception as exc:
            raise ValueError("无法保存配置，请检查系统密钥库和配置目录的写入权限。") from exc
        self.host.profile_config.update(data)
        self.host.config = active_profile(self.host.profile_config)
        self.host.refresh_models()
        self.data = data
        if selected:
            self.select_tab(api, selected)
        else:
            self.render()
        if cleanup_failed:
            self.host.error("配置已保存，但未能从系统密钥库清除旧密钥。")
        else:
            self.host.statusBar().showMessage("模型设置已保存", 3000)

    def apply(self, draft, keys=None, **kwargs):
        try:
            self.commit(draft, keys, **kwargs)
        except ValueError as exc:
            self.host.error(str(exc))

    def make_default(self):
        self.apply(dict(self.data, active_id=self.selected))

    def remove(self):
        draft = self.draft()
        if self.api:
            if self.linked(self.account):
                self.host.error("此连接仍有关联模型，请先为它们更换连接或删除对应模型。")
                return
            item = self.connection(self.account)
            draft["api_connections"].remove(item)
            title, detail = "删除 API 连接", "同时移除系统密钥库中对应的密钥。"
        else:
            item = next(m for m in self.models if m["id"] == self.selected)
            draft["profiles"].remove(item)
            title, detail = "删除模型", "对应的 API 连接和密钥会保留。"
            if self.selected == self.data["active_id"]:
                first = next(iter(draft["profiles"]), None)
                draft["active_id"] = first["id"] if first else None
                if first:
                    detail += f'「{first["name"]}」将成为默认模型。'
        if _confirm(self, f'确认{title}「{item["name"]}」？', detail, "删除"):
            self.apply(draft)

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入模型配置", "", "JSON 文件 (*.json)")
        if not path:
            return
        try:
            data, keys = load_model_file(path)
        except (OSError, ValueError, TypeError) as exc:
            self.host.error("导入配置失败：" + str(exc))
            return
        detail = (f'文件包含 {len(data["profiles"])} 个模型和 {len(data["api_connections"])} 个连接。'
                  "导入会替换现有模型、连接及对应密钥。文件中未包含的密钥需要重新填写。")
        if _confirm(self, "替换当前模型设置？", detail, "导入并替换"):
            self.apply(data, keys, selected=data["active_id"] or data["api_connections"][0]["key_account"],
                       api=not data["profiles"])

    def export_file(self):
        prompt = QMessageBox(self)
        prompt.setWindowTitle("导出模型配置")
        prompt.setText("导出的配置文件是否包含 API Key？")
        prompt.setInformativeText("包含密钥时，文件会以明文保存 API Key。建议只在安全的本地位置保存。")
        without = prompt.addButton("不包含密钥", QMessageBox.ButtonRole.AcceptRole)
        include = prompt.addButton("包含 API Key（明文）", QMessageBox.ButtonRole.ActionRole)
        prompt.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        prompt.setDefaultButton(without)
        prompt.exec()
        if prompt.clickedButton() not in (without, include):
            return
        path, _ = QFileDialog.getSaveFileName(self, "导出模型配置", "LumiLeaf-模型配置.json", "JSON 文件 (*.json)")
        if not path:
            return
        try:
            write_model_file(path, self.data, prompt.clickedButton() is include)
            self.host.statusBar().showMessage("模型配置已导出", 3000)
        except (OSError, ValueError) as exc:
            self.host.error("导出配置失败：" + str(exc))
