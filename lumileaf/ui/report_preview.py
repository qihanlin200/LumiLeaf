"""Display one private, self-contained report and export that exact document."""
from pathlib import Path
import re

from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QTemporaryDir, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter
from PySide6.QtWidgets import QLabel, QStackedWidget, QTextBrowser
from shiboken6 import isValid

from lumileaf.research_agent.storage import atomic_write
from .webengine import webengine_available


def _static_html(body):
    """Expand disclosures and show diagram sources in Qt's rich-text subset."""
    body = body.replace("<small>点击图示放大</small>", "")
    body = re.sub(r'<div class="figure">(.*?)</div>', r'<pre>\1</pre>', body, flags=re.S)
    body = re.sub(r"<summary>([^<]+)</summary>", r"<h3>\1</h3>", body)
    return body


class ReportPreview(QStackedWidget):
    citation = Signal(int)
    exported = Signal(str, object)
    rendered = Signal(str)

    def __init__(self, background):
        super().__init__()
        # setHtml() cannot load a report containing the multi-MB offline Mermaid bundle.
        self.directory = QTemporaryDir()
        if not self.directory.isValid():
            raise OSError(self.directory.errorString())
        self.path = Path(self.directory.filePath("report.html"))
        self.status = QLabel("正在生成报告排版与图表…")
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.addWidget(self.status)
        self.web = None
        self.reader = None
        if webengine_available():
            from .report_web import report_view
            self.web = report_view(self.path, background)
            self.addWidget(self.web)
            self.web.loadFinished.connect(self._loaded)
            self.web.urlChanged.connect(self._location)
            self.web.renderProcessTerminated.connect(lambda *_: self._failed("报告显示进程已退出，请重新打开报告。"))
        else:
            self.reader = QTextBrowser()
            self.reader.setOpenLinks(False)
            self.reader.setAcceptDrops(False)
            self.reader.anchorClicked.connect(self._location)
            self.reader.setAccessibleName("研究报告 · 静态预览")
            self.reader.setToolTip("当前环境使用静态预览，导出 HTML 可查看交互图表。")
            self.addWidget(self.reader)
        self.tools = []
        self.ready = False
        self.failure = ""
        self.pending = None
        self.printing = False
        self.poll = QTimer(self)
        self.poll.setInterval(60)
        self.poll.setSingleShot(True)
        self.poll.timeout.connect(self._check)

    @Slot(str, object)
    def built(self, kind, result):
        if kind == "error":
            self._failed(result)
            return
        self.tools = list(result[2:])
        if self.reader is not None:
            self.reader.document().setDefaultStyleSheet(
                "table {border-collapse: collapse} td, th {border: 1px solid #8494a3; padding: 5px}"
                "pre {white-space: pre-wrap} h2 {margin-top: 18px}")
            self.reader.setHtml(_static_html(result[1]))
            self.setCurrentWidget(self.reader)
            self._ready("静态预览 · 交互图表请导出 HTML 查看")
            return
        # The loading label stays on top until the report is ready. Allow the
        # offscreen Chromium page to lay out SVG and resolve pending fonts.
        self.web.page().setVisible(True)
        self.web.load(self.web.page().source)

    def _location(self, url):
        fragment = url.fragment()
        if fragment.startswith("e") and fragment[1:].isdigit():
            self.citation.emit(int(fragment[1:]))
        elif self.reader is not None and fragment:
            self.reader.scrollToAnchor(fragment)

    def _failed(self, reason):
        self.poll.stop()
        self.ready = False
        self.failure = reason
        self.status.setText(reason)
        self.setCurrentWidget(self.status)
        if self.pending or self.printing:
            self.pending = None
            self.printing = False
            self.exported.emit("error", reason)

    def _loaded(self, ok):
        if not ok:
            self._failed("无法打开本地报告，请重新打开报告。")
            return
        self.attempts = 0
        self._check()

    def _check(self):
        self.attempts += 1
        self.web.page().runJavaScript(
            "window.lumileafReady ? String(document.querySelectorAll('.figure svg').length) : ''",
            self._drawn)

    def _drawn(self, diagrams):
        if not isValid(self) or self.failure:
            return
        if not diagrams:
            if self.attempts < 500:
                self.poll.start()
            else:
                self._failed("报告图表渲染超时，请重新打开报告。")
            return
        if diagrams == "0" and "Mermaid" in self.tools:
            self.tools.remove("Mermaid")
            self.tools.append("时序图或流程图未能绘制，已保留源文")
        self.setCurrentWidget(self.web)
        self.web.page().setVisible(self.web.isVisible())
        self._ready(" · ".join(self.tools) or "内置排版")

    def _ready(self, description):
        self.ready = True
        self.rendered.emit(description)
        if self.pending:
            path, self.pending = self.pending, None
            self.export(path)

    @property
    def exporting(self):
        return bool(self.pending or self.printing)

    def export(self, path):
        if self.failure:
            self.exported.emit("error", self.failure)
        elif self.exporting:
            self.exported.emit("error", "正在导出，请等待本次导出完成。")
        elif not self.ready:
            self.pending = path
        elif path.suffix.lower() == ".pdf":
            self.printing = True
            layout = QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait,
                                 QMarginsF(14, 15, 14, 15), QPageLayout.Unit.Millimeter)
            if self.reader is not None:
                buffer = QBuffer()
                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                writer = QPdfWriter(buffer)
                writer.setPageLayout(layout)
                self.reader.document().print_(writer)
                del writer
                self._save(path, bytes(buffer.data()))
            else:
                self.web.page().printToPdf(lambda data: self._save(path, bytes(data)), layout)
        else:
            self._save(path)

    def _save(self, path, pdf=None):
        if not isValid(self):
            return
        self.printing = False
        try:
            if pdf is not None and not pdf.startswith(b"%PDF-"):
                raise ValueError("未能生成 PDF。")
            atomic_write(path, (pdf if pdf is not None else self.path.read_bytes(),))
        except (OSError, ValueError) as exc:
            self.exported.emit("error", f"报告导出失败\n{path}\n{exc}")
            return
        tools = ["静态排版 · 交互图表请导出 HTML 查看"] if self.reader and pdf is not None else self.tools
        self.exported.emit("done", (path, *tools))
