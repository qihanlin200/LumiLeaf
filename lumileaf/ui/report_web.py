"""Interactive report renderer. Import only after checking the host environment."""
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView


class _ReportPage(QWebEnginePage):
    def __init__(self, path, parent):
        super().__init__(parent)
        self.source = QUrl.fromLocalFile(str(path))
        for attr in ("LocalContentCanAccessFileUrls", "LocalContentCanAccessRemoteUrls",
                     "JavascriptCanOpenWindows", "AllowRunningInsecureContent", "LocalStorageEnabled"):
            self.settings().setAttribute(getattr(QWebEngineSettings.WebAttribute, attr), False)
        self.settings().setAttribute(QWebEngineSettings.WebAttribute.PrintElementBackgrounds, True)

    def acceptNavigationRequest(self, url, kind, main_frame):
        target = QUrl(url)
        target.setFragment(None)
        return main_frame and target == self.source

    def createWindow(self, kind):
        return None


def report_view(path, background):
    view = QWebEngineView()
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
    view.setAcceptDrops(False)
    view.setMinimumSize(0, 0)
    page = _ReportPage(path, view)
    page.setBackgroundColor(QColor(background))
    view.setPage(page)
    return view
