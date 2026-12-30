"""Outgoing LumiLeaf skill installations and MCP pairing in Settings."""
import sqlite3

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QVBoxLayout, QWidget)

from lumileaf.services import agent_connectors, codex_bridge
from lumileaf.services.external_access import AccessStore
from .dropdown import Dropdown
from .elided_label import ElidedLabel
from .external_access import copy_mcp_config, manage, text_label
from .theme import theme_color
from .work_rail import draw_symbol


class AgentIcon(QWidget):
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.setFixedSize(42, 42)

    def paintEvent(self, event):
        color = QColor({"codex": "#82baff", "claude": "#ff996f", "mcp": theme_color("#66ddda")}
                       .get(self.kind, "#bfabff"))
        tint = QColor(color)
        tint.setAlpha(30)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setBrush(tint)
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(self.rect(), 11, 11)
            p.translate(8, 8)
            p.setPen(QPen(color, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if self.kind == "claude":
                p.translate(13, 13)
                for i in range(12):
                    p.rotate(30)
                    p.drawLine(0, 1, 0, 11 if i % 2 else 10)
            elif self.kind == "codex":
                p.drawLine(4, 7, 10, 13)
                p.drawLine(10, 13, 4, 19)
                p.drawLine(13, 19, 22, 19)
            else:
                draw_symbol(p, "shield" if self.kind == "mcp" else "code-monitor", color)


class AgentDialog(QDialog):
    def __init__(self, store, parent, agent=None):
        super().__init__(parent)
        self.store = store
        self.agent = agent
        self.setWindowTitle("编辑 Agent" if agent else "添加 Agent")
        self.setMinimumWidth(480)
        body = QVBoxLayout(self)
        body.setContentsMargins(24, 22, 24, 22)
        body.setSpacing(12)
        body.addWidget(text_label(self.windowTitle(), "SettingsCardTitle"))
        body.addWidget(text_label("Agent 名称"))
        self.name = QLineEdit()
        self.name.setAccessibleName("Agent 名称")
        self.name.setPlaceholderText("例如 My Agent")
        self.name.setMaxLength(60)
        body.addWidget(self.name)
        if not agent:
            body.addWidget(text_label("接入方式"))
        self.mode = Dropdown()
        self.mode.setAccessibleName("接入方式")
        self.mode.addItem("技能目录  ·  SKILL.md")
        self.mode.addItem("配对应用  ·  MCP stdio")
        body.addWidget(self.mode)
        self.directory_label = text_label("技能目录")
        body.addWidget(self.directory_label)
        self.path = QLineEdit()
        self.path.setAccessibleName("Agent 技能目录")
        self.path.setPlaceholderText("例如 ~/.agent/skills")
        self.browse = QPushButton("浏览…")
        self.browse.clicked.connect(self.choose)
        folder = QHBoxLayout()
        folder.addWidget(self.path, 1)
        folder.addWidget(self.browse)
        body.addLayout(folder)
        self.help = text_label("")
        body.addWidget(self.help)
        self.error = text_label("", "ConnectorError")
        self.error.hide()
        body.addWidget(self.error)
        actions = QHBoxLayout()
        body.addLayout(actions)
        if agent:
            self.name.setText(agent.name)
            self.path.setText(str(agent.directory))
            self.mode.hide()
            if codex_bridge.status(agent.directory) in ("installed", "outdated"):
                self.path.setReadOnly(True)
                self.browse.setEnabled(False)
            remove = QPushButton("删除连接器")
            remove.setObjectName("Quiet")
            remove.clicked.connect(self.remove)
            remove.setEnabled(not self.path.isReadOnly())
            actions.addWidget(remove)
        actions.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        actions.addWidget(cancel)
        self.submit = QPushButton()
        self.submit.setObjectName("Primary")
        self.submit.setDefault(True)
        self.submit.clicked.connect(self.save)
        actions.addWidget(self.submit)
        self.mode.currentIndexChanged.connect(self.change_mode)
        self.change_mode()

    def change_mode(self):
        skill = self.mode.currentIndex() == 0
        self.error.hide()
        self.directory_label.setVisible(skill)
        self.path.setVisible(skill)
        self.browse.setVisible(skill)
        if skill:
            self.help.setText("Agent 需支持 SKILL.md 和本机命令。保存后，在列表中点击「安装技能」，将在此目录下创建 lumileaf/SKILL.md。")
            if self.path.isReadOnly():
                self.help.setText("若要更换技能目录或删除连接器，请先在列表中移除 LumiLeaf 技能。")
            self.submit.setText("保存" if self.agent else "添加 Agent")
        else:
            self.help.setText("为此 Agent 生成独立的 MCP 配置，复制后粘贴到它的 MCP 设置。配置含本机凭据路径，只交给可信应用。默认每次访问都要确认。")
            self.submit.setText("配对并复制配置")

    def choose(self):
        directory = QFileDialog.getExistingDirectory(self, "选择 Agent 的技能目录", self.path.text())
        if directory:
            self.path.setText(directory)

    def save(self):
        try:
            if self.mode.currentIndex() == 0:
                agent_connectors.save_agent(self.store, self.name.text(), self.path.text(), self.agent)
            else:
                copy_mcp_config(self.store, self.store.pair(self.name.text()))
            self.accept()
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.error.setText(str(exc))
            self.error.show()

    def remove(self):
        if QMessageBox.question(self, "删除连接器", "从列表中删除此 Agent？本地文件与 MCP 授权将保留。",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        try:
            agent_connectors.forget_agent(self.store, self.agent)
            self.accept()
        except (ValueError, OSError, sqlite3.Error) as exc:
            self.error.setText(str(exc))
            self.error.show()


def connector_row(group, kind, title, detail, state, active, warning=False):
    if group.count():
        rule = QFrame()
        rule.setFixedHeight(1)
        rule.setObjectName("ConnectorRule")
        group.addWidget(rule)
    row = QHBoxLayout()
    row.setContentsMargins(0, 16, 0, 16)
    row.setSpacing(14)
    group.addLayout(row)
    row.addWidget(AgentIcon(kind))
    info = QVBoxLayout()
    info.setSpacing(5)
    row.addLayout(info, 1)
    name = ElidedLabel()
    name.setObjectName("SettingsFieldLabel")
    name.set_full_text(title)
    info.addWidget(name)
    description = ElidedLabel()
    description.setObjectName("SettingsFieldDetail")
    description.set_full_text(detail)
    info.addWidget(description)
    badge = QLabel(state)
    badge.setObjectName("ConnectorState")
    badge.setProperty("active", active)
    badge.setProperty("warning", warning)
    row.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)
    return row


class AgentPanel:
    def __init__(self, window, layout):
        self.window = window
        self.root = window.library.root
        self.add = QPushButton("＋ 添加 Agent")
        self.add.setObjectName("Primary")
        self.add.setAccessibleName("添加 Agent")
        self.add.clicked.connect(lambda: self.edit())
        heading = QHBoxLayout()
        heading.addWidget(text_label("外部 Agent 访问", "SettingsCardTitle"), 1)
        heading.addWidget(self.add)
        layout.addLayout(heading)
        layout.addWidget(text_label("让其他 Agent 调用 LumiLeaf，检索论文、阅读报告或发起研究。"))
        self.rows = QVBoxLayout()
        layout.addLayout(self.rows)
        self.notice = text_label("", "SettingsAutosave")
        self.notice.hide()
        layout.addWidget(self.notice)

    def refresh(self):
        self.notice.hide()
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
        try:
            self.store = AccessStore(self.root)
            for agent in agent_connectors.agents(self.store):
                self.skill_row(group, agent)
            clients = [c["name"] for c in self.store.clients() if not c["revoked"]]
            enabled = bool(self.store.gate()[0])
            self.add.setEnabled(True)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.add.setEnabled(False)
            group.addWidget(text_label(f"连接器配置不可用。{exc}", "ConnectorError"))
            return
        detail = "已配对  ·  " + "、".join(clients) if clients else "配对 MCP 应用，管理访问权限和调用记录"
        if not enabled:
            detail = "已暂停所有 Agent 的技能和 MCP 调用，可在授权管理中开启"
        row = connector_row(group, "mcp", "MCP 与访问权限", detail,
                            "已开启" if enabled else "已关闭", enabled, not enabled)
        access = QPushButton("授权管理")
        access.clicked.connect(self.access)
        row.addWidget(access)

    def skill_row(self, group, agent):
        state = codex_bridge.status(agent.directory)
        label, action = {"absent": ("未安装", "安装技能"), "installed": ("已安装", "移除技能"),
                         "outdated": ("可更新", "更新技能"), "conflict": ("文件冲突", "保留原件")}[state]
        detail = agent.example or str(agent.directory)
        if state == "conflict":
            detail = "同名文件或本地修改已保留  ·  " + str(agent.directory)
        row = connector_row(group, agent.id, agent.name, detail, label, state == "installed",
                            state in ("outdated", "conflict"))
        if agent.custom:
            edit = QPushButton("编辑")
            edit.setObjectName("Quiet")
            edit.clicked.connect(lambda: self.edit(agent))
            row.insertWidget(2, edit)
        if state == "outdated":
            remove = QPushButton("移除技能")
            remove.setObjectName("Quiet")
            remove.clicked.connect(lambda: self.toggle(agent, remove=True))
            row.insertWidget(row.count() - 1, remove)
        button = QPushButton(action)
        button.setAccessibleName(agent.name + " " + action)
        button.setToolTip(str(codex_bridge.skill_path(agent.directory)))
        button.setEnabled(state != "conflict")
        if state in ("absent", "outdated"):
            button.setObjectName("ConnectorAction")
        button.clicked.connect(lambda: self.toggle(agent, remove=state == "installed"))
        row.addWidget(button)

    def toggle(self, agent, *, remove):
        try:
            if remove:
                codex_bridge.uninstall(agent.directory)
            else:
                codex_bridge.install(agent.directory)
        except (OSError, ValueError) as exc:
            self.refresh()
            self.notice.setText(str(exc))
            self.notice.show()
            return
        self.refresh()

    def edit(self, agent=None):
        dialog = AgentDialog(self.store, self.window, agent)
        if dialog.exec():
            self.refresh()
            if dialog.mode.currentIndex() == 1:
                self.notice.setText("已复制 MCP 配置。请粘贴到目标 Agent 的 MCP 设置中。")
                self.notice.show()
        dialog.deleteLater()

    def access(self):
        manage(self.root, self.window)
        self.refresh()
        if self.window.skill_library is not None:
            self.window.skill_library.reload(self.window.skill_library.current_key)
