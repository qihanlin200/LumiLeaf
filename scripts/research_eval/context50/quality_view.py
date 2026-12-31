"""Accessible local comparison; untrusted report text is escaped before display."""
from html import escape as esc
import os
import re
from urllib.parse import quote
from . import INDEX
from .quality import SIDES, WEIGHTS
from .quality_report import DIMENSIONS, LABELS, METRICS, fmt

HEAD = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';script-src 'unsafe-inline';style-src 'unsafe-inline'">
<title>LumiLeaf 与端砚 · 五维质量复评</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f5f6f2;color:#192f34;font:16px/1.72 -apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1380px;padding:38px 5% 90px;margin:auto}a{color:#096452;text-decoration:none}a:hover{text-decoration:underline}
header{border-top:4px solid;padding-top:15px}nav{display:flex;flex-wrap:wrap;gap:8px 24px;font-size:14px;font-weight:550}
h1,h2,h3{line-height:1.4;margin:10px 0}h1{font-size:clamp(26px,3.6vw,46px);letter-spacing:-.035em}h2{margin:32px 0 14px;font-size:23px}
small,.muted{color:#50646a;font-size:14px}p{margin:.6em 0}.lead{max-width:59em}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px}.tile,.panel,article{background:#fff;border:1px solid #dbe2dd;border-radius:9px;padding:20px 24px;min-width:0}
.grid>*{--accent:#007366}.grid>*:nth-child(2){--accent:#515eac}.tile,article{border-top:4px solid var(--accent)}.tile b,article h3{color:var(--accent)}.tile b{display:block;font-size:37px;line-height:1.45}.tile b small{font-weight:400}
.tile{margin:18px 0 0}article h3{font-size:21px}article h3 span{float:right}article{font-size:15px;overflow-wrap:anywhere}
.scroller{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap;font-size:14px;text-align:right}
th,td{padding:9px 14px;border-bottom:1px solid #dfe6e4}th{background:#edf1ed}td:first-child,th:first-child{text-align:left}tr:hover{background:#f6faf8}
.tabs{display:flex;flex-wrap:wrap;gap:6px}button{cursor:pointer;background:#eef2ef;font:inherit;font-size:14px;border-radius:5px;border:0;color:inherit;padding:6px 12px}
button[aria-pressed=true]{background:#213f40;color:white}
.row{display:grid;grid-template-columns:230px 1fr 1fr 95px;gap:20px;align-items:center;padding:10px 0;border-bottom:1px solid #edf0ee;font-size:14px}.row a{font-weight:600}.row>span:last-child{text-align:right}
.bar{display:flex;gap:8px;align-items:center}.track{height:10px;border-radius:3px;flex:1;background:#eef2ef;overflow:hidden}
.fill{height:100%;background:#007366}.bar:nth-child(3) .fill{background:#515eac}.bar b{text-align:right;min-width:72px;font-weight:500}
summary{cursor:pointer;font-weight:600;padding:12px 0}details.case{border-top:1px solid #c8d6d2;padding:6px 0}details[open]>summary{color:#096452}.case>summary{font-size:18px}
.flag{display:inline-block;background:#fcf0de;color:#8c4c0c;padding:1px 8px;font-size:12px;border-radius:3px;margin-left:10px}
.dim{font-size:15px;font-weight:600;background:#f2f6f4;padding:5px 10px;margin-top:14px}.dim b{float:right;color:var(--accent)}
.note{padding:0 8px}.note small{margin-right:6px}.claim{border-bottom:1px solid #e2e8e4;padding:12px 0}.claim p{margin:2px 0}.claim a,.raw a{background:#e5f1ed;border-radius:3px;padding:1px 4px;font-size:13px}
.raw{white-space:pre-wrap;font-size:14px;line-height:1.8}.grid article details{margin-top:12px;border-top:1px solid #d8e2df}
#method{max-width:65em}html{scroll-padding-top:16px}.panel{margin:10px 0}
@media(max-width:920px){main{padding:24px 16px}.grid.answers{grid-template-columns:1fr}.row{grid-template-columns:1fr 1fr;gap:6px 14px}.row a,.row>span:first-child{grid-column:1 / 2}.row>span:last-child{grid-column:2 / 3;grid-row:1}.row .bar{grid-row:2}.panel,article,.tile{padding:12px}.bar{display:block}.tile b{font-size:26px}.grid{gap:8px}.tile small{font-size:12px}.row b{display:block;text-align:left}.tile b small{display:none}}
@media print{.tabs,nav{display:none}details{break-inside:avoid}body{background:white}}
</style></head><body><main>"""

END = """</main><script>
const tabs = document.querySelectorAll('.tabs button');
tabs.forEach(b=>b.addEventListener('click',()=>{
  tabs.forEach(t=>{let on=t===b;t.setAttribute('aria-pressed',String(on));document.getElementById(t.getAttribute('aria-controls')).hidden=!on})
}));
function openCase(hash){const detail=document.getElementById(hash.slice(1));
 if(detail && detail.matches('details.case')){detail.open=true;detail.scrollIntoView()}}
document.querySelectorAll('.row a').forEach(a=>a.onclick=()=>openCase(a.hash));
window.addEventListener('hashchange',()=>openCase(location.hash));openCase(location.hash);
</script></body></html>"""


def charts(report):
    rows = report["rows"]
    out = ['<section class="panel" id="chart"><div class="tabs">']
    for i, label in enumerate(LABELS):
        out.append(f'<button aria-pressed="{str(i==0).lower()}" aria-controls="plot{i}">{label}</button>')
    out.append('</div>')
    for i, k in enumerate(METRICS):
        scale = 100 if k not in ("seconds", "tokens", "calls", "spread") else max(r[k] or 0 for r in rows) or 1
        out.append(f'<section id="plot{i}"'+(' hidden' if i else '')+'>')
        out.append('<div class="row"><span>点击题号展开详情</span><strong>LumiLeaf</strong><strong>端砚</strong><span>前者减后者</span></div>')
        for x,y in zip(rows[::2], rows[1::2]):
            cid = x["case"]
            out.append(f'<div class="row"><a href="#{cid}">{cid}　{esc(INDEX[cid]["category"])}</a>')
            for item in (x,y):
                out.append(f'<div class="bar"><div class="track"><div class="fill" style="width:{100*(item[k] or 0)/scale:.3f}%"></div></div>'
                           f'<b>{fmt(item[k],k)}</b></div>')
            if x[k] is None or y[k] is None:
                diff = "—"
            else:
                delta = x[k]-y[k]
                diff = f"{delta:+,}" if k in ("tokens","calls") else f"{delta:+.2f}"
            out.append(f'<span>{diff}</span></div>')
        out.append('</section>')
    out.append('</section>')
    return ''.join(out)


def html_report(root, out, report, pairs, summary, method):
    def link(path):
        return quote(os.path.relpath(path,out), safe="/.")
    def source(key):
        doc, p = key.split(":")
        return f'<a href="{link(root/"materials"/(doc+".pdf"))}#page={p}" target="_blank" rel="noopener">{key}</a>'
    def text_with_links(text, refs):
        return re.sub(r'\[(P\d\d:\d+)\]',lambda m: source(m[1]) if m[1] in refs else m[0],esc(text))
    a,b = (report["stats"][s] for s in SIDES)
    result = [HEAD,'<header><small>CONTEXT50　/　18 篇论文　/　匿名双顺序评审</small>',
              '<h1>LumiLeaf 与端砚的报告质量复评</h1>',
              '<nav><a href="#dims">五维得分</a><a href="#chart">逐题对比</a><a href="#answers">证据与原文</a>'
              '<a href="#method">评审方法</a><a href="results.csv">逐题 CSV ↗</a><a href="claims.csv">主张核查 CSV ↗</a>'
              '<a href="report.md">文字版 ↗</a><a href="report.json">JSON ↗</a></nav></header>',
              '<div class="grid">']
    for side, group in zip(SIDES,(a,b)):
        result.append(f'<section class="tile">{side}<b>{group["quality"]:.2f} <small>/100</small></b>'
                      f'<small>旧覆盖分 {group["coverage"]:.2f}　·　平均生成 {fmt(group["seconds"])} 秒　·　输入缓存 {fmt(group["cache"],"cache")}</small></section>')
    result.append('</div>'+''.join(f'<p class="lead">{esc(t)}</p>' for t in summary))
    result.append('<h2 id="dims">五维得分</h2><section class="panel"><div class="scroller"><table>'
                  '<tr><th>维度</th><th>权重</th><th>LumiLeaf</th><th>端砚</th><th>加权分差</th></tr>')
    for k,w in WEIGHTS.items():
        result.append(f'<tr><td>{k}</td><td>{w}%</td><td>{a[k]:.2f}</td><td>{b[k]:.2f}</td><td>{(a[k]-b[k])*w/100:+.2f}</td></tr>')
    result.append('</table></div><small>维度按百分制显示。加权分差表示该维度对 LumiLeaf 与端砚总分差的贡献。</small></section>')
    result.extend(['<h2>逐题对比</h2>',charts(report),'<h2 id="answers">报告对读与主张核查</h2>',
                   '<p class="muted">每题可核对两轮短评及对应 PDF 页。两轮核查可能重复同一主张，条数不代表准确率。</p>'])
    for j, (cid,(answers,data)) in enumerate(pairs.items()):
        diff = report["comparisons"][j]
        flags = '<span class="flag">领先方互换</span>' if diff["reversal"] else ''
        if diff["close"]:
            flags += '<span class="flag">差距小于 3 分</span>'
        result.append(f'<details class="case" id="{cid}"><summary>{cid}　{esc(INDEX[cid]["category"])}　'
                      f'{diff["difference"]:+.2f}{flags}</summary><p>{esc(data["question"])}</p>'
                      '<small>任务要点（各 4 分）　'+'　·　'.join(map(esc,data["criteria"]))+'</small><div class="grid answers">')
        for i, answer in enumerate(answers):
            r = report["rows"][2*j+i]
            result.append(f'<article><h3>{r["system"]}<span>{r["quality"]:.2f}</span></h3>'
                          f'<small>两轮得分 {r["turns"][0]:.2f} / {r["turns"][1]:.2f}　·　旧覆盖分 {r["coverage"]:.2f}'
                          f'　·　{esc(r["verdict"] or "已交付")}　<a href="{link(r["path"])}">原稿 ↗</a></small>')
            if "legacy_alignment" in r:
                misses = "、".join(r["legacy_misses"]) or "无"
                result.append(f'<p><small>旧规则未匹配要点　{esc(misses)}　·　参考页匹配率 {r["legacy_alignment"]:.2f}%</small></p>')
            for n,k in enumerate(DIMENSIONS):
                result.append(f'<div class="dim">{k}<b>{r[k]:.2f}</b></div>')
                if n==0:
                    result.append('<small>要点均分　'+' / '.join(f'{v:g}' for v in r["task"])+'</small>')
                for t,rev in enumerate(r["reviews"],1):
                    result.append(f'<p class="note"><small>第 {t} 轮</small>{esc(rev["notes"][n])}</p>')
            result.append(f'<details><summary>主张核查 · {len(r["checks"])} 条</summary>')
            for check in r["checks"]:
                page = source(check["page"]) if check["page"] else '无核对页'
                hit = ('原答案有引' if check["cited"] else '原答案未引此页') if check["page"] else ''
                if "reported_status" in check:
                    hit = '评审原判为' + esc(check["reported_status"])
                result.append(f'<div class="claim"><small>第 {check["round"]} 轮　{page}　{hit}</small>'
                              f'<p><b>{esc(check["status"])}</b>　{esc(check["claim"])}</p>{esc(check["reason"])}</div>')
            result.append('</details><details><summary>阅读报告 · 引用已统一</summary><div class="raw">'+
                          text_with_links(answer["answer"], set(r["refs"]))+'</div></details></article>')
        result.append('</div><p><a href="#chart">返回逐题对比 ↑</a></p></details>')
    result.append('<section id="method"><h2>评审方法与限制</h2>'+''.join(f'<p>{esc(t)}</p>' for t in method)+'</section>')
    return ''.join(result)+END
