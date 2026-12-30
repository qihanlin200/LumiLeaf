"""Use a real local Codex binary with synthetic Responses events, never an external model."""
import json
import os
from threading import Event
import unittest
from unittest.mock import Mock, patch

from lumileaf.services import codex_runtime as runtime
from lumileaf.services.research_engines import executable
from lumileaf.research_agent.operations import RunLimit
from lumileaf.research_agent.policy import Allowance, resolve


def events(number, item):
    response = dict(id=f"resp_{number}", model="deepseek-flash", status="in_progress", output=[])
    yield dict(type="response.created", response=dict(response))
    stub = dict(item, status="in_progress")
    if item["type"] == "function_call":
        stub["arguments"] = ""
    else:
        stub["content"] = []
    yield dict(type="response.output_item.added", output_index=0, item=stub)
    if item["type"] == "message":
        yield dict(type="response.output_text.delta", output_index=0, content_index=0, item_id=item["id"],
                   delta=item["content"][0]["text"])
    yield dict(type="response.output_item.done", output_index=0, item=item)
    response.update(output=[item], status="completed", usage=dict(input_tokens=50, output_tokens=15, total_tokens=65))
    yield dict(type="response.completed", response=response)


class RuntimeTests(unittest.TestCase):
    def test_relay_applies_composer_effort_without_replacing_other_parameters(self):
        for preference, expected in (("low", "low"), ("medium", "high"), ("high", "high"), ("max", "max")):
            limit = RunLimit()
            limit.allowance = Allowance(resolve(), {})
            limit.reserve_review = 0
            config = dict(model="deepseek-flash", endpoint="https://api.deepseek.com", reasoning_effort=preference)
            raw = json.dumps(dict(model=config["model"], tools=[], reasoning=dict(effort="low", summary="auto")))

            async def model(url, headers, payload, consume, cancel):
                self.assertEqual(payload["reasoning"], {"effort": expected, "summary": "auto"})
                consume('data: {"type":"response.completed","response":{"output":[]}}')

            with patch.object(runtime, "cancellable_stream", model):
                runtime.forward((Mock(), raw.encode(), Event()), config, "fake", [], limit, Mock())

    def test_endpoints(self):
        self.assertEqual(runtime.response_url("https://api.deepseek.com/v1/"), "https://api.deepseek.com/responses")
        self.assertEqual(runtime.response_url("http://localhost:3000/v1"), "http://localhost:3000/v1/responses")
        with self.assertRaises(runtime.EngineError):
            runtime.response_url("http://example.org/v1")

    def test_no_builtin_tool_execution(self):
        for item in (dict(type="function_call", name="exec_command"), dict(type="custom_tool_call", name="apply_patch"),
                     dict(type="web_search_call")):
            self.assertFalse(runtime._event_allowed(dict(type="response.output_item.done", item=item), {"library"}))
            self.assertFalse(runtime._event_allowed(dict(type="response.completed", response={"output": [item]}),
                                                    {"library"}))

    def test_unsupported_provider_and_budget_fail_closed(self):
        from lumileaf.research_agent.policy import Exhausted
        limit = RunLimit()
        limit.allowance = Allowance(resolve({"max_model_calls": 1}), {})
        limit.reserve_review = 0
        config = dict(model="deepseek-flash", endpoint="https://api.deepseek.com")
        request = Mock(), b'{"model":"deepseek-flash","tools":[]}', Event()
        with patch.object(runtime, "cancellable_stream", side_effect=ValueError("API 请求失败（HTTP 404）")) as post:
            with self.assertRaisesRegex(runtime.EngineError, "/responses"):
                runtime.forward(request, config, "fake", [], limit, Mock())
            self.assertTrue(request[2].is_set())
            with self.assertRaises(Exhausted):
                runtime.forward(request, config, "fake", [], limit, Mock())
            post.assert_awaited_once()

    def test_trace_contains_only_conversation_and_tools(self):
        rows = runtime._trace_messages([
            dict(type="message", role="user", content=[dict(type="input_text", text="question")]),
            dict(type="reasoning", content="private"),
            dict(type="message", role="developer", content="private"),
            dict(type="function_call", name="library", arguments="{}"),
            dict(type="function_call_output", output="evidence")])
        self.assertEqual([r["content"] for r in rows], ["question", "library {}", "evidence"])

    @unittest.skipUnless(os.getenv("LUMILEAF_TEST_CODEX") == "1", "opt in to local Codex/loopback integration")
    def test_real_app_server(self):
        calls, tools, trace = [], [], []
        limit = RunLimit(35)
        limit.allowance = Allowance(resolve(), {})
        limit.reserve_review = 1
        config = dict(model="deepseek-flash", endpoint="https://api.deepseek.com/v1", codex_executable=executable())
        self.assertTrue(config["codex_executable"])
        specs = [dict(name="library", description="查找本地原文", inputSchema=dict(type="object",
                      properties={"query": {"type": "string"}}, required=["query"], additionalProperties=False))]

        async def model(url, headers, payload, consume, cancel):
            calls.append(payload)
            self.assertEqual(headers, {"Authorization": "Bearer mock-secret"})
            self.assertEqual(url, "https://api.deepseek.com/responses")
            self.assertEqual([t["name"] for t in payload["tools"]], ["library"])
            self.assertEqual(payload["model"], "deepseek-flash")
            if len(calls) == 1:
                item = dict(type="function_call", id="fc_1", call_id="call_1", name="library",
                            arguments='{"query":"research"}', status="completed")
            else:
                self.assertIn("E1", str(payload["input"]))
                item = dict(type="message", id="msg_2", role="assistant", status="completed",
                            content=[dict(type="output_text", text="结果【E1】", annotations=[])])
            for event in events(len(calls), item):
                consume("data: " + json.dumps(event))

        def invoke(name, args):
            tools.append((name, args))
            return True, "【E1】research"

        with patch.object(runtime, "cancellable_stream", model):
            result = runtime.run_turn(config, "mock-secret", "Use the library.", "research", specs, invoke, limit,
                                      lambda *args: trace.append(args))
        self.assertEqual(result, "结果【E1】")
        self.assertEqual(len(calls), 2)
        self.assertEqual(tools, [("library", {"query": "research"})])
        self.assertEqual(limit.allowance.snapshot()["model_calls"], 2)
        self.assertNotIn("mock-secret", str(trace) + str(calls))

    @unittest.skipUnless(os.getenv("LUMILEAF_TEST_CODEX") == "1", "opt in to local Codex/loopback integration")
    def test_real_research_turn_through_publication(self):
        import httpx
        from lumileaf.research_agent.service import execute_run, prepare_run

        sources = [dict(kind="text", id="doc", title="Study", text="research findings")]
        config = dict(model="deepseek-flash", endpoint="https://api.deepseek.com", research_engine="codex",
                      codex_executable=executable())
        run = prepare_run(dict(id="topic", runs=[]), sources, "research", config, force_research=True,
                          web_search=True, policy=dict(skills=[]), defer_versions=True)
        requests = []
        output = []

        def upstream(request):
            data = json.loads(request.content)
            requests.append(request.url.path)
            self.assertEqual(request.headers["authorization"], "Bearer mock-secret")
            self.assertEqual(data["model"], "deepseek-flash")
            if request.url.path == "/chat/completions":
                self.assertIn("research findings", data["messages"][-1]["content"])
                verdict = json.dumps(dict(verdict="PASS", covers_request=True, coverage=[[1]]))
                lines = [dict(choices=[dict(delta=dict(content=verdict), finish_reason="stop")])]
            else:
                self.assertEqual({t["name"] for t in data["tools"]}, {"library", "search"})
                if len(requests) == 1:
                    item = dict(type="function_call", id="fc_1", call_id="call_1", name="library",
                                arguments='{"query":"research"}', status="completed")
                else:
                    self.assertIn("research findings", str(data["input"]))
                    item = dict(type="message", id="msg_2", role="assistant", status="completed",
                                content=[dict(type="output_text", text="研究发现【E1】。", annotations=[])])
                lines = events(len(requests), item)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text="".join("data: " + json.dumps(row) + "\n\n" for row in lines))

        with patch("lumileaf.services.network.client_options", return_value={"transport": httpx.MockTransport(upstream)}):
            execute_run(run, sources, config, "mock-secret", None, RunLimit(30),
                        lambda kind, event: output.append(event))
        self.assertEqual(output[-1]["value"], ("已完成", "研究发现【E1】。"))
        self.assertEqual(requests, ["/responses", "/responses", "/chat/completions"])
        self.assertEqual(run["workflow"]["usage"]["model_calls"], 3)
        self.assertEqual(run["workflow"]["publication"]["verdict"], "PASS")
        self.assertNotIn("mock-secret", str(output))
