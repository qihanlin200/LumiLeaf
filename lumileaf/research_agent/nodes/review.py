"""Independent draft review. A reviewer selects text, never authors published text."""
from lumileaf.services.analysis import ModelContextLimitError

from ..context_capacity import input_capacity
from ..decisions import fits, record
from ..review_read import readable_sources, repair_available, return_to_source
from ..synthesis import article_task, paragraph_sources
from ..evidence_context import citations
from ..review_materials import ReviewSpaceError, review_plan, review_sources
from ..review_protocol import bind_review, check_batch, encode, read_record, review_form, review_instruction
from ..inquiry import review_goals
from ..path_events import enter_path
from ..policy import Exhausted
from ..storage import content_id
from ..publication import (ReviewFormatError, invalid_citation_blocks, normalize_check_blocks,
                           normalize_partition, release)
from ..delivery import paper_only, purpose
from ..revisions import close_conflicts, issue_context, open_issues, register_conflicts, review_issues, split_blocks


def _basis(run, state, evidence):
    return content_id([
        run.get("id"), run.get("epoch"), run.get("policy"), run["question"],
        state["goal_version"], state["plan_version"], state["requirements"],
        state.get("conflicts"), state.get("contract"), state.get("subject"), state.get("focus"),
        state.get("questions"), state.get("claims"), state.get("review_read"), run.get("scope"),
        purpose(state), state.get("new_refs"), state.get("delivery_view", {}).get("reread"), evidence,
    ])


def draft_key(state, evidence, draft):
    """Do not transfer publication or edit rights. Only an unchanged draft may re-enter review."""
    return content_id([draft, state.get("draft_blocks"), state.get("goal"), state.get("focus"),
                       state.get("subject"), state.get("goal_version"), state.get("plan_version"),
                       state.get("requirements"), state.get("questions"), state.get("claims"),
                       state.get("delivery_view"), state.get("contract"), state.get("conflicts"),
                       [{k: v for k, v in row.items() if k not in ("source_version_id", "evidence_id")}
                        for row in evidence]])


def fingerprint(run, state, draft, evidence):
    return content_id([_basis(run, state, evidence), state.get("issue_ledger"),
                       state.get("revision_history"), state.get("draft_blocks"), state.get("rewrite_article"),
                       state.get("review_feedback"), draft])


def withhold(state, publish, emit, reason):
    for key in ("publication", "approval", "mindmap"):
        state.pop(key, None)
    for goal in state.get("requirements", []):
        if goal["status"] == "已满足":
            goal["status"] = "待复核"
    state["quality"] = "待核验"
    state["withheld"] = reason
    record(state, "withhold", reason)
    emit("trace", f"未发布 · {reason}")
    publish("未发布")
    return {"route": "end", "result": ("未发布", f"本轮调查已结束，未发布结论。{reason}")}


def validate(result, goals, blocks, originals, conflicts, issues=None):
    """Compatibility entry point for local diagnostics of archived reviews."""
    try:
        result = bind_review(result, dict(goals=goals, conflicts=conflicts or [], ledger=[]))
        normalized = normalize_partition(result, blocks, originals)
        decision = release(normalize_check_blocks(normalized, len(blocks)), goals, blocks, originals, conflicts)
    except ValueError as exc:
        if issues is not None:
            issues.append(str(exc))
        return None
    return decision["text"], decision["checked"]


def scoped_review(state, result):
    """Strip unrelated requests without ever converting a rejection into approval."""
    if result.get("verdict") != "REWORK":
        return result
    issues = result.get("issues", [])
    if not isinstance(issues, list):
        return result
    keep = [i for i in issues if not paper_only(state, i, "reason")]
    read = result.get("read")
    unrelated_read = paper_only(state, read, "criterion") or paper_only(state, result, "reason")
    if len(keep) == len(issues) and not unrelated_read:
        return result
    if not keep:
        return None
    # The ordinary read validator still requires an open issue for the selected goal.
    return dict(result, issues=keep, read=None if unrelated_read else read, reason="")


