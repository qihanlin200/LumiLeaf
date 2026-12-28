"""Project-local research memory browser. Citations always belong to their source run."""
from collections import defaultdict
import re

from PySide6.QtCore import Qt, Signal, QSignalBlocker
from PySide6.QtWidgets import (QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QPushButton,
                               QSizePolicy, QStackedWidget, QTabBar, QVBoxLayout, QWidget)

from lumileaf.research_agent.notebook import KINDS, rows
from .dropdown import Dropdown
from .memory_graph import MemoryGraph, COLORS, SYMBOLS, color
from .memory_panels import MemoryDetail, location, rule
from .research_overview import label
from .work_rail import menu_symbol_icon


class MemoryPage(QWidget):
    inspect_requested = Signal()
    edit_requested = Signal(str)
    source_requested = Signal(str, int)

    def __init__(self):
        super().__init__()
        self.space = None
        self.records = {}
        self.snapshot = None
        self.detail = MemoryDetail()
        self.detail.anchorClicked.connect(self.open_source)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.setContentsMargins(7, 1, 7, 2)
        header.setSpacing(12)
        self.views = QTabBar()
        self.views.setObjectName("MemoryViews")
        self.compact = False
        self.views.setDrawBase(False)
        for name in ("图谱", "列表", "演化"):
            self.views.addTab(name)
        self.views.setExpanding(False)
        header.addWidget(self.views)
        header.addStretch()
        self.scope = Dropdown()
        self.scope.setObjectName("MemoryScope")
        self.scope.setAccessibleName("记忆范围")
        self.scope.addItems(["整个课题", "当前会话"])
        self.summary = label("", "SettingsFieldDetail")
        self.edit = QPushButton("编辑备忘")
        self.edit.setObjectName("MemoryEdit")
        self.edit.clicked.connect(lambda: self.edit_requested.emit("会话记忆" if self.scope.currentIndex() else "课题记忆"))
        header.addWidget(self.scope)
        header.addWidget(self.summary)
        header.addWidget(self.edit)
        layout.addLayout(header)
        layout.addWidget(rule())
        tools = QHBoxLayout()
        tools.setContentsMargins(5, 2, 7, 2)
        tools.setSpacing(10)
        self.selector = Dropdown()
        self.selector.setAccessibleName("选择研究")
        self.selector.setObjectName("MemoryRun")
        self.selector.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        tools.addWidget(self.selector, 1)
        self.search = QLineEdit()
        self.search.setObjectName("MemorySearch")
        self.search.setPlaceholderText("搜索记忆或论文")
        self.search.setAccessibleName("搜索研究、记忆或论文")
        self.search.setClearButtonEnabled(True)
        self.search_action = self.search.addAction(menu_symbol_icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.kind = Dropdown()
        self.kind.setObjectName("MemoryKind")
        self.kind.setAccessibleName("记忆类型")
        self.kind.addItems(["全部类型", *KINDS])
        tools.addWidget(self.search)
        tools.addWidget(self.kind)
        layout.addLayout(tools)
        self.graph = MemoryGraph()
        self.refresh_icons()
        self.stack = QStackedWidget()
        self.listing = QListWidget()
        self.listing.setObjectName("MemoryList")
        self.listing.setWordWrap(True)
        self.listing.setSpacing(5)
        self.listing.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.empty = label("", "ResearchOverviewMuted", wrap=True)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for pane in (self.graph, self.listing, self.empty):
            self.stack.addWidget(pane)
        layout.addWidget(self.stack, 1)
        self.hint = label("", "ResearchOverviewMuted", wrap=True)
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.hint)
        self.graph.chosen.connect(self.choose)
        self.graph.chosen.connect(lambda: self.inspect_requested.emit())
        self.listing.itemClicked.connect(lambda _: self.inspect_requested.emit())
        self.listing.currentItemChanged.connect(self.pick_list)
        self.scope.currentIndexChanged.connect(self.refresh)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.search.textChanged.connect(self.refresh)
        self.views.currentChanged.connect(self.refresh_icons)
        self.views.currentChanged.connect(self.refresh)
        self.selector.currentIndexChanged.connect(self.draw)

    def refresh_icons(self):
        for i, name in enumerate(("flow", "clipboard", "pulse")):
            self.views.setTabIcon(i, menu_symbol_icon(name, color="#66ddda" if i == self.views.currentIndex() else "#a6b8ce"))
        self.edit.setIcon(menu_symbol_icon("edit"))
        self.kind.setItemIcon(0, menu_symbol_icon("filter"))
        self.search_action.setIcon(menu_symbol_icon("search"))
        self.graph.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange_controls()

    def arrange_controls(self):
        compact = self.width() < 530
        if self.compact != compact:
            self.compact = compact
            for i, name in enumerate(("图谱", "列表", "演化")):
                self.views.setTabText(i, "" if compact else name)
                self.views.setTabToolTip(i, name)
            self.edit.setText("" if compact else "编辑备忘")
            self.edit.setToolTip("编辑备忘")
            self.edit.setAccessibleName("编辑备忘")
        needed = self.views.sizeHint().width() + self.scope.sizeHint().width() + self.edit.sizeHint().width()
        self.summary.setVisible(self.width() > needed + self.summary.sizeHint().width() + 75)
        self.search.setMaximumWidth(max(92, min(215, self.width()//4)) if not self.selector.isHidden() else 16777215)

    def bind(self, space, records):
        snapshot = (space and space["id"], space and space.get("session_id"),
                    tuple((k, v["stamp"]) for k, v in records.items()))
        if self.snapshot == snapshot:
            return
        self.space, self.records = space, records
        with QSignalBlocker(self.search), QSignalBlocker(self.kind):
            if not self.snapshot or snapshot[:2] != self.snapshot[:2]:
                self.search.clear()
                self.kind.setCurrentIndex(0)
        self.snapshot = snapshot
        self.runs = {r["id"]: r for r in (space or {}).get("runs", []) if r["id"] in records}
        self.edit.setEnabled(bool(space))
        self.refresh()

    def refresh(self):
        if self.snapshot is None:
            return
        session = self.space["session_id"] if self.scope.currentIndex() and self.space else None
        words = self.search.text().casefold().split()
        self.filtered = {}
        self.by_run = defaultdict(list)
        for item in rows(self.records, session):
            if self.kind.currentIndex() and item["kind"] != self.kind.currentText():
                continue
            for rid in item["origins"]:
                current = next(t for t in self.records[rid]["items"] if t["id"] == item["id"])
                sources = self.runs[rid].get("evidence", [])
                haystack = " ".join([self.records[rid]["title"], current["text"], current["section"],
                                     *(sources[n-1].get("title", "") for n in current["refs"])]).casefold()
                if all(w in haystack for w in words):
                    self.by_run[rid].append(current)
                    self.filtered.setdefault(item["id"], (rid, current))
        graph = self.views.currentIndex() == 0
        self.summary.setText(f"{len(self.by_run)} 次研究  ·  {len(self.filtered)} 条记忆")
        self.selector.setVisible(graph and bool(self.by_run))
        self.arrange_controls()
        self.hint.setText("双指捏合缩放   ·   双指滑动或拖动画布平移" if graph
                          else "按研究时间从新到旧排列，点击查看原文出处")
        if not self.filtered:
            self.stack.setCurrentWidget(self.empty)
            self.hint.clear()
            self.empty.setText("没有匹配的记忆，试试其他关键词或范围。" if words or self.kind.currentIndex()
                               else "当前范围还没有研究记忆。\n完成研究或资料查证后，会在这里自动整理。")
            self.detail.clear()
            return
        if graph:
            self.stack.setCurrentWidget(self.graph)
            former = self.selector.currentData()
            with QSignalBlocker(self.selector):
                self.selector.clear()
                for rid in reversed(self.records):
                    if rid in self.by_run:
                        record = self.records[rid]
                        date = record["date"][:16].replace("T", " ")
                        self.selector.addItem(menu_symbol_icon("trace", color="#66ddda"),
                                              record["title"] + "     " + date, rid)
                self.selector.setCurrentIndex(max(0, self.selector.findData(former)))
            self.draw()
        else:
            self.stack.setCurrentWidget(self.listing)
            self.listing.clear()
            timeline = self.views.currentIndex() == 2
            for rid in reversed(self.records):
                if rid not in self.by_run:
                    continue
                if timeline:
                    header = QListWidgetItem(self.run_title(rid))
                    header.setForeground(color("#66ddda"))
                    header.setFlags(Qt.ItemFlag.ItemIsEnabled)
                    self.listing.addItem(header)
                for item in self.by_run[rid]:
                    if not timeline and self.filtered[item["id"]][0] != rid:
                        continue
                    meta = item["kind"] if timeline else f"{item['kind']}  ·  {self.run_title(rid)}"
                    row = QListWidgetItem(meta+"\n"+item["text"][:110]+("…" if len(item["text"]) > 110 else ""))
                    row.setIcon(menu_symbol_icon(SYMBOLS[item["kind"]], color=COLORS[item["kind"]]))
                    row.setData(Qt.ItemDataRole.UserRole, (rid, item["id"]))
                    self.listing.addItem(row)
            self.listing.setCurrentRow(int(timeline))

    def run_title(self, rid):
        record = self.records[rid]
        return record["date"][:16].replace("T", " ") + "  ·  " + record["title"]

    def draw(self):
        rid = self.selector.currentData()
        if rid not in self.by_run:
            return
        run = self.runs[rid]
        middle, papers, edges = [], {}, []
        order = (KINDS[0], KINDS[2], KINDS[1], KINDS[3])
        for item in sorted(self.by_run[rid], key=lambda entry: order.index(entry["kind"])):
            key = item["id"]
            middle.append((key, item["kind"], item["text"], COLORS[item["kind"]]))
            edges.append(("run", key))
            for n in item["refs"]:
                evidence = run["evidence"][n-1]
                source = evidence.get("id") or evidence.get("url") or str(n)
                paper = f"source-{source}"
                if paper not in papers:
                    papers[paper] = []
                papers[paper].append(n)
                if (key, paper) not in edges:
                    edges.append((key, paper))
        self.papers = papers
        root = [("run", "研究问题", self.records[rid]["title"], "#66ddda")]
        right = []
        for key, numbers in papers.items():
            row = run["evidence"][numbers[0]-1]
            title = row.get("title") or "未命名来源"
            short = re.split("[:：]", title, maxsplit=1)[0].strip()
            count = len(set(numbers))
            info = f"{count} 处引用" if count > 1 else location(row)
            right.append((key, short or title, info, "#79b7ff"))
        self.graph.draw_graph((root, middle, right), edges)
        self.choose(next((k for k, t, *_ in middle if t == KINDS[1]), middle[0][0]))

    def choose(self, key):
        rid = self.selector.currentData()
        self.graph.focus(key)
        if key in self.papers:
            self.show_item(rid, None, self.papers[key])
        else:
            item = next((t for t in self.by_run[rid] if t["id"] == key), None)
            self.show_item(rid, item)

    def pick_list(self, row):
        if row and row.data(Qt.ItemDataRole.UserRole):
            rid, key = row.data(Qt.ItemDataRole.UserRole)
            self.show_item(rid, next(t for t in self.by_run[rid] if t["id"] == key))

    def show_item(self, rid, item, numbers=None):
        record = self.records[rid]
        run = self.runs[rid]
        session = next((s["name"] for s in self.space["sessions"] if s["id"] == record["session"]), "")
        title = item["kind"] if item else "引用来源" if numbers else "研究问题"
        text = item["text"] if item else record["title"]
        refs = numbers if numbers is not None else (item["refs"] if item else [])
        related = []
        if numbers:
            # Only relate records by an actual shared source in the selected scope.
            source = run["evidence"][numbers[0]-1]
            sid = source.get("id") or source.get("url")
            text = source.get("title") or "未命名来源"
            for other, items in self.by_run.items():
                if other == rid or not sid:
                    continue
                evidence = self.runs[other].get("evidence", [])
                if any((evidence[n-1].get("id") or evidence[n-1].get("url")) == sid
                       for t in items for n in t["refs"]):
                    related.append((other, self.run_title(other)))
        self.detail.display(rid, title, text, record, session, list(dict.fromkeys(refs)),
                            run.get("evidence", []), related)

    def open_source(self, url):
        if url.scheme() == "related":
            index = self.selector.findData(url.path())
            if index >= 0:
                key = self.graph.scene().focus_key
                self.selector.setCurrentIndex(index)
                if key in self.papers:
                    self.choose(key)
            return
        if url.scheme() == "memory":
            rid, _, number = url.path().partition("/")
            if rid in self.runs:
                self.source_requested.emit(rid, int(number) if number.isdigit() else 0)
