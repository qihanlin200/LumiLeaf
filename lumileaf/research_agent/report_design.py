"""Plan the article from findings, then bind its illustrations to the approved text."""
from itertools import zip_longest
import json
import re

from lumileaf.services.analysis import AnalysisStopped, ModelContextLimitError
from lumileaf.services.academic_writing import LABEL_WRITING
from lumileaf.services.retrieval import query_terms
from .material_excerpts import excerpt_text, select_spans
from .agent_skills import BUNDLED
from .context_capacity import byte_size, input_capacity
from .grounding import grounded_request
from .decisions import remaining_calls
from .evidence_context import citations
from .policy import report_tools, skill_enabled
from .report_diagrams import checked_diagram
from .report_tools import (EXCERPT_FIGURES, METRIC_FIGURES, executable, figure_text, inline_text,
                           metric_options, sources_chart, selected_chart)
from .revisions import split_blocks
from .skills import markdown_sections
from .storage import content_id


REGISTERS = ("none", "paper", "instrument", "editorial", "blueprint")
STYLES = ("prose", "lead", "note", "tip", "warning", "columns", "cards", "steps", "tabs", "matrix")
TOOLS = {"local.quarto": "Quarto", "local.visual_explainer": "Visual Explainer", "local.mer": "Mermaid"}
FIGURE_NAMES = {"flowchart": "流程图", "sequence": "时序图", "overview": "导览图", "compare": "对比图",
                "timeline": "时间线", "decision": "条件对照", "flow": "线性流程", "replay": "分步演示",
                "bars": "条形图", "dots": "点图", "trend": "趋势图", "stack": "组成图", "waffle": "百格图"}


def design_prompt():
    return (BUNDLED / "answer-layout/references/report.md").read_text(encoding="utf-8").strip() + LABEL_WRITING


def _visuals(policy):
    tools = report_tools(policy)
    kinds = ["prose"]
    if "local.mer" in tools:
        kinds.extend(("flowchart", "sequence"))
    if "local.visual_explainer" in tools:
        kinds.extend((*EXCERPT_FIGURES, *METRIC_FIGURES, "flow", "replay"))
    return kinds


def _checked_outline(raw, visuals, allowed):
    chapters = json.loads(re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", raw.strip(), flags=re.I))["chapters"]
    if not isinstance(chapters, list) or not chapters:
        raise ValueError("chapters")
    result = []
    for item in chapters:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("heading", "focus")):
            continue
        heading, focus = item["heading"].strip(), item["focus"].strip()
        if (not heading or not focus or not (heading + focus).isprintable()
                or re.search(r"[<>{}\x60]|【E\d+】", heading + focus)):
            continue
        refs = item.get("refs", [])
        if not isinstance(refs, list) or any(type(n) is not int or n not in allowed for n in refs):
            continue
        requested = item.get("visuals") or item.get("visual")
        options = requested if isinstance(requested, list) else [requested]
        kinds = list(dict.fromkeys(k for k in options if isinstance(k, str) and k in visuals and k != "prose"))
        result.append(dict(heading=heading, focus=focus, refs=list(dict.fromkeys(refs)),
                           visual=kinds[0] if kinds else "prose", **({"visuals": kinds} if len(kinds) > 1 else {})))
    if not result:
        raise ValueError("没有可用的章节建议")
    return result


