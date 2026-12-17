# Changelog

## Unreleased

### Added (server core)

- `server/contract.py`: contract constants, message/history sanitization, `AssistantConfig`, `Context.from_payload()`.
- `server/openai.py`: OpenAI-compatible (llama.cpp) provider adapter with status, model discovery, and metrics (renamed from `ollama.py`; endpoints configured in the Ollama era still normalize, and an Ollama server's own OpenAI-compatible route also works).
- `server/tools.py`: host-supplied tool registry with read-only capability filtering.
- `server/markdown.py`: sanitized chat Markdown renderer with an injectable quantity rewriter.
- `server/core.py`: provider-agnostic agent loop (10 rounds, tool retries, no-tools fallback).
- `server/service.py`: stdlib HTTP service implementing the four-endpoint contract with SSE framing.
- `server/test/test_core.py`: 8 unittest tests including SSE headers/event order; `server/requirements.txt`.

### Added

- `ai-assistant.js` / `ai-assistant.css` at the repo root (mounted as `assets/ai-assistant/` in hosts) extracted from RecipeServer with no client-visible behavior change (verified against RecipeServer's assistant unit and Selenium suites: 64 tests passed).
- Host configuration via `window.AiAssistantConfig` or `<script id="ai-assistant-config" type="application/json">`, with RecipeServer-preserving defaults.
- Configurable endpoints, icon/KaTeX URLs, assistant name and labels, mount point, generic context payload, feature flags, and extra request headers.
- Component-scoped CSS token contract (`--assistant-*`) with fallbacks to RecipeServer's tokens.
