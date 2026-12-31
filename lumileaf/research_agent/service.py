"""Prepare bounded runs and route immutable events to their owning project."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from lumileaf.services.analysis import AnalysisStopped
from .catalog import is_catalog_question
from .capabilities import TURN_MODES
from .conversation import recent_messages
from .context_capacity import optional_room
from .mindmap import mindmap_request
from .memory import history_sources, project_leads, validate_history, versions
from .notebook import activate, match_records
from .search_intent import requests_deep_search
from .search_provenance import asks_about_search, previous_search
from .storage import content_id, ensure_session, format_history, identify_evidence, session_memory
from .policy import resolve, permitted_sources, PAPER_MCP, WEB_MCP
from .workflow import execute


def snapshot(sources, config, paper_search, web_search, engine, *, metadata_only=False):
    versions = []
    for source in sources:
        if metadata_only:
            # A directory listing doesn't read or establish a version of the body.
            version = None
        elif source["kind"] == "paper":
            digest = sha256()
            try:
                with Path(source["path"]).open("rb") as stream:
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                version = digest.hexdigest()
            except OSError:
                version = None
        else:
            version = content_id(source.get("text", ""))
        versions.append(dict(source_id=source["id"], source_version_id=version))
    return dict(sources=versions, paper_search=paper_search, web_search=web_search,
                search_engine=engine, model_config=content_id({k: v for k, v in config.items() if not callable(v)}))


def resume_policy(old):
    """Translate the two original per-turn switches before intersecting with today's permissions."""
    if not old:
        return {}
    policy = old.get("policy", {})
    if "skills" not in policy or old.get("requested_modes"):
        return policy
    skills = set(policy["skills"])
    if old.get("force_research"):
        skills.add("research_mode")
    if old.get("paper_search") or old.get("web_search") or old.get("academic"):
        skills.add("deep_search")
    return dict(policy, skills=sorted(skills))


def turn_request(question, requested_skills=(), *, old=None, restart_node=None):
    """Resolve the same requested channels before desktop authorization and run preparation."""
    if old:
        requested = [*old.get("requested_modes", ()), *old.get("requested_skills", ())]
        paper = old.get("paper_search", old.get("academic", False))
        web = old.get("web_search", False)
        # Retry an early routing failure using the original question. Never widen an
        # existing search grant or change the scope of a resumed plan.
        if (restart_node or old.get("status") != "失败" or (old.get("workflow") or {}).get("tasks")
                or "deep_search" in requested or old.get("deep_search_enabled") or paper or web):
            return requested, paper, web
        question = old["question"]
    else:
        requested = list(requested_skills)
    if (not {"library_qa", "deep_search", "mindmap"}.intersection(requested)
            and requests_deep_search(question) and mindmap_request(question) is None):
        requested.append("deep_search")
    deep = "deep_search" in requested
    return requested, deep, deep