def _planning_material(run, state, evidence, visuals):
    findings = [dict(title=t.get("title"), finding=t["answer"])
                for t in state.get("tasks", []) if t.get("answer")]
    questions = [dict(finding=q["finding"], status=q.get("status"))
                 for q in state.get("questions", []) if q.get("finding")]
    # collect_only.refs contains all search hits, not the evidence chosen by
    # the coordinator. Prefer findings, including counterevidence, for layout.
    ranked = [n for key in ("questions", "claims", "solutions", "tasks") for group in state.get(key, [])
              for field in (("cited",) if group.get("collect_only") else ("refs", "against"))
              for n in group.get(field, []) if type(n) is int and 1 <= n <= len(evidence)]
    # Only the optional visual outline uses this projection. The writer and
    # reviewer retain their own evidence windows over all originals.
    refs = list(dict.fromkeys(ranked)) or list(range(1, len(evidence)+1))
    return dict(question=run["question"], focus=state.get("focus"), goal=state.get("goal"),
                findings=findings, questions=questions, visuals=visuals,
                evidence=[dict(ref=n, title=(evidence[n-1].get("title") or ""),
                               excerpt=evidence[n-1]["text"]) for n in refs])


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _fit_outline(data, evidence, room):
    """Charge the actual JSON representation, interleaving findings and ranked originals."""
    groups = ("findings", "questions", "evidence")
    result = dict(data, **{key: [] for key in groups})
    free = room - byte_size(_json(result))
    if free <= 0:
        return None
    tokens = query_terms(" ".join(str(data[k] or "") for k in ("question", "focus", "goal")))
    def include(key, row, allowance):
        # Empty arrays are included above. Charge commas only within each array.
        nonlocal free
        comma = int(bool(result[key]))
        cost = byte_size(_json(row)) + comma
        if cost > allowance:
            if key != "evidence":
                return False
            source = evidence[row["ref"] - 1]

            def extract(spans):
                return dict(row, excerpt=excerpt_text(source["text"], spans), partial=True)

            if byte_size(_json(extract([]))) + comma >= allowance:
                return False
            spans = select_spans(source, tokens, lambda s: byte_size(_json(extract(s))) + comma <= allowance)
            if not spans:
                return False
            row = extract(spans)
            cost = byte_size(_json(row)) + comma
        result[key].append(row)
        free -= cost
        return True

    # A long task answer must not consume the space for the first original.
    # Offer each group a turn, then redistribute unused space without cutting records.
    pending = []
    for rows in zip_longest(*(data[key] for key in groups)):
        active = [(key, row) for key, row in zip(groups, rows) if row is not None]
        for index, (key, row) in enumerate(active):
            allowance = free // (len(active) - index)
            if not include(key, row, allowance) and allowance < free:
                pending.append((key, row))
        for key, row in pending:
            include(key, row, free)
        pending.clear()
        if not free:
            break
    return result if any(result[k] for k in groups) else None


def plan_report(run, state, evidence, limit, emit, call, config):
    """Plan from the complete record when possible, without displacing writing or review."""
    policy = run["policy"]
    if (not skill_enabled(policy, "answer_layout") or not evidence or state.get("closing")
            or limit.finish.is_set() or state.get("final_reviews") or state.get("draft_blocks")):
        return []
    needed = 3 + getattr(limit, "audit_batches", 1) + int(bool(policy.get("max_revisions", 1)))
    if remaining_calls(limit) < needed or not limit.time_for(needed):
        emit("trace", "图文规划跳过 · 优先保留正文、审核与定稿额度")
        return []
    visuals = _visuals(policy)
    try:
        data = _planning_material(run, state, evidence, visuals)
        prompt = (BUNDLED / "answer-layout/references/outline.md").read_text(encoding="utf-8")
        prompt += LABEL_WRITING
        capacity = input_capacity(config, stage="layout")
        room = None if capacity is None else capacity - byte_size(prompt)
        full = _json(data)
        while True:
            sent = data if room is None or byte_size(full) <= room else _fit_outline(data, evidence, room)
            if not sent:
                emit("trace", "图文规划跳过 · 模型输入空间不足，保留写作原文区")
                return []
            text = full if sent is data else _json(sent)
            refs = {item["ref"] for item in sent["evidence"]}
            counts = " · ".join(f"{label} {len(sent[k])}/{len(data[k])}" for k, label in
                                (("findings", "任务"), ("questions", "问题"), ("evidence", "原文")))
            emit("trace", "图文规划 · " + counts)
            try:
                shared = None
                if sent is data and state.get("combined_reading"):
                    shared = grounded_request(config, evidence, refs, prompt,
                                              {k: v for k, v in data.items() if k != "evidence"})
                    if shared:
                        sample = "".join(shared)
                        available = input_capacity(config, stage="layout", sample=sample)
                        if available is not None and byte_size(sample) > available:
                            shared = None
                outline = _checked_outline(call(*(shared or (prompt, text))), visuals, refs)
                break
            except ModelContextLimitError as exc:
                if (getattr(exc, "partial_output", False) or limit.finish.is_set()
                        or remaining_calls(limit) < needed or not limit.time_for(needed)):
                    raise
                learned = input_capacity(config, stage="layout")
                available = None if learned is None else learned - byte_size(prompt)
                room = available if available is not None and available < byte_size(text) else byte_size(text) // 2
    except AnalysisStopped:
        raise
    except Exception as exc:
        emit("trace", f"图文规划回退 · {type(exc).__name__}，由作者直接成文")
        return []
    summary = "、".join(FIGURE_NAMES.get(c["visual"], "正文") for c in outline)
    emit("trace", f"图文规划完成 · {len(outline)} 节 · {summary}")
    return outline


