"""Render the bundled Visual Explainer primitives in Qt, using data-only arguments."""
from functools import lru_cache
from html import escape

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
from PySide6.QtSvgWidgets import QSvgWidget

from lumileaf.research_agent.report_tools import ASSETS, EXCERPT_FIGURES
from .report_figures import figure_note, report_figure
from .theme import theme_color


@lru_cache(maxsize=1)
def _script():
    return (ASSETS / "visual-explainer/bars.js").read_text(encoding="utf-8") + "\nVisualExplainer.render"


def chart_svg(chart, *, desktop=False):
    # A fresh engine only loads the bundled function. It has no network, file
    # bridge, or evaluation of text from the model or the evidence.
    if QCoreApplication.instance() is None:
        return ""
    try:
        from PySide6.QtQml import QJSEngine
        script = _script()
    except (ImportError, OSError, UnicodeError):
        return ""
    engine = QJSEngine()
    render = engine.evaluate(script)
    if not render.isCallable():
        return ""
    # The upstream SVG measures labels in monospace cells. Reserve two for CJK.
    kind = chart.get("kind", "bars")
    rows = chart["rows"]
    if kind == "bars" and rows and any(
            float(value) < 0 or sum(1 + (ord(c) > 255) for c in name) > 22
            or len(value + chart["unit"]) > 12 for name, value in rows):
        from textwrap import wrap
        low = min(0, min(float(v) for _, v in rows))
        high = max(0, max(float(v) for _, v in rows))
        scale = max(abs(low), abs(high)) or 1
        def pos(n):
            return 200 + 248 * (n / scale - low / scale) / ((high / scale - low / scale) or 1)
        zero, top, parts = pos(0), 0, []
        for name, value in rows:
            lines = wrap(name, width=13) or [name]
            height = max(36, 18 * len(lines) + 8)
            y, end = top + height / 2, pos(float(value))
            parts.extend(f'<text x="4" y="{top+18*(i+1)}">{escape(line)}</text>' for i, line in enumerate(lines))
            parts.append(f'<path stroke="#678" d="M{zero} {top}v{height}"/>'
                         f'<rect x="{min(zero, end)}" y="{y-7}" width="{abs(end-zero)}" height="14" fill="#20796e"/>'
                         f'<text x="460" y="{y+4}">{escape(value + chart["unit"])}</text>')
            top += height
        width = max(600, 470 + max(len(v + chart["unit"]) for _, v in rows) * 10)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {top}" '
                f'font-size="12" fill="{theme_color("#e4ebf5") if desktop else "#173e41"}">{"".join(parts)}</svg>')
    if kind in ("bars", "stack"):
        rows = [[name + "\u200b" * sum(ord(c) > 255 for c in name), value] for name, value in rows]
    else:
        rows = [list(row) for row in rows]
    if kind not in ("bars", "stack", "waffle", "flow", "replay") or not rows:
        return ""
    args = [engine.toScriptValue(x) for x in (rows, chart["title"], chart["unit"], kind)]
    result = render.call(args)
    if result.isError():
        return ""
    if kind != "bars":
        return result.toString().replace("\u200b", "")
    ink = theme_color("#e4ebf5") if desktop else "#173e41"
    bar = theme_color("#66ddda") if desktop else "#20796e"
    return (result.toString().replace("\u200b", "")
            .replace('<svg ', '<svg xmlns="http://www.w3.org/2000/svg" ')
            .replace('<text ', f'<text font-size="12" font-family="monospace" fill="{ink}" ')
            .replace('<rect ', f'<rect fill="{bar}" '))


def chart_html(chart):
    if chart.get("kind") in EXCERPT_FIGURES + ("dots", "trend"):
        return report_figure(chart)
    kind = chart.get("kind", "bars")
    svg = chart_svg(chart)
    if not svg and kind in ("flow", "replay") and chart["rows"]:
        # The SVG template fits two short lines. A list can wrap the complete labels.
        entries = "".join(f'<li data-s="{i}">{escape(row[0])}</li>'
                          for i, row in enumerate(chart["rows"], 1))
        svg = f'<ol class="pr-long-flow">{entries}</ol>'
    if not svg:
        return ""
    caption = figure_note(chart) + escape(chart["title"])
    if kind == "waffle":
        name, value = chart["rows"][0]
        caption += f" · {escape(name)} {escape(value)}%"
    if kind == "stack":
        labels = "".join(f"<span>{escape(name)} {escape(value)}{escape(chart['unit'])}</span>"
                         for name, value in chart["rows"])
        svg += f'<div class="pr-key">{labels}</div>'
    if kind == "replay":
        steps = "".join(f"<li>{i} / {len(chart['rows'])}　{escape(row[0])}</li>"
                        for i, row in enumerate(chart["rows"], 1))
        svg += ('<div class="ve-player"><button data-go="-1">上一步</button>'
                '<input type="range" min="0" step="1" aria-label="步骤">'
                '<button data-go="1">下一步</button><button data-play>播放</button></div>'
                f'<ol class="ve-cap">{steps}</ol>')
    css = "bars" if kind == "bars" else "ve-chart" + (" ve-steps" if kind == "replay" else "")
    return f'<figure class="{css}"><figcaption>{caption}</figcaption>{svg}</figure>'


def chart_widget(chart):
    svg = chart_svg(chart, desktop=True)
    if not svg:
        return None
    view = QSvgWidget()
    view.load(svg.encode())
    view.renderer().setAspectRatioMode(Qt.AspectRatioMode.KeepAspectRatio)
    view.setFixedHeight(36 * len(chart["rows"]))
    view.setMaximumWidth(560)
    view.setMinimumWidth(0)
    view.setAccessibleName(chart["title"] + "，" + "，".join(f"{n} {v}{chart['unit']}" for n, v in chart["rows"]))
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(6, 4, 6, 8)
    title = QLabel()
    title.setTextFormat(Qt.TextFormat.PlainText)
    title.setText(chart["title"])
    title.setWordWrap(True)
    title.setObjectName("PanelTitle")
    layout.addWidget(title)
    layout.addWidget(view)
    return box
