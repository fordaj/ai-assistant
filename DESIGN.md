# DESIGN v2 — shared AI Assistant Core + browser client

**Status:** design proposed 2026-11-27, pending review. No code changes yet.
**Target repo:** `fordaj/ai-assistant` (this repo). Branch `docs/contract-v2-design`.

---

## 1. Decisions

| # | Decision | Choice |
|---|---|---|
| D1 | Runtime topology | **One shared implementation, one core process per host.** Each project runs its own instance with its own config. No central assistant service, no host-to-host dependency. |
| D2 | Client delivery | **Pinned git submodule** in each host, containing both the browser files and the core code. |
| D3 | Conversation history | **`sessionStorage`** in the browser, keyed per tab and per context. Core never persists conversations. |
| D4 | Write-capable tools | **RecipeServer only.** All other hosts are read-only. |
| D5 | Models | Both `all_purpose` and `dictation` models are configured per host in that host's own config file. llama.cpp (OpenAI-compatible API) only. |
| D6 | First proof host | **BackupManager** (Go + embedded web UI). |
| D7 | Browser technology | Vanilla HTML/CSS/JS. No framework, no build step for the client. |
| D8 | Compatibility | **None.** Clean break from the v1 contract; no aliases, wrappers, feature flags, or translation layers. |

### Non-goals

- Conversation persistence, cross-device sync, or server-side user accounts.
- Additional LLM/STT providers. llama.cpp via the OpenAI-compatible API is the only provider in v2; its adapter interface remains as a code seam, not a configurable feature.
- Auth UI. v2 assumes LAN/Tailscale, with auth at a reverse proxy if exposed.
- Recipe generation (`/api/ai-recipe`), URL scraping, image transcription, recipe metadata normalization, and recipe revision history stay entirely in RecipeServer.

---

## 2. Why v1 failed

The v1 code was substantially implemented; the failures were at the integration boundary.

1. **Packaging drift.** The work lived in a RecipeServer worktree and a homeboard commit (`0aadcd6`) that was explicitly reset. Result: orphan gitlink in homeboard (`assets/ai-assistant/.git` with no `.gitmodules`), stale `.git/modules` state, RecipeServer `main` still carrying an older copied client. Submodule updates required manual steps at every host.
2. **Silent failure.** The bubble was only created when `/api/ai-status` said `configured === true`. A missed proxy route or bad URL produced *no assistant and no error*.
3. **Domain leakage in the "generic" contract.** Recipe-named SSE states (`listing_recipes`, `reading_recipe`, `updating_recipe`, `opening_recipe`), the `edited → "recipe was updated / reload"` notice, `open_recipe` redirects, and hard dependencies on `window.RecipeIcons`, `RecipeScaler`, and vendored KaTeX. homeboard had to disable four features to render at all.
4. **Dictation was never shared.** The client recorder, RecipeServer's `transcriber.py`, and the `whisper-native` binaries were three disconnected pieces. RecipeServer duplicated the recorder in `speech-button.js`.
5. **No per-host model choice.** Model config lived in RecipeServer's TOML; other hosts had none.

---

## 3. Runtime / deployment

### One implementation, N independent processes

The submodule contains the browser files **and** the core server code. Each host starts its own core process with its own config:

```
python serve.py --config <host-data>/assistant.toml
```

`serve.py` lives in the submodule and is the single shared launcher. Hosts call it from their own run script (or run it as a service). Example layout on one machine:

```
RecipeServer process   ──▶ RecipeServer core :8787 ──▶ llama.cpp :8100
homeboard collector    ──▶ homeboard core    :8788 ──▶ llama.cpp :8100
BackupManager process  ──▶ backup core       :8789 ──▶ llama.cpp :8100
```

Consequences, explicitly:

- **RecipeServer's assistant does not depend on homeboard, or on any other host, being up.** Each core serves exactly one host and has its own config file in that host's data directory. Stopping one host (and its core) changes nothing for the others.
- **There is no central assistant server.** Sharing happens at the source-code level (one repo, one contract, one test suite, pinned by submodule), not at the process level. Upgrading the assistant means bumping each host's pin; hosts can be upgraded independently.
- **llama.cpp is the one shared external dependency.** All cores call the OpenAI-compatible `/v1/chat/completions` API (default `http://127.0.0.1:8100` for chat; dictation and image sidecars typically on `:8101` and `:8102`). llama-server owns model loading and request queueing (one process per model; models stay resident until the process stops); the cores are stateless and never coordinate with one another. Each host's config sets its own endpoint URLs, so a host can use separate server instances if isolation is wanted. If llama.cpp is unreachable, only that host's assistant is unavailable — the same failure mode as any other external service.
- **Cores bind to loopback by default.** A host page points `coreUrl` at `http://127.0.0.1:<host-port>`, and the core allows only that host's origin via CORS. If a host prefers same-origin API paths, it may proxy the four routes to its local core; that is optional host code, not part of the shared design.
- **Port assignments are per host config**; keep a documented convention (`8787` recipe, `8788` homeboard, `8789` backup, …).

### Page → core → llama.cpp flow

```
┌────────────────── host page (any language) ───────────────────────
│  <link  /assets/ai-assistant/ai-assistant.css>                     │
│  <script>window.AiAssistantConfig = { coreUrl, context, ... }</script>
│  <script src="/assets/ai-assistant/ai-assistant.js" defer></script> │
│  window.aiAssistantContext?.() → { id, type, text }                │
└───────────────────────────────┬─────────────────────────────────────┘
                                │ fetch (CORS: this host's origin only)
                                ▼
┌───────────────── this host's core process ──────────────────────────
│  <host-data>/assistant.toml                                        │
│  GET  /api/ai/version    GET  /api/ai/status                       │
│  POST /api/ai/chat (SSE) /markdown /transcribe                     │
│  agent loop · tools · prompt · history · SSE · Markdown · metrics  │
└───────────────┬──────────────────────────────┬──────────────────────┘
                │ llama.cpp /v1/chat/completions, /v1/models  │ tool callback (RecipeServer only)
                ▼                              ▼
          llama.cpp :8100              POST http://127.0.0.1:8000/api/assistant/tools/call
```

### Repo layout

```
ai-assistant/
├── ai-assistant.js          # single IIFE; dictation controller inlined
├── ai-assistant.css         # scoped --assistant-* tokens
├── serve.py                 # shared launcher: python serve.py --config <file>
├── assistant.example.toml   # copy into each host's data dir, then edit
├── server/
│   ├── service.py           # stdlib HTTP server, routes, CORS, SSE
│   ├── config.py            # assistant.toml loader + validation
│   ├── contract.py          # event names, caps, dataclasses
│   ├── core.py              # agent loop, prompt assembly, effects
│   ├── tools.py             # registry, read-only filtering, callback
│   ├── history.py           # sanitize_history (in-memory only)
│   ├── markdown.py          # sanitized renderer + injected rewriter
│   ├── openai.py            # chat adapter; ASR/OCR are llama.cpp sidecars
│   └── test/                # contract + config + SSE tests
├── integrations/            # host snippets + check-host script + notes
├── docs/
│   ├── DESIGN.md            # this file
│   ├── ONBOARDING.md
│   └── CONTRACT.md
├── README.md
└── CHANGELOG.md
```

Browser files stay at the submodule root, which is where every host already links them. Only `ai-assistant.js` and `ai-assistant.css` ship to the browser; the rest of the submodule is server-side or metadata.

---

## 4. Contract v2

v2 endpoints only. The v1 paths (`/api/ai-status`, `/api/ai-assistant`, `/api/assistant-markdown`, `/api/transcribe`) are gone; hosts switch in the same change that bumps the submodule pin.

### `GET /api/ai/version`
```json
{ "service": "ai-assistant", "version": "2.0.0", "contract": "v2" }
```