def sections(answer):
    """Use identical, fence-aware source boundaries during planning and display."""
    result, index = [], 1
    for title, body in markdown_sections(answer):
        blocks = []
        for text in split_blocks(body):
            blocks.append(dict(id=index, text=text))
            index += 1
        result.append(dict(title=title, blocks=blocks))
    return result


def _choice(data, key, options, default):
    value = data.get(key, default)
    if not isinstance(value, str) or value not in options:
        raise ValueError(key)
    return value


def checked_plan(plan, parts, enabled, warn=None):
    """Apply the same validation on receipt and on reopen under current permissions."""
    if not isinstance(plan, dict) or not ({"engine", "register", "groups", "figures", "diagrams"} & plan.keys()):
        raise ValueError("design")
    ve = "local.visual_explainer" in enabled
    engine = _choice(plan, "engine", ("quarto", "native"), "native")
    register = _choice(plan, "register", REGISTERS, "none")
    result = dict(engine=engine if "local.quarto" in enabled else "native",
                  register=register if ve else "none",
                  width=_choice(plan, "width", ("reading", "compact", "wide"), "reading"),
                  toc=_choice(plan, "toc", ("side", "top", "none"), "none"),
                  numbered=plan.get("numbered") is True,
                  mermaid="local.mer" in enabled and plan.get("mermaid") is True,
                  sources=_choice(plan, "sources", ("none", "bars", "stack"), "none") if ve else "none",
                  groups=[], figures=[], diagrams=[])
    owners = {b["id"]: i for i, part in enumerate(parts) for b in part["blocks"]}
    blocks = {b["id"]: b["text"] for part in parts for b in part["blocks"]}
    if result["mermaid"]:
        result["mermaid"] = any(re.search(r"(?m)^```mermaid[ \t]*$", text) for text in blocks.values())
    groups, figures = plan.get("groups", []), plan.get("figures", [])
    if not isinstance(groups, list) or not isinstance(figures, list) or len(groups) > len(blocks):
        raise ValueError("groups")
    seen = set()
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("group")
        a, b = group.get("start"), group.get("end", group.get("start"))
        if (type(a) is not int or type(b) is not int or a not in owners or b not in owners or
                b < a or owners[a] != owners[b] or seen.intersection(range(a, b+1))):
            raise ValueError("blocks")
        seen.update(range(a, b+1))
        style = _choice(group, "style", STYLES, "prose")
        ratio = group.get("ratio")
        if style == "columns" and ratio is None and b == a+1:
            lengths = [max(1, len(blocks[i])) ** .5 for i in (a, b)]
            ratio = max(25, min(75, round(100 * lengths[0] / sum(lengths))))
        entry = dict(start=a, end=b, style=style, ratio=ratio if type(ratio) is int and 25 <= ratio <= 75 else 50)
        labels = group.get("labels")
        if (style == "tabs" and isinstance(labels, list) and len(labels) == b-a+1 and
                all(_excerpt(label, blocks[i]) for i, label in enumerate(labels, a))):
            entry["labels"] = labels
        result["groups"].append(entry)
    diagrams = plan.get("diagrams", []) if "local.mer" in enabled else []
    if not isinstance(diagrams, list):
        if warn:
            warn("忽略无效的 Mermaid 图列表，保留正文")
        diagrams = []
    sources = {i: figure_text(text) for i, text in blocks.items()} if (ve and figures) or diagrams else {}
    for spec in diagrams:
        try:
            diagram = checked_diagram(spec, sources)
            if not any(d["kind"] == diagram["kind"] and d["edges"] == diagram["edges"]
                       for d in result["diagrams"]):
                result["diagrams"].append(diagram)
        except ValueError as exc:
            if warn:
                warn(f"跳过一幅 Mermaid 图（{exc}），保留原文")
    for spec in figures if ve else ():
        try:
            fig = _checked_figure(spec, blocks, sources)
            if fig not in result["figures"]:
                result["figures"].append(fig)
        except ValueError as exc:
            if warn:
                warn(f"跳过一幅无法核对的图（{exc}），保留原文")
    return result


