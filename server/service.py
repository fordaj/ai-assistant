"""A small stdlib HTTP service implementing the documented client contract.

The service owns HTTP details (routing, JSON bodies, SSE framing) only. All
host-specific decisions go through :class:`HostAdapter`:

    config()             -> AssistantConfig (re-read on every request)
    tools()              -> ToolRegistry
    context(payload)     -> Context for this request
    render_markdown(s)   -> sanitized HTML fragment
    transcribe(blob)     -> transcript text
    error_status(exc)    -> HTTP status code for an error

``transcribe`` is optional: if the adapter does not implement it, the endpoint
answers 404. A host may also expose ``status_extras() -> dict`` to add keys to
``/api/ai-status`` (for example an image model or dictation flag).

Endpoints::

    GET  /api/ai-status
    POST /api/ai-assistant        (``stream: true`` -> SSE, else JSON)
    POST /api/assistant-markdown
    POST /api/transcribe          (optional)
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from .contract import EVENT_ERROR, EVENT_RESULT, STATUS_ERROR, AssistantConfig, Context
from .core import run_assistant
from .ollama import ModelRequestError, ModelUnavailable, status as model_status
from .tools import ToolRegistry


@runtime_checkable
class HostAdapter(Protocol):
    """Everything a host must provide to run the service."""

    def config(self) -> AssistantConfig:
        """Return current model/policy settings; re-read for each request."""
        ...

    def tools(self) -> ToolRegistry:
        """Return the tools this host exposes to the model."""
        ...

    def context(self, payload: dict[str, Any]) -> Context:
        """Map a request body to the generic context payload."""
        ...

    def render_markdown(self, text: str) -> str:
        """Render untrusted Markdown to a sanitized HTML fragment."""
        ...

    def transcribe(self, blob: bytes) -> str:
        """Transcribe a recorded audio clip to text (optional)."""
        ...

    def error_status(self, exc: Exception) -> int:
        """Map a raised exception to an HTTP status code."""
        ...


class _BadRequest(ValueError):
    pass


def _make_handler(adapter: HostAdapter) -> type[BaseHTTPRequestHandler]:
    class AssistantHandler(BaseHTTPRequestHandler):
        server_version = "ai-assistant/0.1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            # The host owns logging; keep the service quiet by default.
            pass

        # ----- response helpers ------------------------------------------------

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, default=str, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_bytes(self) -> bytes:
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError as exc:
                raise _BadRequest("Invalid Content-Length") from exc
            if length < 0 or length > 64 * 1024 * 1024:
                raise _BadRequest("Invalid request size")
            return self.rfile.read(length)

        def _read_json(self) -> dict[str, Any]:
            try:
                payload = json.loads(self._read_bytes().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise _BadRequest("Expected a JSON object") from exc
            if not isinstance(payload, dict):
                raise _BadRequest("Expected a JSON object")
            return payload

        def _status_code(self, exc: Exception) -> int:
            try:
                code = int(adapter.error_status(exc))
            except Exception:
                code = 500
            return code if 100 <= code < 600 else 500

        def _start_sse(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.close_connection = True

        def _write_event(self, event: dict[str, Any]) -> None:
            event_type = str(event.get("type", "message")).replace("\n", "")
            body = json.dumps(event, default=str, ensure_ascii=False).encode("utf-8")
            self.wfile.write(f"event: {event_type}\n".encode("utf-8"))
            self.wfile.write(b"data: " + body + b"\n\n")
            self.wfile.flush()

        # ----- routes ----------------------------------------------------------

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/api/ai-status":
                try:
                    payload = model_status(adapter.config())
                    extras = getattr(adapter, "status_extras", None)
                    if callable(extras):
                        extra = extras()
                        if isinstance(extra, dict):
                            payload.update(extra)
                    self._send_json(200, payload)
                except Exception as exc:
                    self._send_json(self._status_code(exc), {"error": str(exc)})
                return
            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            try:
                if path == "/api/ai-assistant":
                    self._assistant()
                elif path == "/api/assistant-markdown":
                    self._markdown()
                elif path == "/api/transcribe":
                    self._transcribe()
                else:
                    self._send_json(404, {"error": "Not found"})
            except _BadRequest as exc:
                self._send_json(400, {"error": str(exc)})
            except (BrokenPipeError, ConnectionResetError):
                # The browser navigated away or closed the stream.
                pass
            except Exception as exc:
                self._send_json(self._status_code(exc), {"error": str(exc)})

        def _assistant(self) -> None:
            payload = self._read_json()
            streaming = payload.get("stream") is True

            if streaming:
                self._start_sse()

                def emit(event: dict[str, Any]) -> None:
                    self._write_event(event)

                try:
                    result = run_assistant(
                        adapter.config(),
                        payload.get("message"),
                        payload.get("history"),
                        adapter.context(payload),
                        adapter.tools(),
                        emit=emit,
                    )
                except (ModelUnavailable, ModelRequestError, ValueError) as exc:
                    emit({"type": EVENT_ERROR, "state": STATUS_ERROR, "message": str(exc)})
                except Exception:
                    # The SSE headers are already on the wire; the client must
                    # still receive a terminal event rather than a broken JSON
                    # error body.
                    emit({"type": EVENT_ERROR, "state": STATUS_ERROR, "message": "Unable to run the assistant"})
                else:
                    emit({"type": EVENT_RESULT, "result": result})
                return

            result = run_assistant(
                adapter.config(),
                payload.get("message"),
                payload.get("history"),
                adapter.context(payload),
                adapter.tools(),
            )
            self._send_json(200, result)

        def _markdown(self) -> None:
            payload = self._read_json()
            text = payload.get("markdown")
            if not isinstance(text, str) or not text.strip():
                self._send_json(400, {"error": "Expected a non-empty markdown string"})
                return
            self._send_json(200, {"html": adapter.render_markdown(text)})

        def _transcribe(self) -> None:
            transcribe = getattr(adapter, "transcribe", None)
            if not callable(transcribe):
                self._send_json(404, {"error": "Transcription is not configured"})
                return
            text = transcribe(self._read_bytes())
            self._send_json(200, {"text": text})

    return AssistantHandler


def create_server(adapter: HostAdapter, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    """Create (but do not start) a threaded HTTP server for ``adapter``."""

    return ThreadingHTTPServer((host, port), _make_handler(adapter))


def serve(adapter: HostAdapter, host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the service until interrupted."""

    with create_server(adapter, host, port) as server:
        server.serve_forever()
