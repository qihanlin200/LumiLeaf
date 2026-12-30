"""Per-library desktop execution preference, separate from model profiles and skills."""
import json
import os
from pathlib import Path
import shutil

from lumileaf.research_agent.storage import atomic_write


NAMES = {"native": "LumiLeaf", "codex": "Codex"}


def load(root):
    path = Path(root) / "research-engine.json"
    if not path.exists():
        return "native", ""
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or not isinstance(data.get("engine"), str)
            or data["engine"] not in NAMES or not isinstance(data.get("codex", ""), str)):
        raise ValueError("研究执行引擎配置无效，请在连接器中重新选择。")
    return data["engine"], data.get("codex", "")


def save(root, engine, path):
    if engine not in NAMES:
        raise ValueError("未知研究执行引擎。")
    atomic_write(Path(root) / "research-engine.json",
                 json.dumps(dict(engine=engine, codex=path), ensure_ascii=False))


def executable(path=""):
    # Finder-launched macOS apps have a narrower PATH than the login shell.
    candidates = [path] if path else [
        shutil.which("codex"), "/opt/homebrew/bin/codex", "/usr/local/bin/codex",
        Path.home() / ".local/bin/codex", "/Applications/Codex.app/Contents/Resources/codex",
    ]
    for item in candidates:
        if (item and Path(item).is_absolute() and Path(item).is_file() and os.access(item, os.X_OK)
                and Path(item).name.lower() in ("codex", "codex.exe", "codex.cmd")):
            return str(item)
    return ""


def configure(root, config, old=None):
    selected, path = load(root)
    # Continuing an earlier run must not silently switch execution engines.
    engine = old.get("research_engine", "native") if old else selected
    config.pop("research_engine", None)
    config.pop("codex_executable", None)
    if engine == "native":
        return
    if engine != "codex":
        raise ValueError("原任务的研究引擎不可用。")
    binary = executable(path)
    if not binary:
        raise ValueError("未找到 Codex CLI。请在「设置 → 连接器」指定程序位置或切换引擎。")
    config.update(research_engine=engine, codex_executable=binary)
