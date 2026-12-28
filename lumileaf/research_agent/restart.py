"""Resolve an explicit replay in this conversation and restore its upstream inputs."""
from copy import deepcopy
import re

from .citation_format import CITATION
from .dependencies import affected_tasks, task_label
from .evidence_context import citations
from .storage import content_id, in_session

_STAGES = {
    "plan": "制定计划|任务规划|研究规划|规划阶段|重新规划|重新制定计划|计划节点|从规划|从头开始",
    "check": "汇合评估|汇总评估|再次评估|研究决策|评估阶段|重新评估|从评估|复评",
    "extra": "定向补查|补充检索|补查",
    "draft": "综合草稿|综合总结|生成(?:一份|一下|一次|新的)?(?:研究)?报告|报告生成|重新写(?:一份)?报告|重写报告|撰写报告|成文|写作阶段|生成草稿|图文规划|从写作|重新撰写",
    "audit": "独立审查|独立审核|最终审查|最终审核|审查|审核|终审|复审|审稿|一次审核",
    "edit": "局部修订|局部修改|修订草稿",
    "result": "发布成果|重新发布|报告排版|重新排版|交付成果",
}
LABELS = dict(plan="制定计划", check="汇合评估", extra="定向补查", draft="综合草稿",
              audit="独立审查", edit="局部修订", result="发布成果", task="子任务", revise="重做")
_ACTION = re.compile(r"重跑|重做|重审|重写报告|再跑|重新(?:从|开始|跑|执行|生成|写|撰写|规划|制定|审|评估|排版|发布|补查|做|修订|进行)|再(?:次)?(?:执行|生成|审核|审查)|从.+(?:开始|继续)(?:跑|执行|生成|研究)?")
_NUMBER = r"[0-9一二两三四五六七八九十百]+"
_DIGITS = "零一二三四五六七八九"


def _number(raw):
    if raw.isdecimal():
        try:
            return int(raw)
        except ValueError:
            return 0
    raw = raw.replace("两", "二")
    if not re.fullmatch(r"(?:[一二三四五六七八九]?百)?(?:[一二三四五六七八九]?十)?[一二三四五六七八九]?", raw):
        return 0
    for marker, scale in (("百", 100), ("十", 10)):
        if marker in raw:
            a, b = raw.split(marker, 1)
            return (_number(a) if a else 1) * scale + (_number(b) if b else 0)
    return _DIGITS.find(raw) if len(raw) == 1 else 0


def label(node):
    kind, _, number = node.partition("-")
    if kind == "task":
        return "子任务 " + task_label(int(number))
    return LABELS[kind] + (f" {number}" if number else "")


