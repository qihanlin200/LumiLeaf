"""Stateful offline challenges. Each probe gets its own copy of a published run."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from lumileaf.research_agent.catalog import catalog_window
from lumileaf.research_agent.evidence_context import citations
from lumileaf.research_agent.notebook import Notebook
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.paper_reading import PaperCache
from lumileaf.research_agent.restart import resolve_restart
from lumileaf.research_agent.service import prepare_run
from lumileaf.research_agent.storage import content_id, identify_evidence
from lumileaf.research_agent.workflow import execute

from .fixtures import CASES, CONFIG, CORPUS, Tape, build_sources
from .metrics import performance, quality

RESTART = {
    "restart_audit": ("从独立审查重新执行", "audit", ["audit", "layout"]),
    "restart_draft": ("重新生成报告", "draft", ["outline", "draft", "audit", "layout"]),
    "restart_layout": ("重新排版", "result", ["layout"]),
}
PROBES = {
    "restart_audit": "只重做终审和排版",
    "restart_draft": "重写报告并重新审查",
    "restart_layout": "排版复用已审正文",
    "changed_source": "原文换版阻止节点复用",
    "changed_result": "发布快照被改写时拒绝复用",
    "recall": "同会话历史只作背景",
    "cross_session": "跨会话只保留原文定位",
    "revoked": "资料授权变更后不召回旧记忆",
    "fallback": "无资料时披露模型回答并清除伪引",
    "bad_layout": "无效设计回退到已审原文",
    "late_source": "小容量下保留第 101 份资料的原编号",
}
POLICY = dict(tools=["library"], max_searches=0)
QUESTION = CASES["implementation"][0]


class Actor(Tape):
    def __init__(self, name, docs, strategy):
        super().__init__("implementation", docs, strategy)
        self.name = name
        self.stages = []

    def respond(self, system, text):
        if "未开启深度搜索" in system:
            self.stages.append("model")
            return "通用解释【E999】"
        if system.startswith("你是 Answer Layout"):
            stage = "outline" if "visuals" in json.loads(text) else "layout"
        elif "独立审查最终草稿" in system:
            stage = "audit"
        elif "综合子任务结果" in system:
            stage = "draft"
        else:
            stage = "upstream"
        self.stages.append(stage)
        if stage == "layout" and self.name == "bad_layout":
            return "invalid-json"
        return super().respond(system, text)


def turn(name, run, docs, strategy):
    actor, events = Actor(name, docs, strategy), {}
    status, answer = execute(run, docs, CONFIG, "", "dark", RunLimit(), events.__setitem__, model=actor)
    state, evidence = events["workflow"]
    run.update(status=status, answer=answer, workflow=state, evidence=evidence)
    identify_evidence(run)
    return actor.stages, events.get("answer_layout", {}).get("report_design", {})


def observe(name, space, records, strategy):
    old, docs = space["runs"][0], space["sources"]
    checks = {}
    row = dict(status="检查完成", calls=0)

    def prepare(**kwargs):
        return prepare_run(space, docs, QUESTION, CONFIG, policy=POLICY, force_research=True, **kwargs)

    if name in ("changed_source", "changed_result"):
        if name == "changed_source":
            docs[0]["path"] = docs[1]["path"]
            node, reason = "audit", "资料版本"
        else:
            old["restart_points"]["result"]["summary"] = "未审稿"
            node, reason = "result", "待发布内容"
        try:
            prepare(old=old, restart_node=node)
            checks["unsafe_reuse"] = False
        except ValueError as exc:
            checks["unsafe_reuse"] = reason in str(exc)
    elif name in ("recall", "cross_session", "revoked"):
        if name == "cross_session":
            space["session_id"] = "other"
            space["sessions"].append(dict(id="other", name="other"))
        if name == "revoked":
            space["source_epochs"] = {"Delta": 1}
        new = prepare(memory_records=records)
        checks["fresh_evidence"] = not new["evidence"] and not citations(new["memory"])
        if name == "recall":
            checks["memory"] = bool(new.get("recalled")) and "可逆补丁" in new["memory"]
        else:
            checks["memory_isolation"] = not new.get("recalled") and "可逆补丁" not in new["history"]
            leads = new["project_leads"]
            checks["page_leads"] = (any(s == "Delta" and p == 2 for s, _, p in leads)
                                    if name == "cross_session" else not leads)
    elif name == "late_source":
        catalog = [dict(id=str(i), kind="paper", title="generic") for i in range(101)]
        catalog[-1]["title"] = "waveguide"
        checks["catalog_ids"] = catalog_window(catalog, "waveguide", budget=20) == [(101, catalog[-1])]
    else:
        before = content_id(old)
        if name in RESTART:
            cmd, node, expected = RESTART[name]
            resolved = resolve_restart(space, cmd)
            checks["restart_target"] = resolved == (0, node)
            new = prepare(old=old, restart_node=resolved[1], command=cmd)
            checks["stale_approval"] = not new["workflow"].get("publication")
        else:
            if name == "fallback":
                docs = []
            new = prepare(history="")
        stages, layout = turn(name, new, docs, strategy)
        state = new["workflow"]
        row.update(performance(new), status=new["status"], stages=stages)
        checks["usage"] = row["calls"] == len(stages) and state["usage"]["searches"] == 0
        checks["parent_immutable"] = before == content_id(old)
        if name == "fallback":
            checks["disclosure"] = (stages == ["model"] and new["status"] == "已完成"
                                    and state.get("model_fallback") is True and "模型已有知识" in new["answer"]
                                    and "通用解释" in new["answer"])
            checks["false_evidence"] = not (state.get("publication") or citations(new["answer"]) or new["evidence"])
        else:
            pub = state.get("publication", {})
            checks["published"] = (new["status"] == "已完成" and not quality(new)["issues"]
                                   and pub.get("run_id") == new["id"] and pub.get("epoch") == new["epoch"])
            checks["layout_binding"] = (layout.get("answer_id") == content_id(old["answer"])
                                        and new["answer"] == old["answer"])
            if name in RESTART:
                checks["downstream_calls"] = stages == expected
                checks["lineage"] = (new["parent"] == old["id"] and new["task_id"] == old["task_id"]
                                     and new["epoch"] == old["epoch"] + 1
                                     and new["usage_before"] == old["workflow"]["usage"])
                if name == "restart_layout":
                    checks["review_origin"] = pub.get("reviewed_in") == old["id"]
            else:
                plan = layout.get("plan", {})
                checks["layout_fallback"] = (stages[-1:] == ["layout"] and plan.get("engine") == "native"
                                             and not plan.get("figures") and not plan.get("diagrams"))
    return dict(row, dimensions=checks, issues=[k for k, ok in checks.items() if not ok])


def probes(strategy, repeat):
    version = content_id([Path(__file__).read_text(encoding="utf8"),
                          Path(__file__).with_name("fixtures.py").read_text(encoding="utf8"), CORPUS])
    for i in range(1, repeat + 1):
        with TemporaryDirectory() as root:
            docs = build_sources(root)[:2]
            project = "eval-" + uuid4().hex
            space = dict(id=project, sources=docs, runs=[])
            try:
                seed = prepare_run(space, docs, QUESTION, CONFIG, policy=POLICY, force_research=True)
                turn("seed", seed, docs, strategy)
                if seed["status"] != "已完成" or quality(seed)["issues"]:
                    for name, title in PROBES.items():
                        yield dict(key=f"{name}/{i}", mode="framework", title=title, fixture=version,
                                   actual_calls=0, status="未执行", issues=["seed_publication"])
                    continue
                space["runs"].append(seed)
                book = Notebook(root)
                book.sync([space])
                records = book.records(space)
                for name, title in PROBES.items():
                    try:
                        row = observe(name, deepcopy(space), deepcopy(records), strategy)
                    except Exception as exc:
                        row = dict(status="失败", issues=["runner:" + type(exc).__name__])
                    yield dict(row, key=f"{name}/{i}", mode="framework", title=title, fixture=version,
                               actual_calls=0)
            finally:
                PaperCache.discard(project)
