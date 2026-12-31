"""LangGraph orchestration for a LumiLeaf research run."""
from copy import deepcopy
from functools import partial
from typing import Tuple, TypedDict

from lumileaf.services.analysis import AnalysisStopped, is_deepseek_flash
from lumileaf.services.network import complete
from lumileaf.services.persona import with_persona
from lumileaf.logger import get_logger
from .nodes.evaluate import evaluate_node
from .nodes.revise import revise_node
from .dependencies import affected_tasks, task_label
from .decisions import remaining_calls, advance, delivery_calls, supplement_budget
from .context_capacity import RunProfile, input_capacity, byte_size
from .delivery import measurement_scope, purpose
from .inquiry import accept_focus
from .implementation_sources import implementation_sources, review_sources
from .path_events import assessment_sources, enter_path, supplement_summary
from .nodes.review import review_node, fingerprint, withhold
from .policy import Allowance, Exhausted, permitted_sources, resolve, skill_enabled, PAPER_MCP, WEB_MCP
from . import brightdata, mcp_research, mindmap, openapi_client, model_fallback
from .storage import content_id
from .restart import remember, label as restart_label
from .nodes.intent import intent_node
from .nodes.plan import plan_node
from .nodes.answer import answer_node
from .nodes.next_task import next_task
from .nodes.subtask import subtask_node
from .nodes.summarize import summarize_node
from .report_design import design_report, plan_report
from .skills import SKILLS, WORKFLOW_SKILLS
from .domain_registry import load_domain_skill
from .capabilities import method_profile
from .search import SEARCH_ENGINES, read_public_source, retrieve_web_evidence, search_web
from .search_ranking import ranked_candidates
from .search_provenance import UNKNOWN
from .memory import versions
from .catalog import is_catalog_question, named_document
from .materials import supplement_refs
from .operations import local_passages, search_academic, traced_model, model_error


log = get_logger(__name__)
from lumileaf.services.lazy import httpx


class ResearchState(TypedDict, total=False):
    route: str
    cursor: int
    summary: str
    result: Tuple[str, str]


def route(state):
    return state["route"]


def stage_config(config, state, stage):
    """Scope fast paths to the supported provider and to bounded, non-contested work."""
    choices = config.get("stage_reasoning", {})
    choice = choices.get(stage) if isinstance(choices, dict) else None
    if is_deepseek_flash(config) and choice in ("low", "high", "max"):
        return dict(config, reasoning_effort=choice)
    if (not is_deepseek_flash(config) or "reasoning_effort" in config or "thinking" in config
            or state.get("conflicts")
            or any(q.get("status") == "冲突" for q in state.get("questions", []))):
        return config
    if (stage == "writing" and state.get("mode") == "research" and purpose(state) != "paper_review"
            and not measurement_scope((state.get("contract") or {}).get("request"))
            and not measurement_scope(state.get("focus"))
            and state.get("combined_reading") and state.get("reviews")
            and state["reviews"][-1].get("decision") == "summarize"
            and state.get("questions") and all(q.get("status") == "足够" and q.get("refs")
                                              for q in state["questions"])
            and not any(state.get(k) for k in ("gap", "revision_count", "final_reviews", "review_read",
                                              "supplement_count", "missed_query", "closing", "synthesis_steps"))):
        # Local findings are already grounded. Compose once, keeping independent audit.
        return dict(config, thinking={"type": "disabled"})
    if stage in ("local_scope", "layout"):
        return dict(config, thinking={"type": "disabled"})
    if stage == "audit" and purpose(state) != "apply":
        return config
    if stage in ("plan", "decision"):
        if (purpose(state) == "paper_review" or state.get("missed_query")
                or state.get("supplement_count") or state.get("review_read")):
            return config
    if stage in ("plan", "decision", "writing", "audit"):
        return dict(config, reasoning_effort="low")
    return config


def writing_config(config, state, *, audit=False):
    return stage_config(config, state, "audit" if audit else "writing")


