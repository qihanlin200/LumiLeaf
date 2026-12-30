"""Model preferences and shared API connections. Secrets live in the system keyring."""
from urllib.parse import urlsplit
import uuid


SEARCH_ENGINES = {"bing": "Bing", "google": "Google"}
PROVIDERS = {
    "api.deepseek.com": "DeepSeek 官方",
    "api.openai.com": "OpenAI 官方",
    "generativelanguage.googleapis.com": "Google AI",
}
TOKEN_FIELDS = ("context_window", "context_length", "max_context_tokens",
                "max_input_tokens", "max_output_tokens", "max_completion_tokens")
PROFILE_FILE_FORMAT = 'lumileaf-model-profiles'


def token_settings(profile):
    result = {k: profile[k] for k in TOKEN_FIELDS if type(profile.get(k)) is int and profile[k] > 0}
    choices = profile.get("stage_reasoning")
    if isinstance(choices, dict):
        result["stage_reasoning"] = {k: v for k, v in choices.items()
                                     if k in ("plan", "decision", "writing", "audit", "layout", "local_scope")
                                     and v in ("low", "high", "max")}
    return result


def endpoint_host(endpoint):
    try:
        return urlsplit(endpoint).hostname or ""
    except ValueError:
        return ""


def provider_name(endpoint):
    """Group API versions on one host, keeping separate local servers distinct."""
    host = endpoint_host(endpoint).rstrip(".")
    if host in PROVIDERS:
        return PROVIDERS[host]
    if not host:
        return "自定义服务商"
    try:
        url = urlsplit(endpoint)
        if url.port and url.port != {"http": 80, "https": 443}.get(url.scheme):
            return f"[{host}]:{url.port}" if ":" in host else f"{host}:{url.port}"
    except ValueError:
        pass
    return host


def validate_endpoint(endpoint):
    try:
        parts = urlsplit(endpoint)
        if (parts.scheme in ("https", "http") and parts.hostname and parts.username is None
                and not parts.query and not parts.fragment and parts.port != 0
                and not any(c.isspace() or c == "\\" for c in endpoint)):
            return
    except ValueError:
        pass
    raise ValueError("请填写有效的 HTTP 或 HTTPS 基础地址，地址中不要包含密钥、账号或查询参数。")


def new_connection(name, endpoint):
    return dict(name=name, endpoint=endpoint, key_account="model:" + uuid.uuid4().hex)


def named_connection(profile, connections):
    """Suggest a distinct, readable name without merging accounts by URL."""
    host = endpoint_host(profile["endpoint"])
    base = PROVIDERS.get(host, host or profile["name"] or "API 连接")
    names = {c["name"] for c in connections}
    name = base
    i = 1
    while name in names:
        i += 1
        name = f"{base} ({i})"
    return dict(name=name, endpoint=profile["endpoint"], key_account=profile["key_account"])


def normalize_profiles(config):
    if config.get("profiles") or ("api_connections" in config and config.get("profiles") == []):
        profiles = [dict(p) for p in config["profiles"]]
    else:
        profiles = [dict(id="legacy", name="默认模型", key_account="api",
                         endpoint=config.get("endpoint", "https://api.openai.com/v1"),
                         model=config.get("model", ""), **token_settings(config))]
    connections = [dict(c) for c in config.get("api_connections", [])]
    accounts = {c["key_account"]: c for c in connections}
    for profile in profiles:
        profile.pop("max_input_chars", None)
        account = profile["key_account"]
        if account not in accounts:
            connection = named_connection(profile, connections)
            accounts[account] = connection
            connections.append(connection)
        # Keep the existing reader, CLI and research request format intact.
        profile["endpoint"] = accounts[account]["endpoint"]
    active = config.get("active_id")
    if not any(p["id"] == active for p in profiles):
        active = profiles[0]["id"] if profiles else None
    return {"profiles": profiles, "active_id": active, "api_connections": connections}


def new_profile():
    identifier = uuid.uuid4().hex
    return dict(id=identifier, name='新模型', endpoint='https://api.openai.com/v1', model='', key_account='model:'+identifier)


