"""Search facts belong to one run. Never infer a call from an enabled tool or generated prose."""
from collections import Counter
import re
from urllib.parse import urlsplit

from .citation_format import CITATION
from .memory import current_record, dependencies_for_turn


EXTERNAL = ("web", "academic")
SUMMARY = "外部检索汇总"
UNKNOWN = "没有找到可核对的同一会话检索记录，无法确认上一轮是否使用了外部检索。"
_CHANNELS = {"web": "网页检索", "crossref": "Crossref", "mcp.oa": "OpenAlex",
             "mcp.git": "GitHub", "mcp.arx": "arXiv", "mcp.brightdata": "Bright Data",
             "mcp.ctx": "Context7", "mcp.hf": "Hugging Face"}


def calls_text(record, separator="、"):
    lines = []
    for key, count in sorted(record["calls"].items()):
        text = f"{_CHANNELS.get(key, key)} {count} 次"
        result = record["responses"].get(key)
        if result:
            text += f"（筛选前返回 {result['received']} 条"
            if result["failed"]:
                text += f"，失败 {result['failed']} 次"
            text += "）"
        lines.append(text)
    return separator.join(lines)


def receipt(state, evidence, answer=""):
    """Use final E numbers, never task-local numbers, counts of mentions, or draft references."""
    cited = {int(m[1]) for m in CITATION.finditer(answer)}
    external = [n for n, item in enumerate(evidence, 1) if item.get("kind") in EXTERNAL]
    local = sum(1 for n in cited if n <= len(evidence) and evidence[n-1].get("kind") in ("paper", "text"))
    return dict(calls=state.get("search_usage", {}), responses=state.get("search_responses", {}),
                refs=external, cited=[n for n in external if n in cited],
                originals=sum(evidence[n-1].get("level") == "原文" for n in external),
                unknown=sum(not evidence[n-1].get("level") for n in external), local_cited=local)


def run_receipt(run):
    state = run.get("workflow") or {}
    answer = run.get("answer", "") if run.get("status") in ("已完成", "部分完成") else ""
    data = receipt(state, run.get("evidence", []), answer)
    if not data["calls"]:
        # The final per-run counter may survive an interrupted workflow snapshot.
        events = run.get("trace", [])
        for _, message in reversed(events[run.get("restart", {}).get("offset", 0):]):
            if message.startswith("本次外部查询累计 · "):
                data["calls"] = {k: int(n) for k, n in re.findall(r" · ([\w.-]+) (\d+) 次", message)}
                break
    return data


def summary_text(record):
    count = len(record["refs"])
    return f"{count} 条 · 正文引用 {len(record['cited'])} 条"


def summary_event(run):
    """Old runs can display the same summary on their last search counter, without changing event IDs."""
    if run.get("status") == "运行中":
        return None
    events = run.get("trace", [])
    for i in range(len(events)-1, run.get("restart", {}).get("offset", 0)-1, -1):
        if events[i][1].startswith((SUMMARY + " · ", "本次外部查询累计 · ")):
            return i
    return None


def source_line(n, row):
    # Never turn a search redirect, signed URL or untrusted title into an active Markdown link.
    title = " ".join((row.get("title") or "").split())[:140]
    title = re.sub(r"https?://\S+", "", title)
    title = re.sub(r"[\[\]【】<>*_|\x60\\]", " ", title).strip()
    url = row.get("original_url") or row.get("url") or row.get("id") or ""
    try:
        host = urlsplit(url).hostname if url.startswith(("http://", "https://")) else None
    except ValueError:
        host = None
    kind = "网页" if row.get("kind") == "web" else "学术"
    level = row.get("level") or "未记录读取范围"
    return " · ".join(filter(None, (f"E{n}", kind + "来源", level, title, host)))


def details_text(run, *, cited_only=False):
    data = run_receipt(run)
    evidence = run.get("evidence", [])
    lines = []
    if data["calls"]:
        if cited_only:
            lines.append("这轮确实发起了外部检索。")
        lines.append("外部调用记录\n" + calls_text(data, "\n") + "\n")
    elif data["refs"]:
        lines.append("已保存外部结果，缺少本轮实际调用记录，无法确认是否重新联网。")
    else:
        state = run.get("workflow") or {}
        if "search_usage" not in state or state.get("usage", {}).get("searches"):
            return "缺少可核对的调用记录，无法确认是否使用外部检索。"
        lines.append("没有记录到外部检索调用。")
        if any("本地依据已足够 · 跳过外部检索" in event[1] for event in run.get("trace", [])):
            lines.append("执行追踪显示，任务判断已有本地依据足够，跳过了外部检索。")
        elif state.get("mode") == "chat":
            lines.append("这轮作为对话处理，直接根据会话上下文作答。")
        elif state.get("source") == "library":
            lines.append("这轮查询范围为本地知识库。")
        return "".join(lines)
    counts = Counter(evidence[n-1]["kind"] for n in data["refs"])
    if data["refs"]:
        coverage = (f"其中 {data['originals']} 条取得原文片段" if not data["unknown"]
                    else f"其中 {data['unknown']} 条缺少读取范围记录")
        lines.append(f"保存了 {len(data['refs'])} 条外部结果（网页 {counts['web']} 条，学术来源 {counts['academic']} 条），"
                     + coverage + "。")
    else:
        lines.append("没有保存外部结果。")
    if run.get("status") in ("已完成", "部分完成"):
        lines.append(f"正文引用了 {len(data['cited'])} 条外部证据和 {data['local_cited']} 条本地证据（按编号去重）。")
    cited = set(data["cited"])
    for label, refs in (("正文已引用", data["cited"]),
                        ("未引用", [] if cited_only else [n for n in data["refs"] if n not in cited])):
        if refs:
            lines.append("\n" + label + "\n" + "\n".join("- " + source_line(n, evidence[n-1]) for n in refs))
    return "\n".join(lines)


