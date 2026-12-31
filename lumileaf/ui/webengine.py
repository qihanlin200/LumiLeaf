"""Decide before creating any Chromium object, including non-visual pages."""
import os
import sys
from importlib.util import find_spec


def webengine_available():
    # On macOS Seatbelt, QWebEnginePage/Profile can abort the host process
    # before Qt emits its first signal. Neither try/except nor a renderer
    # termination callback can recover from this. Do not loosen the sandbox.
    if os.environ.get("LUMILEAF_DISABLE_WEBENGINE") == "1":
        return False
    if sys.platform == "darwin" and (os.environ.get("CODEX_SANDBOX") == "seatbelt"
                                     or os.environ.get("APP_SANDBOX_CONTAINER_ID")):
        return False
    return (find_spec("PySide6.QtWebEngineCore") is not None
            and find_spec("PySide6.QtWebEngineWidgets") is not None)
