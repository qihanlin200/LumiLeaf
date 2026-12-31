"""Find the original measurements behind a quoted proportion, within one authorized PDF."""
import re
import unicodedata
from fractions import Fraction

from lumileaf.services.retrieval import terms
from .paper_reading import page_material

_SCOPE = re.compile(r"分母|分子|占比|比例|比率|样本量|负迁移|混入|口径|"
                    r"\b(?:denominator|numerator|proportion|ratio|fraction|negative transfer)\b", re.I)
_NUMBER = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s*%|(?<![\d./])(\d{1,4})\s*/\s*(\d{1,4})(?![\d./])"
                     r"|([二三四五六七八九十\d])分之([一二三四五六七八九\d])"
                     r"|\b(?:one[- ]|a )(quarter|half|third)\b", re.I)
_DIGITS = "零一二三四五六七八九十"
# Phrase matches carry more information than single words such as 'transfer' or 'rate'.
_CONCEPTS = (
    r"负迁移|negative[\s-]+transfer", r"经验池|(?:成功|失败)经验|experience[\s-]+pools?",
    r"成功率|成功比例|success[\s-]+(?:rates?|ratios?|fractions?)",
    r"失败率|失败比例|failure[\s-]+(?:rates?|ratios?|fractions?)",
    r"准确率|accuracy", r"召回率|recall", r"误报率|false positive rate",
    r"命中率|hit rates?", r"错误率|error rates?", r"通过率|pass rates?",
)
_TABLE = re.compile(r"(?:\btable|表)\s*(\d+)\b", re.I)
GUIDE = ("核对每个比例的原文指标、分子、分母、基线和适用范围，区分观测统计、实验配比和建议。"
         "先核对同一研究的结果段及关联表，不能用数值相近的其他研究替代。"
         "有直接证据时引用该页，未检到时限定范围，不声称原文不存在。")


def _digit(value):
    return int(value) if value.isdigit() else _DIGITS.index(value)


def _values(text):
    for m in _NUMBER.finditer(unicodedata.normalize("NFKC", text)):
        if m[1]:
            value = Fraction(m[1]) / 100
        elif m[6]:
            value = Fraction(1, {"quarter": 4, "half": 2, "third": 3}[m[6].lower()])
        else:
            n, d = (int(m[2]), int(m[3])) if m[2] else (_digit(m[5]), _digit(m[4]))
            if not d:
                continue
            value = Fraction(n, d)
        if 0 < value <= 1:
            yield value, m.start(), m.end()


def targets(question):
    if not _SCOPE.search(question) or re.search(
            r"通读|逐页|逐篇|全部段落|所有段落|每篇|穷举|\bevery (?:paper|page)\b", question, re.I):
        return set()
    return {v for v, _, _ in _values(question)}


def locate(paper, question, values, check):
    """Score the joint signal in a local window. Do not match a number alone."""
    concepts = [re.compile(c, re.I) for c in _CONCEPTS if re.search(c, question, re.I)]
    words = {t for t in terms(question) if len(t) > 3 and t not in
             {"ratio", "percentage", "fraction", "denominator", "what", "quarter", "half", "third"}}
    hits = []
    for page, parts in paper.pages.items():
        check()
        text = unicodedata.normalize("NFKC", "\n".join(p.text for p in parts))
        best = 0
        for value, start, end in _values(text):
            if value not in values:
                continue
            window = text[max(0, start-170):end+170]
            matches = sum(bool(c.search(window)) for c in concepts)
            common = len(words.intersection(terms(window)))
            if matches or common >= 2:
                best = max(best, 5*matches + min(common, 4))
        if best:
            hits.append((-best, page, text))
    pages = {}
    top = sorted(hits)[:2]
    for score, page, _ in top:
        pages[page] = ("比例原文", -score)
    for score, page, text in top:
        for label in _TABLE.findall(text):
            if len(pages) >= 3:
                break
            # Follow a specific reference to its caption, not just any adjacent page.
            caption = re.compile(r"^\s*(?:table|表)\s*" + label + r"\b", re.I | re.M)
            for other in (page-1, page+1):
                rows = paper.pages.get(other, [])
                if any(caption.search(p.text) for p in rows):
                    pages.setdefault(other, ("关联表", -score))
                    break
    return [dict(page=p, **page_material(paper.pages[p]), ratio_role=role, ratio_score=score)
            for p, (role, score) in pages.items()]


def select(paper, question, values, matches, check, *, directed, allowance):
    """Keep explicit reads and tables. Budget only broad keyword hits, per paper."""
    anchors = locate(paper, question, values, check)
    pages = {r["page"]: r for r in anchors}
    selected = []
    for row in matches:
        anchor = pages.get(row["page"])
        if anchor and not row.get("table"):
            if row["text"] == anchor["text"]:
                anchor.update(row)
            if not directed or row["text"] == anchor["text"]:
                continue
        if not directed and not row.get("table"):
            cost = len(row["text"].encode()) + 120
            if cost > allowance and selected:
                continue
            allowance -= cost
        selected.append(row)
    return anchors + selected


def core_refs(evidence):
    """Cap independent audit additions and keep the locator's complete original pages."""
    candidates = [n for n, row in enumerate(evidence, 1)
                  if row.get("ratio_role") and row.get("kind") == "paper" and row.get("level") == "原文"]
    return sorted(candidates, key=lambda n: -evidence[n-1]["ratio_score"])[:6]