def review_node(graph_state, *, run, state, evidence, publish, emit, assess, limit, sources=(),
                model_config=None):
    if state.get("final_reviews"):
        return withhold(state, publish, emit, "本次运行已审核，不能重复送审。")
    draft = graph_state["summary"]
    state["draft"] = draft
    register_conflicts(state)
    blocks = state.get("draft_blocks") or split_blocks(draft)
    state["draft_blocks"] = blocks
    enter_path(state, "audit")
    emit("trace_scope", "audit")
    state["draft_key"] = draft_key(state, evidence, draft)
    publish("审查")
    stamp = fingerprint(run, state, draft, evidence)
    cited = citations(draft)
    mode = purpose(state)
    order, protected = review_sources(state, evidence, cited)
    originals = set(order)
    invalid = sorted(invalid_citation_blocks(blocks, originals))
    missing = [n for n in cited if n not in originals]
    checks = state.setdefault("final_reviews", [])
    audit = dict(snapshot=stamp, verdict="未完成", purpose=mode, requested=cited,
                 visible=[], skipped=order + missing, invalid_blocks=invalid, batches=[])
    checks.append(audit)
    reread = [n for n in state.get("delivery_view", {}).get("reread", []) if n in cited]
    if reread:
        audit["reread"] = reread
    if "\n\n".join(blocks) != draft and blocks != split_blocks(draft):
        return withhold(state, publish, emit, "待审草稿与段落快照不一致，需重新核对。")
    if missing:
        emit("trace", "无法回读的引用 · " + "、".join(f"E{n}" for n in missing))
    if not any(i not in invalid and citations(b) for i, b in enumerate(blocks, 1)):
        reason = "正文缺少可回读的原文引用。"
        if missing:
            reason += "缺少原文 " + "、".join(f"E{n}" for n in missing) + "。"
        if invalid:
            reason += "请核对引用编号、原文范围和页码，涉及段落 " + "、".join(f"B{i}" for i in invalid) + "。"
        audit.update(verdict="未发布", failure="引用校验", error=reason)
        return withhold(state, publish, emit, audit["error"])
    focus = {"apply": "方案可用性", "paper_review": "论文论证与证据", "general": "答复与原问的一致性"}[mode]
    emit("trace", f"独立审查 · {focus} · {len(cited)} 条引用")
    goals = review_goals(state)
    # The complete contract stays in the release fingerprint. Send the
    # canonical request and goals once, with only distinct question text.
    contract = {k: v for k, v in (state.get("contract") or {}).items() if k not in ("goals", "request")}
    goal_text = {g["id"]: g["text"] for g in goals}
    questions = []
    for q in state.get("questions", []):
        item = {k: q[k] for k in ("id", "goal", "required", "against") if k in q}
        if q.get("question") != goal_text.get(q["id"]):
            item["question"] = q.get("question")
        questions.append(item)
    context = dict(request=run["question"], subject=state.get("subject", ""),
                   contract=contract, ledger=issue_context(state), questions=questions,
                   goals=goals,
                   conflicts=state.get("conflicts", []), blocks={f"B{i}": b for i, b in enumerate(blocks, 1)},
                   citations={f"B{i}": [f"E{n}" for n in citations(b)] for i, b in enumerate(blocks, 1)},
                   purpose=mode, invalid_blocks=invalid, evidence="", skipped=missing)
    can_repair = repair_available(state, run, limit) and fits(limit, 2)
    readable = readable_sources(state, run, limit, sources, evidence, originals) if can_repair else {}
    context["can_repair"] = can_repair
    context["readable"] = {f"E{n}": src["kind"] for n, src in readable.items()}
    if reread:
        context["reread"] = [f"E{n}" for n in reread]
    context["form"] = review_form(context)
    instruction = review_instruction(state, context)

    def dispatch_batches(config):
        batches, estimate = review_plan(state, evidence, order, protected, instruction, context, config)
        audit["input_estimate"] = estimate
        if len(batches) > 1 and not fits(limit, len(batches)):
            raise ReviewSpaceError(f"一次审核需分 {len(batches)} 批核对原文，剩余时间或调用额度不足。")
        if can_repair and not fits(limit, len(batches) + 1):
            context.update(can_repair=False, readable={})
        audit["excerpts"] = []
        objections = []
        for index, (refs, body, excerpts) in enumerate(batches, 1):
            limit.check()
            if not limit.current_scope() or stamp != fingerprint(run, state, draft, evidence):
                raise ReviewSpaceError("审核期间依据或目标发生变化。")
            label = "一次审核" if len(batches) == 1 else f"引用核对 {index}/{len(batches)}"
            emit("trace", f"{label} · {len(refs)} 条原文 · 节选 {len(excerpts)} 条")
            context["evidence"] = body
            batch = dict(visible=refs, chars=len(body), excerpts=excerpts)
            if index < len(batches):
                objection = check_batch(assess, context, refs, "")
                batch["verdict"] = "REWORK" if objection else "PASS"
                if objection:
                    issues = objection.get("issues")
                    if not isinstance(issues, list) or not issues or not all(isinstance(i, dict) for i in issues):
                        raise ReviewFormatError("分批核对退回但缺少具体问题。")
                    objections.extend(issues)
            else:
                if audit["visible"]:
                    context["prechecked"] = [f"E{n}" for n in audit["visible"]]
                response = assess(instruction, encode(context))
            audit["batches"].append(batch)
            audit["visible"].extend(refs)
            audit["excerpts"].extend(excerpts)
            checked = set(audit["visible"])
            audit["skipped"] = [n for n in order if n not in checked] + missing
        return read_record(response), objections

    try:
        try:
            raw, objections = dispatch_batches(model_config)
        except ModelContextLimitError as exc:
            # Only a rejected first request can be repartitioned. Never repeat
            # a completed check or resume after the model started to respond.
            window = getattr(exc, "context_window", None)
            if (audit["batches"] or getattr(exc, "partial_output", False)
                    or type(window) is not int or window <= 0 or not fits(limit, 1)):
                raise
            config = dict(model_config or {}, context_window=window)
            estimate = audit["input_estimate"]
            if input_capacity(config) >= estimate["fixed"] + estimate["available"]:
                raise
            emit("trace", f"模型返回上下文窗口 {window} tokens · 重新安排引用核对")
            raw, objections = dispatch_batches(config)
        audit["batches"][-1]["verdict"] = (raw.get("verdict") if raw.get("verdict") in
                                           ("PASS", "LIMITED", "REWORK") else "无效")
        audit["protocol"] = "form" if "coverage" in raw else "legacy"
        if isinstance(raw.get("coverage"), list):
            audit["coverage"] = raw["coverage"]
        bound = bind_review(raw, context)
        if objections:
            # A later coverage decision cannot override a citation objection.
            other = bound.get("issues") or []
            if not isinstance(other, list):
                raise ReviewFormatError("审核意见格式错误。")
            bound = dict(verdict="REWORK", issues=objections + other, reason="分批核对发现引用问题。")
        result = scoped_review(state, bound)
        if result is not bound:
            audit["scope_adjusted"] = True
        if result is None:
            return withhold(state, publish, emit, "缺少针对用户目标的有效审查。")
    except (ReviewSpaceError, ModelContextLimitError) as exc:
        reason = str(exc) if isinstance(exc, ReviewSpaceError) else "模型上下文不足，未完成全部引用核对。"
        audit.update(failure="终审上下文", error=reason, verdict="未发布")
        return withhold(state, publish, emit, reason)
    except ReviewFormatError as exc:
        audit.update(failure="记录校验", error=str(exc), verdict="未发布")
        return withhold(state, publish, emit, "记录校验未通过。" + str(exc))
    except Exhausted:
        return withhold(state, publish, emit, "审查额度不足。")
    except Exception as exc:
        limit.check()
        return withhold(state, publish, emit, f"审查无法完成（{type(exc).__name__}）。")
    limit.check()
    if stamp != fingerprint(run, state, draft, evidence):
        return withhold(state, publish, emit, "审查期间依据或目标发生变化，需重新核对。")
    originals.intersection_update(audit["visible"])
    if result.get("verdict") in ("PASS", "LIMITED") and not originals.issuperset(reread):
        audit.update(verdict="未发布", failure="引用校验", error="上游引用未完成原文回读。")
        return withhold(state, publish, emit, audit["error"])
    reason = result.get("reason")
    reason = reason.strip() if isinstance(reason, str) else ""
    audit["reason"] = reason
    verdict = result.get("verdict")
    audit["model_verdict"] = verdict if verdict in ("PASS", "LIMITED", "REWORK") else "无效"

    if verdict == "REWORK":
        audit["verdict"] = "REWORK"
        stop = review_issues(state, result, blocks, originals)
        audit["issues"] = [i["id"] for i in open_issues(state)]
        reason = reason or "；".join(i["reason"] for i in open_issues(state))
        audit["reason"] = reason
        if state.get("closing") or limit.finish.is_set():
            return withhold(state, publish, emit, "按当前依据收尾，草稿仍需修订。")
        if stop:
            return withhold(state, publish, emit, stop)
        if not repair_available(state, run, limit):
            return withhold(state, publish, emit, "本轮未允许修订或剩余额度不足。")
        if result.get("read") not in (None, {}):
            failure = return_to_source(result["read"], state, run, limit, sources, evidence, originals, emit)
            if failure:
                audit["read_error"] = failure
                return withhold(state, publish, emit, failure)
        if result.get("rewrite_article") is True and article_task(state) and not state.get("review_read"):
            state["rewrite_article"] = True
        state["revision_count"] = 1
        state["review_feedback"] = reason
        audit["revision_input"] = revision_stamp(run, state, evidence)
        record(state, "rework", reason)
        emit("trace", f"退回草稿 · {reason}")
        return {"route": "summarize"}

    normalized = (normalize_partition(result, blocks, originals)
                  if len(goals) == len(state["requirements"]) else result)
    if normalized is not result:
        audit["normalized"] = "完整段落分组"
        emit("trace", "校正审查记录 · 从获准段落提取原文引用")
    else:
        normalized = normalize_check_blocks(result, len(blocks))
        if normalized is not result:
            audit["normalized"] = "段落编号"
            emit("trace", "本地校正 · 统一审查段落编号")
    args = goals, blocks, originals, state.get("conflicts")
    application = mode == "apply"
    try:
        decision = release(normalized, *args, application=application, request=run["question"])
    except ValueError as exc:
        audit["failure"] = "记录校验" if isinstance(exc, ReviewFormatError) else "内容核验"
        audit.update(error=str(exc), verdict="未发布")
        return withhold(state, publish, emit, audit["failure"] + "未通过。" + str(exc))
    verdict = decision["verdict"]
    if decision["excluded"]:
        audit["excluded"] = decision["excluded"]
        emit("trace", "限定交付 · 已隔离存疑段落 " + "、".join(f"B{i}" for i in decision["excluded"]))
    resolved = result.get("resolved")
    resolved = resolved if isinstance(resolved, list) else []
    if verdict == "LIMITED":
        if result.get("issues"):
            review_issues(state, result, blocks, originals)
        for item in open_issues(state):
            if item["id"] in resolved and len(checks) not in item["rounds"]:
                continue
            if not item["block"] or item["block"] in decision["approved"]:
                return withhold(state, publish, emit, "拟交付段落仍有未解决的问题。")
    for issue in open_issues(state):
        if verdict == "PASS" or (issue["id"] in resolved and len(checks) not in issue["rounds"]):
            issue["status"] = "已解决"
    close_conflicts(state, decision["closed"])
    audit["resolutions"] = decision["closed"]
    text, checked = decision["text"], decision["checked"]
    for goal in state["requirements"]:
        goal.update(checked[goal["id"]])
    if verdict == "LIMITED":
        text = "以下只列出已核实的部分。\n\n" + text
        missing = [g["text"] for g in goals if checked[g["id"]]["status"] != "已满足"]
        gap = "、".join(missing) or "完整请求仍有未覆盖的部分"
        if decision["excluded"]:
            gap += "。未交付的存疑段落 " + "、".join(f"B{i}" for i in decision["excluded"])
        state["gap"] = gap
    else:
        state.pop("gap", None)
        state.pop("stop_reason", None)
    audit.update(verdict=verdict, checks=[dict(item, goal=i) for i, item in checked.items()],
                 cited=citations(text))
    # Publication checks the actual draft independently of provisional research findings.
    audit["question_checks"] = [
        dict(question=q["id"], goal=q["goal"], research=q["status"], version=q.get("version", 0),
             refs=q.get("refs", []), release=checked[q["id"]]["status"],
             blocks=checked[q["id"]].get("blocks", []), release_refs=checked[q["id"]].get("refs", []))
        for q in state.get("questions", []) if q["id"] in checked]
    state["delivery_view"]["cited"] = citations(text)
    state["delivery_view"]["paragraphs"] = paragraph_sources(blocks, checked, decision["approved"], evidence)
    state["quality"] = "主张已核实" if verdict == "PASS" else "部分核实"
    enter_path(state, "result")
    state["approval"] = dict(verdict=verdict, snapshot=fingerprint(run, state, draft, evidence),
                             answer_id=content_id(text), cited=citations(text))
    record(state, "approve", verdict)
    emit("trace", "独立审查 · " + ("全部通过" if verdict == "PASS" else "限定通过"))
    emit("trace_scope", "result")
    return {"route": "deliver", "summary": text}