def deliver_node(graph_state, *, run, state, evidence, limit, emit, publish, design=None, config=None):
    limit.reserve_review = False
    summary = graph_state["summary"]
    layout = None
    limit.before_dispatch()
    approval = state.pop("approval")
    if (not limit.current_scope() or approval["snapshot"] != fingerprint(run, state, state["draft"], evidence)
            or approval["answer_id"] != content_id(summary)):
        return withhold(state, publish, emit, "发布前审查快照已变化。")
    remember(run, dict(state, approval=approval), evidence, "result", emit, summary=summary)
    if skill_enabled(run["policy"], "answer_layout"):
        layout = design_report(summary, run, evidence, limit, emit, design, config,
                               cited=approval.get("cited"), outline=state.get("visual_outline", ()))
    limit.before_dispatch()
    if not limit.current_scope() or approval["snapshot"] != fingerprint(run, state, state["draft"], evidence):
        return withhold(state, publish, emit, "排版期间审查快照已变化。")
    state["publication"] = dict(approval, run_id=run.get("id"), epoch=run.get("epoch", 1))
    if layout is not None:
        emit("answer_layout", {"report_design": layout})
    publish("完成")
    status = "已完成" if approval["verdict"] in ("PASS", "REVISED") else "部分完成"
    return {"result": (status, summary)}


