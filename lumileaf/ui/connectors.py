"""Local skill sources in System Settings."""
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from lumileaf.research_agent import capabilities, codex_skills
from .agent_connectors import AgentPanel
from .external_access import text_label as caption


def build_connectors(window, layout):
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
