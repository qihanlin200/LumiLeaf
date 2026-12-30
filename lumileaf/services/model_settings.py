"""Persist a model catalog without ever writing key material to config.json."""
import json
import os
from pathlib import Path
import tempfile

from .identity import KEYRING_SERVICE
from .lazy import keyring
from .profiles import export_profiles, import_catalog, normalize_profiles


def read_key(account):
    try:
        return keyring.get_password(KEYRING_SERVICE, account) or ""
    except Exception as exc:
        raise ValueError("无法读取系统密钥库，请检查访问权限。") from exc


def _forget(accounts):
    failed = False
    for account in accounts:
        try:
            keyring.delete_password(KEYRING_SERVICE, account)
        except keyring.errors.PasswordDeleteError:
            pass  # A local API may never have had a key.
        except Exception:
            failed = True
    return failed


def save_catalog(library, previous, draft, new_keys=None):
    """Stage fresh accounts first. Retire old ones only after the atomic file replace."""
    before = {c["key_account"] for c in previous["api_connections"]}
    updated = normalize_profiles(draft)
    after = {c["key_account"] for c in updated["api_connections"]}
    new_keys = new_keys or {}
    if not set(new_keys) <= after - before:
        raise ValueError("新密钥必须使用独立的密钥库账户。")
    saved = library.config()
    for name in ("endpoint", "model", "max_input_chars", "api_key"):
        saved.pop(name, None)
    saved.update(updated)
    written = []
    try:
        for account, secret in new_keys.items():
            if secret:
                keyring.set_password(KEYRING_SERVICE, account, secret)
                written.append(account)
        library.save_config(saved)
    except Exception:
        _forget(written)
        raise
    return updated, _forget(before - after)


def load_model_file(path):
    source = Path(path)
    if source.stat().st_size > 1024 * 1024:
        raise ValueError("配置文件超过 1 MB。")
    return import_catalog(json.loads(source.read_text(encoding="utf-8")))


def write_model_file(path, data, include_keys=False):
    keys = {c["key_account"]: read_key(c["key_account"])
            for c in data["api_connections"]} if include_keys else {}
    document = export_profiles(data, keys)
    if not document["connections"]:
        raise ValueError("没有可以导出的 API 连接。")
    content = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    if len(content) > 1024 * 1024:
        raise ValueError("配置文件超过 1 MB。")
    target = Path(path)
    descriptor, temporary = tempfile.mkstemp(prefix=".LumiLeaf-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as file:
            file.write(content)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