def active_profile(config):
    if not config["profiles"]:
        # Empty settings still need a well-formed request for the reader's setup prompt.
        return dict(id=None, name="", model="", endpoint="", key_account="api")
    return next(p for p in config["profiles"] if p["id"] == config["active_id"])


def export_profiles(config, secrets=None):
    """Export references by position. No local keyring accounts or profile IDs travel."""
    data = normalize_profiles(config)
    secrets = secrets or {}
    connections, positions, rows = [], {}, []
    for conn in data["api_connections"]:
        positions[conn["key_account"]] = len(connections)
        item = dict(name=conn["name"], endpoint=conn["endpoint"])
        if secrets.get(conn["key_account"]):
            item["api_key"] = secrets[conn["key_account"]]
        connections.append(item)
    active = None
    for i, profile in enumerate(data["profiles"]):
        index = positions[profile["key_account"]]
        if secrets.get(profile["id"]):  # Earlier callers supply keys by model ID.
            connections[index]["api_key"] = secrets[profile["id"]]
        if profile["id"] == data["active_id"]:
            active = i
        rows.append(dict(name=profile["name"], model=profile["model"], connection=index,
                         **token_settings(profile)))
    return dict(format=PROFILE_FILE_FORMAT, version=2, active=active, profiles=rows, connections=connections)


def _field(row, field, *, required=True):
    value = row.get(field)
    if not isinstance(value, str) or len(value) > 2048 or (required and not value.strip()):
        raise ValueError(f"配置文件中的 {field} 无效。")
    return value.strip()


def import_catalog(document):
    """Load v1 model-only or v2 shared settings, always assigning fresh local IDs."""
    if (not isinstance(document, dict)
            or document.get("format") not in (PROFILE_FILE_FORMAT, "paperreader-model-profiles")
            or type(document.get("version")) is not int or document["version"] not in (1, 2)):
        raise ValueError("不是受支持的 LumiLeaf 模型配置文件。")
    legacy = document["version"] == 1
    rows = document.get("profiles")
    sources = rows if legacy else document.get("connections")
    if (not isinstance(rows, list) or not isinstance(sources, list)
            or len(rows) > 100 or not 1 <= len(sources) <= 100):
        raise ValueError("配置文件须包含 1 至 100 个 API 连接，模型不能超过 100 个。")
    active = document.get("active")
    if (rows and (type(active) is not int or not 0 <= active < len(rows))) or (not rows and active is not None):
        raise ValueError("配置文件的默认模型位置无效。")
    profiles, connections, secrets = [], [], {}
    for row in sources:
        if not isinstance(row, dict):
            raise ValueError("API 连接格式错误。")
        conn = new_connection(_field(row, "name"), _field(row, "endpoint"))
        validate_endpoint(conn["endpoint"])
        if legacy:
            conn = named_connection(conn, connections)
        key = row.get("api_key")
        if key is not None and (not isinstance(key, str) or len(key) > 16384):
            raise ValueError("配置文件中的 API Key 无效。")
        if key:
            secrets[conn["key_account"]] = key
        connections.append(conn)
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"第 {i+1} 个模型配置格式错误。")
        index = i if legacy else row.get("connection")
        if type(index) is not int or not 0 <= index < len(connections):
            raise ValueError(f"第 {i+1} 个模型的 API 连接无效。")
        if any(type(row[k]) is not int or row[k] <= 0 for k in TOKEN_FIELDS if k in row):
            raise ValueError(f"第 {i+1} 个模型的上下文或输入输出容量无效。")
        conn = connections[index]
        profile = new_profile()
        profile.update(name=_field(row, "name"), model=_field(row, "model", required=False),
                       endpoint=conn["endpoint"], key_account=conn["key_account"], **token_settings(row))
        profiles.append(profile)
    return dict(profiles=profiles, active_id=profiles[active]["id"] if profiles else None,
                api_connections=connections), secrets


def import_profiles(document):
    """Compatibility interface for callers interested only in the selected models."""
    data, secrets = import_catalog(document)
    return data["profiles"], data["active_id"], {
        p["id"]: secrets[p["key_account"]] for p in data["profiles"] if p["key_account"] in secrets
    }