def resolve_restart(space, text):
    """Return a run position and node ID. Never infer an action from a quoted question."""
    raw = "".join(text.split()).rstrip("。！!吧")
    for pattern in _STAGES.values():
        raw = re.sub(r'[“「"](' + pattern + r')[”」"]', r'\1', raw)
    quoted = re.search(r'[《“「"]([^》”」"]+)[》”」"]', raw)
    request = raw.replace(quoted[0], "") if quoted else raw
    if (not _ACTION.search(request) or re.search(
            r"为什么|怎么|如何|能否|是否|可不可以|能不能|什么是|如果|假如|不用|不要|取消|别再|不必|先别|不想|不需要|不允许|不会|不再|禁止|[?？]", request)):
        return None
    branch = re.search(rf"(?:子任务|分支)([A-Za-z]+|{_NUMBER})|(?:从|重跑)任务(?!ID)([A-Za-z]+)(?![0-9A-Za-z])"
                       rf"|task-(\d+)|第({_NUMBER})个?子任务|([A-Z]+)(?:分支|节点)", request)
    direct = re.search(r"(?:从|节点)(check-\d+|extra-\d+|revise-\d+-\d+|draft|audit|edit|plan|result)", request)
    candidates = [(match.start(), key) for key, pattern in _STAGES.items()
                  if (match := re.search(pattern, request))]
    if not candidates and "报告" in request and re.search("重新生成|再次生成|重新写|重写", request):
        candidates.append((request.index("报告"), "draft"))
    if "重审" in request:
        candidates.append((request.index("重审"), "audit"))
    if direct:
        candidates.append((direct.start(), direct[1]))
    if branch:
        candidates.append((branch.start(), "task"))
    if not candidates:
        return None
    # A named starting point wins over a later instruction to regenerate the report.
    node = min(candidates)[1]
    runs = space.get("runs", []) if space else []
    latest = {}
    for i, run in enumerate(runs):
        if not in_session(space, run) or run.get("project_id", space["id"]) != space["id"]:
            continue
        state = run.get("workflow") or {}
        if state.get("model_fallback"):
            continue
        if state.get("tasks") or state.get("mode") == "research" or run.get("force_research"):
            latest[run.get("task_id", run["id"])] = i
    indices = list(latest.values())
    order = re.search(rf"第({_NUMBER})(?:个|次|条|轮|份)?(?:研究任务|任务|研究|报告|提问|问题|对话)", request)
    token = re.search(r"(?<!子)(?:任务|运行)(?:ID|编号|号)?[#：:]?([a-fA-F0-9]{6,}|[0-9]+)", request)
    numbered = re.search(r"(?<!子)任务([一二两三四五六七八九十百]+)", request)
    named = re.search(r"(?:关于|有关)(.+?)的(?:研究任务|任务|研究|报告)", request)
    if not named:
        topic = re.search(r"(?:把|将|针对|给|对|从|^)([A-Za-z][A-Za-z0-9._+-]*)的?(?:研究)?任务", request)
        if topic and topic[1].casefold() not in ("id", "task"):
            named = topic
    if order or numbered or (token and token[1].isdigit() and len(token[1]) < 6):
        pos = _number((order or numbered or token)[1])
        indices = indices[pos-1:pos] if pos > 0 else []
    elif token:
        key = token[1].lower()
        tasks = {r.get("task_id", r["id"]) for r in runs if in_session(space, r)
                 and any(str(r.get(k, "")).lower().startswith(key) for k in ("task_id", "id"))}
        indices = [i for k, i in latest.items() if k in tasks]
    elif quoted or named:
        subject = (quoted or named)[1].casefold()
        indices = [i for i in indices if subject in "".join(runs[i]["question"].split()).casefold()]
    elif "上上" in request:
        indices = sorted(indices)[-2:-1]
    else:
        indices = sorted(indices)[-1:]
    if len(indices) != 1:
        raise ValueError("请在当前会话指定唯一的研究任务，例如“从第 2 个任务的独立审查重新执行”。")
    index = indices[0]
    state = runs[index].get("workflow") or {}
    if node == "task":
        tag = next(x for x in branch.groups() if x)
        choices = [n for n in range(1, len(state.get("tasks", []))+1)
                   if tag.upper() == task_label(n) or _number(tag) == n]
        if not choices:
            raise ValueError("该研究中没有这个子任务，请核对工作流中的字母或编号。")
        node = f"task-{choices[0]}"
    elif node in ("check", "extra"):
        rounds = [r["id"].split("-")[-1] for r in state.get("reviews", [])
                  if node == "check" or r.get("followup")]
        number = re.search(rf"第({_NUMBER})(?:次|轮)(?:汇合|再次|定向)?(?:评估|补查)", request)
        node += "-" + (str(_number(number[1])) if number else rounds[-1] if rounds else "1")
    return index, node


def _basis(state, rows):
    # The desktop worker attaches persistent IDs after the corresponding graph event.
    return content_id([state, [{k: v for k, v in row.items() if k not in ("source_version_id", "evidence_id")}
                               for row in rows]])


def remember(run, state, evidence, node, emit, *, summary=None):
    """Capture inputs before a mutable decision. Evidence is append-only and stays in the run."""
    snapshot = deepcopy({k: v for k, v in state.items()
                         if k not in ("timing", "usage", "search_usage", "abilities", "closing")})
    point = dict(state=snapshot, count=len(evidence), digest=_basis(snapshot, evidence))
    if node in ("edit", "result"):
        # The review stamp includes the original run and the exact evidence representation.
        # Persisted UI copies can have additional ID fields added after dispatch.
        point["origin"] = dict(id=run.get("id"), epoch=run.get("epoch"))
        point["identified"] = [i for i, row in enumerate(evidence) if "evidence_id" in row]
        if node == "result":
            point["summary"] = summary
    run.setdefault("restart_points", {})[node] = point
    emit("restart_point", (node, point))


