# 5. A proxy to turn model thinking off

Status: accepted

## Context

Thinking models (gemma4, qwen3) think by default on Ollama's OpenAI-compatible
`/v1`. For Mealie's photo import and ingredient parser, that adds tens of
seconds and can exceed reverse-proxy timeouts. Ollama honors
`"reasoning_effort": "none"` in the body, but Mealie's provider settings put
extra parameters in the URL query, which Ollama ignores.

## Decision

A tiny pass-through that adds `"reasoning_effort": "none"` to JSON POST bodies
that don't already set it and streams everything else unchanged. Mealie,
autotag and imagegen all point at it.

## Consequences

- Fast structured answers without changing Mealie or Ollama.
- One more hop. It's stateless, so it's harmless if unused (for example with
  a hosted API via `LLM_URL`).
- If Mealie gains body parameters for providers, this service can go away.
