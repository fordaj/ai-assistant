"""The client-visible contract shared by the core, the provider adapter, and hosts.

This module deliberately has no dependencies outside the standard library: it is
safe for a host to import just the constants and dataclasses when building its
adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

# Conversation management. The browser keeps its own copy; these caps keep the
# prompt stable even if a caller sends a huge history.
MAX_MESSAGE_CHARS = 4000
MAX_HISTORY_MESSAGES = 20
MAX_HISTORY_CHARS = MAX_MESSAGE_CHARS

# Event types exchanged over SSE (``event: <type>`` / ``data: <json>``).
EVENT_STATUS = "status"
EVENT_METRICS = "metrics"
EVENT_ERROR = "error"
EVENT_RESULT = "result"

# Normalized assistant states shared with the browser status line. Hosts may
# emit these from a tool's status callback; the core emits the first and the
# last ones itself.
STATUS_CHECKING_MODEL = "checking_model"
STATUS_LISTING_RECIPES = "listing_recipes"
STATUS_READING_RECIPE = "reading_recipe"
STATUS_UPDATING_RECIPE = "updating_recipe"
STATUS_OPENING_RECIPE = "opening_recipe"
STATUS_THINKING = "thinking"
STATUS_ERROR = "error"

EventCallback = Callable[[dict[str, Any]], None]
"""Receives raw core events, e.g. ``{"type": "status", "state": "...", "message": "..."}``."""

EmitStatus = Callable[[str, str], None]
"""Receives ``(state, message)`` when a tool wants to update the status line."""


@dataclass(frozen=True)
class AssistantConfig:
    """The model and policy settings the core needs for one request.

    A host re-reads ``prompt_text`` (and, if applicable, ``read_only``) before
    every call so live edits to its configuration take effect immediately.

    ``endpoint`` is the Ollama base URL (an ``/v1`` suffix is tolerated);
    ``model`` may be empty, in which case the core asks the server for its first
    installed model. ``keep_alive`` is in *minutes*: ``-1`` keeps the model
    loaded forever, ``0`` unloads it immediately, a positive number keeps it
    loaded that long. ``read_only`` removes every write-capable tool from the
    request. ``model_timeout_seconds`` bounds a single model request.
    """

    endpoint: str = ""
    model: str = ""
    keep_alive: int | str = 0
    prompt_text: str = ""
    read_only: bool = False
    model_timeout_seconds: float = 120

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint and self.prompt_text)


@dataclass(frozen=True)
class Context:
    """A generic description of what the user is looking at.

    Hosts map their own notion of a page to these four fields. ``contextText``
    is embedded in the system prompt as *data* (never as instructions) and
    ``capabilities`` tells the host which tools make sense here.
    """

    contextId: str = ""
    contextType: str = ""
    contextText: str = ""
    capabilities: tuple[str, ...] = ()

    @classmethod
    def from_payload(cls, payload: object) -> "Context":
        """Build a Context from a JSON-ish payload.

        Accepts the documented camelCase keys, snake_case aliases, and a
        ``{"context": {...}}`` wrapper (the shape of an ``/api/ai-assistant``
        request). Unknown or malformed values are ignored rather than raising,
        so a sloppy client cannot break a chat request.
        """

        if not isinstance(payload, dict):
            return cls()
        raw = payload.get("context")
        if not isinstance(raw, dict):
            raw = payload

        def read(*names: str) -> str:
            for name in names:
                value = raw.get(name)
                if isinstance(value, str):
                    return value.strip()
            return ""

        capabilities = raw.get("capabilities")
        if isinstance(capabilities, str):
            caps = tuple(part.strip() for part in capabilities.split(",") if part.strip())
        elif isinstance(capabilities, (list, tuple)):
            caps = tuple(str(part).strip() for part in capabilities if str(part).strip())
        else:
            caps = ()

        return cls(
            contextId=read("contextId", "context_id", "path"),
            contextType=read("contextType", "context_type"),
            contextText=read("contextText", "context_text"),
            capabilities=caps,
        )


def sanitize_history(history: object) -> list[dict[str, str]]:
    """Clamp the client-supplied conversation to the last exchanges."""

    if history is None:
        return []
    if not isinstance(history, list):
        raise ValueError("history must be a list of messages")

    clean: list[dict[str, str]] = []
    for item in history[-MAX_HISTORY_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str):
            text = content.strip()
            if text:
                clean.append({"role": role, "content": text[:MAX_HISTORY_CHARS]})
    return clean


def sanitize_message(message: object) -> str:
    """Validate and trim a single user message."""

    if not isinstance(message, str) or not message.strip():
        raise ValueError("Expected a non-empty message")
    text = message.strip()
    if len(text) > MAX_MESSAGE_CHARS:
        raise ValueError(f"The message is too long (at most {MAX_MESSAGE_CHARS} characters)")
    return text
