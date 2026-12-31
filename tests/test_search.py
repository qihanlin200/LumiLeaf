"""Bright Data SERP request and result mapping."""
import json
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QUrl

from lumileaf.research_agent.operations import RunLimit, search_academic
from lumileaf.research_agent.search import read_public_source, retrieve_web_evidence, search_web
from lumileaf.research_agent.search_ranking import match_score, ranked_candidates
from lumileaf.research_agent.workflow import execute
from lumileaf.ui.research import ResearchWorkspace


class SearchTests(unittest.TestCase):
    def test_crossref_matches_translated_concepts_without_counting_synonyms_twice(self):
        import httpx

        rows = [{"DOI": "10.1010/1", "title": ["Agent Memory Update"]},
                {"DOI": "10.1010/2", "title": ["Agent Behavior"]},
                {"DOI": "10.1010/3", "title": ["Study of Evolution and Evolving Methods"]}]
        response = httpx.Response(200, json={"message": {"items": rows}},
                                  request=httpx.Request("GET", "https://api.crossref.org/works"))
        with patch("httpx.get", return_value=response):
            hits = search_academic("Agent 记忆 进化")
        self.assertEqual([item["id"] for item in hits], ["10.1010/1"])

    def test_rank_before_reads_excludes_navigation_and_preserves_original_urls(self):
        def candidate(url, title):
            return dict(kind="web", id=url, url=url, title=title, level="搜索摘要")

        strong = candidate("https://example.org/p?id=1&utm_source=listing#abstract", "Evolving agent memory")
        different = candidate("https://example.org/p?id=2", "Agent memory")
        pages = [
            candidate("https://openreview.net/revisions?id=1", "Revision history for Evolving agent memory"),
            candidate("https://www.google.com/goto?url=opaque", "Evolving agent memory"),
            candidate("https://example.org/other", "Off-topic results"),
            candidate("https://example.org/p/?id=1", "Memory"),
            different, strong,
        ]
        read = Mock(side_effect=lambda item, *_: dict(item, level="原文", text="Agent memory"))
        results = retrieve_web_evidence("Agent 记忆进化", Mock(), Mock(), maximum=3,
                                        search=lambda _: pages, read=read)
        self.assertEqual([call.args[0] for call in read.call_args_list], [strong, different])
        self.assertEqual(results[0]["url"], strong["url"])
        self.assertEqual(ranked_candidates("revision history", pages[:2]), [pages[0]])

    def test_new_result_page_fills_holes_after_filtering_and_skips_duplicate_urls(self):
        first = dict(id="https://example.org/a?utm_source=test", title="Agent memory")
        second = dict(id="https://example.org/b", title="Agent memory")
        pages = [[dict(id="https://www.google.com/goto?url=opaque"), first],
                 [dict(id="https://example.org/a#notes", title="Memory"), second]]
        search = Mock(side_effect=pages)
        results = retrieve_web_evidence("agent memory", Mock(), Mock(), maximum=10,
                                        search=search, read=lambda item, *_: item)
        self.assertEqual(results, [first, second])
        self.assertEqual(search.call_count, 2)

    def test_rank_academic_candidates_across_pages_without_promoting_metadata(self):
        partial = dict(kind="academic", id="10.1234/a", title="Memory", level="题录")
        strong = dict(kind="academic", id="10.1234/B", title="Memory update in agents", level="题录")
        duplicate = dict(strong, id="10.1234/b")
        query = "Agent 记忆更新"
        self.assertGreater(match_score(query, strong), match_score(query, partial))
        self.assertEqual(match_score(query, dict(partial, title="Unrelated", text="Agent Memory Journal")), 0)
        self.assertEqual(ranked_candidates(query, [partial, strong, duplicate]), [strong, partial])
        self.assertEqual(strong["level"], "题录")

    def test_unrelated_second_page_is_not_read_when_first_page_has_topic_matches(self):
        first = dict(id="https://example.org/a", title="Agent memory")
        search = Mock(side_effect=[[first], [dict(id="https://example.org/b", title="Unrelated")]])
        read = Mock(side_effect=lambda item, *_: item)
        results = retrieve_web_evidence("agent memory", Mock(), Mock(), search=search, read=read)
        self.assertEqual(results, [first])
        self.assertEqual(read.call_count, 1)

    def test_public_source_matches_translated_terms_and_discards_repeated_headings(self):
        import httpx

        url = "https://example.org/article"
        entry = dict(kind="web", url=url, title="Memory update", level="搜索摘要", text="Snippet")
        paragraph = "We evaluate evolving memory over repeated trials."
        html = f"<h1>Memory update</h1><p>{paragraph}</p><p>{paragraph}</p>"
        response = httpx.Response(200, text=html, request=httpx.Request("GET", url))
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("93.184.215.14", 443))]), \
             patch("lumileaf.research_agent.search.httpx.stream", return_value=nullcontext(response)):
            result = read_public_source(entry, "记忆进化", RunLimit())
        self.assertEqual(result["level"], "原文")
        self.assertEqual(result["text"], paragraph)

    def test_public_source_http_status_logs_status_and_safe_redirect(self):
        import httpx

        url = "https://example.org/article?token=secret"
        response = httpx.Response(403, headers={"location": "https://example.org/login?key=private"},
                                  request=httpx.Request("GET", url))
        entry = dict(kind="web", url=url, title="Example", level="搜索摘要", text="Summary")
        with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("93.184.215.14", 443))]), \
             patch("lumileaf.research_agent.search.httpx.stream", return_value=nullcontext(response)), \
             patch("lumileaf.research_agent.search.log") as log:
            result = read_public_source(entry, "example", RunLimit())

        self.assertIs(result, entry)
        message = log.warning.call_args.args[0].format(*log.warning.call_args.args[1:])
        self.assertIn("HTTP 403", message)
        self.assertIn("example.org/article", message)
        self.assertIn("example.org/login", message)
        self.assertNotIn("secret", message)
        self.assertNotIn("private", message)

    def test_brightdata_serp_results_become_web_evidence(self):
        response = Mock()
        response.json.return_value = {"status_code": 200, "body": json.dumps({"organic": [
            {"link": "https://example.org/one", "title": "First", "description": "Summary"},
            {"link": "https://example.org/untitled"},
            {"link": "https://example.org/two", "title": "Second"},
        ]})}
        post = Mock(return_value=response)
        with patch("lumileaf.research_agent.search.search_key", return_value="test-key"), \
             patch("lumileaf.research_agent.search.brightdata_zone", return_value="test-zone"), \
             patch("lumileaf.research_agent.search.httpx", SimpleNamespace(post=post)):
            results = search_web("学术 研究")

        response.raise_for_status.assert_called_once_with()
        self.assertEqual(post.call_args.args, ("https://api.brightdata.com/request",))
        self.assertEqual(post.call_args.kwargs["json"], {
            "zone": "test-zone", "url": "https://www.bing.com/search?q=%E5%AD%A6%E6%9C%AF+%E7%A0%94%E7%A9%B6&brd_json=1",
            "format": "json",
        })
        self.assertEqual([(item["url"], item["text"]) for item in results], [
            ("https://example.org/one", "Summary"),
            ("https://example.org/two", ""),
        ])

    def test_brightdata_requires_key_and_zone(self):
        with patch("lumileaf.research_agent.search.search_key", return_value=""):
            with self.assertRaisesRegex(ValueError, "API Key"):
                search_web("test")

    def test_google_engine_uses_google_serp_and_page_offset(self):
        response = Mock()
        response.json.return_value = {"status_code": 200, "body": json.dumps({"organic": [
            {"link": "https://example.org/google", "title": "Google result", "snippet": "Excerpt"},
        ]})}
        post = Mock(return_value=response)
        with patch("lumileaf.research_agent.search.search_key", return_value="test-key"), \
             patch("lumileaf.research_agent.search.brightdata_zone", return_value="test-zone"), \
             patch("lumileaf.research_agent.search.httpx", SimpleNamespace(post=post)):
            results = search_web("research agents", start=10, engine="google")
        self.assertEqual(post.call_args.kwargs["json"]["url"],
                         "https://www.google.com/search?q=research+agents&brd_json=1&start=10")
        self.assertEqual(results[0]["text"], "Excerpt")

    def test_bing_second_page_uses_first_parameter(self):
        response = Mock()
        response.json.return_value = {"organic": []}
        post = Mock(return_value=response)
        with patch("lumileaf.research_agent.search.search_key", return_value="test-key"), \
             patch("lumileaf.research_agent.search.brightdata_zone", return_value="test-zone"), \
             patch("lumileaf.research_agent.search.httpx", SimpleNamespace(post=post)):
            search_web("test", start=10)
        self.assertIn("&first=11", post.call_args.kwargs["json"]["url"])

    def test_workflow_uses_run_search_engine(self):
        run = {"workflow": {}, "evidence": [], "scanned": 0, "academic": False,
               "paper_search": False, "web_search": True, "search_engine": "google",
               "question": "research agents", "history": "", "plan": "", "query": "research agents"}
        captured = []

        def web_evidence(query, limit, emit, *, search, maximum, questions):
            self.assertEqual(maximum, 10)
            search("test", start=10)
            return []

        def model(config, key, messages, on_chunk=None, *, cancel=None):
            if "判断用户当前的意图" in messages[0]["content"]:
                return '{"mode":"chat","source":"model"}'
            return "完成。"

        with patch("lumileaf.research_agent.workflow.retrieve_web_evidence", side_effect=web_evidence), \
             patch("lumileaf.research_agent.workflow.search_web",
                   side_effect=lambda query, **kwargs: captured.append(kwargs) or []):
            execute(run, [], {"model": "fake"}, "", "dark", RunLimit(),
                    lambda *args: None, model=model, academic=lambda query: [])
        self.assertEqual(captured, [{"engine": "google", "start": 10, "timeout": 90}])
        with patch("lumileaf.research_agent.search.search_key", return_value="test-key"), \
             patch("lumileaf.research_agent.search.brightdata_zone", return_value=""):
            with self.assertRaisesRegex(ValueError, "SERP Zone"):
                search_web("test")

    def test_brightdata_inner_error_is_not_treated_as_empty_results(self):
        response = Mock()
        response.json.return_value = {"status_code": 403, "body": ""}
        with patch("lumileaf.research_agent.search.search_key", return_value="test-key"), \
             patch("lumileaf.research_agent.search.brightdata_zone", return_value="test-zone"), \
             patch("lumileaf.research_agent.search.httpx", SimpleNamespace(post=Mock(return_value=response))):
            with self.assertRaisesRegex(ValueError, "HTTP 403"):
                search_web("test")

    def test_web_search_stops_at_five_when_three_pages_have_original_text(self):
        pages = [dict(id=str(i), kind="web", level="搜索摘要", text="snippet") for i in range(10)]
        calls = []

        def read(item, query, limit):
            calls.append(item["id"])
            return dict(item, level="原文") if int(item["id"]) < 3 else item

        results = retrieve_web_evidence("question", Mock(), lambda *args: None,
                                        search=lambda query: pages, read=read)
        self.assertEqual(calls, [str(i) for i in range(5)])
        self.assertEqual(len(results), 5)

    def test_web_reads_follow_configured_budget_and_deduplicate_pages(self):
        pages = [dict(id=str(i), level="搜索摘要") for i in range(18)]
        results = retrieve_web_evidence("question", Mock(), Mock(), maximum=15,
                                        search=lambda q, start=0: pages[start:start+10],
                                        read=lambda item, *_: item)
        self.assertEqual(results, pages[:15])

    def test_web_search_extends_to_ten_when_original_text_is_scarce(self):
        pages = [dict(id=str(i), kind="web", level="搜索摘要", text="snippet") for i in range(10)]
        calls = []

        def read(item, query, limit):
            calls.append(item["id"])
            return dict(item, level="原文") if item["id"] == "0" else item

        results = retrieve_web_evidence("question", Mock(), lambda *args: None,
                                        search=lambda query: pages, read=read)
        self.assertEqual(calls, [str(i) for i in range(10)])
        self.assertEqual(len(results), 10)

    def test_failed_second_serp_page_keeps_first_page_evidence(self):
        pages = [dict(id=str(i), kind="web", level="搜索摘要", text="snippet") for i in range(7)]

        def search(query, *, start=0):
            if start:
                raise ValueError("second page unavailable")
            return pages

        results = retrieve_web_evidence("question", Mock(), lambda *args: None,
                                        search=search, read=lambda item, *_: item)
        self.assertEqual(len(results), 7)

    def test_both_search_buttons_use_web_and_crossref(self):
        run = {"workflow": {}, "evidence": [], "scanned": 0, "academic": True,
               "paper_search": True, "web_search": True, "question": "research agents",
               "history": "", "plan": "", "query": "research agents"}
        web = dict(id="https://example.org/web", url="https://example.org/web", kind="web",
                   title="Web", text="web evidence", level="原文")
        paper = dict(id="paper", url="https://example.org/paper", kind="academic",
                     title="Paper", text="paper evidence", level="题录")
        web_search = Mock(return_value=[web])
        crossref = Mock(return_value=[paper])

        def model(config, key, messages, on_chunk=None, *, cancel=None):
            if "判断用户当前的意图" in messages[0]["content"]:
                return '{"mode":"chat","source":"model"}'
            return "两条来源均已查阅。"

        with patch("lumileaf.research_agent.workflow.retrieve_web_evidence", web_search), \
             patch("lumileaf.research_agent.workflow.read_public_source", side_effect=lambda item, *_: item):
            status, _ = execute(run, [], {"model": "fake"}, "", "dark", RunLimit(),
                                lambda *args: None, model=model, academic=crossref)
        self.assertEqual(status, "已完成")
        web_search.assert_called_once()
        crossref.assert_called_once()

    def test_web_citation_has_detail_and_source_links_without_showing_url(self):
        workspace = SimpleNamespace(selected=lambda: {"runs": [{"evidence": [
            {"kind": "web", "url": "https://example.org/article"},
            {"kind": "academic", "url": "https://example.org/paper"},
        ]}]})
        self.assertEqual(ResearchWorkspace.citation_href(workspace, 0, 1), "research-content:0-1")
        self.assertEqual(ResearchWorkspace.web_citation_href(workspace, 0, 1), "research-web:0-1")
        self.assertEqual(ResearchWorkspace.citation_href(workspace, 0, 2), "research-content:0-2")
        self.assertEqual(ResearchWorkspace.web_citation_href(workspace, 0, 2), "")
        run = workspace.selected()["runs"][0]
        detail = SimpleNamespace(selected=workspace.selected, content=object(),
                                 show_detail=Mock())
        ResearchWorkspace.open_detail(detail, QUrl("research-content:0-1"))
        detail.show_detail.assert_called_once_with((run, 1, None), detail.content)
        detail.open_detail = Mock()
        ResearchWorkspace.open_pdf(detail, QUrl("research-web:0-1"))
        detail.open_detail.assert_called_once()
