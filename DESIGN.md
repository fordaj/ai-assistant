# DESIGN v2 — shared AI Assistant Core + browser client

**Status:** design proposed 2026-11-27, pending review. No code changes yet.
**Target repo:** `fordaj/ai-assistant` (this repo). Branch `docs/contract-v2-design`.

---

## 1. Decisions (confirmed 2026-11-27)

| # | Decision | Choice |
|---|---|---|
| D1 | Backend topology | **One shared Assistant Core service** on the LAN. Hosts do not embed or reimplement a backend. |
| D2 | Client delivery | **Pinned git submodule** in each host. The core does *not* serve a second copy of the client. |
| D3 | Conversation history | **`sessionStorage`** in the browser, keyed per tab and per context. Core never persists conversations. |
| D4 | Write-capable tools | **RecipeServer only.** All other hosts are read-only. |
| D5 | Per-project models | Both `all_purpose_model` and `dictation_model` are selected per host from central config. |
| D6 | First proof host | **BackupManager** (Go + embedded web UI). |
| D7 | Browser technology | Vanilla HTML/CSS/JS. No framework, no build step for the client. |

### Non-goals for v2

- Conversation persistence, cross-device sync, or server-side user accounts.
- Additional LLM providers (Ollama first; the adapter seam exists but only Ollama ships).
- Auth UI. v2 assumes LAN/Tailscale, with auth at a reverse proxy if exposed.
- Recipe generation (`/api/ai-recipe`), URL scraping, image transcription, recipe metadata normalization, and recipe revision history stay entirely in RecipeServer.

---

## 2. Why v1 failed (root causes this design addresses)

The v1 code was substantially implemented; the failures were at the integration boundary.

1. **Packaging drift.** The work lived in a RecipeServer worktree and a homeboard commit (`0aadcd6`) that was explicitly reset. Result: orphan gitlink in homeboard (`assets/ai-assistant/.git` with no `.gitmodules`), stale `.git/modules` state, RecipeServer `main` still carrying an older copied client. Submodule updates required manual steps at every host.
2. **Silent failure.** The bubble is only created when `/api/ai-status` says `configured === true`. A missed proxy route or bad URL produced *no assistant and no error*.
3. **Domain leakage in the "generic" contract.** Recipe-named SSE states (`listing_recipes`, `reading_recipe`, `updating_recipe`, `opening_recipe`), the `edited → "recipe was updated / reload"` notice, `open_recipe` redirects, and hard dependencies on `window.RecipeIcons`, `RecipeScaler`, and vendored KaTeX. homeboard had to disable four features to render at all.
4. **Dictation was never shared.** The client recorder, RecipeServer's `transcriber.py`, and the `whisper-native` binaries were three disconnected pieces. RecipeServer duplicated the recorder in `speech-button.js`.
5. **No per-host model choice.** Model config lived in RecipeServer's TOML; other hosts had none.

---

## 3. Architecture

```
┌──────────────────────── host page (any language) ────────────────────────┐
│  <link  /assets/ai-assistant/ai-assistant.css>                            │
│  <script>window.AiAssistantConfig = { coreUrl, context, labels, ... }</script>
│  <script src="/assets/ai-assistant/ai-assistant.js" defer></script>       │
│                                                                            │
│  window.aiAssistantContext?.()  →  { id, type, text }   (optional hook)   │
└───────────────────────────────┬────────────────────────────────────────────┘
                                │ fetch, CORS (Origin allowlist)
                                ▼
┌──────────────────────── Assistant Core :8787 ─────────────────────────────┐
│  assistant.toml (host profiles)                                           │
│  GET  /api/ai/version    GET  /api/ai/status                              │
│  POST /api/ai/chat (SSE) POST /api/ai/markdown  POST /api/ai/transcribe    │
│                                                                            │
│  agent loop · tool registry · prompt assembly · history sanitizer         │
│  Markdown sanitizer · metrics · STT providers · contract tests            │
└───────────┬──────────────────────────────────┬─────────────────────────────┘
            │ Ollama /api/chat, /api/tags      │ tool callback (RecipeServer)
            ▼                                  ▼
      Ollama :11434                     POST /api/assistant/tools/call
      (chat + audio models)             (recipe logic stays in RecipeServer)
```