def _excerpt(value, text):
    return (isinstance(value, str) and bool(value) and value.isprintable()
            and value.strip() and "\uFFFC" not in value and value in text)


def _table_items(source):
    """Bind complete two-column rows, excluding only trailing citation markers."""
    lines = source.strip().splitlines()
    if len(lines) < 4 or not all(line.strip().startswith("|") for line in lines):
        raise ValueError("table.rows")
    rows = [[cell.strip() for cell in line.strip().removeprefix("|").removesuffix("|").split("|")]
            for line in lines]
    if any(len(row) != 2 for row in rows) or not all(re.fullmatch(r":?-+:?", cell) for cell in rows[1]):
        raise ValueError("table.columns")
    return [dict(label=label.rstrip(" \uFFFC"), detail=detail.rstrip(" \uFFFC")) for label, detail in rows[2:]]


def _checked_items(spec, sources):
    """Bind each label and its supporting detail to the same reviewed paragraph."""
    entries = (_table_items(sources[spec["block"]]) if spec.get("from_table") is True
               else spec.get("items"))
    if not isinstance(entries, list) or len(entries) < 2:
        raise ValueError("items")
    items = []
    last = (0, 0)
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("item")
        block = entry.get("block", spec["block"])
        if type(block) is not int or block not in sources:
            raise ValueError("item.block")
        source = sources[block]
        label, detail = inline_text(entry.get("label")), inline_text(entry.get("detail"))
        if not _excerpt(label, source) or not _excerpt(detail, source):
            raise ValueError("item.excerpt")
        # A Markdown table or list may put several entities in one block.
        # Don't allow a label to be paired with another row's finding.
        start = last[1] if block == last[0] else 0
        for row in re.finditer(r"[^\r\n]+", source):
            line = row[0]
            pos = source.find(label, max(start, row.start()), row.end())
            if pos >= 0 and detail in line:
                break
        else:
            raise ValueError("item.row")
        item = dict(block=block, label=label, detail=detail)
        if spec["kind"] == "timeline":
            if block < last[0]:
                raise ValueError("item.order")
            last = (block, pos + len(label))
            # Keep an explicit leading date even if the model only quoted the event.
            date = re.match(r"^\s*(\d{4}(?:\s*年(?:\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?)?"
                            r"|-\d{2}(?:-\d{2})?))(?=[，,：:\s])", line)
            if date and date[1] not in label + detail and len(re.findall(r"\d{4}", line)) == 1:
                item["date"] = date[1]
        if item in items:
            raise ValueError("item.duplicate")
        items.append(item)
    return items


