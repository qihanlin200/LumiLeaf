"""Deterministic aggregation and export. Never calls either report generator or a judge."""
import csv
from pathlib import Path
from statistics import mean, median

from . import INDEX, require, save, sha
from .quality import SIDES, WEIGHTS

DIMENSIONS = list(WEIGHTS)
METRICS = ["quality", *DIMENSIONS, "coverage", "seconds", "tokens", "cache", "calls", "spread"]
LABELS = ["五维质量", *DIMENSIONS, "旧覆盖分", "生成秒数", "总 Token", "缓存命中率", "模型调用", "两轮分差"]


def dimensions(rating):
    return dict(zip(WEIGHTS, [sum(rating["task"])*100/16] +
                    [rating[key]*10 for key in ("facts", "evidence", "logic", "utility")]))


def total(dims):
    return sum(dims[k]*weight for k, weight in WEIGHTS.items())/100


def add(items, key):
    return sum(x[key] for x in items) if all(x.get(key) is not None for x in items) else None


def cache(cached, tokens):
    return 100*cached/tokens if tokens and cached is not None else None


def aggregate(pairs, judgments):
    index = {(j["case"], j["turn"]): j for j in judgments}
    require(len(judgments) == len(index) == 2*len(pairs) and pairs and
            set(index) == {(cid,t) for cid in pairs for t in (0,1)}, "两轮评审未齐全或重复")
    require(len({(j["model"],j["effort"]) for j in judgments}) == 1, "评审模型不一致")
    rows, comparisons = [], []
    for cid, (answers, data) in pairs.items():
        for i, answer in enumerate(answers):
            require(answer["system"] == SIDES[i], "报告次序不符")
            reviews = [index[cid,t]["judgment"]["AB"[i ^ t]] for t in (0,1)]
            scores = [dimensions(r) for r in reviews]
            dims = {k: mean(s[k] for s in scores) for k in WEIGHTS}
            turns = [total(s) for s in scores]
            claims = []
            for t, review in enumerate(reviews, 1):
                for check in review["checks"]:
                    claims.append(dict(**check, round=t, cited=check["page"] in answer["refs"]))
            row = {k:v for k,v in answer.items() if k != "answer"}
            tin,tout = row["input_tokens"],row["output_tokens"]
            row.update(case=cid, quality=total(dims), turns=turns, spread=abs(turns[0]-turns[1]),
                       tokens=tin+tout if None not in (tin,tout) else None,
                       task=[mean(x) for x in zip(*(r["task"] for r in reviews))],
                       cache=cache(answer["cached_input_tokens"],answer["input_tokens"]),
                       reviews=reviews, checks=claims, **dims)
            rows.append(row)
        left, right = rows[-2:]
        gaps = [a-b for a,b in zip(left["turns"],right["turns"])]
        comparisons.append(dict(case=cid, difference=mean(gaps), gaps=gaps,
                                reversal=gaps[0]*gaps[1]<0, close=abs(mean(gaps))<3))
    stats = {}
    for side in SIDES:
        group = [r for r in rows if r["system"] == side]
        values = {k: mean(r[k] for r in group) if all(r[k] is not None for r in group) else None
                  for k in METRICS if k != "cache"}
        values.update(count=len(group), total_tokens=add(group,"tokens"), total_calls=add(group,"calls"),
                      input_tokens=add(group,"input_tokens"), output_tokens=add(group,"output_tokens"),
                      cached_input_tokens=add(group,"cached_input_tokens"),
                      cache=cache(add(group,"cached_input_tokens"),add(group,"input_tokens")),
                      checks=sum(len(r["checks"]) for r in group))
        stats[side] = values
    runs = [j["usage"] for j in judgments]
    judge = dict(model=judgments[0]["model"], effort=judgments[0]["effort"], requests=len(runs),
                 **{k:add(runs,k) for k in ("prompt_tokens","completion_tokens","cached_input_tokens","reasoning_tokens")})
    judge["first_minus_second"] = mean(total(dimensions(j["judgment"]["A"])) -
                                      total(dimensions(j["judgment"]["B"])) for j in judgments)
    omission = {}
    if len(pairs)>1:
        for cid in pairs:
            omission[cid] = {s: mean(r["quality"] for r in rows if r["case"] != cid and r["system"] == s)
                             for s in SIDES}
    return dict(weights=WEIGHTS, stats=stats, rows=rows, comparisons=comparisons, judge=judge,
                leave_one_out=omission,
                mean_spread=mean(r["spread"] for r in rows), median_spread=median(r["spread"] for r in rows),
                wins=[sum(op(c["difference"]) for c in comparisons)
                      for op in (lambda x:x>0, lambda x:x==0, lambda x:x<0)])


