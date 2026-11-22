"""Ollama provider adapter.

This is the only module that talks to a model server. It uses Ollama's native
``/api/chat``, ``/api/ps``, and ``/api/tags`` routes with the standard library
``urllib``; an OpenAI-style ``/v1`` suffix on a configured endpoint is stripped
so existing configurations keep working.

Every failure is reported as one of two exceptions:

``ModelUnavailable``
    The endpoint is not configured or cannot be reached.
``ModelRequestError``
    The endpoint answered, but with an error or an unusable payload.

Callers (``core.py`` and ``service.py``) only see those two types.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from .contract import AssistantConfig

# Generation settings. Low temperature keeps the model following the system
# prompt instead of improvising; the token budget leaves room for reasoning
# models that spend part of it on thinking.
MODEL_TIMEOUT_SECONDS = 120
AVAILABILITY_TIMEOUT_SECONDS = 3
MAX_MODEL_RESPONSE_BYTES = 10 * 1024 * 1024
MODEL_TEMPERATURE = 0.2
MAX_MODEL_TOKENS = 8192
ERROR_BODY_READ_BYTES = 2000

USER_AGENT = "ai-assistant/0.1.0"

OLLAMA_CHAT_PATH = "/api/chat"
OLLAMA_PS_PATH = "/api/ps"
OLLAMA_TAGS_PATH = "/api/tags"


class ModelUnavailable(RuntimeError):
    """The configured model endpoint cannot be reached or is not configured."""


class ModelRequestError(RuntimeError):
    """The model endpoint returned an error or unusable response."""


# Best-effort probes never crash a request: any of these means "unavailable".
MODEL_PROBE_ERRORS = (HTTPError, URLError, OSError, ValueError, ModelRequestError, json.JSONDecodeError)


# Endpoint suffixes pointing at a specific Ollama (or OpenAI-compatible) route.
# Stripping them leaves the base URL of the Ollama server.
_OLLAMA_ENDPOINT_SUFFIXES = (
    "/v1/chat/completions",
    "/chat/completions",
    "/api/chat",
    "/api/ps",
    "/api/tags",
    "/v1",
    "/api",
)


def normalize_ollama_base_url(endpoint: str) -> str:
    """Return the Ollama server base URL for a configured endpoint."""

    endpoint = (endpoint or "").strip()
    if not endpoint:
        raise ValueError("Model endpoint is not configured")

    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Model endpoint must be an http or https URL")

    base = endpoint.rstrip("/")
    path = parsed.path.rstrip("/")
    for suffix in _OLLAMA_ENDPOINT_SUFFIXES:
        if path.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    return base


def ollama_chat_url(endpoint: str) -> str:
    return f"{normalize_ollama_base_url(endpoint)}{OLLAMA_CHAT_PATH}"


def ollama_ps_url(endpoint: str) -> str:
    return f"{normalize_ollama_base_url(endpoint)}{OLLAMA_PS_PATH}"


def ollama_tags_url(endpoint: str) -> str:
    return f"{normalize_ollama_base_url(endpoint)}{OLLAMA_TAGS_PATH}"


def keep_alive_seconds(value: object) -> int | None:
    """Map configured minutes-before-unload to Ollama's ``keep_alive`` seconds.

    ``-1`` keeps the model loaded forever, ``0`` unloads it immediately, and a
    positive number keeps it loaded for that many minutes. Blank or unparseable
    values return ``None`` so the option is omitted and Ollama applies its own
    default.
    """

    try:
        minutes = int(str(value).strip(), 10)
    except (TypeError, ValueError):
        return None
    if minutes < 0:
        return -1
    return minutes * 60


def _read_response(response: Any, limit: int) -> bytes:
    """Read at most ``limit`` bytes, rejecting a larger declared/inline body."""

    content_length = response.headers.get("Content-Length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            declared_length = 0
        if declared_length > limit:
            raise ModelRequestError("Model response is too large")

    body = response.read(limit + 1)
    if len(body) > limit:
        raise ModelRequestError("Model response is too large")
    return body


def _name_from_entry(entry: object, name_keys: tuple[str, ...]) -> str | None:
    if isinstance(entry, str):
        return entry
    if not isinstance(entry, dict):
        return None
    first_truthy = next((entry[key] for key in name_keys if entry.get(key)), None)
    if not isinstance(first_truthy, str) or not first_truthy.strip():
        return None
    return first_truthy.strip()


def _model_names_from_payload(payload: object, name_keys: tuple[str, ...]) -> list[str]:
    if not isinstance(payload, dict):
        return []
    entries = payload.get("data")
    if not isinstance(entries, list):
        entries = payload.get("models")
    if not isinstance(entries, list):
        return []
    names: list[str] = []
    for entry in entries:
        name = _name_from_entry(entry, name_keys)
        if name is not None:
            names.append(name)
    return names


def _fetch_model_names(url: str, *, name_keys: tuple[str, ...], timeout: float) -> list[str]:
    """GET a JSON model list; a non-2xx answer yields no names, never an error."""

    request = Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}, method="GET")
    with urlopen(request, timeout=timeout) as response:
        if not 200 <= response.status < 300:
            return []
        payload = json.loads(_read_response(response, MAX_MODEL_RESPONSE_BYTES))
    return _model_names_from_payload(payload, name_keys)


def list_models(endpoint: str, timeout: float = AVAILABILITY_TIMEOUT_SECONDS) -> list[str]:
    """Return the installed model names reported by ``/api/tags``."""

    return _fetch_model_names(
        ollama_tags_url(endpoint),
        name_keys=("id", "name", "model"),
        timeout=timeout,
    )


def loaded_model_names(endpoint: str, timeout: float = AVAILABILITY_TIMEOUT_SECONDS) -> list[str]:
    """Return the names of the models currently loaded in memory."""

    return _fetch_model_names(
        ollama_ps_url(endpoint),
        name_keys=("name", "model"),
        timeout=timeout,
    )


def is_available(endpoint: str, timeout: float = AVAILABILITY_TIMEOUT_SECONDS) -> bool:
    """Best-effort probe. 404/405 means "no list route" but chat still works."""

    try:
        list_models(endpoint, timeout=timeout)
    except HTTPError as exc:
        with exc:
            if exc.code in {404, 405}:
                return True
            return False
    except MODEL_PROBE_ERRORS:
        return False
    return True


def resolve_model_name(endpoint: str, configured_name: str = "") -> str:
    """Use the configured name, or auto-select the first installed model."""

    configured_name = configured_name.strip()
    if configured_name:
        return configured_name
    try:
        models = list_models(endpoint)
    except MODEL_PROBE_ERRORS:
        return ""
    return models[0] if models else ""


def _duration_seconds(payload: dict[str, Any], key: str) -> float | None:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return value / 1_000_000_000


def _metrics_from_ollama_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize Ollama's nanosecond timings into display-friendly metrics."""

    load_seconds = _duration_seconds(payload, "load_duration")
    generation_seconds = _duration_seconds(payload, "eval_duration")
    total_seconds = _duration_seconds(payload, "total_duration")
    prompt_seconds = _duration_seconds(payload, "prompt_eval_duration")
    token_count = payload.get("eval_count")
    prompt_token_count = payload.get("prompt_eval_count")

    metrics: dict[str, Any] = {}
    if load_seconds is not None:
        metrics["model_load_seconds"] = round(load_seconds, 3)
    if generation_seconds is not None:
        metrics["generation_seconds"] = round(generation_seconds, 3)
    if total_seconds is not None:
        metrics["total_seconds"] = round(total_seconds, 3)
    if isinstance(token_count, int) and not isinstance(token_count, bool):
        metrics["token_count"] = token_count
    if isinstance(prompt_token_count, int) and not isinstance(prompt_token_count, bool):
        metrics["prompt_token_count"] = prompt_token_count
    if token_count and generation_seconds:
        metrics["tokens_per_second"] = round(token_count / generation_seconds, 2)
    if prompt_token_count and prompt_seconds:
        metrics["prompt_tokens_per_second"] = round(prompt_token_count / prompt_seconds, 2)
    return metrics


