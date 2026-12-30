"""One ephemeral Codex app-server per research turn, using LumiLeaf's model account."""
import asyncio
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlsplit

from .network import cancellable_stream, reasoning_effort


class EngineError(Exception):
    """Only curated messages, never raw RPC errors, HTTP bodies or stderr."""


def response_url(endpoint):
    url = endpoint.strip().rstrip("/")
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment
            or not (parsed.scheme == "https" or
                    (parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise EngineError("Codex 需要 HTTPS 或本机模型服务地址。")
    if parsed.hostname == "api.deepseek.com" and parsed.path == "/v1":
        url = url[:-3]
    return url + "/responses"


@contextmanager
def relay(inbox):
    """Give Codex a single-use process-local provider. Only the worker touches keys and budgets."""
    token = secrets.token_urlsafe(32)
    closing = Event()

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/responses" or self.headers.get("Authorization") != "Bearer " + token:
                self.send_error(403)
                return
            size = self.headers.get("Content-Length", "")
            if not size.isdecimal() or len(size) > 9 or not 0 < int(size) <= 64 * 1024 * 1024:
                self.send_error(413)
                return
            finished = Event()
            inbox.put(("request", (self, self.rfile.read(int(size)), finished)))
            while not finished.wait(0.1) and not closing.is_set():
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", token
        finally:
            closing.set()
            server.shutdown()
            thread.join()


def _event_allowed(event, names):
    # Even unsolicited tool calls must never reach Codex's built-in shell, file or web tools.
    kind = event.get("type", "")
    if kind.startswith("response.output_item."):
        items = [event["item"]]
    elif kind in ("response.created", "response.in_progress", "response.completed"):
        items = event["response"].get("output", [])
    else:
        return kind.startswith(("response.output_text.", "response.content_part.", "response.reasoning",
                                "response.function_call_arguments.", "response.refusal."))
    return all(item.get("type") in ("message", "reasoning") or
               (item.get("type") == "function_call" and item.get("name") in names) for item in items)


def _trace_messages(items):
    """Show the dialogue and authorized tool calls, excluding private reasoning and transport details."""
    rows = []
    for item in items:
        if item.get("type") == "function_call":
            rows.append(dict(role="assistant", content=item["name"] + " " + item.get("arguments", "")))
        elif item.get("type") == "function_call_output":
            rows.append(dict(role="tool", content=str(item.get("output", ""))))
        elif item.get("type") == "message" and item.get("role") in ("user", "assistant"):
            content = item.get("content", "")
            if isinstance(content, list):
                content = "\n".join(part["text"] for part in content
                                    if part.get("type") in ("input_text", "output_text"))
            rows.append(dict(role=item["role"], content=content))
    return rows


def forward(request, config, key, tools, limit, emit):
    """Relay only the advertised research functions. Count every Responses round, including retries."""
    from lumileaf.research_agent.operations import request_usage
    handler, raw, finished = request
    try:
        limit.before_dispatch()
        payload = json.loads(raw)
        if payload.get("model") != config["model"]:
            raise EngineError("Codex 请求的模型与本轮设置不一致，已停止。")
        names = {t["name"] for t in tools}
        functions = [t for t in payload.get("tools", []) if t.get("type") == "function" and t.get("name") in names]
        if {t["name"] for t in functions} != names:
            raise EngineError("当前 Codex 未正确注册研究工具，请更新 Codex CLI。")
        payload.update(tools=functions, stream=True, store=False, tool_choice="auto")
        effort = reasoning_effort(config)
        if effort:
            payload["reasoning"] = dict(payload.get("reasoning") or {}, effort=effort)
        payload.pop("previous_response_id", None)
        payload.pop("stream_options", None)
        url = response_url(config["endpoint"])
        headers = {"Authorization": "Bearer " + key} if key else {}
        first, done, usage, output = None, False, {}, []

        def consume(line):
            nonlocal first, done
            if not line.startswith("data:"):
                return
            try:
                event = json.loads(line[5:])
            except ValueError as exc:
                raise EngineError("模型返回的流格式不兼容。Codex 需要流式 Responses API。") from exc
            if event.get("type") in ("response.failed", "response.incomplete", "error"):
                raise EngineError("模型服务未完成本轮回答，请核对模型、上下文容量与服务状态。")
            if not _event_allowed(event, names):
                raise EngineError("模型返回了未授权的工具或不完整的事件，已停止。")
            if first is None:
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.end_headers()
                first = monotonic()
            if event["type"] == "response.output_item.done":
                output.extend(_trace_messages([event["item"]]))
            if event["type"] == "response.completed":
                if event["response"].get("status", "completed") != "completed":
                    raise EngineError("模型未完整返回本轮回答，已停止。")
                usage.update(request_usage(event["response"].get("usage")))
                done = True
            handler.wfile.write((line + "\n\n").encode())
            return done

        limit.allowance.charge("model_calls", int(limit.reserve_review))
        start = monotonic()
        emit("trace", "Codex · 请求模型 " + config["model"])
        try:
            asyncio.run(cancellable_stream(url, headers, payload, consume, limit))
            if not done:
                raise EngineError("Codex 未收到完整的 Responses 流，请检查模型接口。")
            messages = [dict(role="system", content=payload.get("instructions", ""))]
            messages.extend(_trace_messages(payload.get("input", [])))
            emit("trace_model", dict(model=config["model"], messages=messages, error="",
                                     response="\n".join(row["content"] for row in output)))
        except ValueError as exc:
            if str(exc).startswith("API 请求失败（HTTP 404）"):
                raise EngineError("Codex 无法访问 /responses。请确认模型和服务地址支持 Responses API。") from exc
            raise
        finally:
            limit.record_call(start, first, False, False, not done, usage, stage="codex")
            if usage:
                emit("trace_usage", usage)
    finally:
        finished.set()


@contextmanager
def process(binary, url, token, inbox):
    with TemporaryDirectory(prefix="lumileaf-codex-") as folder:
        home = Path(folder) / "home"
        home.mkdir()
        work = Path(folder) / "work"
        work.mkdir()
        # Do not inherit the user's Codex identity, MCP clients, hooks, or ambient credentials.
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG")
               if k in os.environ}
        env.update(HOME=folder, USERPROFILE=folder, CODEX_HOME=str(home), LUMILEAF_RELAY=token,
                   PATH=os.pathsep.join([str(Path(binary).parent), os.environ.get("PATH", os.defpath)]))
        (home / "config.toml").write_text(f"""
model_provider = "lumileaf"
approval_policy = "never"
sandbox_mode = "read-only"
web_search = "disabled"
check_for_update_on_startup = false
[model_providers.lumileaf]
name = "LumiLeaf"
base_url = "{url}"
wire_api = "responses"
env_key = "LUMILEAF_RELAY"
supports_websockets = false
request_max_retries = 0
stream_max_retries = 0
[features]
shell_tool = false
multi_agent = false
apps = false
hooks = false
enable_request_compression = false
[analytics]
enabled = false
""", encoding="utf-8")
        try:
            child = subprocess.Popen([binary, "app-server", "--listen", "stdio://"], env=env, cwd=work,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     start_new_session=os.name != "nt",
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            raise EngineError("无法启动 Codex CLI，请检查程序路径和运行环境。") from exc

        def read():
            try:
                for line in child.stdout:
                    inbox.put(("rpc", json.loads(line)))
            except (OSError, ValueError):
                pass
            finally:
                inbox.put(("closed", None))

        reader = Thread(target=read, daemon=True)
        reader.start()
        try:
            yield child, work
        finally:
            with suppress(BrokenPipeError):
                child.stdin.close()
            try:
                child.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    child.kill()
                else:
                    try:
                        os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                child.wait()
            reader.join(timeout=1)
            child.stdout.close()


def run_turn(config, key, instructions, prompt, tools, invoke, limit, emit):
    """Drive JSON-RPC on the owning worker. Publish only a completed final message."""
    from lumileaf.services.analysis import AnalysisStopped
    inbox = Queue()
    limit.before_dispatch()
    response_url(config["endpoint"])
    with relay(inbox) as (url, token), process(config["codex_executable"], url, token, inbox) as (child, work):
        def send(**fields):
            child.stdin.write((json.dumps(fields, ensure_ascii=False) + "\n").encode())
            child.stdin.flush()

        send(id=1, method="initialize", params=dict(clientInfo=dict(name="lumileaf", version="1"),
                                                   capabilities=dict(experimentalApi=True)))
        thread_id = turn_id = None
        answer = ""
        boot = monotonic()
        focus, closing = "", False
        while True:
            limit.check()
            if not turn_id and monotonic() - boot > 25:
                raise EngineError("Codex 启动超时，请检查 CLI 版本与程序位置。")
            if turn_id and (limit.focus() != focus or limit.finish.is_set() != closing):
                focus, closing = limit.focus(), limit.finish.is_set()
                message = focus + ("\n请停止检索，根据已有证据尽快完成回答。" if closing else "")
                send(id=4, method="turn/steer", params=dict(threadId=thread_id, expectedTurnId=turn_id,
                                                           input=[dict(type="text", text=message)]))
            try:
                kind, data = inbox.get(timeout=0.1)
            except Empty:
                continue
            if kind == "closed":
                raise EngineError("Codex 进程已退出，请检查 Codex CLI 及其运行环境。")
            if kind == "request":
                forward(data, config, key, tools, limit, emit)
                continue
            method, ident = data.get("method"), data.get("id")
            params = data.get("params") or {}
            if not method:
                if "error" in data:
                    raise EngineError("Codex 拒绝了会话请求，请检查 CLI 版本和模型配置。")
                if ident == 1:
                    send(method="initialized")
                    send(id=2, method="thread/start", params=dict(
                        model=config["model"], modelProvider="lumileaf", cwd=str(work), ephemeral=True,
                        sandbox="read-only", approvalPolicy="never", baseInstructions=instructions,
                        dynamicTools=tools))
                elif ident == 2:
                    result = data["result"]
                    if result["model"] != config["model"] or result["modelProvider"] != "lumileaf":
                        raise EngineError("Codex 未使用指定的模型服务，已停止。")
                    thread_id = result["thread"]["id"]
                    send(id=3, method="turn/start", params=dict(threadId=thread_id,
                                                               input=[dict(type="text", text=prompt)]))
                elif ident == 3:
                    turn_id = data["result"]["turn"]["id"]
            elif ident is not None:
                if (method == "item/tool/call" and turn_id and params.get("threadId") == thread_id
                        and params.get("turnId") == turn_id):
                    limit.before_dispatch()
                    success, text = invoke(params["tool"], params["arguments"])
                    send(id=ident, result=dict(success=success, contentItems=[dict(type="inputText", text=text)]))
                else:
                    send(id=ident, error=dict(code=-32601, message="Unsupported request"))
            elif params.get("threadId") == thread_id and thread_id:
                if method == "item/agentMessage/delta":
                    emit("task_chunk", params["delta"])
                elif method == "item/completed":
                    item = params["item"]
                    if item["type"] == "agentMessage" and item.get("phase") != "commentary":
                        answer = item["text"].strip()
                elif method == "turn/completed" and params["turn"]["id"] == turn_id:
                    if params["turn"]["status"] == "interrupted":
                        raise AnalysisStopped()
                    if params["turn"]["status"] != "completed" or not answer:
                        raise EngineError("Codex 未完成回答。请检查模型是否支持流式 Responses API 与工具调用。")
                    limit.before_dispatch()
                    return answer
