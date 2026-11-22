"""Provider-agnostic Assistant Core.

A host app supplies configuration, tools, and context through a small adapter;
this package supplies the agent loop, Ollama plumbing, SSE contract, and the
sanitized chat-Markdown renderer. There are no imports from, or dependencies on,
any particular host application.

See ``README.md`` in the repository root for the HTTP/SSE contract this
package implements.
"""

from __future__ import annotations

from .contract import (
    EVENT_ERROR,
    EVENT_METRICS,
    EVENT_RESULT,
    EVENT_STATUS,
    MAX_HISTORY_CHARS,
    MAX_HISTORY_MESSAGES,
    MAX_MESSAGE_CHARS,
    STATUS_CHECKING_MODEL,
    STATUS_ERROR,
    STATUS_LISTING_RECIPES,
    STATUS_OPENING_RECIPE,
    STATUS_READING_RECIPE,
    STATUS_THINKING,
    STATUS_UPDATING_RECIPE,
    AssistantConfig,
    Context,
    EmitStatus,
    EventCallback,
    sanitize_history,
    sanitize_message,
)
from .core import MAX_TOOL_ROUNDS, run_assistant
from .markdown import MAX_RENDER_CHARS, render_chat_markdown
from .ollama import (
    ERROR_BODY_READ_BYTES,
    MAX_MODEL_RESPONSE_BYTES,
    MAX_MODEL_TOKENS,
    MODEL_TEMPERATURE,
    MODEL_TIMEOUT_SECONDS,
    USER_AGENT,
    ModelRequestError,
    ModelUnavailable,
    chat,
    is_available,
    keep_alive_seconds,
    list_models,
    normalize_ollama_base_url,
    ollama_chat_url,
    ollama_ps_url,
    ollama_tags_url,
    resolve_model_name,
    status,
)
from .service import HostAdapter, create_server, serve
from .tools import Tool, ToolRegistry

__all__ = [
    "EVENT_ERROR",
    "EVENT_METRICS",
    "EVENT_RESULT",
    "EVENT_STATUS",
    "MAX_HISTORY_CHARS",
    "MAX_HISTORY_MESSAGES",
    "MAX_MESSAGE_CHARS",
    "MAX_RENDER_CHARS",
    "MAX_TOOL_ROUNDS",
    "STATUS_CHECKING_MODEL",
    "STATUS_ERROR",
    "STATUS_LISTING_RECIPES",
    "STATUS_OPENING_RECIPE",
    "STATUS_READING_RECIPE",
    "STATUS_THINKING",
    "STATUS_UPDATING_RECIPE",
    "USER_AGENT",
    "ModelRequestError",
    "ModelUnavailable",
    "AssistantConfig",
    "Context",
    "EmitStatus",
    "EventCallback",
    "HostAdapter",
    "Tool",
    "ToolRegistry",
    "chat",
    "create_server",
    "is_available",
    "keep_alive_seconds",
    "list_models",
    "normalize_ollama_base_url",
    "ollama_chat_url",
    "ollama_ps_url",
    "ollama_tags_url",
    "render_chat_markdown",
    "resolve_model_name",
    "run_assistant",
    "sanitize_history",
    "sanitize_message",
    "serve",
    "status",
    "ERROR_BODY_READ_BYTES",
    "MAX_MODEL_RESPONSE_BYTES",
    "MAX_MODEL_TOKENS",
    "MODEL_TEMPERATURE",
    "MODEL_TIMEOUT_SECONDS",
]
