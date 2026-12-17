# ai-assistant

A reusable AI assistant for self-hosted apps: a drop-in browser client plus a
provider-agnostic server core (the server core lands in the next phase). It was
extracted from [RecipeServer](https://github.com/fordaj/RecipeServer) without
changing that app's client-visible behavior.

## Layout

- `ai-assistant.js` / `ai-assistant.css` at the repo root — the drop-in browser client. Self-contained; no build step, no runtime dependencies. Mounted as `assets/ai-assistant/` in hosts so the generated URLs (`/assets/ai-assistant/ai-assistant.js`) stay stable.
- `server/` — the provider-agnostic Assistant Core: agent loop, OpenAI-compatible (llama.cpp) adapter, pluggable tools, sanitized Markdown renderer, and a stdlib HTTP service. See `server/README.md`.

## Philosophy

- **Hosts own configuration and secrets.** The client never sees an API key.
- **Defaults are RecipeServer's behavior.** A host that supplies no config gets exactly the old client.
- **The submodule is packaging, not architecture.** The reusable pieces are the documented HTTP/SSE contract and the token contract below.

## Embedding the client

```html
<script>
  window.AiAssistantConfig = {
    name: "House Assistant",
    endpoints: {
      status: "/api/ai-status",
      assistant: "/api/ai-assistant",
      markdown: "/api/assistant-markdown",
      transcribe: "/api/transcribe",
    },
    context: {
      contextId: "home/status",
      contextType: "dashboard",
      contextText: "...",
      capabilities: [],
    },
    features: { katex: false, quantities: false, dictation: false },
  };
</script>
<link rel="stylesheet" href="/assets/ai-assistant/ai-assistant.css" />
<script src="/assets/icons.js" defer></script>
<script src="/assets/ai-assistant/ai-assistant.js" defer></script>
```

The submodule is mounted at `assets/ai-assistant/` (or whatever path the host
serves under that URL), so the two client files sit at the submodule root.

Config may also be provided as `<script id="ai-assistant-config" type="application/json">{...}</script>`.
When both are present, `window.AiAssistantConfig` wins. Nested objects are deep-merged with defaults.

### Configuration reference

| Key                    | Default                                      | Purpose                                                                                                                                                             |
| ---------------------- | -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `endpoints.status`     | `/api/ai-status`                             | Capability probe; the bubble is not rendered unless `configured === true`.                                                                                          |
| `endpoints.assistant`  | `/api/ai-assistant`                          | Chat request (SSE when `stream: true`).                                                                                                                             |
| `endpoints.markdown`   | `/api/assistant-markdown`                    | Server-side Markdown → sanitized HTML. Falls back to plain text on failure.                                                                                         |
| `endpoints.transcribe` | `/api/transcribe`                            | Dictation upload.                                                                                                                                                   |
| `icons.*`              | `/assets/{ai,send,microphone,checkmark}.svg` | Icon URLs (requires `window.RecipeIcons.loadSvgIcon`).                                                                                                              |
| `katex.*`              | `/assets/katex/dist/...`                     | Lazily loaded KaTeX assets.                                                                                                                                         |
| `name`                 | `"AI assistant"`                             | Assistant name; also the panel's accessible label.                                                                                                                  |
| `labels.*`             | RecipeServer strings                         | Bubble/title/close/intro/unavailable/placeholder/send labels.                                                                                                       |
| `accentColor`          | `null`                                       | Optional CSS color; sets `--assistant-accent` on the wrapper.                                                                                                       |
| `mount`                | `null`                                       | Element or selector to mount into; defaults to `document.body`.                                                                                                     |
| `context`              | `null`                                       | Generic `{contextId, contextType, contextText, capabilities}` payload. When `null`, the legacy behavior detects `#recipe-metadata` and derives `path` from the URL. |
| `features.icons`       | `true`                                       | Inline SVG icons via `RecipeIcons`.                                                                                                                                 |
| `features.katex`       | `true`                                       | Lazy math rendering.                                                                                                                                                |
| `features.quantities`  | `true`                                       | `.quantity` typesetting via a global `RecipeScaler`.                                                                                                                |
| `features.dictation`   | `true`                                       | Microphone/long-press (still gated on HTTPS + server capability).                                                                                                   |
| `headers`              | `{}`                                         | Extra headers added to every API request.                                                                                                                           |

## Running the core service

```python
from server.service import create_server

server = create_server(my_host_adapter, host="127.0.0.1", port=8765)
server.serve_forever()
```

A host adapter supplies `config()`, `tools()`, `context(payload)`,
`render_markdown(text)`, `error_status(exc)`, and optionally `transcribe(blob)`
and `status_extras()`. See `server/service.py` for the protocol. Install the
optional Markdown dependencies from `server/requirements.txt` if the host does
not already provide them. Run the core tests with:

```
uv run --with markdown --with pymdown-extensions --with beautifulsoup4 \
  python -m unittest discover -s server/test -v
```

### CSS token contract

All colors are component-scoped aliases defined on `.ai-assistant`, each falling
back to the host's token and then to a standalone value:

`--assistant-accent`, `--assistant-accent-hover`, `--assistant-page-bg`,
`--assistant-card-bg`, `--assistant-text`, `--assistant-border`,
`--assistant-hover-border`, `--assistant-hover-bg`, `--assistant-heading`,
`--assistant-text-muted`, `--assistant-muted`, `--assistant-metadata`,
`--assistant-input-bg`, `--assistant-danger`, `--assistant-subtle-shadow`,
`--assistant-hover-shadow`, `--assistant-font-body`.

RecipeServer's `--food-color`, `--card-bg`, `--text-color`, etc. are honored
automatically. A host with different tokens either overrides the aliases or
sets `accentColor` in config.

### Client ↔ server contract

- `GET /api/ai-status` → `{configured, available, model, all_purpose_model, image_model, image_configured, image_available, dictation_enabled}`.
- `POST /api/ai-assistant` → `{message, history, path?, context?, stream: true}`; SSE events `status | metrics | error | result` with `event:`/`data:` lines; non-streaming result `{reply, edited, path, metrics, open?}`.
- `POST /api/assistant-markdown` → `{markdown}` → `{html}`.
- `POST /api/transcribe` → audio blob → `{text}`.

## Consumers

- **RecipeServer** — first consumer; keeps its exact endpoints and client behavior via an adapter.
- **homeboard** — second consumer; Node proxy with read-only tools and its own theming.

## Onboarding other hosts

Adding a third consumer is a four-step change: add this repo as a submodule,
include the two root-level browser files, set `window.AiAssistantConfig`, and
implement the four-endpoint contract (or proxy to a running Assistant Core via
a `HostAdapter`). See RecipeServer (`ai_assistant.py` adapter) and homeboard
(`collector/server.js` proxy) for the two patterns.

Not every sibling project is a good fit. AirFrame and smart-string-lights have
size-constrained ESP32 firmware UIs with no backend LLM; the remaining
self-hosted repos are CLI tools with no browser UI. Onboard only where there is
a real dashboard to put the bubble on.

## Versioning

Pinned via git submodule commit. Hosts upgrade explicitly with
`git submodule update --remote` (or by checking out a tag) and review the diff.
See `CHANGELOG.md`.