def _upstream(state):
    for key in ("publication", "approval", "final_reviews", "revision_history", "revision_count",
                "issue_ledger", "rewrite_article", "review_feedback", "withheld", "stop_reason",
                "resume_draft", "draft_key", "closing", "active_revisions", "pending_revision",
                "followup_query", "followup_target", "followup_read", "followup_local", "mindmap",
                "timing", "usage", "search_usage", "quality", "model_fallback"):
        state.pop(key, None)
    for goal in state.get("requirements", []):
        goal.update(status="待核对", refs=[])
        goal.pop("blocks", None)


def _tasks(state, previous, evidence, number, owner):
    """Reopen a branch and its dependants. Compact evidence of unaffected branches consistently."""
    tasks = state["tasks"]
    if not 1 <= number <= len(tasks):
        raise ValueError("该子任务为后续补查产生，请从对应评估节点重跑。")
    if len(previous["tasks"]) < len(tasks):
        raise ValueError("当前任务与保存的计划不一致，请从制定计划重新执行。")
    reset = set(affected_tasks(tasks, number - 1))
    keep = {}
    for i, task in enumerate(tasks):
        prior = previous["tasks"][i]
        if i not in reset and prior.get("status") == "已完成":
            keep[i] = deepcopy(prior)
        else:
            for k in ("checkpoint", "reading_notes", "material_view", "error", "reused_from"):
                task.pop(k, None)
            task.update(status="待执行", answer="", cited=[], refs=[])
    # The saved answers already use global evidence numbers. Compact those once,
    # sharing the same mapping across all retained branches.
    rows, remap = [], {}
    for i, task in keep.items():
        refs = task.get("refs", [])
        view = task.get("material_view") or {}
        if (any(not isinstance(n, int) or not 1 <= n <= len(evidence) for n in refs)
                or not set(citations(task["answer"])).issubset(refs)
                or any(span.get("ref") not in refs for span in view.get("excerpts", []))):
            raise ValueError("保留的子任务缺少对应原文，请从制定计划重新执行。")
        for n in refs:
            if n not in remap:
                rows.append(evidence[n-1])
                remap[n] = len(rows)
        task["refs"] = [remap[n] for n in refs]
        task["answer"] = CITATION.sub(lambda m: f"【E{remap[int(m[1])]}】", task["answer"])
        task["cited"] = citations(task["answer"])
        for key in ("visible", "skipped", "ranked"):
            if key in view:
                view[key] = [remap[n] for n in view[key] if n in refs]
        for span in view.get("excerpts", []):
            span["ref"] = remap[span["ref"]]
        task["reused_from"] = owner
        tasks[i] = task
    return rows


def _legacy(state, node):
    """Recover only inputs that a previous installation actually persisted."""
    if node == "plan":
        return {k: state[k] for k in ("mode", "purpose", "skill", "intent", "subject", "source", "focus",
                                       "documents", "domain_skills", "mcp", "openapi") if k in state}
    if node.startswith(("extra-", "revise-")):
        raise ValueError("旧记录未保存该补查的输入，请从汇合评估重新执行。")
    if node.startswith("check-") and node != "check-" + str(len(state.get("reviews", [])) or 1):
        raise ValueError("旧记录仅能恢复最后一次汇合评估。")
    _upstream(state)
    if node != "audit":
        for key in ("draft", "draft_blocks", "visual_outline", "delivery_view", "writing_view", "review_read"):
            state.pop(key, None)
    if node == "tasks" or node.startswith("check-"):
        for key in ("claims", "questions", "conflicts", "solutions", "gap", "assessment", "reviews",
                    "investigations", "new_refs", "supplement_count", "source_read_count", "domain_supplements",
                    "no_gain", "review_feedback", "stalled_reviews", "batch"):
            state.pop(key, None)
    return state


