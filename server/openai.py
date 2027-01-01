"""OpenAI-compatible provider adapter.

This is the only module that talks to a model server. It uses the OpenAI
chat-completions shape (``POST /v1/chat/completions`` and ``GET /v1/models``)
against a llama.cpp ``llama-server`` (or any other OpenAI-compatible server)
with the standard library ``urllib``. A configured endpoint may be a bare
base URL, carry a ``/v1`` suffix, or point at a full route URL; all are
normalized to the server base.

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

OPENAI_CHAT_PATH = "/v1/chat/completions"
OPENAI_MODELS_PATH = "/v1/models"


class ModelUnavailable(RuntimeError):
    """The configured model endpoint cannot be reached or is not configured."""


class ModelRequestError(RuntimeError):
    """The model endpoint returned an error or an unusable response."""


# Best-effort probes never crash a request: any of these means "unavailable".
MODEL_PROBE_ERRORS = (HTTPError, URLError, OSError, ValueError, ModelRequestError, json.JSONDecodeError)


# Endpoint suffixes pointing at a specific route. Stripping them leaves the
# base URL of the server.
_OPENAI_ENDPOINT_SUFFIXES = (
    "/v1/chat/completions",
    "/chat/completions",
    "/v1/models",
    "/models",
    "/v1",
)


def normalize_openai_base_url(endpoint: str) -> str:
    """Return the model server base URL for a configured endpoint."""

    endpoint = (endpoint or "").strip()
    if not endpoint:
        raise ValueError("Model endpoint is not configured")

    parsed = urlsplit(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Model endpoint must be an http or https URL")

    base = endpoint.rstrip("/")
    path = parsed.path.rstrip("/")
    for suffix in _OPENAI_ENDPOINT_SUFFIXES:
        if path.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            break
    return base


def openai_chat_url(endpoint: str) -> str:
    return f"{normalize_openai_base_url(endpoint)}{OPENAI_CHAT_PATH}"


def openai_models_url(endpoint: str) -> str:
    return f"{normalize_openai_base_url(endpoint)}{OPENAI_MODELS_PATH}"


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
    """Return the model names reported by ``GET /v1/models``."""

    return _fetch_model_names(
        openai_models_url(endpoint),
        name_keys=("id", "name", "model"),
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
    """Use the configured name, or auto-select the first served model."""

    configured_name = configured_name.strip()
    if configured_name:
        return configured_name
    try:
        models = list_models(endpoint)
    except MODEL_PROBE_ERRORS:
        return ""
    return models[0] if models else ""


def _int_or_none(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _ms_seconds(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return value / 1000.0


def _metrics_from_openai_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Normalize OpenAI ``usage`` (and llama.cpp ``timings``) for display."""

    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    timings = payload.get("timings")
    if not isinstance(timings, dict):
        timings = {}
    generation_seconds = _ms_seconds(timings.get("predicted_ms"))
    prompt_seconds = _ms_seconds(timings.get("prompt_ms"))
    token_count = _int_or_none(usage.get("completion_tokens"))
    prompt_token_count = _int_or_none(usage.get("prompt_tokens"))

    metrics: dict[str, Any] = {}
    if generation_seconds is not None:
        metrics["generation_seconds"] = round(generation_seconds, 3)
    if prompt_seconds is not None:
        metrics["prompt_seconds"] = round(prompt_seconds, 3)
    if token_count is not None:
        metrics["token_count"] = token_count
    if prompt_token_count is not None:
        metrics["prompt_token_count"] = prompt_token_count
    if token_count and generation_seconds:
        metrics["tokens_per_second"] = round(token_count / generation_seconds, 2)
    if prompt_token_count and prompt_seconds:
        metrics["prompt_tokens_per_second"] = round(prompt_token_count / prompt_seconds, 2)
    return metrics


def _error_detail(body: bytes) -> str:
    """Extract a readable error message from an error response body.

    Servers report errors as ``{"error": "..."}``, OpenAI-shaped
    ``{"error": {"message": ...}}``, or plain text. Anything else
    falls back to the raw body text.
    """

    text = body.decode("utf-8", errors="replace").strip()
    if not text:
        return ""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return text
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, str) and error.strip():
            return error.strip()
        if isinstance(error, dict):
            detail = error.get("message")
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
    return text


def chat(
    config: AssistantConfig,
    messages: Sequence[dict[str, Any]],
    tools: Sequence[dict[str, Any]] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send one non-streaming OpenAI chat-completions request.

    Returns ``(message_dict, metrics_dict)`` where ``message_dict`` is the
    OpenAI assistant message (``content`` plus any ``tool_calls``). ``tools``
    is a list of OpenAI-shaped tool definitions (see
    ``ToolRegistry.as_openai_tools``) or ``None``.
    """

    chat_url = openai_chat_url(config.endpoint)
    # No up-front model-name gate: with no configured name the model is
    # auto-detected by a GET probe, but a server that is not running yet
    # refuses that probe while still accepting the chat request itself
    # (starting on demand). Send the request with the name we have
    # (possibly "") so the request goes out; if the server rejects the
    # empty name, resolve it now that the server is answering and retry
    # once.
    model_name = resolve_model_name(config.endpoint, config.model)

    response = None
    for attempt in (1, 2):
        payload: dict[str, Any] = {
            "model": model_name,
            "messages": list(messages),
            "stream": False,
            "temperature": MODEL_TEMPERATURE,
            "max_tokens": MAX_MODEL_TOKENS,
            "reasoning_effort": "none",
        }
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
            break
        except HTTPError as exc:
            # Surface the body: servers use it to say things like "does not support tools".
            with exc:
                details = _error_detail(exc.read(ERROR_BODY_READ_BYTES))
            if attempt == 1 and not model_name:
                resolved = resolve_model_name(config.endpoint, config.model)
                if resolved:
                    model_name = resolved
                    continue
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
        detail = error.get("message") if isinstance(error, dict) else error
        raise ModelRequestError(f"The model returned an error: {detail}")

    choices = answer.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ModelRequestError("The model returned a response without a choice")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ModelRequestError("The model returned a response without a message")
    return message, _metrics_from_openai_payload(answer)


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