def prepare_run(space, sources, question, config, *, old=None, history=None,
                paper_search=False, web_search=False, engine="bing", policy=None, turn_policy=None,
                preferences="", force_research=False, defer_versions=False, capability_version=None,
                memory_records=None, restart_node=None, command="", requested_skills=(), mention_text=""):
    session_id = ensure_session(space)
    if old and (old.get("project_id", space["id"]) != space["id"]
                or old.get("session_id", "default") != session_id):
        raise ValueError("不能跨会话续跑研究")
    # Keep the original policy hash for callers that do not use the capability library.
    previous = resume_policy(old) if capability_version else (old or {}).get("policy", {})
    policy = resolve({} if policy is None else policy, space.get("research_policy", {}),
                     {} if turn_policy is None else turn_policy, previous)
    sources = permitted_sources(sources, policy)
    requested_skills, paper, web = turn_request(question, requested_skills, old=old, restart_node=restart_node)
    if old:
        force_research = old.get("force_research", False)
        mention_text = old.get("mention_text", "")
    if requested_skills and not set(requested_skills).issubset(policy.get("skills", requested_skills)):
        raise ValueError("指定技能已停用或超出当前权限，请重新选择。")
    # A route is not an instruction to load into the model's domain skill prompt.
    modes = [name for name in TURN_MODES if name in requested_skills]
    requested_skills = [name for name in requested_skills if name not in TURN_MODES]
    force_research = force_research or "research_mode" in modes
    if "deep_search" in modes:
        paper_search, web_search = paper, web
    deep_search_enabled = bool(paper_search or web_search)
    paper_search = paper_search and bool((PAPER_MCP | {"crossref"}).intersection(policy["tools"]))
    web_search = web_search and bool((WEB_MCP | {"web", "openapi"}).intersection(policy["tools"]))
    if "deep_search" in modes and not (paper_search or web_search):
        raise ValueError("深度搜索没有可用的检索服务，请检查能力库和课题授权。")
    # A legacy run without a capability snapshot predates the mode switches.
    allowed_modes = policy.get("skills", TURN_MODES) if capability_version else TURN_MODES
    if force_research and "research_mode" not in allowed_modes:
        raise ValueError("研究模式已停用或超出当前权限。")
    if deep_search_enabled and "deep_search" not in allowed_modes:
        raise ValueError("深度搜索已停用或超出当前权限。")
    if restart_node:
        if not old:
            raise ValueError("缺少原任务。")
        if old.get("research_engine") == "codex" and restart_node not in ("audit", "edit", "result", "plan"):
            raise ValueError("Codex 独立执行取证和写作，请从制定计划或独立审查重新执行。")
        if not old.get("scope"):
            raise ValueError("旧任务没有可核对的资料快照，请重新发起研究。")
        history = old.get("history", "")
    material = mindmap_request(question)
    if material is not None:
        force_research = paper_search = web_search = False
    # A retry needs content hashes now to decide whether checkpoints are valid.
    # New desktop turns wait for a source-consuming route on the worker.
    deferred = defer_versions and not old and bool(sources)
    catalog = not modes and not requested_skills and not force_research and is_catalog_question(question)
    scope = snapshot(sources, config, paper_search, web_search, engine, metadata_only=deferred or catalog)
    if modes:
        scope["requested_modes"] = modes
    if requested_skills:
        scope["requested_skills"] = list(requested_skills)
    if deferred:
        scope["deferred"] = True
    if force_research:
        scope["force_research"] = True
    epochs = space.get("source_epochs", {})
    if epochs:
        scope["epochs"] = {s["id"]: epochs[s["id"]] for s in sources if s["id"] in epochs}
    conversation, memory, bindings, leads = [], "", [], []
    candidates = []
    search_record = None
    if material:
        history = ""
    if history is None:
        runs = space.get("runs", [])
        end = next((i for i, item in enumerate(runs) if old and item["id"] == old["id"]), len(runs))
        if (material is None and not (force_research or modes or requested_skills or deep_search_enabled)
                and asks_about_search(question)):
            search_record = previous_search(space, runs[:end], {s["id"] for s in sources})
            history = ""
    if history is None:
        memory = session_memory(space) if material is None else ""
        allowed = {s["id"] for s in sources}
        conversation = recent_messages(space, runs[:end], allowed, bindings=bindings, budget=optional_room(config, question, history=True),
                                       live=None if deferred else versions(scope),
                                       for_map=material == "", report_only=material == "" and "报告" in question)
        if material is None and sources and not catalog:
            leads = project_leads(space, runs[:end], allowed, question)
            if memory_records:
                candidates, pages = match_records(space, runs[:end], memory_records, question, allowed)
                leads = list(dict.fromkeys(pages + leads))
        history = format_history(memory, conversation)
    scope["history_sources"] = history_sources(bindings)
    if restart_node:
        scope["history_sources"] = old["scope"].get("history_sources", [])
        conversation = deepcopy(old.get("conversation", []))
        memory = old.get("memory", "")
        leads = deepcopy(old.get("project_leads", []))
    scope["policy"] = content_id(policy)
    if capability_version:
        scope["capabilities"] = capability_version
    scope["context"] = content_id([session_id, history, preferences])
    context = dict(scope=scope, conversation=conversation, history=history, memory=memory,
                   session_id=session_id, preferences=preferences)
    if search_record is not None:
        context["_search_record"] = search_record
        scope["history_sources"] = sorted(search_record.get("versions", {}))
    if "research_mode" not in allowed_modes:
        context["research_disabled"] = True
    if requested_skills or modes:
        context["mention_text"] = mention_text
    if modes:
        context["requested_modes"] = modes
    if requested_skills:
        context["requested_skills"] = requested_skills
    if candidates:
        if deferred:
            context["_pending_recall"] = candidates
        else:
            activate(context, candidates, budget=optional_room(config, question, occupied=history))
    plan = old.get("plan", "") if old else ""
    reuse = bool(old and old.get("question") == question and old.get("scope") == scope
                 and all(item["source_version_id"] for item in scope["sources"]))
    if restart_node and not reuse:
        raise ValueError("资料版本、模型、授权或原始请求已变化，无法安全复用指定节点。请重新发起研究。")
    workflow = deepcopy(old.get("workflow")) if reuse and not restart_node else None
    workflow = workflow or {"phase": "规划", "tasks": []}
    from .nodes.review import draft_key
    draft = workflow.get("draft")
    workflow.pop("resume_draft", None)
    if (reuse and draft and workflow.get("draft_blocks") and workflow.get("delivery_view")
            and not workflow.get("publication")
            and not workflow.get("revision_history") and not workflow.get("review_read")
            and not workflow.get("pending_revision") and not workflow.get("followup_query")
            and all(t.get("status") == "已完成" for t in workflow["tasks"])
            and workflow.get("draft_key") == draft_key(workflow, old["evidence"], draft)):
        workflow["resume_draft"] = dict(text=draft, blocks=workflow["draft_blocks"],
                                         view=workflow["delivery_view"], contract=workflow.get("contract"))
    for field in ("publication", "approval", "final_reviews", "draft", "mindmap", "review_feedback",
                  "withheld", "closing", "active_revisions", "path_transitions", "issue_ledger",
                  "draft_blocks", "solutions", "writing_view", "visual_outline", "rewrite_article", "revision_history",
                  "stalled_reviews", "contract", "review_read", "revision_count"):
        workflow.pop(field, None)
    if workflow["tasks"]:
        workflow["phase"] = "执行"
        if workflow.get("pending_revision"):
            review = workflow["reviews"][-1]
            workflow["reviews"] = [dict(review, id="check-1", reused_from=old["id"])]
        else:
            workflow.pop("reviews", None)
        for field in ("quality", "delivery_view", "stop_reason"):
            workflow.pop(field, None)
        workflow.pop("path_step", None)
        for task in workflow["tasks"]:
            if task["status"] == "已完成":
                task["reused_from"] = old["id"]
            elif task["status"] != "已跳过":
                task["status"] = "待执行"
    run_id = uuid4().hex
    task_id = old.get("task_id", old["id"]) if old else run_id
    related = [r for r in space.get("runs", []) if r.get("task_id", r["id"]) == task_id]
    latest = related[-1] if related else old
    if latest and old and latest["id"] != old["id"]:
        raise ValueError("该任务已有后续运行，请从最新记录续跑")
    run = dict(
        **context, force_research=force_research, research_engine=config.get("research_engine", "native"),
        history_versions=bindings if deferred and any(bindings) else [], project_leads=leads,
        policy=policy, epoch=latest.get("epoch", 1)+1 if latest else 1,
        usage_before=deepcopy(((latest or {}).get("workflow") or {}).get("usage",
                              (latest or {}).get("usage_before", {}))),
        id=run_id, project_id=space["id"], task_id=task_id,
        workflow=workflow, question=question, plan=plan,
        query=f"{question}\n{plan}", sources=[item["id"] for item in sources],
        status="运行中", answer="", trace=[], parent=old["id"] if old else None,
        evidence=deepcopy(old["evidence"]) if reuse else [],
        scanned=old["scanned"] if reuse else 0, academic=paper_search or web_search,
        paper_search=paper_search, web_search=web_search, search_engine=engine,
        deep_search_enabled=deep_search_enabled,
        academic_done=bool(reuse and old.get("academic_done")),
    )
    if restart_node:
        from .restart import restore
        return restore(run, old, restart_node, command)
    return run