def restore(run, old, requested, command):
    """The old record remains immutable. Rebuild the graph independently of the event log."""
    if old.get("status") == "运行中":
        raise ValueError("该任务仍在运行，请先停止本次执行。")
    previous = old.get("workflow") or {}
    if requested != "plan" and not previous.get("tasks"):
        raise ValueError("这次研究尚未建立有效计划，请从制定计划重新执行。")
    points = old.get("restart_points", {})
    # A legacy record may lack the pre-edit state or the reviewed delivery envelope.
    # It can still be submitted for a fresh independent review.
    node = "audit" if requested in ("edit", "result") and requested not in points else requested
    if requested == "edit" and node == "audit" and not previous.get("issue_ledger"):
        raise ValueError("本次没有可重做的修订意见，请从独立审查重新执行。")
    key = "tasks" if node.startswith("task-") else node
    point = points.get(key)
    rows = run["evidence"]
    if point:
        state = deepcopy(point["state"])
        rows = rows[:point["count"]]
        if len(rows) != point["count"] or point["digest"] != _basis(state, rows):
            raise ValueError("重跑节点的输入已变化，不能复用旧的材料或判断。")
    else:
        state = _legacy(deepcopy(previous), key)
    state.setdefault("tasks", [])
    replay = {}
    if node in ("edit", "result"):
        from .nodes.review import revision_stamp, fingerprint
        origin = dict(run, **point["origin"])
        identified = set(point["identified"])
        original = [row if i in identified else {k: v for k, v in row.items()
                                                if k not in ("source_version_id", "evidence_id")}
                    for i, row in enumerate(rows)]
        if node == "edit":
            audit = state["final_reviews"][0]
            if audit.get("revision_input") != revision_stamp(origin, state, original):
                raise ValueError("原审查意见与修订材料不一致，请重新独立审查。")
            audit["revision_input"] = revision_stamp(run, state, rows)
        else:
            approval = state.pop("approval")
            if (approval["snapshot"] != fingerprint(origin, state, state["draft"], original)
                    or approval["answer_id"] != content_id(point["summary"])):
                raise ValueError("原审查记录与待发布内容不一致，请重新独立审查。")
            replay = dict(summary=point["summary"], approval=dict(approval,
                          snapshot=fingerprint(run, state, state["draft"], rows), reviewed_in=origin["id"]))
    if node == "plan":
        state["tasks"] = []
        rows = []
    elif node.startswith("task-"):
        rows = _tasks(state, previous, old["evidence"], int(node[5:]), old["id"])
    elif node == "audit":
        from .revisions import split_blocks
        draft, blocks = state.get("draft"), state.get("draft_blocks")
        if not draft or not blocks or not state.get("delivery_view") or not state.get("requirements"):
            raise ValueError("没有可送审的完整草稿，请先重新生成报告。")
        if draft != "\n\n".join(blocks) and split_blocks(draft) != blocks:
            raise ValueError("草稿与段落记录不一致，请重新生成报告。")
    elif node == "draft" and not any(t.get("status") == "已完成" for t in state["tasks"]):
        raise ValueError("还没有完成的研究结果，请从对应子任务重跑。")

    if node != "plan" and not state.get("contract"):
        from .decisions import contract
        contract(run, state, {})
    if not point and (key == "tasks" or key.startswith("check-")):
        from .inquiry import initialize
        initialize(state, run, {})
    for task in state["tasks"]:
        if task["status"] == "已完成":
            task["reused_from"] = old["id"]
    for k in ("approval", "publication", "withheld", "closing", "resume_draft", "usage", "timing", "search_usage"):
        state.pop(k, None)
    entries = state.get("path_transitions", [])
    if not point:
        discard = {"result", "audit", "draft"}
        if node == "audit":
            discard.remove("draft")
        if key == "tasks" or key.startswith("check-"):
            discard.update(e["target"] for e in entries if not e["target"].startswith("task-") and e["target"] != "plan")
        entries = [e for e in entries if e["target"] not in discard]
    state["path_transitions"] = entries
    upstream = entries[-1]["target"] if entries else "plan"
    phase = {"plan": "规划", "draft": "总结", "edit": "总结", "audit": "审查", "result": "交付"}.get(node, "执行")
    state.update(phase=phase, mode="research", intent="research", presentation_skill="research_card",
                 path_step="tasks" if node.startswith("task-") else "draft" if node == "edit" else node)
    if node.startswith("task-"):
        state["restarting_task"] = int(node[5:])
    run.update(workflow=state, evidence=deepcopy(rows), scanned=0, academic_done=False,
               restart=dict(node=node, requested=requested, command=command, upstream=upstream,
                            offset=len(old.get("trace", [])), **replay))
    # Copy lightweight event metadata. Large model payloads are resolved from their owner.
    for field in ("trace", "trace_nodes", "trace_usage"):
        if field in old:
            run[field] = deepcopy(old[field])
    inherited = {}
    for name, entry in points.items():
        if name == key or node == "audit" and name in ("edit", "result"):
            break
        if node != "plan":
            inherited[name] = entry
    if key == "tasks" and point:
        inherited[key] = point
    run["restart_points"] = deepcopy(inherited)
    return run
