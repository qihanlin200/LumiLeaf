"""A restricted host must never reach a Chromium constructor."""
import os
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QVBoxLayout

from lumileaf.ui.markdown import MarkdownBrowser
from lumileaf.ui.mermaid import MermaidRenderer
from lumileaf.ui.report_preview import ReportPreview
from lumileaf.ui.research import ReportExportJob, ResearchWorkspace
from lumileaf.ui.research_download import ResearchDownload
from lumileaf.ui.tool_output import show_figures
from lumileaf.ui.webengine import webengine_available


class WebEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_host_policy_precedes_import_and_does_not_disable_desktop(self):
        with patch.object(sys, "platform", "darwin"), patch.dict(os.environ, {
            "CODEX_SANDBOX": "", "APP_SANDBOX_CONTAINER_ID": "", "LUMILEAF_DISABLE_WEBENGINE": "",
        }), patch("lumileaf.ui.webengine.find_spec", return_value=object()) as lookup:
            for name, value in (("CODEX_SANDBOX", "seatbelt"), ("APP_SANDBOX_CONTAINER_ID", "app")):
                with patch.dict(os.environ, {name: value}):
                    self.assertFalse(webengine_available())
            lookup.assert_not_called()
            self.assertTrue(webengine_available())
            lookup.return_value = None
            self.assertFalse(webengine_available())

    @patch.dict(os.environ, LUMILEAF_DISABLE_WEBENGINE="1")
    @patch.dict(sys.modules, {"PySide6.QtWebEngineCore": None, "PySide6.QtWebEngineWidgets": None,
                              "lumileaf.ui.report_web": None})
    def test_native_preview_diagrams_and_download_without_importing_chromium(self):
        diagram = "flowchart TD\nA --> B"
        fence = "```mermaid\n" + diagram + "\n```"
        preview = ReportPreview("#ffffff")
        self.assertIsNone(preview.web)
        job = ReportExportJob(dict(status="已完成", question="测试标题", answer="测试正文\n\n" + fence),
                              preview.path)
        job.events.update.connect(preview.built)
        job.run()
        self.assertTrue(preview.ready, preview.failure)
        self.assertIn("测试正文", preview.reader.toPlainText())
        self.assertIn("A --> B", preview.reader.toPlainText())
        self.assertNotIn("lumileafReady", preview.reader.toPlainText())
        self.assertIn("lumileafReady", preview.path.read_text(encoding="utf-8"))
        citations = []
        preview.citation.connect(citations.append)
        preview.reader.anchorClicked.emit(QUrl("#e2"))
        self.assertEqual(citations, [2])

        browser = MarkdownBrowser()
        browser.set_markdown(fence)
        self.app.processEvents()
        self.assertIn("A --> B", browser.toPlainText())
        self.assertIsNone(browser._mermaid_renderer)
        self.assertFalse(browser._mermaid_pending)
        renderer = MermaidRenderer()
        results = []
        renderer.ready.connect(lambda key, image: results.append((key, image)))
        renderer.request("diagram", diagram, {})
        self.assertEqual(results, [("diagram", None)])
        card = SimpleNamespace(figure_layout=QVBoxLayout())
        show_figures(card, [{"diagram": diagram, "title": "流程图"}])
        self.assertEqual(card.figure_layout.itemAt(1).widget().text(), diagram)

        messages = []
        workspace = SimpleNamespace(set_download_status=messages.append, pdf_downloader=None)
        ResearchWorkspace.start_browser_download(workspace, {})
        self.assertIsNone(workspace.pdf_downloader)
        self.assertIn("浏览器", messages[0])
        with self.assertRaisesRegex(RuntimeError, "浏览器"):
            ResearchDownload(preview.path.parent)