The core binds to loopback by default and is exposed on the LAN only via an explicit config setting or a trusted reverse proxy. Host identity comes from `Origin` matched against an allowlist in `assistant.toml`; the same allowlist drives CORS. Model names and provider endpoints are never sent to the browser.

### Repo layout

```
ai-assistant/
├── client/
│   ├── ai-assistant.js          # single IIFE + window.AiAssistant API
│   ├── ai-assistant.css         # scoped --assistant-* tokens
│   └── dictation.js             # shared recorder controller (browser)
├── server/
│   ├── service.py               # stdlib HTTP server, routes, CORS, SSE
│   ├── profile.py               # assistant.toml loader / host profiles
│   ├── contract.py              # event names, caps, dataclasses
│   ├── core.py                  # agent loop, prompt assembly, effects
│   ├── tools.py                 # registry, read-only filtering, callback
│   ├── history.py               # sanitize_history (in-memory only)
│   ├── markdown.py              # sanitized renderer + injected rewriter
│   ├── providers/
│   │   └── ollama.py            # chat + audio-model STT (v2's only provider)
│   └── test/                    # contract + profile + SSE tests
├── config/assistant.example.toml
├── integrations/                # host snippets + check-host script + notes
├── docs/
│   ├── DESIGN.md                # this file
│   ├── ONBOARDING.md
│   └── CONTRACT.md
├── ai-assistant.js              # compatibility copy at repo root (v1 paths)
└── ai-assistant.css
```

v1 kept JS/CSS at the repo root because hosts linked to `/assets/ai-assistant/ai-assistant.js`. To avoid breaking pinned consumers, v2 keeps root copies as thin wrappers or re-exports during a deprecation window; new hosts use `client/`. Exact mechanism to be decided during implementation (see Open Issues).

---

## 4. Contract v2

All routes are served by the core. Legacy v1 paths (`/api/ai-status`, `/api/ai-assistant`, `/api/assistant-markdown`, `/api/transcribe`) are accepted as deprecated aliases for one release.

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
  "dictation": { "enabled": true, "available": true, "model": "hf.co/ggml-org/Qwen3-ASR-0.6B-GGUF:Q8_0", "provider": "ollama" },
  "version": "2.0.0"
}
```
The client creates the bubble when `configured && available`, but renders a visible **unavailable/error state** when the core cannot be reached or the host is not in the allowlist. No silent invisibility.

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
- `context.text` is capped by profile (`contextMaxChars`, default 24,000). Core composes `system prompt + context + history + message`.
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
`effects` replaces v1's recipe-specific `edited` / `open` fields. The core passes through whatever the host's tool callback returns; the browser dispatches effects through a config-supplied handler map. A host that doesn't recognise an effect ignores it. This is the key change that removes RecipeServer leakage from the generic client.

### `POST /api/ai/markdown`
`{ "markdown": "string (<= 100000 chars)" } → { "html": "sanitized string" }`.
Rewriter injection point lets RecipeServer register quantity/KaTeX handling without the core knowing about recipes.

### `POST /api/ai/transcribe`
Raw audio bytes with a supported `Content-Type` (`audio/webm`, `audio/ogg`, `audio/mp4`, `audio/wav`, `audio/mpeg`). Response `{ "text": "string" }`. Provider and model come from the host profile, never the request. Errors: 403 disabled/insecure context, 400 bad audio, 413 too large, 415 unsupported type, 503 provider unavailable.

### CORS / identity
- `Origin` must be in the host allowlist; allowed origins get `Access-Control-Allow-Origin: <origin>`, `Vary: Origin`, `Access-Control-Allow-Headers: Content-Type, X-Ai-Assistant-Host`, and `OPTIONS` preflight support.
- `X-Ai-Assistant-Host` is accepted only from loopback (tests/local debugging).
- No credentials in v1. If auth is added later, use explicit origins + `Access-Control-Allow-Credentials: true`.

---

## 5. Configuration — `assistant.toml`

One central file owned by the core. Per-project model selection lives here, not in host code.

```toml
[server]
bind = "127.0.0.1"
port = 8787
expose_lan = false
trusted_proxies = ["127.0.0.1"]      # only these may set X-Forwarded-Proto
allow_origins_from_profile = true
log_level = "info"

