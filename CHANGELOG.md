# Changelog

## Unreleased

### Added

- `client/ai-assistant.js` / `client/ai-assistant.css` extracted from RecipeServer with no client-visible behavior change (verified against RecipeServer's assistant unit and Selenium suites: 64 tests passed).
- Host configuration via `window.AiAssistantConfig` or `<script id="ai-assistant-config" type="application/json">`, with RecipeServer-preserving defaults.
- Configurable endpoints, icon/KaTeX URLs, assistant name and labels, mount point, generic context payload, feature flags, and extra request headers.
- Component-scoped CSS token contract (`--assistant-*`) with fallbacks to RecipeServer's tokens.