### `GET /api/ai/status`
```json
{
  "configured": true,
  "available": true,
  "host": { "id": "recipe", "readOnly": false, "capabilities": ["list_recipes", "read_recipe", "open_recipe", "update_current_recipe"] },
  "model": "qwen2.5:14b",
  "features": { "dictation": true, "katex": true, "quantities": true, "icons": false },
  "dictation": { "enabled": true, "available": true, "model": "hf.co/ggml-org/Qwen3-ASR-0.6B-GGUF:Q8_0" },
  "version": "2.0.0"
}
```
The client creates the bubble when `configured && available`, but renders a visible **unavailable/error state** when the core cannot be reached or the origin is not allowed. No silent invisibility.

### `POST /api/ai/chat`
Request:
```json
{
  "message": "string (<= 4000 chars)",
  "history": [{ "role": "user|assistant", "content": "string (<= 4000 chars)" }],
  "context": { "id": "string", "type": "recipe|dashboard|movie|job|...", "text": "string" },
  "conversationId": "opaque client-generated id (metrics/cancellation only)",
  "stream": true
}
```
- `history` is **untrusted input**. Core re-sanitizes: last 20 messages, roles `user`/`assistant`, trimmed, char-capped.
- `context.text` is capped by this host's config (`context_max_chars`, default 24,000). Core composes `system prompt + context + history + message`.
- Streaming response: `Content-Type: text/event-stream`, `Cache-Control: no-store`, `Connection: close`, `X-Accel-Buffering: no`, plus CORS headers.

SSE events (generic — no recipe names):
| event | data |
|---|---|
| `status` | `{ "state": "checking_model" \| "preparing_context" \| "thinking" \| "calling_tool" \| "finalizing" \| "complete" \| "error", "message": "..." }` |
| `metrics` | `{ "metrics": { ... } }` |
| `error` | `{ "state": "error", "message": "..." }` |
| `result` | full result object (terminal) |

Non-streaming result:
```json
{
  "reply": "markdown string",
  "metrics": { "...": "..." },
  "effects": [
    { "type": "reload", "payload": {} },
    { "type": "navigate", "payload": { "url": "/recipes/boeuf-bourguignon.html", "title": "Beef Bourguignon" } }
  ]
}
```
`effects` replaces v1's recipe-specific `edited` / `open` fields. The core passes through whatever the host's tool callback returns; the browser dispatches effects through a config-supplied handler map. This is the change that removes RecipeServer leakage from the generic client. RecipeServer adopts `effects` directly in its migration commit.

### `POST /api/ai/markdown`
`{ "markdown": "string (<= 100000 chars)" } → { "html": "sanitized string" }`.
A rewriter injection point lets RecipeServer register quantity/KaTeX handling without the core knowing about recipes.

### `POST /api/ai/transcribe`
Raw audio bytes with a supported `Content-Type` (`audio/webm`, `audio/ogg`, `audio/mp4`, `audio/wav`, `audio/mpeg`). Response `{ "text": "string" }`. The model comes from this host's config, never the request. Errors: 403 disabled/insecure context, 400 bad audio, 413 too large, 415 unsupported type, 503 provider unavailable.

### CORS / identity
- `allowed_origins` in the core config normally contains exactly one entry: the host page's origin. Allowed origins get `Access-Control-Allow-Origin: <origin>`, `Vary: Origin`, `Access-Control-Allow-Headers: Content-Type`, and `OPTIONS` preflight support.
- No credentials in this release. If auth is added later, use explicit origins + `Access-Control-Allow-Credentials: true`.

---

## 5. Configuration — one `assistant.toml` per host

Each host owns a config file in its data directory, copied from `assistant.example.toml` and edited. There is no central config and no `[hosts.*]` profile table. This is where per-project model choice lives.

RecipeServer example:

