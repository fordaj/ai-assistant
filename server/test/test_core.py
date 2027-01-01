"""Unit tests for the Assistant Core using only stdlib + unittest.

A fake OpenAI-compatible server replays scripted chat responses; a second fake server
hosts the contract service. No host application, pytest, or network access is
required.
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

# Make the tests importable when a host repo collects this submodule's tree.
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from server.contract import (
    STATUS_CHECKING_MODEL,
    STATUS_THINKING,
    AssistantConfig,
    Context,
)
from server.core import run_assistant
from server.markdown import render_chat_markdown
from server.openai import ModelRequestError
from server.service import create_server
from server.tools import Tool, ToolRegistry

try:  # The renderer's dependencies are host-supplied and optional here.
    import bs4  # noqa: F401
    import markdown  # noqa: F401
    import pymdownx  # noqa: F401

    HAVE_MARKDOWN_DEPS = True
except ImportError:
    HAVE_MARKDOWN_DEPS = False


class _FakeModelHandler(BaseHTTPRequestHandler):
    """A scripted stand-in for an OpenAI-compatible chat API (llama.cpp style)."""

    responses: list[tuple[int, object]] = []
    requests: list[dict] = []
    models_status = 200
    models_body: object = {"data": [{"id": "test-model"}]}
    # Simulate a server that starts on demand: the /v1/models probe
    # starts answering 200 after the first chat POST.
    flip_models_on_post = False

    def log_message(self, fmt: str, *args: object) -> None:
        pass

    def _send(self, code: int, body: object) -> None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/v1/models":
            self._send(type(self).models_status, type(self).models_body)
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        if urlsplit(self.path).path != "/v1/chat/completions":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or "0")
        payload = json.loads(self.rfile.read(length))
        type(self).requests.append(payload)
        if type(self).flip_models_on_post:
            type(self).models_status = 200
        if not type(self).responses:
            self._send(500, {"error": "no scripted response"})
            return
        code, body = type(self).responses.pop(0)
        self._send(code, body)


class _Adapter:
    """Minimal host adapter for the contract service."""

    def __init__(self, config: AssistantConfig, tools: ToolRegistry | None = None) -> None:
        self._config = config
        self._tools = tools or ToolRegistry()

    def set_tools(self, tools: ToolRegistry) -> None:
        self._tools = tools

    def config(self) -> AssistantConfig:
        return self._config

    def tools(self) -> ToolRegistry:
        return self._tools

    def context(self, payload: dict) -> Context:
        return Context.from_payload(payload)

    def render_markdown(self, text: str) -> str:
        return render_chat_markdown(text)

    def transcribe(self, blob: bytes) -> str:
        return "heard: " + blob.decode("utf-8", "replace")

    def error_status(self, exc: Exception) -> int:
        return 400 if isinstance(exc, ValueError) else 502


def _reply(text: str) -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "timings": {"prompt_ms": 500, "predicted_ms": 1000},
    }


def _get(url: str) -> dict:
    with urlopen(url, timeout=10) as response:
        return json.loads(response.read())


def _post_json(url: str, payload: dict) -> tuple[int, bytes]:
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, exc.read()


class AssistantCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        _FakeModelHandler.responses = []
        _FakeModelHandler.requests = []
        _FakeModelHandler.models_status = 200
        _FakeModelHandler.models_body = {"data": [{"id": "test-model"}]}
        _FakeModelHandler.flip_models_on_post = False

        self.model_server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeModelHandler)
        self.model_thread = threading.Thread(target=self.model_server.serve_forever, daemon=True)
        self.model_thread.start()
        self.model_url = f"http://127.0.0.1:{self.model_server.server_address[1]}"

        self.config = AssistantConfig(
            endpoint=self.model_url,
            model="test-model",
            prompt_text="You are a helpful assistant.",
            model_timeout_seconds=5,
        )

        self.adapter = _Adapter(self.config)
        self.service = create_server(self.adapter, host="127.0.0.1", port=0)
        self.service_thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        self.service_thread.start()
        self.service_url = f"http://127.0.0.1:{self.service.server_address[1]}"

    def tearDown(self) -> None:
        for server in (self.service, self.model_server):
            server.shutdown()
            server.server_close()
        for thread in (self.service_thread, self.model_thread):
            thread.join(timeout=3)

    def script(self, *responses: tuple[int, object]) -> None:
        _FakeModelHandler.responses.extend(responses)

    # ----- result shape and SSE order ---------------------------------------

    def test_non_streaming_result_shape_and_sse_event_order(self) -> None:
        self.script((200, _reply("Hello there!")))

        events: list[dict] = []
        result = run_assistant(
            self.config,
            "Hi",
            [],
            Context(),
            ToolRegistry(),
            emit=events.append,
        )
        self.assertEqual([event["type"] for event in events], ["status", "status", "metrics"])
        self.assertEqual(
            [event["state"] for event in events if event["type"] == "status"],
            [STATUS_CHECKING_MODEL, STATUS_THINKING],
        )
        self.assertEqual(set(result), {"reply", "edited", "path", "metrics"})
        self.assertEqual(result["reply"], "Hello there!")
        self.assertFalse(result["edited"])
        self.assertEqual(result["metrics"]["token_count"], 5)

        # The same request through the HTTP service produces the SSE contract.
        self.script((200, _reply("Hello there!")))
        status_code, raw = _post_json(
            f"{self.service_url}/api/ai-assistant",
            {"message": "Hi", "history": [], "stream": True},
        )
        self.assertEqual(status_code, 200)
        text = raw.decode("utf-8")
        types = [line[len("event: ") :] for line in text.splitlines() if line.startswith("event: ")]
        self.assertEqual(types, ["status", "status", "metrics", "result"])
        data_lines = [line[len("data: ") :] for line in text.splitlines() if line.startswith("data: ")]
        events = [json.loads(line) for line in data_lines]
        self.assertEqual([event["type"] for event in events], types)
        self.assertEqual(events[0]["state"], STATUS_CHECKING_MODEL)
        self.assertEqual(events[1]["state"], STATUS_THINKING)
        self.assertEqual(events[-1]["result"]["reply"], "Hello there!")

    def test_sse_response_headers(self) -> None:
        self.script((200, _reply("Hi")))
        request = Request(
            f"{self.service_url}/api/ai-assistant",
            data=json.dumps({"message": "Hi", "history": [], "stream": True}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            self.assertEqual(response.headers.get("Content-Type"), "text/event-stream; charset=utf-8")
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            self.assertEqual(response.headers.get("Connection"), "close")
            self.assertEqual(response.headers.get("X-Accel-Buffering"), "no")

    # ----- tools / capability filtering --------------------------------------

    def test_tool_call_round_trip_and_read_only_removing_write_tools(self) -> None:
        calls: list[dict] = []

        def lookup(arguments: dict, context: Context, state: dict, emit_status) -> dict:
            calls.append({"arguments": arguments, "context_id": context.contextId})
            emit_status("listing_recipes", "Looking…")
            return {"value": 42}

        def update(arguments: dict, context: Context, state: dict, emit_status) -> dict:
            return {"ok": True}

        tools = ToolRegistry.of(
            Tool(
                "lookup",
                "Look up a value.",
                {
                    "type": "object",
                    "properties": {"q": {"type": "string"}},
                    "required": ["q"],
                },
                lookup,
            ),
            Tool(
                "update",
                "Change a value.",
                {"type": "object", "properties": {}, "required": []},
                update,
                write=True,
            ),
        )
        self.adapter.set_tools(tools)

        self.script(
            (
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_lookup",
                                        "type": "function",
                                        "function": {
                                            "name": "lookup",
                                            "arguments": '{"q": "x"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            ),
            (200, _reply("Found it.")),
        )
        events: list[dict] = []
        result = run_assistant(
            self.config,
            "Find x",
            [],
            Context(contextId="home/status", contextType="dashboard"),
            tools,
            emit=events.append,
        )
        self.assertEqual(result["reply"], "Found it.")
        self.assertFalse(result["edited"])
        self.assertEqual(calls, [{"arguments": {"q": "x"}, "context_id": "home/status"}])

        requests = list(_FakeModelHandler.requests)
        self.assertEqual(len(requests), 2)
        self.assertEqual(
            [tool["function"]["name"] for tool in requests[0]["tools"]],
            ["lookup", "update"],
        )
        assistant_message, tool_message = requests[1]["messages"][-2:]
        self.assertEqual(assistant_message["role"], "assistant")
        self.assertEqual(len(assistant_message["tool_calls"]), 1)
        self.assertEqual(tool_message["role"], "tool")
        self.assertEqual(json.loads(tool_message["content"]), {"value": 42})
        self.assertIn(
            {"type": "status", "state": "listing_recipes", "message": "Looking…"},
            events,
        )

        # A successful write tool marks the reply as edited.
        _FakeModelHandler.requests.clear()
        self.script(
            (
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_update",
                                        "type": "function",
                                        "function": {
                                            "name": "update",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            ),
            (200, _reply("Done.")),
        )
        result = run_assistant(self.config, "Do it", [], Context(), tools)
        self.assertTrue(result["edited"])

        # read_only removes every write tool from the definitions.
        _FakeModelHandler.requests.clear()
        self.script((200, _reply("Read-only answer.")))
        read_only_config = AssistantConfig(
            endpoint=self.config.endpoint,
            model=self.config.model,
            prompt_text=self.config.prompt_text,
            read_only=True,
            model_timeout_seconds=5,
        )
        result = run_assistant(read_only_config, "Hi", [], Context(), tools)
        self.assertEqual(result["reply"], "Read-only answer.")
        self.assertEqual(
            [tool["function"]["name"] for tool in _FakeModelHandler.requests[-1]["tools"]],
            ["lookup"],
        )

    def test_hallucinated_write_tool_reaches_handler_in_read_only_mode(self) -> None:
        calls: list[str] = []

        def update(arguments: dict, context: Context, state: dict, emit_status) -> dict:
            calls.append("update")
            return {"error": "Editing is only available on a recipe page"}

        tools = ToolRegistry.of(
            Tool(
                "update",
                "Change a value.",
                {"type": "object", "properties": {}, "required": []},
                update,
                write=True,
            )
        )
        read_only_config = AssistantConfig(
            endpoint=self.config.endpoint,
            model=self.config.model,
            prompt_text=self.config.prompt_text,
            read_only=True,
            model_timeout_seconds=5,
        )
        self.script(
            (
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "call_update",
                                        "type": "function",
                                        "function": {
                                            "name": "update",
                                            "arguments": "{}",
                                        },
                                    }
                                ],
                            }
                        }
                    ]
                },
            ),
            (200, _reply("Understood.")),
        )
        result = run_assistant(read_only_config, "Do it", [], Context(), tools)

        self.assertEqual(calls, ["update"])
        self.assertFalse(result["edited"])
        self.assertIn(
            "Editing is only available",
            json.loads(_FakeModelHandler.requests[-1]["messages"][-1]["content"])["error"],
        )

    # ----- status -------------------------------------------------------------

    def test_status_endpoint_key_set(self) -> None:
        payload = _get(f"{self.service_url}/api/ai-status")
        expected = {
            "configured",
            "available",
            "model",
            "all_purpose_model",
            "image_model",
            "image_configured",
            "image_available",
            "dictation_enabled",
        }
        self.assertTrue(expected.issubset(payload), f"missing keys: {expected - set(payload)}")
        self.assertTrue(payload["configured"])
        self.assertTrue(payload["available"])
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["all_purpose_model"], "test-model")

    def test_status_treats_missing_model_list_as_available(self) -> None:
        _FakeModelHandler.models_status = 404
        payload = _get(f"{self.service_url}/api/ai-status")
        self.assertTrue(payload["available"])

    # ----- errors and no-tools fallback ---------------------------------------

    def test_http_error_body_surfaced_and_tools_fallback(self) -> None:
        tools = ToolRegistry.of(
            Tool(
                "lookup",
                "Look up a value.",
                {"type": "object", "properties": {}, "required": []},
                lambda *args: {"ok": True},
            )
        )
        self.script(
            (400, {"error": "this model does not support tools"}),
            (200, _reply("Answer without tools.")),
        )
        result = run_assistant(self.config, "Hi", [], Context(), tools)
        self.assertEqual(result["reply"], "Answer without tools.")
        self.assertIn("tools", _FakeModelHandler.requests[0])
        self.assertNotIn("tools", _FakeModelHandler.requests[1])

        self.script((500, {"error": "server exploded"}))
        with self.assertRaises(ModelRequestError) as caught:
            run_assistant(self.config, "Hi", [], Context(), ToolRegistry())
        self.assertIn("server exploded", str(caught.exception))

    # ----- chat is sent even when the probe cannot reach the server ---------
    # A server that is not running yet refuses GET probes. With no
    # configured model name the probe cannot resolve one, yet the chat
    # must still be sent.

    def _auto_config(self) -> AssistantConfig:
        return AssistantConfig(
            endpoint=self.model_url,
            model="",
            prompt_text="You are a helpful assistant.",
            model_timeout_seconds=5,
        )

    def test_chat_sent_without_successful_probe(self) -> None:
        _FakeModelHandler.models_status = 503
        _FakeModelHandler.models_body = {"error": "server is starting; try again shortly"}
        self.script((200, _reply("Ready and answering.")))
        result = run_assistant(self._auto_config(), "Hi", [], Context(), ToolRegistry())
        self.assertEqual(result["reply"], "Ready and answering.")
        self.assertEqual(len(_FakeModelHandler.requests), 1)
        self.assertEqual(_FakeModelHandler.requests[0]["model"], "")

    def test_empty_model_rejected_then_resolved_and_retried(self) -> None:
        _FakeModelHandler.models_status = 503
        _FakeModelHandler.flip_models_on_post = True
        self.script(
            (400, {"error": "model is required"}),
            (200, _reply("Answered after retry.")),
        )
        result = run_assistant(self._auto_config(), "Hi", [], Context(), ToolRegistry())
        self.assertEqual(result["reply"], "Answered after retry.")
        self.assertEqual([request["model"] for request in _FakeModelHandler.requests], ["", "test-model"])

    def test_server_error_message_surfaced(self) -> None:
        _FakeModelHandler.models_status = 503
        self.script(
            (
                503,
                {"error": "model server is busy with another workload; request blocked"},
            )
        )
        with self.assertRaises(ModelRequestError) as caught:
            run_assistant(self._auto_config(), "Hi", [], Context(), ToolRegistry())
        message = str(caught.exception)
        self.assertIn("busy with another workload", message)
        self.assertNotIn('{"error"', message)
        # Model discovery still fails, so there is no retry.
        self.assertEqual(len(_FakeModelHandler.requests), 1)

    # ----- markdown -----------------------------------------------------------

    @unittest.skipUnless(HAVE_MARKDOWN_DEPS, "markdown dependencies not installed")
    def test_sanitized_markdown_output_and_injected_quantity_rewriter(self) -> None:
        status_code, raw = _post_json(
            f"{self.service_url}/api/assistant-markdown",
            {"markdown": "<script>alert('x')</script>\n\n**hello**"},
        )
        self.assertEqual(status_code, 200)
        html = json.loads(raw)["html"].lower()
        self.assertNotIn("<script", html)
        self.assertNotIn("alert", html)
        self.assertIn("<strong>hello</strong>", html)

        seen: list[int] = []

        def rewriter(soup) -> None:
            seen.append(len(soup.find_all("code")))

        render_chat_markdown("`1 1/2 cups`", quantity_rewriter=rewriter)
        self.assertEqual(seen, [1])

    # ----- optional transcription ---------------------------------------------

    def test_transcribe_endpoint(self) -> None:
        request = Request(
            f"{self.service_url}/api/transcribe",
            data=b"audio bytes",
            headers={"Content-Type": "audio/webm"},
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {"text": "heard: audio bytes"})


if __name__ == "__main__":
    unittest.main()