def execute_run(run, sources, config, key, theme, limit, emit, *, include_model_details=False):
    sequence = 0
    node_id = run.get("restart", {}).get("node", "plan")
    anchors = {}

    def freeze_versions():
        scope = run.get("scope", {})
        if not scope.get("deferred"):
            return
        limit.before_dispatch()
        allowed = permitted_sources(sources, run["policy"])
        scope["sources"] = snapshot(allowed, config, scope["paper_search"], scope["web_search"],
                                    scope["search_engine"])["sources"]
        scope.pop("deferred")
        validate_history(run)
        forward("source_versions", scope)

    def forward(kind, value):
        nonlocal sequence, node_id
        if kind == "trace_scope":
            node_id = value
            return
        # Only the local trace viewer opts into model messages. Exports remain metadata-only.
        if kind == "trace_model" and not include_model_details:
            return
        if kind == "workflow":
            run["workflow"], run["evidence"] = deepcopy(value)
            if run["workflow"].get("mode") in ("lookup", "research"):
                freeze_versions()
            identify_evidence(run)
            value = (run["workflow"], run["evidence"])
        elif kind in ("checkpoint", "academic"):
            run["evidence"] = deepcopy(value)
            identify_evidence(run)
            value = run["evidence"]
        sequence += 1
        if kind == "trace":
            anchors[node_id] = sequence
        emit("run_event", dict(project_id=run["project_id"], run_id=run["id"],
                               session_id=run.get("session_id"), task_id=run["task_id"], epoch=run.get("epoch", 1),
                               sequence=sequence, node_id=node_id, trace_sequence=anchors.get(node_id), kind=kind, value=deepcopy(value)))

    def current_scope():
        scope = run.get("scope")
        if not scope:
            return True
        allowed = permitted_sources(sources, run["policy"])
        latest = snapshot(allowed, config, scope["paper_search"], scope["web_search"], scope["search_engine"])
        return latest["sources"] == scope["sources"] and latest["model_config"] == scope["model_config"]

    if limit is not None:
        limit.current_scope = current_scope
    try:
        pending = run.pop("_pending_recall", [])
        if "_search_record" in run:
            freeze_versions()
        if (pending or run.get("history_versions")) and (
                run.get("requested_modes") or run.get("requested_skills") or run.get("force_research")
                or not is_catalog_question(run["question"])):
            freeze_versions()
        if pending:
            activate(run, pending, budget=optional_room(config, run["question"], occupied=run.get("history", "")))
            if run.get("recalled"):
                forward("memory_recall", {key: run[key] for key in ("scope", "memory", "history", "recalled")})
        if run.get("recalled"):
            forward("trace", "记忆召回 · " + "、".join(
                f"{m['kind']}（{m['run'][:8]}）" for m in run["recalled"]))
        result = execute(run, sources, config, key, theme, limit, forward)
    except AnalysisStopped:
        result = ("已停止" if limit.stop.is_set() else "达到时间上限"), ""
    forward("done", result)