def execute(run, sources, config, key, theme, limit, emit, *, model=complete, academic=search_academic):
    """Run a research turn with an optional, independently loaded domain profile."""
    config = RunProfile(config)
    limit.observe_input = config.observe
    policy = run["policy"] = resolve(run.get("policy", {}))
    capabilities = getattr(limit, "capabilities", {})
    limit.local_tools = policy.get("local_tools", ())
    sources = permitted_sources(sources, policy)
    run.setdefault("deep_search_enabled", any(run.get(k) for k in ("academic", "paper_search", "web_search")))
    allowed_mcp = set(policy["tools"]).intersection(capabilities.get("mcp", {}))
    run["paper_search"] = bool(run.get("paper_search", run.get("academic"))
                               and ("crossref" in policy["tools"] or allowed_mcp & PAPER_MCP))
    run["web_search"] = bool(run.get("web_search") and (
        "web" in policy["tools"] or allowed_mcp & WEB_MCP or openapi_client.available(run, capabilities)))
    run["academic"] = run["paper_search"] or run["web_search"]
    state = run.setdefault("workflow", {})
    limit.allowance = Allowance(policy, run.get("usage_before", {}))
    limit.reserve_review = False
    evidence = list(run["evidence"])

    def publish(phase):
        state["phase"] = phase
        if limit.finish.is_set():
            state["closing"] = True
        state["usage"] = limit.allowance.snapshot()
        state["search_usage"] = limit.allowance.channel_usage()
        state["search_responses"] = limit.allowance.search_responses()
        state["timing"] = limit.timing(phase)
        # Qt queues Python objects by reference. Send an independent snapshot.
        emit("workflow", (deepcopy(state), deepcopy(evidence)))

    if "_search_record" in run:
        # This is a local read of a validated record. It needs neither a graph nor a configured model.
        limit.before_dispatch()
        record = run.pop("_search_record")
        live = versions(run["scope"])
        if any(not v or live.get(k) != v for k, v in record.get("versions", {}).items()):
            record = {}
        state.update(mode="chat", source="history", search_record_id=record.get("id"))
        answer = UNKNOWN
        if record:
            label = "Run " + record["id"][:8]
            emit("trace", "核对检索记录 · " + label)
            answer = label + "\n\n" + record["text"]
        publish("完成")
        return "已完成", answer

    def call(system, text, stream=lambda _: None, *, send=emit, stage=None):
        limit.check()
        turns = text if isinstance(text, list) else [{"role": "user", "content": text}]
        messages = [{"role": "system", "content": system}, *turns]
        # Only dialogue speaks as the assistant. Research stages, including
        # the first draft and edits, must be independent of the UI theme.
        if stage == "chat":
            messages = with_persona(messages, theme=theme)
        profile = stage_config(config, state, stage)
        local_edit = stage == "writing" and state.get("revision_count") and not state.get("rewrite_article")
        result = traced_model(model, profile, key, messages, stream, limit, send, optional=stage == "layout",
                              reconnect=not local_edit, stage=stage)
        limit.check()
        return result

    def assess(system, text):
        # No theme, chat history, author instructions or skill prompts enter the reviewer.
        profile = writing_config(config, state, audit=True)
        return traced_model(model, profile, key, [{"role": "system", "content": system},
                            {"role": "user", "content": text}], lambda _: None, limit, emit, audit=True)

    def discover(query, *, send=emit):
        limit.check()
        channels = [run["web_search"], run["paper_search"], run.get("search_engine")]
        try:
            results = limit.allowance.search(query, channels, lambda: retrieve(query, send))
            for item in results:
                if item.get("read_error"):
                    send("trace", f"原文未展开 · {item['read_error']}")
            return results
        except Exhausted as exc:
            send("trace", str(exc))
            return []
        finally:
            counts = limit.allowance.channel_usage()
            if counts:
                send("trace", "本次外部查询累计 · " + " · ".join(
                    f"{name} {count} 次" for name, count in sorted(counts.items())))

    def search_once(send, fn, *args, **kwargs):
        limit.before_dispatch()
        from time import monotonic
        channel = "web" if fn is search_web else "crossref"
        limit.allowance.charge("searches", channel=channel)
        send("trace", "调用工具 · " + ("网页检索" if fn is search_web else "学术题录检索"))
        if fn is search_web or academic is search_academic:
            kwargs["timeout"] = limit.timeout(channel, 90 if fn is search_web else 5)
        start = monotonic()
        result = limit.allowance.observe_search(channel, fn, *args, **kwargs)
        limit.observed(channel, monotonic() - start)
        return result

    def retrieve(query, send):
        results = openapi_client.retrieve(run, capabilities, limit, send)
        if results is not None:
            return results
        results = mcp_research.retrieve(query, run, capabilities, limit, send)
        if results is not None:
            # Do not retry an MCP request through a separately metered provider.
            return results
        results = []
        reader = mcp_research.available(run, capabilities).get(brightdata.SERVICE)
        if reader and "web_fetch" in reader["tools"]:
            links = brightdata.question_links(run["question"])
            if links:
                return brightdata.read_pages([dict(url=url) for url in links], query, reader, limit, send)
        else:
            reader = None
        if run.get("web_search") and "web" in policy["tools"] and policy["max_web_reads"]:
            try:
                engine = run.get("search_engine", "bing")
                if engine not in SEARCH_ENGINES:
                    engine = "bing"
                search = partial(search_once, send, search_web, engine=engine)
                if reader:
                    hits = ranked_candidates(query, search(query))
                    results.extend(brightdata.read_pages(hits[:policy["max_web_reads"]], query, reader, limit, send))
                else:
                    results.extend(retrieve_web_evidence(query, limit, send, search=search, maximum=policy["max_web_reads"],
                                                         questions=[q.get("text", "") for q in state.get("questions", [])
                                                                    if q.get("required") and not q.get("finding")]))
            except Exhausted as exc:
                send("trace", str(exc))
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError) as exc:
                detail = ("请求超时" if isinstance(exc, httpx.TimeoutException)
                          else str(exc) if isinstance(exc, ValueError)
                          else type(exc).__name__)
                send("trace", f"网页检索失败 · {detail} · 继续核对已有资料")
        if not run.get("paper_search") or "crossref" not in policy["tools"] or not policy["max_academic_results"]:
            return results
        lookup = (partial(academic, maximum=policy["max_academic_results"])
                  if academic is search_academic else academic)
        try:
            limit.check()
            try:
                papers = search_once(send, lookup, query)
            except httpx.TimeoutException:
                # One retry for the read-only bibliographic lookup, within the same run.
                limit.check()
                send("trace", "论文检索超时 · 原查询重试 1 次")
                papers = search_once(send, lookup, query)
        except Exhausted as exc:
            send("trace", str(exc))
            return results
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
            if not results:
                raise
            papers = []
        combined = {}
        for paper in papers:
            combined.setdefault(paper["id"].casefold(), paper)
        # A subsequent page is a separate charged lookup. Never retry through another provider.
        target = policy["max_academic_reads"]
        if (academic is search_academic and papers and target and
                sum(bool(row.get("pdf_urls")) for row in combined.values()) < target):
            try:
                for paper in search_once(send, lookup, query, offset=policy["max_academic_results"]):
                    combined.setdefault(paper["id"].casefold(), paper)
            except (Exhausted, httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
                send("trace", "学术检索 · 保留已有候选，未取得下一页")
        count = 0
        for item in ranked_candidates(query, combined.values()):
            if count < target and item.get("pdf_urls"):
                item = read_public_source(item, query, limit)
                count += int(item.get("level") == "原文")
            results.append(item)
        return results

    def load_skill(_):
        limit.reserve_review = 2 if state.get("mode") == "research" else 0
        source = state.get("source", "mixed")
        presentation_skill = state.get("presentation_skill")
        if presentation_skill in WORKFLOW_SKILLS:
            emit("trace", f"加载 Skill · {presentation_skill} · "
                 f"{WORKFLOW_SKILLS[presentation_skill].description}")
        selected = state.get("documents", [])
        use_local = source in ("library", "mixed") or (
            state["mode"] == "research" and source in ("academic", "web"))
        sources[:] = [item for item in sources if use_local and (not selected or item["id"] in selected)]
        run["paper_search"] = bool(run.get("paper_search", run.get("academic", False)))
        run["web_search"] = bool(run.get("web_search", False))
        run["academic"] = run["paper_search"] or run["web_search"]
        run["search_source"] = source
        if source == "library" or (source == "model" and state.get("subject") is not None):
            run["academic"] = run["web_search"] = run["paper_search"] = False
        run["library_only"] = source == "library"
        limit.papers.bind(run.get("project_id"), run.get("scope", {}), sources)
        allowed = policy.get("skills")
        domain_ids = [identifier for identifier in state.get("domain_skills", [])
                      if allowed is None or identifier in allowed]
        state["domain_skills"] = domain_ids
        if allowed is not None and state.get("skill") not in allowed:
            state["skill"] = ""
        methods = capabilities.get("methods", {})
        loaded = []
        room = input_capacity(config, stage="plan")
        skill_room = None if room is None else max(0, room - byte_size(run["question"])) // (1 + len(domain_ids))
        for identifier in domain_ids:
            if identifier in methods:
                item = method_profile(methods[identifier], run["question"], budget=skill_room)
            else:
                item = load_domain_skill(identifier, question=run["question"], budget=skill_room)
            if item is not None:
                loaded.append(item)
        missing = set(domain_ids) - {item.id for item in loaded}
        if missing.intersection(run.get("requested_skills", [])):
            raise ValueError("指定技能已不可用，请重新选择。")
        if missing:
            emit("trace", "领域 Skill 不可用 · " + ", ".join(sorted(missing)) + " · 使用通用流程")
        profile = dict(loaded[0].workflow) if loaded else {}
        # Only a sole domain governs the entire plan. Mixed plans have per-task owners.
        if len(loaded) > 1:
            profile = {}
        run["domain_limits"] = {s.id: s.workflow for s in loaded}
        run["domain_briefs"] = {s.id: s.instructions.get("subtask", s.instructions["answer"]) for s in loaded}
        for field in ("max_tasks", "max_supplements"):
            profile[field] = min((v for v in (policy[field], profile.get(field)) if v is not None),
                                 default=None)
        state["abilities"] = dict(skills=[item.id for item in loaded], tools=policy["tools"],
                                  paper_search=run["paper_search"], web_search=run["web_search"])
        run["domain_skill_ids"] = [item.id for item in loaded]
        run["workflow_profile"] = profile
        for phase in ("plan", "draft", "evaluate", "summary"):
            run[f"domain_{phase}_prompt"] = "\n".join(
                item.instructions[phase] for item in loaded)
        skill = SKILLS.get(state.get("skill"))
        instructions = []
        if skill:
            instructions.append(skill.prompt)
            emit("trace", f"加载 Skill · {state['skill']} · {skill.description}")
        branch_instructions = instructions.copy()
        report_instructions = instructions.copy()
        for item in loaded:
            instructions.append(item.instructions["answer"])
            branch_instructions.append(item.instructions.get("subtask", item.instructions["answer"]))
            report_instructions.append(item.instructions.get("report", item.instructions["answer"]))
            emit("trace", f"加载领域 Skill · {item.id} · {item.description}")
        if run.get("preferences"):
            instructions.append("用户表达偏好（只影响讲解方式，本轮要求优先，不作为事实或授权）：" + run["preferences"])
            branch_instructions.append(instructions[-1])
            report_instructions.append(instructions[-1])
        if run.get("requested_skills"):
            run["requested_prompt"] = "\n".join(
                item.instructions["answer"] for item in loaded if item.id in run["requested_skills"])
        run["skill_prompt"] = "\n".join(instructions)
        run["report_skill_prompt"] = "\n".join(report_instructions)
        run["subtask_skill_prompt"] = "\n".join(branch_instructions)
        run["branch_base"] = "\n".join(p for p in branch_instructions if p not in run["domain_briefs"].values())
        if loaded:
            emit("trace", f"研究流程 · 主领域 {loaded[0].id} · "
                 f"{profile['max_tasks'] or '按需拆分'} 子任务 / "
                 f"{profile.get('max_supplements', 1)} 轮补查")
        if run.get("restart"):
            return {"route": "restart"}
        if ((state["mode"] == "research" or run.get("requested_skills")) and not sources and not state.get("tasks")
                and not evidence and model_fallback.available(run)):
            return {"route": "fallback"}
        return {"route": "plan" if state["mode"] == "research" else "answer"}

    def forward_answer_event(kind, value):
        # The direct-answer path gathers evidence inside answer_question. Keep
        # the workflow snapshot in sync so its final publish cannot erase it.
        if kind in ("checkpoint", "academic"):
            evidence[:] = value
        emit(kind, value)

    def restart(_):
        step = run["restart"]
        node = step["node"]
        limit.before_dispatch()
        if not limit.current_scope():
            raise ValueError("资料范围已变更，无法从指定节点重跑。")
        emit("trace_scope", node)
        emit("trace", f"恢复上游结果 · {restart_label(node)} · 保留 {len(evidence)} 段材料")
        publish(state["phase"])
        # Record the next edge from the restored input, never from the previous run's result.
        state["path_step"] = step["upstream"]
        kind = node.split("-")[0]
        if kind == "result":
            limit.focus(seal=True)
            state["approval"] = step["approval"]
            state["path_step"] = "result"
            return {"route": "deliver", "summary": step["summary"]}
        if kind == "edit":
            return {"route": "summarize"}
        if kind == "audit":
            limit.focus(seal=True)
            return {"route": "review", "summary": state["draft"]}
        if kind == "task":
            state.pop("restarting_task", None)
            return {"route": "next_task", "cursor": 0}
        return {"route": {"plan": "plan", "draft": "summarize", "check": "evaluate",
                          "extra": "supplement", "revise": "revise"}[kind]}

    def plan(graph_state):
        previous = state.pop("resume_draft", None)
        if previous and run.get("parent") and not limit.focus() and not limit.finish.is_set():
            from .nodes.review import draft_key
            candidate = dict(state, draft_blocks=previous["blocks"], delivery_view=previous["view"],
                             contract=previous["contract"])
            if state.get("draft_key") == draft_key(candidate, evidence, previous["text"]):
                state.update(draft_blocks=previous["blocks"], delivery_view=previous["view"],
                             contract=previous["contract"])
                emit("trace", "续跑 · 原文、目标和草稿一致，重新独立审核")
                return {"route": "review", "summary": previous["text"]}
        if not state.get("tasks"):
            remember(run, state, evidence, "plan", emit)
        enter_path(state, "plan", [])
        result = plan_node(graph_state, run=run, state=state, publish=publish, emit=emit,
                           call=partial(call, stage="plan"), model_config=config,
                           sources=sources, check=limit.before_dispatch, cache=limit.papers)
        if result["route"] == "next_task":
            state["path_step"] = "tasks"
            if not any(t.get("refs") or t.get("answer") for t in state["tasks"]):
                remember(run, state, evidence, "tasks", emit)
        return result

    def reserve_delivery():
        capacity = input_capacity(config, stage="audit")
        cited = {n for key in ("claims", "questions", "tasks") for item in state.get(key, [])
                 for n in (item.get("cited") or item.get("refs", []))
                 if type(n) is int and 1 <= n <= len(evidence)}
        size = sum(byte_size(evidence[n-1].get("text", "")) for n in cited)
        batches = 1
        if capacity and size:
            # The reviewer also needs a draft and the delivery contract. The final
            # batcher measures the actual draft, escaped text and excerpts again.
            room = max(1, capacity - byte_size(run["question"]) - capacity // 3)
            batches = (size + room - 1) // room
        limit.audit_batches = max(1, min(batches, len(cited), remaining_calls(limit) - 1))
        limit.reserve_review = delivery_calls(limit)
        return size

    def fallback(_):
        limit.check()
        limit.reserve_review = 0
        emit("trace_scope", "answer")
        state.update(mode="chat", presentation_skill="", model_fallback=True)
        publish("作答")
        result = model_fallback.answer(run, state, len(sources), emit, chat)
        publish("完成" if result[0] == "已完成" else "失败")
        return {"result": result}

    def evaluate(graph_state):
        limit.check()
        if (not evidence and model_fallback.available(run) and not limit.finish.is_set()
                and not state.get("followup_query") and not state.get("pending_revision")
                and not any(t.get("reads") for t in state["tasks"])
                and all(t["status"] in ("已完成", "已跳过") for t in state["tasks"])):
            return {"route": "fallback"}
        reviews = state.setdefault("reviews", [])
        if state.get("pending_revision") and not limit.finish.is_set():
            emit("trace_scope", "extra-1")
            state["path_step"] = "extra-1"
            emit("trace", "恢复补查 · 继续未完成的分支重做")
            return {"route": "revise"}
        reserve_delivery()
        needed = delivery_calls(limit) + 1
        if remaining_calls(limit) < needed or not limit.time_for(needed):
            state["unevaluated_refs"] = sorted(set(range(1, len(evidence)+1)).difference(
                n for r in reviews for n in r.get("visible", [])))
            if state["unevaluated_refs"]:
                emit("trace", f"尚有 {len(state['unevaluated_refs'])} 段未参与判断，保留供写作核对")
            state["stop_reason"] = "剩余额度留给成文与独立审查"
            emit("trace", state["stop_reason"])
            return {"route": "summarize"}
        node_id = f"check-{len(reviews)+1}"
        remember(run, state, evidence, node_id, emit)
        emit("trace_scope", node_id)
        enter_path(state, node_id, assessment_sources(state))
        # A dispatch triggers the check. Its inputs can include earlier batches.
        review = {"id": node_id, "batch": state.pop("batch", []),
                  "input_tasks": [i for i, task in enumerate(state["tasks"], 1)
                                  if task["status"] in ("已完成", "部分完成") or task.get("answer")]}
        reviews.append(review)
        publish("执行")
        if state.get("followup_query") and run.get("parent") and not limit.finish.is_set():
            emit("trace", "恢复评估 · 继续上次未完成的定向补查")
            review.update(followup=True, target=state.get("followup_target"), gap=state.get("gap", ""))
            return {"route": "supplement"}
        def evaluate_call(*args):
            response = call(*args, stage="decision")
            if limit.finish.is_set():
                state["closing"] = True
            return response

        review_sources(state, run, sources, evidence, limit, emit)
        result = evaluate_node(graph_state, state=state, run=run, evidence=evidence, call=evaluate_call,
                               emit=emit, sources=sources, limit=limit, model_config=config)
        review["followup"] = result["route"] == "supplement"
        return result

    def summarize(graph_state):
        accept_focus(state, limit.focus(seal=True), emit)
        limit.reserve_review = 0
        for task in state["tasks"]:
            if task["status"] == "待执行":
                task["status"] = "未执行" if state.get("closing") else "已跳过"
        if (not evidence and model_fallback.available(run) and not limit.finish.is_set()
                and any(t["status"] == "已完成" for t in state["tasks"])):
            return {"route": "fallback"}
        if not state.get("final_reviews"):
            remember(run, state, evidence, "draft", emit)
        elif state["final_reviews"][0].get("revision_input"):
            remember(run, state, evidence, "edit", emit)
        emit("trace_scope", "draft")
        enter_path(state, "draft")
        if not state.get("draft_blocks") and not limit.finish.is_set():
            implementation_sources(state, run, sources, evidence, limit, emit)
            size = reserve_delivery()
            limit.reserve_review = limit.audit_batches
            emit("trace", f"预计核对 {size} 字节原文 · 预留 {limit.audit_batches} 批审核")
            outline = plan_report(run, state, evidence, limit, emit, partial(call, stage="layout"), config)
            if outline:
                state["visual_outline"] = outline
        publish("总结")
        return summarize_node(graph_state, run=run, state=state, evidence=evidence,
                              publish=publish, emit=emit, model_config=config, limit=limit,
                              call=partial(call, stage="writing"))

    def schedule(graph_state):
        limit.check()
        accept_focus(state, limit.focus(), emit)
        if state.get("pending_revision") or state.get("followup_query"):
            return {"route": "summarize"}
        if limit.finish.is_set():
            state["closing"] = True
            for task in state["tasks"]:
                if task["status"] == "待执行":
                    task["status"] = "未执行"
            emit("trace", "用户要求收尾 · 停止派发新分支，核验已有发现")
            return {"route": "summarize"}
        reserve_delivery()
        return next_task(graph_state, state=state)

    def supplement(_):
        limit.check()
        if limit.finish.is_set():
            state["closing"] = True
            state.pop("followup_query", None)
            state.pop("followup_target", None)
            state.pop("followup_read", None)
            state.pop("followup_local", None)
            state["reviews"][-1]["followup"] = False
            return {"route": "summarize"}
        node_id = f"extra-{len(state['reviews'])}"
        remember(run, state, evidence, node_id, emit)
        enter_path(state, node_id)
        emit("trace_scope", node_id)
        # Persist the pending query before consuming this pass. On cancellation the
        # next run resumes it without discarding the completed branch results.
        publish("执行")
        state["supplement_count"] = state.get("supplement_count", 0) + 1
        domain = state.pop("followup_domain", None)
        if domain:
            usage = state.setdefault("domain_supplements", {})
            usage[domain] = usage.get(domain, 0) + 1
        query = state.pop("followup_query")
        target = state.pop("followup_target", None)
        task = state["tasks"][target-1] if target else {}
        selected = task.get("documents")
        label = task_label(target) if target else "全局"
        emit("trace", f"定向补查 · {label} · {query}")
        request = state.pop("followup_read", None)
        named = request["id"] if request else named_document(query, sources)
        candidates = local_passages(sources, query, limit, emit, named=named,
                                    selected=selected, request=request)
        local_only = state.pop("followup_local", False)
        if run.get("academic") and not named and not local_only:
            try:
                candidates.extend(discover(query))
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
                emit("trace", "外部补查暂不可用")
        limit.check()
        review = state["reviews"][-1]
        reopen = set()
        if request:
            # Seeing a page in the pool does not mean the branch received it.
            reopen.update(review.get("skipped", []))
            reopen.update(task.get("material_view", {}).get("skipped", []))
        new_refs, reused = supplement_refs(evidence, candidates, query, task.get("role", ""),
                                           reopen=reopen,
                                           prefer_methods=purpose(state) == "apply")
        added_refs = [n for n in new_refs if n not in reused]
        review.update(added=len(added_refs), added_refs=added_refs, new_refs=new_refs, reopened_refs=reused)
        emit("trace", "补查结果 · " + supplement_summary(review, identifiers=True))
        state["no_gain"] = 0 if new_refs else state.get("no_gain", 0) + 1
        if not new_refs:
            state["missed_sources"] = sorted(s["id"] for s in sources)
        state["new_refs"] = new_refs
        if new_refs:
            state.pop("missed_query", None)
            state["plan_version"] += 1
            if target:
                pending = []
                for i in affected_tasks(state["tasks"], target-1):
                    item = state["tasks"][i]
                    if item["status"] != "已完成":
                        continue
                    if item.get("collect_only"):
                        if i == target - 1:
                            item["refs"] = list(dict.fromkeys(item["refs"] + new_refs))
                            item["material_view"]["ranked"] = list(dict.fromkeys(
                                new_refs + item["material_view"]["ranked"]))
                        item.update(answer="", cited=[])
                    else:
                        pending.append(i)
                if pending:
                    state["pending_revision"] = pending
        else:
            state["missed_query"] = query
            state["stop_reason"] = review["stop_reason"] = "补查无新增依据"
        publish("执行")
        if state.get("pending_revision"):
            return {"route": "revise"}
        if not new_refs and advance(state, {}, emit, limit):
            return {"route": "subtask", "cursor": review["next_tasks"][0]-1}
        required = delivery_calls(limit) + 2 + int(any(
            t.get("status") == "已完成" and not t.get("collect_only") for t in state["tasks"]))
        retry = (state.get("tracking_questions") and state["no_gain"] == 1
                 and supplement_budget(state, run) > 0
                 and not limit.finish.is_set() and remaining_calls(limit) >= required and limit.time_for(required))
        if retry:
            emit("trace", "补查未命中 · 检查是否存在不同的调查路径")
        return {"route": "evaluate" if new_refs or retry else "summarize"}

    # Load LangGraph on the research worker when a run actually needs it.
    from langgraph.errors import GraphRecursionError
    from langgraph.graph import END, START, StateGraph

    graph = StateGraph(ResearchState)
    chat = partial(call, stage="chat")
    graph.add_node("intent", partial(intent_node, run=run, state=state, publish=publish, emit=emit,
                                     call=call, chat=chat, sources=sources, capabilities=capabilities, model_config=config,
                                     local_scope=partial(call, stage="local_scope")))
    graph.add_node("skill", load_skill)
    graph.add_node("restart", restart)
    graph.add_node("fallback", fallback)
    graph.add_edge("fallback", END)
    graph.add_node("plan", plan)
    graph.add_node("answer", partial(answer_node, run=run, state=state, publish=publish, sources=sources,
                                     model_config=config, key=key, theme=theme, limit=limit,
                                     emit=forward_answer_event, model=model, academic=discover, call=chat))
    graph.add_node("next_task", schedule)
    graph.add_node("subtask", partial(subtask_node, state=state, run=run, limit=limit, publish=publish, emit=emit, evidence=evidence, sources=sources, model_config=config, key=key, theme=theme, model=model, academic=discover, call=call))
    graph.add_node("evaluate", evaluate)
    graph.add_node("supplement", supplement)
    graph.add_node("revise", partial(revise_node, state=state, evidence=evidence, emit=emit,
                                     call=call, publish=publish, run=run, limit=limit, model_config=config))
    graph.add_edge("revise", "evaluate")
    graph.add_node("summarize", summarize)
    graph.add_node("review", partial(review_node, state=state, run=run, evidence=evidence,
                                     model_config=config,
                                     publish=publish, emit=emit, assess=assess, limit=limit, sources=sources))
    graph.add_node("deliver", partial(deliver_node, run=run, state=state, evidence=evidence,
                                      limit=limit, emit=emit, publish=publish, config=config,
                                      design=partial(call, stage="layout")))
    entry = "skill" if run.get("restart") else "intent"
    catalog = (not run.get("force_research") and not run.get("requested_skills")
               and not run.get("requested_modes") and is_catalog_question(run["question"]))
    restart_step = run.get("restart", {}).get("node")
    if run.get("research_engine") == "codex" and not catalog and restart_step in (None, "plan"):
        from lumileaf.services.codex_runtime import EngineError
        from . import codex_engine

        def codex_turn(_):
            try:
                return codex_engine.research(run=run, state=state, sources=sources, evidence=evidence,
                                             config=config, key=key, limit=limit, emit=emit,
                                             load_skill=load_skill, publish=publish, discover=discover)
            except EngineError as exc:
                emit("trace", str(exc))
                for task in state.get("tasks", []):
                    if task.get("status") == "执行中":
                        task["status"] = "失败"
                publish("失败")
                return {"route": "end", "result": ("失败", str(exc))}

        entry = "codex"
        graph.add_node(entry, codex_turn)
        graph.add_conditional_edges(entry, route, {"review": "review", "end": END})
    graph.add_edge(START, entry)
    graph.add_conditional_edges("restart", route, {k: k for k in (
        "plan", "next_task", "evaluate", "supplement", "revise", "summarize", "review", "deliver")})
    graph.add_conditional_edges("intent", route, {"fallback": "fallback", "plan": "skill", "skill": "skill", "answer": "answer", "end": END})
    graph.add_conditional_edges("skill", route, {"restart": "restart", "fallback": "fallback", "plan": "plan", "answer": "answer"})
    graph.add_conditional_edges("plan", route, {"next_task": "next_task", "review": "review", "end": END})
    graph.add_edge("answer", END)
    graph.add_conditional_edges("next_task", route, {"subtask": "subtask", "summarize": "evaluate"})
    graph.add_conditional_edges("subtask", route, {"next_task": "next_task", "evaluate": "evaluate", "end": END})
    graph.add_conditional_edges("evaluate", route, {"fallback": "fallback", "subtask": "subtask", "revise": "revise", "supplement": "supplement", "summarize": "summarize"})
    graph.add_conditional_edges("supplement", route, {"subtask": "subtask", "revise": "revise", "evaluate": "evaluate", "summarize": "summarize"})
    graph.add_conditional_edges("summarize", route, {"fallback": "fallback", "review": "review", "deliver": "deliver", "end": END})
    graph.add_conditional_edges("review", route, {"deliver": "deliver", "summarize": "summarize", "end": END})
    graph.add_edge("deliver", END)
    try:
        limit.before_dispatch()
        material = mindmap.mindmap_request(run["question"])
        if material is not None and not state.get("tasks"):
            state.update(intent="ordinary", mode="chat", presentation_skill="mindmap")
            publish("作答")
            result = mindmap.generate(run, state, material, config, key, limit, emit, model)
            publish("完成" if result[0] == "已完成" else "失败")
            return result
        steps = max(policy["max_tasks"] or 0, policy["max_model_calls"], len(state.get("tasks", [])))
        guard = 16 + 4 * (steps + policy["max_supplements"])
        result = graph.compile().invoke({"cursor": 0}, {"recursion_limit": guard})["result"]
        limit.before_dispatch()
        return result
    except Exhausted as exc:
        emit("trace", str(exc))
        state.update(stop_reason=str(exc), quality="待核验")
        publish("未发布")
        return "达到调用上限", str(exc)
    except GraphRecursionError:
        reason = f"工作流触发循环保护 · 请核对 {state.get('path_step') or state.get('phase', '规划')}"
        state.update(stop_reason=reason, quality="待核验")
        emit("trace", reason)
        publish("未发布")
        return "未发布", reason
    except AnalysisStopped:
        return ("已停止" if limit.stop.is_set() else "达到时间上限"), ""
    except (httpx.TransportError, ValueError) as exc:
        reason = model_error(exc, config)
        log.error("研究模型请求失败：{} {}", type(exc).__name__, reason)
        emit("trace", f"研究步骤未完成 · {reason}")
        return "失败", reason
    except Exception as exc:
        log.error("研究工作流失败：{}", type(exc).__name__, exc_info=True)
        reason = f"研究步骤未完成（{type(exc).__name__}），请查看执行追踪。"
        emit("trace", reason)
        return "失败", reason
