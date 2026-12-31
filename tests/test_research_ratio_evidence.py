"""Offline regression for proportion retrieval and uncited counterevidence."""
from fractions import Fraction
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from lumileaf.research_agent.operations import RunLimit, collect_local
from lumileaf.research_agent.ratio_evidence import targets, select, core_refs
from lumileaf.research_agent.review_materials import review_sources
from lumileaf.research_agent.evidence_context import evidence_view
from lumileaf.services.retrieval import Passage


class RatioTests(TestCase):
    def setUp(self):
        self.question = "负迁移占五分之一，分母和混入失败经验的比例能直接比较吗？"
        rows = ["20% of our training data was removed.", "Table 4 Effects vs baseline.",
                "See Table 4. Negative transfer occurs in 20% of pairs.",
                "The experience pool has success ratios of 20%, 50% and 80%.",
                "Negative transfer was measured in 120% of tasks."]
        self.paper = SimpleNamespace(pages={i:[Passage(i, row, ())] for i,row in enumerate(rows)})
        self.hits = [dict(page=0, text="baseline " * 30) for _ in range(40)]

    def test_exact_proportions_and_scope(self):
        for term in ("五分之一", "20.0％", "1/5"):
            self.assertEqual(targets(term + "的分母"), {Fraction(1, 5)})
        self.assertEqual(targets("ratio of one quarter"), {Fraction(1, 4)})
        for q in ("阅读第 1/2 章", "比例为 1/0", "第三节 20%", "逐页分析占比20%"):
            self.assertFalse(targets(q))

    def locate(self, directed=False):
        return select(self.paper, self.question, targets(self.question), self.hits, lambda: None,
                      directed=directed, allowance=800)

    def test_same_number_without_metric_is_not_evidence(self):
        selected = self.locate()
        self.assertEqual({r["page"] for r in selected if r.get("ratio_role")}, {1, 2, 3})
        self.assertEqual(next(r["ratio_role"] for r in selected if r["page"] == 1), "关联表")
        self.assertLess(len(selected), len(self.hits))
        self.assertTrue(all(row in self.locate(True) for row in self.hits))
        self.assertEqual(len(self.locate(True)), len(self.hits)+3)

    def test_no_broadening_explicit_page_scope(self):
        limit = RunLimit()
        limit.papers = Mock()
        limit.papers.lookup.return_value = (self.hits, [], True)
        run = dict(scanned=0, evidence=[], query="rate", question="只读第1页，"+self.question)
        entries,_ = collect_local(run, [dict(id="p", title="Paper", kind="paper")], limit, lambda *a: None)
        limit.papers.cached.assert_not_called()
        self.assertEqual(len(entries), len(self.hits))

    def test_uncited_pages_are_protected_without_leaking_into_restricted_edits(self):
        rows = [dict(row, kind="paper", level="原文", id="p") for row in self.locate()]
        state = dict(tasks=[], purpose="general")
        cited = len(rows)
        order, protected = review_sources(state,rows,[cited])
        self.assertEqual(protected, set(core_refs(rows)))
        self.assertEqual(len(protected), 3)
        self.assertIn(cited, order)
        _,view = evidence_view(state, rows, lambda *a: None, restrict={cited})
        self.assertEqual(view["visible"], [cited])
        _,view = evidence_view(state, rows, lambda *a: None, first=[cited])
        self.assertEqual(view["visible"][:3], core_refs(rows))
