"""Small shared controls for the model catalog and its two editors."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QSize, QSignalBlocker, Slot
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget,
)

from lumileaf.services.model_settings import read_key
from lumileaf.services.network import complete
from lumileaf.services.profiles import endpoint_host, provider_name
from lumileaf.ui.dropdown import Dropdown
from lumileaf.ui.window_parts.jobs import Job
from lumileaf.ui.work_rail import menu_symbol_icon

CONTEXT_FIELDS = ("context_window", "context_length", "max_context_tokens")
BRANDS = {"api.deepseek.com": "deepseek", "api.openai.com": "openai",
          "generativelanguage.googleapis.com": "gemini"}


def context_limit(profile):
    return next((profile[k] for k in CONTEXT_FIELDS if type(profile.get(k)) is int and profile[k] > 0), 0)


def provider_icon(connection):
    brand = BRANDS.get(endpoint_host(connection["endpoint"]).rstrip("."))
    if brand:
        return QIcon(str(Path(__file__).resolve().parents[1] / "assets" / f"model-{brand}.svg"))
    return menu_symbol_icon("link", color="#b3a7f7", size=48)


@dataclass(frozen=True)
class ModelOption:
    profile: dict
    connection: str
    qualifier: str

    @property
    def label(self):
        return self.profile["model"] + (" · " + self.qualifier if self.qualifier else "")


def model_groups(data):
    """Group for display only. Each option still selects one saved profile and account."""
    connections = {c["key_account"]: c["name"] for c in data.get("api_connections", [])}
    groups = {}
    for profile in data["profiles"]:
        groups.setdefault(provider_name(profile["endpoint"]), []).append(profile)
    result = {}
    for provider, profiles in groups.items():
        counts = Counter(p["model"] for p in profiles)
        options = []
        for profile in profiles:
            connection = connections.get(profile["key_account"], provider)
            qualifier = connection if counts[profile["model"]] > 1 else ""
            options.append(ModelOption(profile, connection, qualifier))
        result[provider] = options
    return result


def fill_model_combo(combo, groups, selected, *, default=None):
    """Populate the reader and narrow settings pickers without changing the active profile."""
    with QSignalBlocker(combo):
        combo.clear()
        for provider, options in groups.items():
            icon = provider_icon(options[0].profile)
            if len(groups) > 1:
                combo.addItem(icon, provider)
                header = combo.model().item(combo.count() - 1)
                header.setFlags(Qt.ItemFlag.NoItemFlags)
                font = combo.font()
                font.setBold(True)
                header.setFont(font)
            for option in options:
                profile = option.profile
                text = option.label if profile["model"] else profile["name"]
                if profile["model"] and profile["name"] != profile["model"]:
                    text = profile["name"] + " · " + text
                if profile["id"] == default:
                    text += " · 默认"
                combo.addItem(text, profile["id"])
                combo.setItemData(combo.count() - 1, option.connection, Qt.ItemDataRole.ToolTipRole)
        combo.setCurrentIndex(combo.findData(selected) if selected else -1)


def button(text, name, callback=None, icon=None, color="#a6b8ce"):
    control = QPushButton(text)
    control.setAutoDefault(False)
    control.setObjectName(name)
    control.setCursor(Qt.CursorShape.PointingHandCursor)
    if icon:
        control.setIcon(menu_symbol_icon(icon, color=color, size=32))
        control.setIconSize(QSize(16, 16))
    if callback:
        control.clicked.connect(callback)
    return control


def label(text, name="", *, wrap=False):
    result = QLabel()
    result.setTextFormat(Qt.TextFormat.PlainText)
    result.setObjectName(name)
    result.setText(text)
    result.setWordWrap(wrap)
    return result


def compact_label(text, name):
    result = label(text, name)
    result.setToolTip(text)
    result.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return result


def rule(vertical=False):
    separator = QFrame()
    separator.setObjectName("ModelRule")
    if vertical:
        separator.setFixedWidth(1)
    else:
        separator.setFixedHeight(1)
    return separator


def picker(name, description):
    box = Dropdown()
    box.setObjectName(name)
    box.setAccessibleName(description)
    box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    box.setIconSize(QSize(21, 21))
    return box


class ConnectionTest(QWidget):
    """Use the normal streaming client. Late results never update another draft."""

    def __init__(self, page, profile, *, draft_key=None):
        super().__init__()
        self.pool = page.host.pool
        self.results = page.test_results
        self.profile = profile
        self.draft_key = draft_key
        self.job = None
        self.stale = False
        self.status = label("", "SettingsConnectionStatus", wrap=True)
        self.test = button("测试连接", "TestModelConnection", self.start, "pulse")
        self.test.setToolTip("使用当前模型向 /chat/completions 发送简短的流式请求，可能产生少量费用。")
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        if draft_key is None:
            row.addWidget(self.status, 1)
        row.addWidget(self.test)
        self.clear()
        if draft_key is None:
            last = self.results.get(self.identity(profile()))
            if last:
                self.show_success(last)

    @staticmethod
    def identity(profile):
        return profile["key_account"], profile["endpoint"], profile["model"]

    def clear(self):
        self.stale = self.job is not None
        self.status.setVisible(self.draft_key is None)
        self.status.setText("" if self.draft_key else "尚未测试")
        self.status.setToolTip("")
        self.status.setObjectName("SettingsConnectionStatus")
        self.status.style().polish(self.status)

    def start(self):
        try:
            profile = self.profile()
            key = self.draft_key() if self.draft_key else read_key(profile["key_account"])
        except ValueError as exc:
            self.failed(str(exc))
            return
        self.stale = False
        self.request = self.identity(profile)
        self.results.pop(self.request, None)
        self.test.setEnabled(False)
        self.status.show()
        self.status.setText("正在测试…")
        self.job = Job(lambda emit: complete(profile, key, [{"role": "user", "content": "Reply only OK."}],
                                             on_chunk=emit), streaming=True)
        self.job.signals.done.connect(self.succeeded)
        self.job.signals.error.connect(self.failed)
        self.pool.start(self.job)

    @Slot(object)
    def succeeded(self, _response):
        now = datetime.now()
        self.results[self.request] = now
        self.show_success(now)

    def show_success(self, when):
        self.finish("✓  连接正常  ·  " + when.strftime("%H:%M") + " 测试", "ModelTestPassed")

    @Slot(str)
    def failed(self, message):
        self.finish("连接失败 · " + message, "ModelTestError")

    def finish(self, text, style):
        self.job = None
        self.test.setEnabled(True)
        if self.stale:
            self.clear()
            return
        self.status.setObjectName(style)
        self.status.setText(text[:160] + ("…" if len(text) > 160 else ""))
        self.status.setToolTip(text)
        self.status.show()
        self.status.style().polish(self.status)
