"""Render chat Markdown (user and assistant messages) to a safe HTML fragment.

Messages are untrusted input, so the rendered fragment is sanitized: no scripts,
no event handlers, no ``javascript:`` URLs, no forms, only disabled task-list
checkboxes. Math is emitted in the generic ``\\(...\\)`` / ``\\[...\\]`` spans the
host's KaTeX auto-render typesets. Inline-code quantities are optional: a host
that has a recipe scaler can inject a ``quantity_rewriter`` callable which is
passed the parsed BeautifulSoup tree and rewrites ``<code>`` spans in place.

The ``markdown``, ``pymdown-extensions``, and ``beautifulsoup4`` packages are
optional host dependencies; they are imported lazily so the rest of the core
can be used without them.
"""

from __future__ import annotations

from typing import Any, Callable
from urllib.parse import urlsplit

# Upper cap on a single render call. This also bounds user-typed messages and
# keeps the endpoint from becoming an unbounded HTML factory.
MAX_RENDER_CHARS = 100_000

# Tags that never survive sanitization. KaTeX math is built from spans/divs
# inserted by the renderer, not from tags a model is allowed to emit here.
_BLOCKED_TAGS = {
    "script",
    "style",
    "iframe",
    "object",
    "embed",
    "form",
    "base",
    "link",
    "meta",
    "svg",
    "math",
    "audio",
    "video",
    "button",
    "select",
    "textarea",
    "noscript",
    "template",
}

_URL_ATTRIBUTES = ("href", "src")
_ALLOWED_URL_SCHEMES = ("http", "https", "mailto")
_EXTERNAL_SCHEMES = ("http", "https")

QuantityRewriter = Callable[[Any], None]
"""Receives a BeautifulSoup tree and rewrites quantity code spans in place."""


def _is_allowed_url(value: str) -> bool:
    text = value.strip()
    # Fragments and schemeless relative URLs are always fine.
    if text.startswith("#"):
        return True
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    if not parts.scheme:
        return True
    return parts.scheme.lower() in _ALLOWED_URL_SCHEMES


def _sanitize(soup: Any) -> None:
    for tag in list(soup.find_all(True)):
        name = (tag.name or "").lower()

        if not isinstance(tag.attrs, dict):
            # A parent was decomposed earlier in this loop; the orphaned
            # child's attributes are gone too.
            continue

        if name in _BLOCKED_TAGS:
            tag.decompose()
            continue

        if name == "input":
            # Only task-list checkboxes survive, and only disabled.
            input_type = (tag.get("type") or "").lower()
            if input_type != "checkbox":
                tag.decompose()
                continue
            checked = tag.has_attr("checked")
            tag.attrs = {"type": "checkbox", "disabled": ""}
            if checked:
                tag.attrs["checked"] = ""
            continue

        for attribute in list(tag.attrs):
            lowered = attribute.lower()
            if lowered.startswith("on") or lowered in ("style", "id", "srcdoc", "formaction", "xlink:href"):
                del tag.attrs[attribute]
                continue
            if lowered in _URL_ATTRIBUTES and not _is_allowed_url(str(tag.get(attribute) or "")):
                del tag.attrs[attribute]

    # External links open in a new tab so the ephemeral conversation survives.
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href") or "").strip().lower()
        if href.startswith(_EXTERNAL_SCHEMES):
            anchor["target"] = "_blank"
            anchor["rel"] = "noopener noreferrer"


def render_chat_markdown(text: str, quantity_rewriter: QuantityRewriter | None = None) -> str:
    """Render Markdown to a sanitized HTML fragment for the chat panel.

    ``quantity_rewriter`` is injected by the host (it may be ``None``). It is
    called with the parsed BeautifulSoup tree before sanitization so its
    ``.quantity`` spans survive. The core itself has no knowledge of a recipe
    scaler or any other host-specific renderer.
    """

    try:
        import markdown
        from bs4 import BeautifulSoup
    except ImportError as exc:  # pragma: no cover - exercised only without host deps
        raise RuntimeError("Chat Markdown rendering requires markdown, pymdown-extensions, and beautifulsoup4") from exc

    if not isinstance(text, str):
        raise ValueError("Expected a Markdown string")
    if len(text) > MAX_RENDER_CHARS:
        raise ValueError(f"The Markdown is too long (at most {MAX_RENDER_CHARS} characters)")

    renderer = markdown.Markdown(
        extensions=[
            "pymdownx.extra",
            "pymdownx.blocks.html",
            "pymdownx.tasklist",
            "pymdownx.arithmatex",
        ],
        extension_configs={"pymdownx.arithmatex": {"generic": True}},
    )
    body = renderer.convert(text)

    soup = BeautifulSoup(body, "html.parser")
    if quantity_rewriter is not None:
        quantity_rewriter(soup)
    _sanitize(soup)
    return str(soup)
