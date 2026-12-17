# Assistant Core (server)

This directory will hold the provider-agnostic server core: the agent loop,
pluggable tool registry, prompt assembly, SSE event emission, and sanitized
Markdown rendering. It is extracted from RecipeServer's `ai_assistant.py`,
`assistant_render.py`, and the model plumbing in `ai_recipe.py` (now the OpenAI-compatible adapter in `openai.py`).

Status: pending extraction (Phase 3 of the shared-assistant plan). The contract
it must expose is documented in the root `README.md`.