```toml
[server]
bind = "127.0.0.1"
port = 8787
allowed_origins = ["https://recipes.lan"]
trusted_proxies = ["127.0.0.1"]      # only these may set X-Forwarded-Proto
log_level = "info"

[assistant]
host_id = "recipe"
read_only = false
prompt = "prompts/recipe.md"
capabilities = ["list_recipes", "read_recipe", "open_recipe", "update_current_recipe"]
effects = ["reload", "navigate"]
features = { dictation = true, icons = true, katex = true, quantities = true }
labels = { reload = "The recipe was updated", reloadAction = "Reload page" }

[models]
all_purpose = "qwen2.5:14b"
dictation = "qwen3-asr-local"

[limits]
history_turns = 20
context_max_chars = 24000
message_max_chars = 4000

[llama_cpp]
base_url = "http://127.0.0.1:8100"
dictation_url = "http://127.0.0.1:8101"
image_url = "http://127.0.0.1:8102"
request_timeout_seconds = 120
temperature = 0.2
max_tokens = 8192

[tool_callback]
url = "http://127.0.0.1:8000/api/assistant/tools/call"
token_env = "AI_ASSISTANT_RECIPE_TOKEN"
forward_user_auth = "Authorization"
```

homeboard's config differs only where it needs to: `host_id = "homeboard"`, port `8788`, its own origin, `read_only = true`, `capabilities = []`, a different `prompt`, its own `all_purpose` / `dictation` model names, and its own endpoint URLs if desired. BackupManager is `host_id = "backup"`, port `8789`, `dictation = false`, read-only.

Rules:
- Every model value is resolved **server-side from this host's config**. A browser cannot override it.
- llama.cpp via the OpenAI-compatible API is the only provider for chat, dictation, and image transcription; there is no provider key in the config.
- `read_only = true` filters out any write capability in `ToolRegistry.for_capabilities` before the agent loop sees tools.
- Config is loaded at startup; restart the host's core to reload it.

---

## 6. Browser client

### Config surface

```html
<link rel="stylesheet" href="/assets/ai-assistant/ai-assistant.css">
<script>
  window.AiAssistantConfig = {
    coreUrl: "http://127.0.0.1:8787",
    mount: document.body,
    context: () => ({ id: location.pathname, type: "job", text: document.body.innerText.slice(0, 24000) }),
    effects: {
      reload: () => location.reload(),
      navigate: ({ url }) => { if (new URL(url, location.href).origin === location.origin) location.href = url; }
    },
    labels: { name: "Assistant", composerPlaceholder: "Ask about this page…" },
    accentColor: "#8d5542",
    debug: false
  };
</script>
<script src="/assets/ai-assistant/ai-assistant.js" defer></script>
```

`context` may be a static object or a function evaluated per request. Hosts that need server-derived context can inject it as `<script id="ai-assistant-context" type="application/json">…</script>`.

### Public API

- `window.AiAssistant.version`
- `window.AiAssistant.dictation.attach(element, { onTranscript, mode: "tap"|"hold" })`
- `window.AiAssistant.clearHistory(contextId?)`
- `window.AiAssistant.open()` / `.close()` (for host UI buttons)

`AiAssistant` is no longer an anonymous IIFE-only class; the small API lets RecipeServer's `speech-button.js` reuse the same dictation controller instead of duplicating ~450 lines.

### Theming

Component-scoped aliases with host-token + literal fallbacks (`--assistant-accent: var(--food-color, #8d5542)`, etc.). `accentColor` sets the accent inline. No new global CSS tokens required.

---

## 7. Dictation

