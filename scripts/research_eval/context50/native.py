"""Run LumiLeaf on a prepared Context50 corpus. Only 'run --live' opens the keyring."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import mean
from uuid import uuid4

from lumileaf.research_agent import capabilities
from lumileaf.research_agent.citation_format import CITATION
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.paper_reading import PaperCache
from lumileaf.research_agent.policy import policy_guard, read_policy, resolve
from lumileaf.research_agent.service import execute_run, prepare_run
from lumileaf.research_agent.storage import content_id
from ..metrics import performance, quality
from ..report import revision
from . import DOCS, INDEX, check, fingerprint, load, require, save, sha
from .live import validate
from .score import REF, evaluate

# These three cases have already informed manual calibration of Context50.
PILOT = {"A1", "C2", "E1"}
VERSIONS = {f"P{i:02}": doc["sha256"] for i, doc in enumerate(DOCS, 1)}
SCOPE = "\n\n仅依据本地提供的 18 篇 PDF，用中文回答。区分原文、推导与建议，证据不足时说明缺口。"


def questions(ids):
    return {cid: INDEX[cid]["question"] + SCOPE for cid in ids}


def preflight(batch, ids=None):
    check()
    frozen = validate(batch)
    ids = ids or frozen["cases"]
    require(len(set(ids)) == len(ids) and set(ids) <= set(frozen["cases"]), "题号重复或不在原批次中")
    docs = []
    for code, doc in zip(VERSIONS, DOCS):
        path = batch/"materials"/(code+".pdf")
        require(not path.is_symlink() and sha(path) == frozen["files"][path.name] == doc["sha256"],
                code + " 原文不匹配")
        docs.append(dict(id=code, title=doc["title"], kind="paper", path=str(path.resolve())))
    return ids, docs


def diagnostics(run):
    """Only emit validator messages and counters, never the draft or model feedback."""
    state = run["workflow"]
    audit = (state.get("final_reviews") or [{}])[-1]
    review = {k: audit[k] for k in ("model_verdict", "verdict", "failure", "normalized",
                                    "protocol", "local_corrections", "invalid_blocks", "unsupported_goals") if k in audit}
    if audit:
        review.update(batches=len(audit.get("batches", [])), visible=len(audit.get("visible", [])),
                      skipped=len(audit.get("skipped", [])), issues=len(audit.get("issues", [])))
    if audit.get("correction"):
        review["correction"] = {k: audit["correction"][k] for k in ("kind", "trigger", "status", "support", "blocks")
                                if k in audit["correction"]}
        # Make the digest stable across JSON's conversion of integer object keys.
        if "support" in review["correction"]:
            review["correction"]["support"] = {str(n): item for n, item in audit["correction"]["support"].items()}
    failure = None
    if run["status"] not in ("已完成", "部分完成"):
        cause = state.get("withheld") or audit.get("error") or state.get("stop_reason")
        if not cause and run["status"] == "未发布":
            cause = run.get("answer")
        failure = dict(stage=state.get("path_step") or state.get("phase"),
                       category=audit.get("failure") or run["status"],
                       reason=" ".join(str(cause or run["status"]).split())[:500])
    ratios = []
    for n, row in enumerate(run.get("evidence", []), 1):
        if row.get("ratio_role") and row.get("id") in VERSIONS and type(row.get("page")) is int:
            ratios.append(dict(ref=n, page=f"{row['id']}:{row['page']+1}", role=row["ratio_role"],
                               decision=any(n in r.get("visible", []) for r in state.get("reviews", [])),
                               writing=n in state.get("writing_view", {}).get("visible", []),
                               audit=n in audit.get("visible", []),
                               draft_cited=n in audit.get("requested", [])))
    return dict(review=review, failure=failure, ratio_trace=ratios)


def receipt(run, layout):
    """Retain page locators and digests, never private prompts, drafts or raw excerpts."""
    state = run["workflow"]
    pub = state.get("publication") or {}
    perf = performance(run)
    checks = quality(run)
    issues = checks["issues"]
    versions = {v["source_id"]: v["source_version_id"] for v in run["scope"]["sources"]}
    if (versions != VERSIONS or state.get("usage", {}).get("searches") != 0
            or run["history"] or run["conversation"] or run["project_leads"]):
        issues.append("scope")
    if pub and (pub.get("run_id") != run["id"] or pub.get("epoch") != run["epoch"]):
        issues.append("run_binding")
    if layout and layout.get("answer_id") != pub.get("answer_id"):
        issues.append("layout_binding")
    if any(item.get("id") not in VERSIONS or item.get("source_version_id") != VERSIONS[item["id"]]
           for item in run["evidence"]):
        issues.append("evidence_scope")
    requests = []
    for r in state.get("timing", {}).get("requests", []):
        item = {k: r[k] for k in ("stage", "start_ms", "elapsed_ms", "first_ms", "failed",
                                   "reasoning_effort") if k in r}
        item.update({k: v for k, v in r.get("usage", {}).items() if k in (
            "prompt_tokens", "completion_tokens", "cached_input_tokens", "reasoning_tokens")})
        requests.append(item)
    stages = Counter(r.get("stage", "unknown") for r in requests)
    # Count transport choices separately from provider-reported cache hits.
    prefix_views = dict(decision=sum(bool(b.get("stable_originals")) for r in state.get("reviews", [])
                                     for b in r.get("batches", [])),
                        writing=bool(state.get("writing_view", {}).get("stable_originals")))
    pages = {}
    for i in checks["citations"]:
        if not 1 <= i <= len(run["evidence"]):
            issues.append("unknown_ref")
            continue
        item = run["evidence"][i-1]
        code, page = item.get("id"), item.get("page")
        if (code not in VERSIONS or item.get("source_version_id") != VERSIONS[code]
                or type(page) is not int or not 0 <= page < DOCS[int(code[1:])-1]["pages"]):
            issues.append("invalid_locator")
            continue
        pages[str(i)] = f"[{code}:{page+1}]"
    return dict(status=run["status"], verdict=pub.get("verdict"), answer_hash=pub.get("answer_id"),
                pages=pages, requests=requests, prefix_views=prefix_views, stage_calls=dict(stages), issues=issues, goal_coverage=checks["goal_coverage"],
                evidence_count=len(run["evidence"]), layout=bool(layout), **diagnostics(run), **perf)


def grade(cid, meta, answer):
    require(not meta["issues"], "、".join(meta["issues"]))
    require((meta["status"], meta["verdict"]) in (("已完成", "PASS"), ("已完成", "REVISED"),
                                                ("部分完成", "LIMITED")), "未发布")
    require(answer.strip() and content_id(answer) == meta["answer_hash"], "发布正文不匹配")
    # Handwritten P labels must never supply page credit. Only convert approved E IDs.
    body = REF.sub("", answer)
    require(meta["pages"] and set(CITATION.findall(body)) == set(meta["pages"]), "引用映射不完整")
    require(all(REF.fullmatch(v) for v in meta["pages"].values()), "引用定位格式错误")
    result = evaluate(INDEX[cid], CITATION.sub(lambda m: meta["pages"][m[1]], body))
    require(not result["invalid"], "引用页越界")
    for item in result["checks"]:
        item.pop("excerpt")
    return result


def runtime(docs):
    from lumileaf.services.identity import DATA_DIR, KEYRING_SERVICE
    from lumileaf.services.lazy import keyring
    from lumileaf.services.profiles import active_profile, normalize_profiles

    config = active_profile(normalize_profiles(load(DATA_DIR/"config.json")))
    project = "benchmark-context50"
    settings = capabilities.runtime_settings(capabilities.load_profiles(DATA_DIR), project, {})
    policy = resolve(read_policy(DATA_DIR, project), dict(tools=["library"], max_searches=0))
    policy = capabilities.authorize_run(settings, policy, docs, False, False, lambda _: False)
    require("library" in policy["tools"] and "local.pdf" in policy["local_tools"] and
            set(policy.get("sources", VERSIONS)) >= VERSIONS.keys(), "当前权限不允许读取全部 PDF")
    guard = capabilities.live_guard(DATA_DIR, project, {}, settings, policy_guard(DATA_DIR, project, policy))
    key = keyring.get_password(KEYRING_SERVICE, config.get("key_account", "api"))
    require(config["model"] and key, "当前模型或密钥不可用")
    return config, key, settings, policy, guard


def run_one(out, cid, docs, runtime_data):
    folder = out/"runs"/cid
    batch_hash = sha(out/"manifest.json")
    if (folder/"result.json").exists():
        prior = read_receipt(folder, cid, batch_hash)
        return prior["status"]
    require(not folder.exists(), cid + " 已启动且未留完整回执，禁止自动重发")
    config, key, settings, policy, guard = runtime_data
    project = "eval-" + uuid4().hex
    run = prepare_run(dict(id=project, runs=[]), docs, questions([cid])[cid], config, history="",
                      force_research=True, policy=policy, capability_version=capabilities.version(settings))
    require({v["source_id"]: v["source_version_id"] for v in run["scope"]["sources"]} == VERSIONS
            and not run["academic"] and run["force_research"] and guard(), "输入或权限变化")
    limit, events = RunLimit(seconds=policy["max_seconds"]), {}
    limit.capabilities, limit.authorized = settings, guard

    def emit(_, event):
        if event["kind"] in ("answer_layout", "done"):
            events[event["kind"]] = event["value"]

    folder.mkdir(parents=True, exist_ok=False)
    started = dict(case=cid, manifest=batch_hash, question=content_id(run["question"]), run=run["id"])
    save(folder/"started.json", started)
    try:
        execute_run(run, docs, config, key, "dark", limit, emit)
        run["status"], run["answer"] = events["done"]
        # Failed attempts can end after the last workflow snapshot.
        run["workflow"].update(timing=limit.timing("end"), usage=limit.allowance.snapshot())
        info = receipt(run, events.get("answer_layout", {}).get("report_design"))
        if run["status"] in ("已完成", "部分完成") and not info["issues"]:
            (folder/"answer.md").write_bytes(run["answer"].encode("utf8"))
        result = dict(**started, **info)
        save(folder/"result.json", dict(result, digest=content_id(result)))
        print(cid, info["status"], "调用", info["calls"], flush=True)
        return info["status"]
    finally:
        PaperCache.discard(project)


def run(out, ids, docs):
    data = runtime(docs)
    config, _, settings, policy, _ = data
    manifest = dict(cases=ids, suite=fingerprint(), questions=content_id(questions(ids)),
                    model=config["model"], profile=content_id(config), policy=content_id(policy),
                    capabilities=capabilities.version(settings), revision=revision())
    if out.exists():
        require(load(out/"manifest.json") == manifest, "批次配置或代码已变化，请使用新目录")
    else:
        out.mkdir(mode=0o700, parents=True)
        save(out/"manifest.json", manifest)
    for cid in ids:
        if run_one(out, cid, docs, data) in ("失败", "已停止"):
            break


def read_receipt(folder, cid, manifest_hash):
    meta = load(folder/"result.json")
    started = load(folder/"started.json")
    require(isinstance(meta, dict) and isinstance(started, dict), "回执格式不匹配")
    checksum = meta.pop("digest", None)
    require(checksum == content_id(meta), "结果回执已变更")
    require(meta["case"] == cid and meta["manifest"] == manifest_hash
            and meta["question"] == content_id(questions([cid])[cid])
            and all(meta[k] == started[k] for k in ("case", "manifest", "question", "run")), "回执不匹配")
    return meta


def read_row(out, cid, manifest_hash):
    folder = out/"runs"/cid
    row = dict(case=cid, category=INDEX[cid]["category"], pilot=cid in PILOT, valid=False)
    try:
        meta = read_receipt(folder, cid, manifest_hash)
        for k in ("status", "verdict", "answer_hash", "pages", "issues", "goal_coverage", "evidence_count",
                  "layout", "calls", "elapsed_ms", "stage_calls", "prompt_tokens", "completion_tokens",
                  "first_chunk_ms", "cache_rate", "supplements", "revisions"):
            row[k] = meta[k]
        for k in ("provider_wall_ms", "cached_input_tokens", "reasoning_tokens", "requests", "prefix_views",
                  "review", "failure", "ratio_trace"):
            if k in meta:
                row[k] = meta[k]
        failure = meta.get("failure") or {}
        require(meta["status"] in ("已完成", "部分完成"),
                " · ".join(filter(None, (failure.get("category"), failure.get("reason")))) or "未发布")
        require(not meta["issues"], "、".join(meta["issues"]))
        row.update(grade(cid, meta, (folder/"answer.md").read_bytes().decode("utf8")))
        row["valid"] = True
    except (OSError, KeyError, TypeError, ValueError) as exc:
        row["error"] = str(exc) if isinstance(exc, ValueError) else "回执或正文缺失"
    return row


def summarize(rows):
    valid = [r for r in rows if r["valid"]]
    # Include unsuccessful attempts in resource metrics, excluding genuinely missing readings.
    def avg(key):
        group = valid if key in ("coverage", "page_alignment") else rows
        values = [r[key] for r in group if r.get(key) is not None]
        return dict(n=len(values), mean=round(mean(values), 2) if values else None)
    return dict(total=len(rows), delivered=len(valid), full=sum(r["status"] == "已完成" for r in valid),
                **{k: avg(k) for k in ("coverage", "page_alignment", "calls", "elapsed_ms",
                                       "prompt_tokens", "completion_tokens")})


def compare(report, baseline):
    require(report["conditions"] == baseline["conditions"], "题目、语料、评分器、模型或权限不可比")
    prior = {r["case"]: r for r in baseline["rows"]}
    require(len(prior) == len(baseline["rows"]) and set(prior) == {r["case"] for r in report["rows"]}
            and all(r["valid"] for r in prior.values()), "基线不完整")
    for row in report["rows"]:
        old = prior[row["case"]]
        if row["valid"]:
            row["lost"] = [a["label"] for a, b in zip(old["checks"], row["checks"]) if a["hit"] and not b["hit"]]
            row["lost_pages"] = sorted(set(old["anchors"]) - set(row["anchors"]))
            row["delta"] = round(row["coverage"] - old["coverage"], 2)
            if (row["lost"] or row["lost_pages"] or
                    old["status"] == "已完成" and row["status"] != "已完成"):
                report["regressions"].append(row["case"])


def score(out, baseline=None, min_coverage=None):
    manifest = load(out/"manifest.json")
    ids = manifest["cases"]
    require(ids and len(set(ids)) == len(ids) and set(ids) <= INDEX.keys() and manifest["suite"] == fingerprint()
            and manifest["questions"] == content_id(questions(ids)), "题库或输入协议变化")
    rows = [read_row(out, cid, sha(out/"manifest.json")) for cid in ids]
    conditions = {k: v for k, v in manifest.items() if k != "revision"}
    conditions.update(scorer=sha(Path(__file__).with_name("score.py")), adapter=sha(Path(__file__)))
    groups = {name: summarize([r for r in rows if r["category"] == name])
              for name in dict.fromkeys(r["category"] for r in rows)}
    report = dict(conditions=conditions, revision=manifest["revision"], rows=rows, regressions=[],
                  pilot=summarize([r for r in rows if r["pilot"]]),
                  remaining=summarize([r for r in rows if not r["pilot"]]), categories=groups)
    if baseline:
        require(baseline.resolve() != (out/"report.json").resolve(), "基线不能指向本次报告")
        compare(report, load(baseline))
        report["baseline"] = sha(baseline)
    report["min_coverage"] = min_coverage
    report["below_threshold"] = [r["case"] for r in rows if r["valid"] and min_coverage is not None
                                 and r["coverage"] < min_coverage]
    report["passed"] = (all(r["valid"] for r in rows) and not report["regressions"]
                        and not report["below_threshold"])
    save(out/"report.json", report)
    lines = ["# LumiLeaf · Context50", "", f"模型 {manifest['model']}　代码 {manifest['revision'][:12]}",
             "", "覆盖与参考页按有效交付计算。部分交付单列，修订稿 REVISED 未经二次语义审核。自动匹配不验证结论真伪。",
             "", "| 分组 | 完整 / 部分 / 总题数 | 覆盖 /100 | 参考页 % |", "|---|---:|---:|---:|"]
    for name, g in [("已校准", report["pilot"]), ("其余题", report["remaining"]), *groups.items()]:
        if g["total"]:
            lines.append(f"| {name} | {g['full']} / {g['delivered']-g['full']} / {g['total']} | "
                         f"{g['coverage']['mean'] if g['delivered'] else '—'} | "
                         f"{g['page_alignment']['mean'] if g['delivered'] else '—'} |")
    lines += ["", "| 题号 | 状态 | 审查 | 覆盖 | 差值 | 调用 | 耗时 ms | 异常或未命中 |",
              "|---|---|---|---:|---:|---:|---:|---|"]
    for row in rows:
        miss = row.get("error") or "、".join(c["label"] for c in row.get("checks", []) if not c["hit"])
        if row.get("lost_pages"):
            miss += " 丢失参考页 " + "、".join(row["lost_pages"])
        cols = [row.get(k) for k in ("case", "status", "verdict", "coverage", "delta", "calls", "elapsed_ms")]
        lines.append("| " + " | ".join(str(v) if v is not None else "—" for v in cols) + " | "
                     + miss.replace("|", r"\|") + " |")
    for row in rows:
        review = row.get("review", {})
        correction = review.get("correction")
        changes = list(review.get("local_corrections", []))
        if correction:
            changes.append(f"{correction['kind']}（{correction['status']}） · {correction['trigger']}")
        if changes:
            lines.append(f"\n{row['case']} 审查补正　" + "、".join(changes))
    if min_coverage is not None:
        lines += ["", f"逐题最低覆盖 {min_coverage}，未达标题目为 " + ("、".join(report["below_threshold"]) or "无")]
    if report["regressions"]:
        lines += ["", "相对基线有退化的题目为 " + "、".join(report["regressions"])]
    (out/"report.md").write_text("\n".join(lines)+"\n", encoding="utf8")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="LumiLeaf 原生研究模式 · Context50")
    sub = parser.add_subparsers(dest="action", required=True)
    verify = sub.add_parser("check", help="离线核对原批次和 18 份 PDF")
    live = sub.add_parser("run", help="按题串行调用当前模型，独立课题，无外部检索")
    for cmd in (verify, live):
        cmd.add_argument("batch", type=Path)
        cmd.add_argument("--ids", nargs="+", choices=INDEX)
    live.add_argument("--live", action="store_true", required=True)
    live.add_argument("--out", type=Path, required=True)
    report = sub.add_parser("score", help="离线复评已发布回答")
    report.add_argument("out", type=Path)
    report.add_argument("--baseline", type=Path, help="上一批 report.json")
    report.add_argument("--min-coverage", type=float, help="逐题自动覆盖下限 0 到 100")
    args = parser.parse_args(argv)
    minimum = getattr(args, "min_coverage", None)
    if minimum is not None and not 0 <= minimum <= 100:
        parser.error("覆盖下限须在 0 到 100 之间")
    try:
        if args.action != "score":
            ids, docs = preflight(args.batch, args.ids)
            if args.action == "check":
                print(len(docs), "份 PDF 已核验，", len(ids), "题，模型请求 0")
                return 0
            run(args.out, ids, docs)
        result = score(args.out, getattr(args, "baseline", None), minimum)
        print("有效交付", sum(r["valid"] for r in result["rows"]), "/", len(result["rows"]), args.out/"report.md")
        return int(not result["passed"])
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