def chat(
    config: AssistantConfig,
    messages: Sequence[dict[str, Any]],
    tools: Sequence[dict[str, Any]] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send one non-streaming native chat request.

    Returns ``(message_dict, metrics_dict)``. ``tools`` is an Ollama/OpenAI-style
    tool-definition list (see ``ToolRegistry.as_openai_tools``) or ``None``.
    """

    chat_url = ollama_chat_url(config.endpoint)
    model_name = resolve_model_name(config.endpoint, config.model)
    if not model_name:
        raise ModelUnavailable("Could not determine a model name; configure a model for the assistant.")

    payload: dict[str, Any] = {
        "model": model_name,
        "messages": list(messages),
        "stream": False,
        "options": {"temperature": MODEL_TEMPERATURE, "num_predict": MAX_MODEL_TOKENS},
    }
    keep_alive = keep_alive_seconds(config.keep_alive)
    if keep_alive is not None:
        payload["keep_alive"] = keep_alive  # Seconds; negative = never unload.
    if tools:
        payload["tools"] = list(tools)

    request = Request(
        chat_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )

    try:
        response = urlopen(request, timeout=config.model_timeout_seconds)
    except HTTPError as exc:
        # Surface the body: Ollama uses it to say things like "does not support tools".
        with exc:
            details = exc.read(ERROR_BODY_READ_BYTES).decode("utf-8", errors="replace").strip()
        message = f"Model request failed (HTTP {exc.code})"
        if details:
            message = f"{message}: {details}"
        raise ModelRequestError(message) from exc
    except (URLError, OSError) as exc:
        raise ModelUnavailable(f"Could not reach the model endpoint: {exc}") from exc

    try:
        with response:
            body = _read_response(response, MAX_MODEL_RESPONSE_BYTES)
    except (OSError, TimeoutError) as exc:
        raise ModelRequestError(f"The model response was interrupted: {exc}") from exc

    try:
        answer = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ModelRequestError("The model returned invalid JSON") from exc
    if not isinstance(answer, dict):
        raise ModelRequestError("The model returned an invalid response")
    error = answer.get("error")
    if error:
        raise ModelRequestError(f"The model returned an error: {error}")

    message = answer.get("message")
    if not isinstance(message, dict):
        raise ModelRequestError("The model returned a response without a message")
    return message, _metrics_from_ollama_payload(answer)


def status(config: AssistantConfig) -> dict[str, Any]:
    """Build the ``/api/ai-status`` payload.

    The key set matches the documented client contract. A host can override any
    of them (for example to advertise an image model or dictation) by putting a
    ``status_extras`` dict on its config object.
    """

    configured = bool(config.endpoint and config.prompt_text)
    model = config.model.strip()
    result: dict[str, Any] = {
        "configured": configured,
        "available": False,
        # `model` is the legacy key kept for browser compatibility; both keys
        # carry the same value.
        "model": model,
        "all_purpose_model": model,
        "image_model": "",
        "image_configured": False,
        "image_available": False,
        "dictation_enabled": bool(getattr(config, "dictation_enabled", False)),
    }

    extras = getattr(config, "status_extras", None)
    if isinstance(extras, dict):
        result.update(extras)

    if not configured:
        return result
    available = is_available(config.endpoint)
    result["available"] = available
    result["image_available"] = bool(available and result["image_configured"])
    return result
