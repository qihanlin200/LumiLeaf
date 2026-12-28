"""Skill targets are independent from MCP credentials and imported local skills."""
from dataclasses import dataclass
import os
from pathlib import Path
from uuid import uuid4

from . import codex_bridge


@dataclass(frozen=True)
class Agent:
    id: str
    name: str
    directory: Path
    example: str = ""

    @property
    def custom(self):
        return self.id not in ("codex", "claude")


def agents(store):
    claude = os.getenv("CLAUDE_CONFIG_DIR") or Path.home() / ".claude"
    result = [
        Agent("codex", "Codex", codex_bridge.skill_path().parents[1], "$lumileaf 列出我的论文"),
        Agent("claude", "Claude Code", Path(claude).expanduser() / "skills", "/lumileaf 列出我的论文"),
    ]
    with store.db() as db:
        for row in db.execute("SELECT * FROM skill_agents ORDER BY rowid"):
            result.append(Agent(row["id"], row["name"], Path(row["directory"])))
    return result


def save_agent(store, name, directory, previous=None):
    if previous and not previous.custom:
        raise ValueError("预设 Agent 不可编辑。")
    name = name.strip()
    if not name or len(name) > 60 or not name.isprintable():
        raise ValueError("请输入 1 至 60 个可显示字符的 Agent 名称。")
    try:
        folder = Path(directory.strip()).expanduser()
        if not folder.is_absolute() or not folder.name or not str(folder).isprintable():
            raise ValueError("请填写技能目录的绝对路径。")
        folder = folder.resolve()
    except RuntimeError as exc:
        raise ValueError("无法解析技能目录，请检查路径。") from exc
    if (folder.exists() and not folder.is_dir()) or (folder / "SKILL.md").exists() or not folder.name:
        raise ValueError("请选择存放多个技能的上级目录。")
    for target in agents(store):
        if target == previous:
            continue
        if target.name.casefold() == name.casefold():
            raise ValueError("该 Agent 名称已使用。")
        if (target.directory == folder or
                (folder.exists() and target.directory.exists() and folder.samefile(target.directory))):
            raise ValueError(f"该目录已用于 {target.name}。")
    with store.db() as db:
        if previous is None:
            db.execute("INSERT INTO skill_agents VALUES(?,?,?)", (uuid4().hex, name, str(folder)))
        else:
            if previous.directory != folder:
                _check_detach(previous)
            db.execute("UPDATE skill_agents SET name=?, directory=? WHERE id=?", (name, str(folder), previous.id))


def _check_detach(agent):
    if not agent.custom:
        raise ValueError("预设 Agent 不可删除。")
    if codex_bridge.status(agent.directory) in ("installed", "outdated"):
        raise ValueError("请先移除已安装的 LumiLeaf 技能。")


def forget_agent(store, agent):
    _check_detach(agent)
    with store.db() as db:
        db.execute("DELETE FROM skill_agents WHERE id=?", (agent.id,))