- **One controller**, inlined in `ai-assistant.js`: `MediaRecorder`, preferred MIME list, 450 ms long press / 10 px tolerance, state pill (`preparing|recording|transcribing|complete|error`), blob POST. Used by the chat composer mic and by RecipeServer's search-field button.
- **One endpoint** (`POST /api/ai/transcribe`) in each core: decode/normalize to 16 kHz mono WAV with PyAV, then call that host's llama.cpp ASR server (chat `input_audio` or `/v1/audio/transcriptions`).
- Ported from RecipeServer's working `transcriber.py`: base64 WAV in `messages[].images`, native `/api/chat` with `think: false`, then strip the Qwen3-ASR `language <name><asr_text>` envelope. Per-host model choice comes from `[models].dictation`.
- **`whisper-native` is not part of v2.** It is a standalone binary-packaging project with no assistant wiring; the stale `whisper_server` bytecode in RecipeServer's `__pycache__` is evidence of an engine already retired in favour of Qwen3-ASR.
- **Gating:** the mic is shown only when status says `dictation.enabled && available`, the page is a secure context (HTTPS or loopback), and `MediaRecorder`/`getUserMedia` exist. The core treats `X-Forwarded-Proto` as trustworthy only from `trusted_proxies` — fixes the v1 spoofing hole.
- **Trailing-punctuation behaviour** (RecipeServer strips a trailing period from dictated search queries) is a client-side post-processor configured by the host.

---

## 8. Conversation history

- Browser stores turns in `sessionStorage` under `ai-assistant:v2:<hostId>:<contextId>`, capped at 20 turns / 4000 chars each, with a visible **Clear conversation** control (`AiAssistant.clearHistory()`).
- `contextId` comes from `context.id` or `location.pathname`, so switching recipes/pages does not leak conversation into a different context. Closing the tab removes it.
- Every chat request includes `history`; the core sanitizes it again and never writes it to disk. `conversationId` is used only for metrics and `AbortController` cancellation.
- No server-side conversation store. An opt-in in-memory TTL store is deferred; adding it later does not change the client contract.

---

## 9. Tool protocol (cross-service)

Read-only by default; only RecipeServer gets write capabilities.

```http
POST {tool_callback.url}
Authorization: Bearer <token from token_env>
X-Ai-Assistant-User: <opaque forwarded header, if configured>
Content-Type: application/json

{ "name": "update_current_recipe", "arguments": { ... },
  "conversationId": "...", "contextId": "..." }
```

Response:
```json
{ "content": "tool result for the model", "effects": [{ "type": "reload", "payload": {} }] }
```

- Core validates `name` against this host's `capabilities` and strips write tools when `read_only = true`.
- RecipeServer keeps all four handlers, path validation, metadata checks, and revision snapshots behind this single endpoint. No recipe logic moves into the core.
- `forward_user_auth` copies the caller's header opaquely so RecipeServer's EDIT permission check still applies when OIDC is enabled. On a trusted LAN it may be left unset, but the seam is wired from the start.
- Errors from the callback become a generic tool error in the agent loop; the existing "degrade to plain text" behaviour is preserved.

---

## 10. Shared vs per-project

**Shared code:** launcher; OpenAI-compatible (llama.cpp) adapter; agent loop; tool registry + callback protocol; prompt assembly; history sanitizer; Markdown sanitizer; SSE framing and status vocabulary; dictation recorder + audio encode + envelope strip; status/version endpoints; metrics; config schema; contract tests; base CSS/theme tokens; a11y and mobile sheet.

**Per project (config or thin glue):** prompt/persona text and labels; context provider and truncation rules; tool implementations and their authorization; which capabilities are enabled; effect handlers; CSS token aliases and accent; feature flags; model names and endpoint URLs in its own `assistant.toml`; port and allowed origin; launcher invocation from the host's run script; reverse-proxy/auth policy.

**Stays exclusively in RecipeServer:** `/api/ai-recipe`, URL scraping, image transcription, recipe metadata normalization, recipe revision history, config UI and startup prompts, generated-page wiring, `open_recipe` URL conventions.

---

## 11. Submodule reliability contract

Because D2 keeps submodules, these are required:

1. Every host has a real `.gitmodules` entry and a pinned commit/tag. No orphan gitlinks.
2. Hosts initialize with `git submodule update --init`; CI asserts the gitlink matches the expected release and that `ai-assistant.js` / `.css` exist.
3. Build integration excludes `server/`, `docs/`, `.git*`, tests, config examples, and metadata from the published site/binary. Only the two browser files ship.
4. Client exposes `window.AiAssistant.version`; a host smoke test asserts it matches the pinned release.
5. Shared repo publishes semver tags + CHANGELOG; host upgrades are explicit commits with a one-line pin bump.
6. Client renders an explicit error state when its core is unreachable or the origin is not allowed.