[defaults]
all_purpose_model = "llama3.1:8b"
dictation_model = "hf.co/ggml-org/Qwen3-ASR-0.6B-GGUF:Q8_0"
dictation_provider = "ollama"
keep_alive_minutes = 0
history_turns = 20
context_max_chars = 24000
message_max_chars = 4000
read_only = true
features = { dictation = true, icons = false, katex = false, quantities = false }

[providers.ollama]
base_url = "http://127.0.0.1:11434"
request_timeout_seconds = 120
temperature = 0.2
num_predict = 8192

[hosts.recipe]
origin = "https://recipes.lan"
prompt = "prompts/recipe.md"
all_purpose_model = "qwen2.5:14b"
dictation_provider = "ollama"
dictation_model = "hf.co/ggml-org/Qwen3-ASR-0.6B-GGUF:Q8_0"
read_only = false
capabilities = ["list_recipes", "read_recipe", "open_recipe", "update_current_recipe"]
tool_callback = { url = "https://recipes.lan/api/assistant/tools/call", token_env = "AI_ASSISTANT_RECIPE_TOKEN", forward_user_auth = "Authorization" }
effects = ["reload", "navigate"]
features = { dictation = true, icons = true, katex = true, quantities = true }
labels = { reload = "The recipe was updated", reloadAction = "Reload page" }

[hosts.homeboard]
origin = "http://homeboard.lan:8080"
prompt = "prompts/homeboard.md"
all_purpose_model = "llama3.1:8b"
dictation_provider = "ollama"
dictation_model = "hf.co/ggml-org/Qwen3-ASR-0.6B-GGUF:Q8_0"  # per-host override; any installed Ollama ASR model
read_only = true
capabilities = []
features = { dictation = true, icons = false, katex = false, quantities = false }

[hosts.backup]
origin = "http://backup.lan:8080"
prompt = "prompts/backup.md"
all_purpose_model = "llama3.1:8b"
read_only = true
capabilities = []
features = { dictation = false }
```

Rules:
- Every model/provider value is resolved **server-side from the profile**. A browser cannot override it.
- v2 ships exactly one provider, `ollama`, for both chat and dictation. `dictation_provider` remains in the schema only as the provider-seam key; other values are rejected during config validation.
- `read_only = true` filters out any write capability in `ToolRegistry.for_capabilities` before the agent loop sees tools.
- Profiles are loaded at startup; reload via restart (v2), with SIGHUP/file-watch deferred.

---

## 6. Browser client

### Config surface

```html
<link rel="stylesheet" href="/assets/ai-assistant/ai-assistant.css">
<script>
  window.AiAssistantConfig = {
    coreUrl: "http://core.lan:8787",
    mount: document.body,
    context: () => ({ id: location.pathname, type: "job", text: document.body.innerText.slice(0, 24000) }),
    effects: {
      reload: () => location.reload(),
      navigate: ({ url }) => { if (new URL(url, location.href).origin === location.origin) location.href = url; }
    },
    labels: { name: "Assistant", composerPlaceholder: "Ask about this page…" },
    accentColor: "#8d5542",
    features: {},              // overrides profile; useful for local debugging
    headers: {},               // extra request headers (auth), never model config
    debug: false
  };