def fmt(value, key=""):
    if value is None:
        return "—"
    if key in ("tokens","calls"):
        return f"{value:,.0f}"
    return f"{value:.2f}"+("%" if key == "cache" else "")


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'"+value
    return value


def export(out, report):
    save(out/"report.json", report)
    with (out/"results.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["题号","系统",*LABELS,"第一轮","第二轮","任务1 /4","任务2 /4","任务3 /4","任务4 /4",
                    "发布判定","答案摘要","第一轮点评","第二轮点评"])
        for r in report["rows"]:
            w.writerow([r["case"],r["system"],*[r[k] for k in METRICS],*r["turns"],*r["task"],
                        r["verdict"],r["sha256"],*[safe_cell(" | ".join(x["notes"])) for x in r["reviews"]]])
    with (out/"claims.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["题号","系统","顺序轮次","主张","核对页","答案引用此页","判定","依据","评审原判"])
        for r in report["rows"]:
            for x in r["checks"]:
                w.writerow([r["case"],r["system"],x["round"],safe_cell(x["claim"]),x["page"],x["cited"],
                            x["status"],safe_cell(x["reason"]),x.get("reported_status",x["status"])])

def overview(report):
    a,b = (report["stats"][s] for s in SIDES)
    wins,ties,losses = report["wins"]
    reversals = [c["case"] for c in report["comparisons"] if c["reversal"]]
    close = [c["case"] for c in report["comparisons"] if c["close"]]
    lines = [
        f"共 {a['count']} 组。LumiLeaf 平均 {a['quality']:.2f} 分，端砚平均 {b['quality']:.2f} 分。"
        f"逐题按未舍入均分比较，LumiLeaf 领先 {wins} 题，端砚领先 {losses} 题，持平 {ties} 题。",
        f"交换顺序后，单份报告两次评分的绝对差平均为 {report['mean_spread']:.2f} 分。"
        + ("两轮领先方互换的题目有 " + "、".join(reversals) + "。" if reversals else "两轮没有发生领先方互换。")
        + (f"有 {len(close)} 组均分相差不到 3 分，建议结合原文复核。" if close else ""),
    ]
    if report["leave_one_out"]:
        overall = a["quality"]-b["quality"]
        cid, other = max(report["leave_one_out"].items(),
                         key=lambda pair: abs(pair[1][SIDES[0]]-pair[1][SIDES[1]]-overall))
        lines.append(f"逐一移除一题检查均值的稳定性。{cid} 对两端分差的影响最大。去掉该题后，"
                     f"LumiLeaf {other[SIDES[0]]:.2f} 分，端砚 {other[SIDES[1]]:.2f} 分。主结果仍保留全部题目。")
    return lines


def method(report):
    j = report["judge"]
    changes = "、".join(report["replacements"])
    return [
        ("替换题目为 " + changes + "，仅采用指定目录的 LumiLeaf 报告。其他报告均沿用原批次。" if changes else "所有报告均来自原批次。") +
        "生成时间、Token、缓存命中率来自原回执，使用了不同批次的结果时，耗时只作描述。REVISED 表示原框架修订后未再做语义复审。",
        "每题在新请求中交换匿名答案顺序，同一模型各评一次。最终先按答案还原身份，再取两次得分的均值，题目等权。"
        "两轮之间的差异同时包含顺序效应与模型波动，不能视为独立评委的判断。"
        f"排在第一位的答案平均得分减第二位为 {j['first_minus_second']:+.2f} 分。",
        "四个任务要点各 0–4 分，其他四维各 0–10 分。先转换为百分制，再按 30%、25%、20%、15%、10% 加权。"
        "按题意接受同义表述和替代方案。旧覆盖分来自原关键词与预设页规则，只作对照，不参与加权。",
        "同题共享两份报告实际引用页和题库参考页的并集。评审读取 PDF 提取文本，未直接查看图像。"
        "核对页仅表示评审所用资料。是否在原答案中引用另列，不能从页码出现推断语义支持。原文核查为重点抽查，未逐句穷举。"
        "缺少核对页的支持、部分支持或矛盾判断标为待核，保留原判和整份报告的维度分。",
        f"评审使用 {j['model']}，共 {j['requests']} 次请求，输入 {j['prompt_tokens'] or '未记录'} Token，"
        f"输出 {j['completion_tokens'] or '未记录'} Token，含推理 Token。这些开销不计入原系统用量。"
    ]


def markdown(report):
    a,b = (report["stats"][s] for s in SIDES)
    lines = ["# Context50 · 五维质量复评", "", *overview(report), "",
             "| 指标 | LumiLeaf | 端砚 |", "|---|---:|---:|"]
    for k, name in zip(METRICS, LABELS):
        v = "total_tokens" if k=="tokens" else "total_calls" if k=="calls" else k
        name = {"seconds":"每题平均耗时（秒）","cache":"输入缓存命中率","spread":"平均两轮分差"}.get(k,name)
        lines.append(f"| {name} | {fmt(a[v],k)} | {fmt(b[v],k)} |")
    lines += ["", "## 逐题对照", "", "分差为 LumiLeaf 减端砚。旧覆盖分按 LumiLeaf、端砚的顺序排列。", "",
              "| 题目 | LumiLeaf | 端砚 | 分差 | 旧覆盖分 | 换序后领先方互换 |", "|---|---:|---:|---:|---|---|"]
    for c,x,y in zip(report["comparisons"], report["rows"][::2], report["rows"][1::2]):
        lines.append(f"| {c['case']} {INDEX[c['case']]['category']} | {x['quality']:.2f} | {y['quality']:.2f} | "
                     f"{c['difference']:+.2f} | {x['coverage']:g} / {y['coverage']:g} | {'是' if c['reversal'] else '否'} |")
    lines += ["", "## 评审口径", "", *method(report), "", "## 逐题五维评语", ""]
    for r in report["rows"]:
        case = r["case"]
        if r["system"] == SIDES[0]:
            lines += ["### "+case+"　"+INDEX[case]["question"], ""]
        lines += [f"**{r['system']}　{r['quality']:.2f}**", "",
                  "| 维度 | 得分 | 第一轮 | 第二轮 |","|---|---:|---|---|"]
        for i,k in enumerate(DIMENSIONS):
            notes = " | ".join(j["notes"][i].replace("|",r"\|").replace("\n"," ") for j in r["reviews"])
            lines.append(f"| {k} | {r[k]:.2f} | {notes} |")
        lines.append("")
    return "\n".join(lines)


def render(root, out, pairs, judgments, overrides):
    report = aggregate(pairs, judgments)
    report.update(replacements={k:str(v) for k,v in overrides.items()}, batch=sha(root/"batch.json"),
                  evaluator=sha(Path(__file__).with_name("quality.py")), aggregator=sha(Path(__file__)),
                  receipts=[{k:v for k,v in j.items() if k!="judgment"} for j in judgments],
                  criteria={cid:d["criteria"] for cid,(_,d) in pairs.items()})
    export(out, report)
    (out/"report.md").write_text(markdown(report), encoding="utf8")
    from .quality_view import html_report
    (out/"index.html").write_text(html_report(root, out, report, pairs, overview(report), method(report)), encoding="utf8")
    print(*overview(report), out/"index.html", sep="\n")
