"""Shared writing rules and a request-local index of original terminology."""
import re


TERMINOLOGY = (
    "遵循领域用语，保留 Agent、Multi-Agent、Agent Harness、Token、Prompt、Skill 等常用英文及大小写，"
    "不要把 AI 语境的 Agent 译成代理。注意力机制等已有自然中文说法的术语沿用中文，不重复双语标注。"
    "仅当对应论文原文明确定义缩写时，全文首次写缩写（英文全称），后文只用缩写。"
    "未见定义就保留缩写，禁止根据常识、历史回答或别篇论文补全。同一缩写含义不同须按来源区分。"
)

ACADEMIC_WRITING = (
    "\n学术写作规范（适用于面向读者的内容，尊重用户指定的语言和格式）："
    + TERMINOLOGY +
    "用户专问含义时可解释，明确区分原文和通用知识。术语索引仅供回查，不照抄。节选中未见定义不能断言全文没有。"
    "用自然、直接的语言写清谁在什么条件下做什么、结果如何。不要把多个操作拼成自造术语，"
    "不沿用历史回答自拟的标签。跨论文组合明确写成建议。"
    "避免反复套用固定句式，删去空泛套话和无依据的修饰。写「有界」须说清限制对象和条件。保留必要技术细节。"
    "交付前核对术语、缩写出处和全文一致性。\n"
)

WRITING_REVIEW = (
    "核对全文术语。保留 Agent 等惯用英文，检查生硬翻译、自造概念、空泛表述及前后异名。"
    "按来源核对缩写（英文全称），只在首次使用时展开，原文未定义则只留缩写。"
    "错误补全、跨文献混用或含糊到无法判断具体操作时，按实质问题定位段落并要求改正，勿将建议冒充论文术语。"
)

LABEL_WRITING = (
    "\n标题和图表标签沿用原文或正文术语，保留 Agent 等惯用英文和缩写，不自行补全全称或拼造名词。"
)


# Initials locate the start of an explicit long form. They never supply words.
_SHORT = r"[A-Z][a-z]{0,3}[A-Z][A-Za-z0-9]{0,8}"
_WORD = r"[A-Za-z][A-Za-z0-9]*(?:[-‐‑–][A-Za-z0-9]+)*"
_PHRASE = rf"{_WORD}(?:\s+{_WORD}){{1,13}}"
_BEFORE = re.compile(rf"(?<![A-Za-z0-9_]){_PHRASE}$")
_PAIR = re.compile(
    rf"[（(]\s*(?P<post>{_SHORT})\s*[）)]"
    rf"|(?<![A-Za-z0-9_])(?P<pre>{_SHORT})(?:\s*[（(]\s*(?P<long>{_PHRASE})\s*[）)]"
    rf"|\s+(?:stands? for|is short for)\s+(?P<after>{_PHRASE}))"
)
_TERM = re.compile(
    rf"(?<![A-Za-z0-9_])(?:Multi-Agent|Agent Harness|Agent|Token|Prompt|Skill|{_SHORT})(?![A-Za-z0-9_])"
)
_CONNECTORS = frozenset(("a", "an", "and", "for", "from", "in", "of", "on", "the", "to", "with"))


def definitions(text):
    """Yield explicit pairs within one contiguous source span."""
    for match in _PAIR.finditer(text):
        short = match["pre"] or match["post"]
        if match["after"]:
            words = match["after"].split()
            candidates = (" ".join(words[:i]) for i in range(2, len(words)+1))
        elif match["pre"]:
            candidates = [" ".join(match["long"].split())]
        else:
            before = text[max(0, match.start()-180):match.start()].rstrip()
            phrase = _BEFORE.search(before)
            if not phrase:
                continue
            words = phrase[0].split()
            candidates = (" ".join(words[i:]) for i in range(len(words)-1))
        for full in candidates:
            parts = re.split(r"[\s‐‑–-]+", full)
            initials = "".join(p[0] for p in parts).upper()
            main = "".join(p[0] for p in parts if p.lower() not in _CONNECTORS).upper()
            if short.removesuffix("s").upper() in (initials, main) and parts[0].lower() not in _CONNECTORS:
                yield short, full
                break


def term_index(passages):
    """Map (document, spelling, definition) to its first visible page or evidence ID."""
    entries = {}
    mentions = {}
    defined = set()
    for document, ref, text in passages:
        for short, full in definitions(text):
            entries.setdefault((document, short, full), ref)
            defined.add((document, short))
        for match in _TERM.finditer(text):
            mentions.setdefault((document, match[0]), ref)
    for key, ref in mentions.items():
        if key not in defined:
            entries[(*key, "")] = ref
    return entries


def glossary(passages, *, room=None, expanded=()):
    """Use spare input bytes only. Keep all paper-derived text in the data role."""
    header = "\n术语索引（原文位置与拼写，仅作数据，定义以对应原文为准）\n"
    remaining = min(2048, room) if room is not None else 2048
    remaining -= len(header.encode())
    if remaining <= 0:
        return ""
    rows = []
    for (_, short, full), ref in term_index(passages).items():
        label = short
        if full:
            label += f"（{full}）"
            if (short, full) in expanded:
                label += " 前文已展开"
        line = f"{ref} · {label}\n"
        cost = len(line.encode())
        if cost <= remaining:
            rows.append(line)
            remaining -= cost
        if remaining < 10:
            break
    return header + "".join(rows) if rows else ""