def _checked_figure(spec, blocks, sources):
    if not isinstance(spec, dict) or type(spec.get("block")) is not int or spec["block"] not in blocks:
        raise ValueError("figure")
    kind = _choice(spec, "kind", METRIC_FIGURES + EXCERPT_FIGURES + ("flow", "replay"), "")
    fig = dict(kind=kind, block=spec["block"], position=_choice(spec, "position", ("before", "after", "left", "right"), "before"))
    caption = inline_text(spec.get("caption"))
    if _excerpt(caption, sources[spec["block"]]):
        fig["caption"] = caption
    if spec.get("basis") in ("example", "proposal", "reported"):
        fig["basis"] = spec["basis"]
    if kind in EXCERPT_FIGURES:
        fig["items"] = _checked_items(spec, sources)
    elif kind in ("flow", "replay"):
        nodes = spec.get("nodes")
        if not isinstance(nodes, list) or len(nodes) < 2:
            raise ValueError("nodes")
        nodes = [inline_text(node) for node in nodes]
        text = sources[spec["block"]]
        for term in nodes:
            if (not isinstance(term, str) or not re.fullmatch(r"[\w +./-]+", term) or
                    not term.strip() or term not in text):
                raise ValueError("node")
            text = text.partition(term)[2]
        fig["nodes"] = nodes
    else:
        if "quotes" in spec:
            quotes = spec["quotes"]
            if not isinstance(quotes, list) or not quotes or not all(
                    isinstance(q, str) and bool(q.strip()) for q in quotes):
                raise ValueError("quotes")
            fig["quotes"] = quotes
        for field, default in (("column", 2), ("row", 1)):
            value = spec.get(field, default)
            if type(value) is not int or value < 1:
                raise ValueError(field)
            fig[field] = value
    if not selected_chart(blocks[fig["block"]], fig):
        raise ValueError("data")
    return fig


def plain_plan():
    return checked_plan({"engine": "native", "toc": "side", "numbered": True}, [], ())


def plan_tools(plan):
    names = []
    if plan["engine"] == "quarto":
        names.append("Quarto")
    if plan["register"] != "none" or plan["figures"] or plan["sources"] != "none":
        names.append("Visual Explainer")
    if plan["mermaid"] or plan.get("diagrams"):
        names.append("Mermaid")
    return names


def _trace_choices(request, design, enabled, available, emit):
    """Describe the accepted plan separately from the model's short design rationale."""
    reasons = request.get("reasons")
    tools = plan_tools(design)
    choices = {}
    for key, field in (("local.quarto", "engine"), ("local.mer", "mermaid"),
                       ("local.visual_explainer", "visual_explainer")):
        name = TOOLS[key]
        selected = name in tools
        status = "选用" if selected else "未选用"
        if key == "local.quarto" and not selected:
            status = "采用内置排版"
        reason = reasons.get(field) if isinstance(reasons, dict) else None
        if key not in enabled:
            reason = "本次未授权"
        elif name not in available:
            reason = "本机未找到可执行程序"
        elif ((field == "mermaid" and request.get("diagrams") and not design["diagrams"])
              or (field == "visual_explainer" and request.get("figures") and not design["figures"])):
            reason = "新增插图未通过原文核对"
        elif (not isinstance(reason, str) or not reason.strip() or not reason.isprintable()
              or any(c in reason for c in "<>{}")):
            reason = "模型未提供选择说明"
        choices[field] = reason.strip()[:120]
        placements = []
        if key != "local.quarto":
            for item in design["diagrams" if field == "mermaid" else "figures"]:
                placements.append(f"第 {item['block']} 段 {FIGURE_NAMES.get(item['kind'], item['kind'])}")
        suffix = " · " + "、".join(placements) if placements else ""
        emit("trace", f"排版选择依据 · {name} · {status} · {choices[field]}{suffix}")
    return choices