def search_note(state, evidence, *, requested=False, draft=""):
    data = receipt(state, evidence, draft)
    calls = calls_text(data)
    if not (calls or data["refs"] or requested):
        return ""
    facts = (f"已发起 {calls}" if calls else "没有可核实的本轮调用记录")
    note = (f"\n系统检索记录（仅用于核对执行情况）：{facts}。证据中有 {len(data['refs'])} 条外部结果，"
            f"其中 {data['originals']} 条取得原文片段。")
    if draft:
        note += f"当前稿引用 {len(data['cited'])} 条外部证据。核查文中的检索声明，若与记录冲突须纠正。"
    elif state.get("tasks"):
        used = {n for task in state["tasks"] for n in task.get("cited", [])}
        if used:
            note += f"已完成子任务引用了 {len(used.intersection(data['refs']))} 条外部证据，最终正文引用另计。"
    return (note + "不得凭猜测宣称已联网、未检索或工具不可用。对照本地和外部依据，仅引用直接支持或反驳结论的可见材料。"
            "区分检索、读取片段、读完全文和实际引用。题录或搜索摘要只作线索，不为增加引用数而引用。")


_DENIAL = re.compile(r"^(本轮|本次)(未|没有)(?:执行|进行|使用|调用)(外部网页检索|网页检索|网页搜索|"
                     r"外部检索|外部搜索|深度搜索工具|深度搜索)(?=[，。；、]|$)")


def check_search_disclosure(text, state, emit):
    """Correct only a direct, current-run denial before audit. Preserve examples and other limitations."""
    calls = state.get("search_usage", {})
    if not calls:
        return text
    lines = text.splitlines(keepends=True)
    fenced = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("\x60\x60\x60", "~~~")):
            fenced = not fenced
        match = _DENIAL.match(line) if not fenced else None
        if not match or ("网页" in match[3] and not calls.get("web")):
            continue
        rest = line[match.end():]
        if rest.startswith("、"):
            rest = "，未执行" + rest[1:]
        activity = "网页检索" if "网页" in match[3] else "外部检索"
        lines[i] = match[1] + "已发起" + activity + rest
        emit("trace", "核对检索记录 · 按实际调用更正检索说明")
    return "".join(lines)


# Retrospective provenance requests only. A new search or a question about search methods still uses the router.
_QUERY = re.compile(
    r"(?:外部(?:来源|数据|资料|证据|文献|网站|网页|检索|搜索|工具)|联网|上网|网页检索|网络搜索|"
    r"深度(?:检索|搜索)|检索工具|搜索工具|deep\s*search|external (?:sources?|data)|web search|search the web)", re.I)
_HISTORY = re.compile(
    r"(?:上一[轮次条]|上次|刚才|刚刚|这次|这轮).{0,20}(?:用[了过到]|调用|使用|引用|搜了|检索了|联网|有无|哪些|多少|几次|了吗|过吗)|"
    r"你.{0,5}(?:用[了过到]|调用过|使用过|引用的|检索了|搜了|联网了)|"
    r"(?:是否|有没(?:有)?|到底|真的).{0,7}(?:没|用|联网|上网|搜了|检索了|引用)|"
    r"(?:为什么|为何|怎么|为啥).{0,5}(?:没|未|不曾)|"
    r"引用了|调用了|用到了|使用了|联网了|检索了|搜了|did you|have you|last (?:answer|turn)", re.I)
_NEW = re.compile(r"重新|再(?:帮|查|搜|用|检索)|补充(?:检索|搜索)|请(?:帮我)?(?:查|搜|用|检索)|如何(?:用|使用|实现)|怎么(?:用|实现)|"
                  r"(?:是否|有没(?:有)?)(?:需要|应该|建议|必要|可能|办法|能|可以|支持)|"
                  r"你(?:现在)?(?:能否|能|可以|支持)(?:直接)?(?:用|使用|调用|联网|上网)|"
                  r"(?:请|帮我|再|继续)联网|联网(?:查找|核实|补充|查询|查一下)|"
                  r"请(?:帮我)?(?:分析|总结|研究|验证|设计|写)|(?:来|去)(?:查找|核实|对比)|"
                  r"解释一下.{0,8}(?:原理|概念)|翻译|举例|假设|如果|[“「\x60\"]|search again", re.I)


def asks_about_search(question):
    return bool(_QUERY.search(question) and _HISTORY.search(question) and not _NEW.search(question))


def previous_search(space, previous, allowed):
    """Resolve chained questions to the underlying run without crossing session or permission boundaries."""
    target = None
    for prior in reversed(previous):
        if prior.get("session_id", "default") != space.get("session_id", "default"):
            continue
        if target and prior["id"] != target:
            continue
        if not current_record(space, prior, allowed):
            break
        state = prior.get("workflow") or {}
        if "search_record_id" in state:
            target = state["search_record_id"]
            if not target:
                break
            continue
        if (not prior.get("evidence") and not state.get("search_usage")
                and asks_about_search(prior.get("question", "")) and state.get("mode") in ("chat", None)):
            continue
        return dict(id=prior["id"], versions=dependencies_for_turn(prior),
                    text=details_text(prior, cited_only=True))
    return {}
