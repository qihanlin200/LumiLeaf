"""Research execution, external access and local skill sources in System Settings."""
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from lumileaf.research_agent import capabilities, codex_skills
from lumileaf.services import research_engines as engines
from .agent_connectors import AgentPanel, connector_row
from .external_access import text_label as caption


class EnginePanel:
    def __init__(self, window, layout):
        self.window = window
        self.root = window.library.root
        layout.addWidget(caption("研究执行引擎", "SettingsCardTitle"))
        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)
        self.note = caption("")
        layout.addWidget(self.note)

    def refresh(self):
        if self.rows.count():
            old = self.rows.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        frame = QFrame()
        frame.setObjectName("ConnectorGroup")
        self.rows.addWidget(frame)
        group = QVBoxLayout(frame)
        group.setContentsMargins(18, 0, 18, 0)
        group.setSpacing(0)
        self.note.setText("新提问沿用研究空间所选模型，续跑保留原引擎。Codex 需要支持 Responses API 的模型，如 DeepSeek Flash。")
        try:
            self.selected, self.path = engines.load(self.root)
        except (ValueError, OSError) as exc:
            self.selected, self.path = "", ""
            self.note.setText(f"引擎设置不可用，请重新选择。{exc}")
        binary = engines.executable(self.path)
        for key, name in engines.NAMES.items():
            current = self.selected == key
            missing = key == "codex" and not binary
            detail = ("由内置工作流规划、检索、写作和审查。" if key == "native" else
                      "请选择本机的 Codex CLI 可执行文件。" if missing else
                      "由本机 Codex 规划、调用已授权的工具并起草回答，LumiLeaf 核查研究报告。")
            state = ("未找到程序" if missing else "使用中" if current else
                     "内置" if key == "native" else "已找到程序")
            row = connector_row(group, key, name, detail, state, current and not missing, missing)
            if key == "codex":
                browse = QPushButton("选择程序")
                browse.setAccessibleName("选择 Codex 程序")
                browse.setToolTip(binary or self.path or "选择可信任的 Codex CLI 程序")
                browse.clicked.connect(self.choose)
                row.addWidget(browse)
                if self.path:
                    auto = QPushButton("自动查找")
                    auto.clicked.connect(lambda: self.change(self.selected or "native", ""))
                    row.addWidget(auto)
            if not current:
                switch = QPushButton("切换引擎")
                switch.setObjectName("ConnectorAction")
                switch.setAccessibleName("切换到 " + name)
                switch.setEnabled(not missing)
                switch.clicked.connect(lambda checked=False, k=key: self.change(k, self.path))
                row.addWidget(switch)

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self.window, "选择可信任的 Codex CLI 程序",
                                              engines.executable(self.path) or str(Path.home()))
        if path:
            if not engines.executable(path):
                self.note.setText("请选择可执行的 codex、codex.exe 或 codex.cmd 文件。")
                return
            self.change(self.selected or "native", path)

    def change(self, engine, path):
        try:
            engines.save(self.root, engine, path)
        except (ValueError, OSError) as exc:
            self.note.setText(f"未能保存执行引擎。{exc}")
            return
        self.refresh()
        if self.window.research_workspace is not None:
            self.window.research_workspace.refresh_engine()


def build_connectors(window, layout):
    engine_panel = EnginePanel(window, layout)
    agents = AgentPanel(window, layout)
    layout.addWidget(caption("安装技能不会自动授权。未配对的命令行调用每次都需要确认。"))
    root = window.library.root
    status = caption("", "SettingsAutosave")
    group = QFrame()
    group.setObjectName("ConnectorGroup")
    layout.addWidget(group)
    local = QVBoxLayout(group)
    local.setContentsMargins(18, 16, 18, 16)
    local.setSpacing(12)
    heading = QHBoxLayout()
    heading.addWidget(caption("在 LumiLeaf 中使用本地技能", "SettingsFieldLabel"), 1)
    heading.addWidget(status)
    local.addLayout(heading)
    area = QHBoxLayout()
    area.setSpacing(10)
    path = QLineEdit()
    path.setObjectName("CodexSkillsPath")
    path.setAccessibleName("Codex 技能目录")
    path.setReadOnly(True)
    area.addWidget(path, 1)
    browse = QPushButton("选择目录")
    area.addWidget(browse)
    local.addLayout(area)
    note = caption("")
    local.addWidget(note)
    connect = QPushButton("连接")
    connect.setObjectName("ConnectorAction")
    disconnect = QPushButton("断开连接")
    refresh = QPushButton("刷新")
    manage = QPushButton("管理技能")
    manage.setObjectName("ConnectorAction")
    for button in (connect, manage, refresh, disconnect):
        area.addWidget(button)
    layout.addWidget(caption("仅连接可信目录。技能说明、指令和参考文本可能发送给当前模型。读取时不会执行脚本或修改源文件。"))
    layout.addStretch()

    def set_path(directory):
        path.setText(str(directory))
        path.setToolTip(path.text())
        path.setCursorPosition(len(path.text()))

    def choose():
        directory = QFileDialog.getExistingDirectory(window, "选择 Codex 技能目录", path.text())
        if directory:
            set_path(directory)
            note.setText("将读取此目录及 .system 下各技能文件夹中的 SKILL.md。")

    def update_page():
        engine_panel.refresh()
        agents.refresh()
        try:
            data = capabilities.load_profiles(root)
        except (OSError, ValueError) as exc:
            status.setText("配置不可用")
            note.setText(str(exc))
            for button in (connect, disconnect, manage, browse):
                button.hide()
            refresh.show()
            return
        directory = data.get("codex_skills")
        connected = bool(directory)
        set_path(directory or codex_skills.default_folder())
        browse.setVisible(not connected)
        connect.setVisible(not connected)
        disconnect.setVisible(connected)
        refresh.setVisible(connected)
        manage.setVisible(connected)
        if not connected:
            status.setText("未连接")
            note.setText("导入所选目录及 .system 下的 SKILL.md，在能力库启用后即可用于论文阅读和研究。")
            return
        try:
            docs, skipped = codex_skills.scan(directory)
        except (OSError, ValueError, TypeError) as exc:
            status.setText("目录不可用")
            note.setText(f"{exc} 恢复目录后刷新，或断开后重新选择。")
            manage.setEnabled(False)
            return
        manage.setEnabled(bool(docs))
        status.setText("已连接")
        active = data["layers"].get("global", {})
        enabled = sum(active.get(codex_skills.identifier(folder), {}).get("enabled", False)
                      for folder, _ in docs.values())
        summary = (f"发现 {len(docs)} 个技能，已启用 {enabled} 个。可在能力库调整。" if docs else
                   "未发现可用技能，请检查目录。")
        if skipped:
            summary += f" 已跳过 {len(skipped)} 项，" + "、".join(skipped[:3])
        note.setText(summary)

    def change(enabled):
        try:
            capabilities.set_codex_folder(root, Path(path.text()) if enabled else None)
        except (OSError, ValueError) as exc:
            note.setText(str(exc))
            return
        reload_skills()

    def reload_skills():
        update_page()
        window.refresh_reading_skills()
        if window.skill_library is not None:
            window.skill_library.reload(window.skill_library.current_key)

    browse.clicked.connect(choose)
    connect.clicked.connect(lambda: change(True))
    disconnect.clicked.connect(lambda: change(False))
    refresh.clicked.connect(reload_skills)
    manage.clicked.connect(window.manage_codex_skills)
    return update_page