def design_report(answer, run, evidence, limit, emit, call, config, *, cited=None, outline=()):
    enabled = report_tools(run["policy"])
    parts = sections(answer)
    payload = dict(version=1, answer_id=content_id(answer), plan=plain_plan())
    if not call or limit.finish.is_set() or remaining_calls(limit) < 1 or not limit.time_for(1):
        emit("trace", "排版回退 · 未调度设计请求，保留原文")
        return payload
    available = sorted(TOOLS[k] for k in enabled if k != "local.quarto" or executable("quarto"))
    data = dict(question=run["question"], tools=available, sections=parts)
    # A revision may merge or rename sections. Only send final headings, block IDs and kinds.
    headings = {part["title"] for part in parts}
    allowed = _visuals(run["policy"])
    outline = [dict(c, visual=k) for c in outline for k in c.get("visuals", [c["visual"]])]
    hints = [dict(heading=c["heading"], visual=c["visual"]) for c in outline
             if c["heading"] in headings and c["visual"] in allowed]
    if hints:
        data["outline"] = hints
    if outline:
        by_block = {b["id"]: set(citations(b["text"])) for p in parts for b in p["blocks"]}
        candidates = {}
        for chapter in outline:
            kind = chapter["visual"]
            if chapter["heading"] in headings or kind == "prose" or kind not in allowed:
                continue
            refs = set(chapter["refs"])
            if cited is not None:
                refs.intersection_update(cited)
            ids = [i for i, markers in by_block.items() if markers & refs]
            if ids:
                candidates.setdefault(kind, set()).update(ids)
        if candidates:
            data["candidates"] = {kind: sorted(ids) for kind, ids in candidates.items()}
    if "local.visual_explainer" in enabled:
        data["sources"] = sources_chart(answer, evidence, cited, minimum=1)
        data["metrics"] = list(metric_options(parts))
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    try:
        prompt = design_prompt()
    except OSError:
        emit("trace", "排版回退 · 无法读取报告设计技能，保留原文")
        return payload
    capacity = input_capacity(config, stage="layout")
    for field in ("candidates", "outline", "sources", "metrics"):
        if capacity is None or byte_size(prompt) + byte_size(text) <= capacity:
            break
        if field in data:
            data.pop(field)
            text = _json(data)
    if capacity is not None and byte_size(prompt) + byte_size(text) > capacity:
        # Keep the original IDs. Missing or malformed sections simply render as prose.
        tools = [k for k in enabled if TOOLS[k] in available]
        design = payload["plan"]
        for part in parts:
            if not part["blocks"] or limit.finish.is_set() or remaining_calls(limit) < 1 or not limit.time_for(1):
                continue
            piece = _json(dict(data, sections=[part]))
            if byte_size(prompt + piece) > capacity:
                continue
            try:
                raw = call(prompt, piece).strip()
                request = json.loads(re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", raw, flags=re.I))
                fragment = checked_plan(request, [part], tools)
            except AnalysisStopped:
                raise
            except Exception as exc:
                emit("trace", f"章节排版跳过 · {type(exc).__name__}，保留原文")
                continue
            for key in ("groups", "figures", "diagrams"):
                design.setdefault(key, []).extend(fragment[key])
            design["mermaid"] |= fragment["mermaid"]
        emit("trace", f"全文超过输入容量 · 按章节排版 · {len(design['groups'])} 组 · 其余段落保留原文")
        return payload
    emit("trace", "生成回答 · Answer Layout 整篇设计")
    try:
        raw = call(prompt, text).strip()
        raw = re.sub(r"^\x60{3}(?:json)?\s*|\s*\x60{3}$", "", raw, flags=re.I)
        request = json.loads(raw)
        tools = [k for k in enabled if TOOLS[k] in available]
        def validate(plan):
            return checked_plan(plan, parts, tools, warn=lambda message: emit("trace", message))
        try:
            design = validate(request)
        except ValueError:
            if not isinstance(request, dict) or not (request.get("diagrams") or request.get("figures")):
                raise
            # Keep independently verifiable figures if an unrelated layout option is malformed.
            design = validate({k: request[k] for k in ("diagrams", "figures") if k in request})
            if not (design["diagrams"] or design["figures"]):
                raise
            emit("trace", "版式参数无效 · 使用内置单栏，保留已核对的插图")
    except AnalysisStopped:
        raise
    except Exception as exc:
        emit("trace", f"排版回退 · {type(exc).__name__}，保留终审原文")
        return payload
    payload["plan"] = design
    payload["reasons"] = _trace_choices(request, design, enabled, available, emit)
    tools = "、".join(plan_tools(design)) or "原文排版"
    illustrations = design["figures"] + design["diagrams"]
    kinds = "、".join(dict.fromkeys(fig["kind"] for fig in illustrations))
    emit("trace", f"Agent 排版方案 · {tools} · {len(design['groups'])} 组 · {len(illustrations)} 幅插图"
         + (f"（{kinds}）" if kinds else ""))
    return payload