</script>
<script src="/assets/ai-assistant/ai-assistant.js" defer></script>
```

`context` may be a static object or a function evaluated per request. Both `context` and profile context are merged; the profile wins on `id`/`type` only if the browser omits them. Hosts that need server-derived context can inject it into the page as JSON (e.g. `<script id="ai-assistant-context" type="application/json">`).

### Public API

- `window.AiAssistant.version`
- `window.AiAssistant.dictation.attach(element, { onTranscript, mode: "tap"|"hold" })`
- `window.AiAssistant.clearHistory(contextId?)`
- `window.AiAssistant.open()` / `.close()` (for host UI buttons)

`AiAssistant` is no longer an anonymous IIFE-only class; it exposes a small API so RecipeServer's `speech-button.js` can reuse the same dictation controller instead of duplicating ~450 lines.

### Theming

Component-scoped aliases with host-token + literal fallbacks, as in v1 (`--assistant-accent: var(--food-color, #8d5542)`, etc.). `accentColor` sets the accent inline. No new global CSS tokens required.

---

## 7. Dictation design

- **One controller** (`client/dictation.js`): `MediaRecorder`, preferred MIME list, 450 ms long press / 10 px tolerance, state pill (`preparing|recording|transcribing|complete|error`), blob POST. Used by the chat composer mic and by RecipeServer's search-field button.
- **One endpoint** (`POST /api/ai/transcribe`): decode/normalize to 16 kHz mono WAV, then call the profile's Ollama audio model.
- **Provider:** `ollama` only in v2, ported from RecipeServer's working `transcriber.py`: PyAV decode → 16 kHz mono WAV → base64 in `messages[].images` → native `/api/chat` with `think: false` → strip the Qwen3-ASR `language <name><asr_text>` envelope. Per-project model selection still works: each profile chooses its own `dictation_model` from the models installed on its Ollama endpoint.
- **Not in v2:** `whisper-native` / `whisper-server` / `whisper-cli`. That repo is a standalone binary-packaging project with no wiring to the assistant; the stale `whisper_server` bytecode in RecipeServer's `__pycache__` is evidence of an engine that was removed when Ollama/Qwen3-ASR replaced it. The provider seam remains in the code, so a non-Ollama STT provider can be added later without touching the client contract.
- **Gating:** mic is shown only when status says `dictation.enabled && available`, the page is a secure context (HTTPS or loopback), and `MediaRecorder`/`getUserMedia` exist. The core treats `X-Forwarded-Proto` as trustworthy only from `trusted_proxies` — fixes the v1 spoofing hole.
- **Trailing-punctuation behaviour** (RecipeServer strips a trailing period from dictated search queries) becomes a configurable client-side post-processor, not a hard-coded rule.

---

## 8. Conversation history design

- Client stores turns in `sessionStorage` under `ai-assistant:v2:<hostId>:<contextId>`, capped at 20 turns / 4000 chars each, with a visible **Clear conversation** control (`AiAssistant.clearHistory()`).
- `contextId` comes from `context.id` or `location.pathname`, so switching recipes/pages does not leak conversation into a different context. Closing the tab removes it.
- Every chat request includes `history`; the core sanitizes it again and never writes it to disk. `conversationId` is used only for metrics and `AbortController` cancellation.
- No server-side conversation store in v2. An opt-in in-memory TTL store is deferred; adopting it later does not change the client contract.

---

## 9. Tool protocol (cross-service)

Read-only by default; only RecipeServer gets write capabilities (D4).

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

- Core validates `name` against the profile's `capabilities` and strips write tools when `read_only = true`.
- RecipeServer keeps all four handlers, path validation, metadata checks, and revision snapshots behind this single endpoint. No recipe logic moves into the core.
- `forward_user_auth` copies the caller's header opaquely so RecipeServer's EDIT permission check still applies when OIDC is enabled. v1 on a trusted LAN may leave it unset, but the seam is wired from the start.
- Errors from the callback become a generic tool error in the agent loop; the existing "degrade to plain text" behaviour is preserved.

---

## 10. Shared vs per-project (final boundary)

**Shared core / client:** provider adapters; agent loop; tool registry + callback protocol; prompt assembly; history sanitizer; Markdown sanitizer; SSE framing and status vocabulary; dictation recorder + STT dispatch; status/version endpoints; metrics; config schema; contract tests; base CSS/theme tokens; a11y and mobile sheet.

**Per project:** prompt/persona text and labels; context provider and truncation rules; tool implementations and their authorization; which capabilities are enabled; effect handlers; CSS token aliases and accent; feature flags; asset URLs; model profile in `assistant.toml`; reverse-proxy/auth policy.

**Stays exclusively in RecipeServer:** `/api/ai-recipe`, URL scraping, image transcription, recipe metadata normalization, recipe revision history, config UI and startup prompts, generated-page wiring, `open_recipe` URL conventions.

---

## 11. Submodule reliability contract

Because D2 keeps submodules, these are required, not optional:

1. Every host has a real `.gitmodules` entry and a pinned commit/tag. No orphan gitlinks.
2. Hosts initialize with `git submodule update --init`; CI asserts the gitlink matches the expected release and that `ai-assistant.js` / `.css` exist.
3. Build integration excludes `server/`, `docs/`, `.git*`, tests, and metadata from the published site/binary. Only the two client files (and `dictation.js`, inlined or served separately — decision during implementation) ship.
4. Client exposes `window.AiAssistant.version`; a host smoke test asserts it matches the pinned release.
5. Shared repo publishes semver tags + CHANGELOG; host upgrades are explicit commits with a one-line pin bump.
6. Client renders an explicit error state when the core is unreachable or the origin is not allowed.

---

## 12. Migration stages and acceptance criteria

| Stage | Work | Done when |
|---|---|---|
| 1 | Contract v2 in shared repo: generic states, `effects`, version route, CORS/OPTIONS, Python 3.11+ syntax, stale docs corrected, tests pass | Contract tests replay headers/SSE/effects/CORS; no recipe-named states in shared code |
| 2 | Runnable core service: `assistant.toml`, profiles, Ollama STT with per-host models, history sanitizer, tool callback | Core runs standalone; two profiles switch chat/ASR models; status reflects per-host config |
| 3 | Client generalization: config-driven endpoints/labels, one dictation controller, sessionStorage history, error state, public API | RecipeServer's `speech-button.js` delegates to shared controller; no `RecipeIcons`/`RecipeScaler` hard dependency |
| 4 | **BackupManager onboarding** (D6): submodule + two tags + context hook + build exclusion | Go binary builds from a fresh non-recursive clone with a clear error; dashboard shows assistant; status uses backup profile; no Python in host process |
| 5 | RecipeServer migration behind a flag: keep prompt/tools/auth, remove duplicated legacy agent loop, point client at core, add tool callback endpoint | Existing assistant test suite passes; zero client-visible regression; write tools still work |
| 6 | homeboard cleanup: remove orphan gitlink and stale `.git/modules`, add real submodule + two tags + context hook | `git submodule status` clean; hosted build contains only client assets |
| 7 | Docs, contract tests, upgrade playbook | ONBOARDING.md covers Python/Node/Go; CONTRACT.md matches code |

---

## 13. Testing strategy

- **Shared repo:** profile parsing/validation; CORS allowlist and preflight; SSE header/event order; non-streaming result; history sanitizing; tool read-only filtering and callback; Markdown sanitizer; effect dispatch; per-host dictation model selection; version endpoint.
- **Host smoke tests:** page loads client, status is reachable, correct profile/model reported, history isolated between two `contextId`s, build includes only browser assets, submodule pin matches tag.
- **RecipeServer parity:** existing `test_ai_assistant.py`, `test/e2e/test_ai_assistant.py`, and `test_assistant_markdown.py` remain the safety net; run before and after the client swap.
- **BackupManager proof:** no Python runtime in the host; assistant works from the Go binary.

---

## 14. Open issues to resolve during implementation

1. **Root-vs-`client/` asset paths.** Pinned v1 consumers link to `/assets/ai-assistant/ai-assistant.js`; decide between compatibility wrappers at the repo root or a one-time coordinated pin bump.
2. **`effects` migration.** Confirm RecipeServer accepts `effects` instead of `edited`/`open`, or keep a compatibility translation layer in its profile for one release.
3. **STT model availability.** At status time, probe that each profile's `dictation_model` exists on its Ollama endpoint and surface a clear "pull this model" message, mirroring RecipeServer's 404 handling.
4. **Go `//go:embed` with submodules.** Verify fresh-clone behaviour and make the failure explicit in the build script.
5. **Client file count.** `dictation.js` can be a third file or inlined into `ai-assistant.js`. Inlining keeps the "two files" integration promise; a separate file is cleaner. Pick one.
6. **Auth forwarding.** Decide exact header name and whether v1 RecipeServer requires the service token when OIDC is enabled.
7. **Rate limiting / abuse.** LAN-only for v2; revisit before any internet exposure.
8. **Config reload.** Restart-only in v2; SIGHUP/file-watch deferred.
