"""Offline tests for source-bound terminology in reading and research."""
import json
from unittest import TestCase
from unittest.mock import Mock

from lumileaf.research_agent.context_capacity import request_with_evidence
from lumileaf.research_agent.evidence_context import evidence_glossary
from lumileaf.research_agent.materials import render_passage
from lumileaf.research_agent.interactions import snapshot_question
from lumileaf.research_agent.model_fallback import answer
from lumileaf.research_agent.nodes.intent import respond
from lumileaf.services.academic_writing import ACADEMIC_WRITING, definitions, glossary, term_index
from lumileaf.services.analysis import run_analysis


class TerminologyTests(TestCase):
    def test_explicit_definitions_preserve_spelling_and_original_location(self):
        rows = [
            ("a", "E1", "Agent 使用 ACE、ADAS 和 RAG。"),
            ("a", "E3", "介绍Automated Design of\nAgentic Systems (ADAS)."),
            ("a", "E4", "ACE（Agentic Context Engineering）. Retrieval-Augmented Generation (RAG)."),
            ("b", "E5", "ACE stands for Automatic Code Editing. ADAS 未展开。"),
        ]
        table = term_index(rows)
        self.assertEqual(table[("a", "ADAS", "Automated Design of Agentic Systems")], "E3")
        self.assertEqual(table[("a", "RAG", "Retrieval-Augmented Generation")], "E4")
        self.assertEqual(table[("a", "Agent", "")], "E1")
        self.assertEqual(table[("a", "ACE", "Agentic Context Engineering")], "E4")
        self.assertEqual(table[("b", "ACE", "Automatic Code Editing")], "E5")
        self.assertIn(("b", "ADAS", ""), table)
        self.assertNotIn(("a", "ADAS", ""), table)
        self.assertFalse(list(definitions("ACE (see Figure 3). No explicit definition of RAG.")))

    def test_glossary_is_optional_and_keeps_complete_entries(self):
        rows = [("a", "E1", "Agentic Context Engineering (ACE). Agent uses RAG.")]
        expanded = set(definitions("ACE（Agentic Context Engineering）"))
        text = glossary(rows, expanded=expanded)
        self.assertIn("E1 · ACE（Agentic Context Engineering） 前文已展开", text)
        self.assertNotIn("RAG（", text)
        self.assertEqual(glossary(rows, room=20), "")
        self.assertLessEqual(len(glossary(rows * 10, room=115).encode()), 115)
        self.assertNotIn("前文已展开", glossary(rows))

    def test_index_never_changes_originals_or_displaces_evidence(self):
        source = [dict(kind="paper", id="a", text="Agentic Context Engineering (ACE).")]
        body = render_passage(1, source[0], None)
        def prepare(room):
            return "写作", "问题", body, dict(visible=[1], skipped=[])
        def request(config):
            return request_with_evidence(config, prepare, lambda s, p: p, Mock(),
                                         originals=source, term_sources=source)
        ordinary, view = request(dict(max_input_tokens=32 + (len(("写作问题" + body).encode()) + 2)//3))
        self.assertEqual(ordinary, "问题" + body)
        self.assertEqual(view["evidence_bytes"], len(body.encode()))
        prompt, view = request(dict(model="deepseek-flash", endpoint="https://api.deepseek.com/v1"))
        self.assertTrue(view["stable_originals"])
        self.assertEqual(json.loads(prompt)["originals"], [body])
        self.assertIn("E1 · ACE（Agentic Context Engineering）", json.loads(prompt)["context"])

    def test_hidden_text_metadata_and_separate_spans_cannot_supply_definitions(self):
        first = "Agentic Context Engineering"
        text = first + " hidden " + "(ACE)."
        evidence = [
            dict(id="a", text=text, calculated="Language Model (LM)"),
            dict(id="b", kind="academic", text="Automatic Code Editing (ACE)"),
            dict(id="c", kind="web", text="Alpha Beta (AB)"),
            dict(id="d", text="Automatic Code Evaluation (ACE)"),
        ]
        view = dict(visible=[1, 2, 3], excerpts=[dict(ref=1, spans=[[0, len(first)], [len(text)-6, len(text)]])])
        result = evidence_glossary(evidence, view)
        self.assertIn("E1 · ACE", result)
        for invalid in ("ACE（", "LM", "AB", "E2", "E3", "E4", "hidden"):
            self.assertNotIn(invalid, result)

    def test_reading_modes_use_same_policy_and_only_original_definitions(self):
        for mode, expected in (("quick", 1), ("full", 1), ("deep", 2)):
            with self.subTest(mode=mode):
                model = Mock(return_value="模型写下 Automatic Code Editing (ACE)")
                run_analysis([(2, "Agentic Context Engineering (ACE).")], {}, "", mode, model, Mock())
                self.assertEqual(model.call_count, expected)
                for call in model.call_args_list:
                    system, user = call.args[2][:2]
                    self.assertIn(ACADEMIC_WRITING, system["content"])
                    self.assertNotIn("Agentic Context Engineering", system["content"])
                    index = user["content"].split("术语索引（原文位置")[-1]
                    self.assertIn("p.3 · ACE（Agentic Context Engineering）", index)
                    self.assertNotIn("Automatic Code Editing", index)

    def test_quick_read_does_not_pull_in_omitted_definitions(self):
        pages = [(n, "Body " * 2000) for n in range(10)]
        pages[0] = (0, "Introduction\nACE " + "body " * 2000)
        pages[4] = (4, "Agentic Context Engineering (ACE).")
        model = Mock(return_value="摘要")
        run_analysis(pages, {}, "", "quick", model, Mock())
        user = model.call_args.args[2][1]["content"]
        self.assertIn("p.1 · ACE", user)
        self.assertNotIn("Agentic Context Engineering", user)

    def test_segment_expansions_do_not_suppress_the_standalone_final_report(self):
        pages = [(n, "Large Language Model (LLM)") for n in range(21)]
        model = Mock(return_value="LLM（Large Language Model）")
        run_analysis(pages, {}, "", "deep", model, Mock())
        first, second, final = [call.args[2][1]["content"] for call in model.call_args_list]
        self.assertNotIn("前文已展开", first)
        self.assertIn("p.21 · LLM（Large Language Model） 前文已展开", second)
        self.assertNotIn("前文已展开", final)

    def test_research_chat_fallback_and_side_questions(self):
        run = dict(question="为什么用 Agent？", workflow={}, evidence=[
            dict(id="a", text="Agentic Context Engineering (ACE)"),
            dict(id="b", level="题录", text="Automatic Code Editing (ACE)")])
        for action in (lambda call: respond(run, call, Mock()),
                       lambda call: answer(run, {}, 0, Mock(), call)):
            call = Mock(return_value="解释")
            action(call)
            self.assertIn(ACADEMIC_WRITING, call.call_args.args[0])
        messages, refs = snapshot_question(run, dict(question="解释一下 ACE"))
        self.assertEqual(refs, {1})
        self.assertIn(ACADEMIC_WRITING, messages[0]["content"])
        self.assertIn("E1 · ACE（Agentic Context Engineering）", messages[-1]["content"])
        self.assertNotIn("Automatic Code Editing", str(messages))