---

## 12. Migration stages and acceptance criteria

| Stage | Work | Done when |
|---|---|---|
| 1 | Contract v2 in shared repo: generic states, `effects`, version route, CORS/OPTIONS, Python 3.11+ syntax, stale docs replaced | Contract tests replay headers/SSE/effects/CORS; no v1 routes or recipe-named states remain |
| 2 | Runnable core: `serve.py`, per-host `assistant.toml`, llama.cpp chat + ASR with per-host models, history sanitizer, tool callback | Core starts from a host's config file; two configs select different chat/ASR models; status reflects that config |
| 3 | Client generalization: config-driven endpoints/labels, one dictation controller, sessionStorage history, error state, public API | RecipeServer's `speech-button.js` delegates to the shared controller; no `RecipeIcons`/`RecipeScaler` hard dependency |
| 4 | **BackupManager onboarding** (D6): submodule + two tags + context hook + build exclusion + its own core process started by the run script | Go binary builds from a fresh non-recursive clone with a clear error; dashboard shows assistant; assistant works with homeboard stopped; no Python code inside the Go binary |
| 5 | RecipeServer migration: keep prompt/tools/auth, remove duplicated legacy agent loop, point client at its own core, add tool callback endpoint with `effects` | Existing assistant test suite passes; write tools still work; RecipeServer works with homeboard stopped |
| 6 | homeboard cleanup: remove orphan gitlink and stale `.git/modules`, add real submodule + two tags + context hook + its own core process | `git submodule status` clean; hosted build contains only client assets |
| 7 | Docs, contract tests, upgrade playbook | ONBOARDING.md covers Python/Node/Go per-host launch; CONTRACT.md matches code |

---

## 13. Testing strategy

- **Shared repo:** config parsing/validation; CORS allowlist and preflight; SSE header/event order; non-streaming result; history sanitizing; tool read-only filtering and callback; Markdown sanitizer; effect dispatch; per-host dictation model selection; version endpoint.
- **Host smoke tests:** page loads client, its own core is reachable, correct model reported, history isolated between two `contextId`s, build includes only browser assets, submodule pin matches tag, assistant works with all other hosts stopped.
- **RecipeServer parity:** existing `test_ai_assistant.py`, `test/e2e/test_ai_assistant.py`, and `test_assistant_markdown.py` remain the safety net; run before and after the client swap.
- **BackupManager proof:** no Python code inside the Go binary; the core runs as its own process started by the host's run script.

---

## 14. Open issues to resolve during implementation

1. **STT model availability.** At status time, probe that this host's `dictation` model exists on its llama.cpp endpoint and surface a clear "start the ASR server" message, mirroring RecipeServer's 404 handling.
2. **Go `//go:embed` with submodules.** Verify fresh-clone behaviour and make the failure explicit in the build script.
3. **Port convention.** Fix the per-host port assignments and document them in ONBOARDING.md (start with 8787/8788/8789).
4. **Launcher ownership.** Decide whether host run scripts start the core directly, or a process supervisor/Task Scheduler entry is preferred per platform.
5. **Auth forwarding.** Decide exact header name and whether RecipeServer requires the service token when OIDC is enabled.
6. **Rate limiting / abuse.** LAN-only for v2; revisit before any internet exposure.
7. **Config reload.** Restart-only; SIGHUP/file-watch deferred.
8. **Runtime dependencies per host.** Each core process needs Python 3.11+ with `markdown`, `pymdown-extensions`, `beautifulsoup4`, and an audio decoder (`PyAV`, as RecipeServer already uses, or `ffmpeg`). Decide whether each host installs into its own environment or all cores share one venv; the Go hosts currently have a Python 3.14 venv that is tooling-only.