def revision_stamp(run, state, evidence):
    audit = state["final_reviews"][0]
    return content_id([fingerprint(run, state, state["draft"], evidence),
                       audit["visible"], audit.get("coverage"), audit["issues"], audit["invalid_blocks"]])


def finish_revision(summary, *, run, state, evidence, publish, emit):
    """Validate provenance and the edit receipt without claiming a second judgment."""
    blocks = state["draft_blocks"]
    receipt = state["revision_history"][-1]
    audit = state["final_reviews"][0]
    issues = open_issues(state)
    cited = citations(summary)
    originals, _ = review_sources(state, evidence, cited)
    visible = set(audit["visible"]).union(state["delivery_view"]["visible"])
    if (receipt.get("failed") or receipt["after"] != content_id(blocks) or summary != "\n\n".join(blocks)
            or set(receipt["issues"]) != {i["id"] for i in issues}):
        return withhold(state, publish, emit, "修订记录与正文不一致。")
    unchanged = set(receipt.get("unchanged", []))
    gaps = set(receipt.get("gaps", []))
    if not receipt.get("rewrite_article"):
        changed = set(receipt["blocks"])
        if (changed | unchanged != {i["block"] for i in issues} or changed & unchanged
                or not gaps <= changed or any(
                    (i["block"] in unchanged and i.get("severity") != "minor")
                    or (i["block"] in gaps and i.get("severity") != "evidence") for i in issues)):
            return withhold(state, publish, emit, "修订范围与审核意见不一致。")
    if not cited or invalid_citation_blocks(blocks, visible.intersection(originals)):
        return withhold(state, publish, emit, "修订稿缺少有效原文引用或存在无法定位的引用。")
    if state.get("review_read") and not receipt.get("new_refs"):
        return withhold(state, publish, emit, "修订段落未引用定向补读的原文。")
    if state.get("conflicts"):
        return withhold(state, publish, emit, "原文冲突尚未核销，无法仅凭修订稿确认。")
    if any(goal.get("kind") == "execution" for goal in state["requirements"]):
        return withhold(state, publish, emit, "缺少实际运行记录，无法仅凭修订稿确认执行结果。")
    for item in issues:
        if item["block"] in unchanged:
            item["status"] = "轻微问题，保留原文"
        elif item["block"] in gaps:
            item["status"] = "已标注缺证"
        else:
            item["status"] = "已修改，未复审"
    for goal in state["requirements"]:
        goal.update(status="未复审", refs=[])
    quality = "修订稿未复审" if receipt["blocks"] else "仅余轻微问题，保留原文"
    state.update(draft=summary, quality=quality)
    state.pop("stop_reason", None)
    state["delivery_view"].update(cited=cited, paragraphs=paragraph_sources(
        blocks, {}, range(1, len(blocks)+1), evidence))
    state["approval"] = dict(verdict="REVISED", snapshot=fingerprint(run, state, summary, evidence),
                             answer_id=content_id(summary), cited=cited)
    enter_path(state, "result")
    record(state, "revised", state["quality"])
    changes = receipt.get("citation_changes", {})
    if receipt["blocks"]:
        emit("trace", "修订段落 · " + "、".join(f"B{i}" for i in receipt["blocks"])
             + " · 引用变化 " + ("，".join(f"{k} {v['before']} → {v['after']}" for k, v in changes.items()) or "无"))
    emit("trace", "修订完成 · 已核对引用范围和修改记录，未再次调用模型审核")
    emit("trace_scope", "result")
    return {"route": "deliver", "summary": summary}
