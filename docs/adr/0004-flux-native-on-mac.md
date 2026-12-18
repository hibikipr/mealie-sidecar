# 4. FLUX runs natively on a Mac, outside Docker

Status: accepted

## Context

Image models need a GPU. Typical home Docker hosts (NAS, mini PC) have none,
and Docker on macOS gets no access to Apple's Metal GPU. Apple Silicon Macs,
which many self-hosters already own, run FLUX well through MLX.

## Decision

`imagegen` doesn't run a model. It calls any server that speaks the OpenAI
`/v1/images/generations` API (`FLUX_URL`). The documented setup is
mlx-openai-server on a Mac as a LaunchAgent, with FLUX.1-schnell 4-bit loaded
on demand and unloaded after 60 s idle. The feature is off when `FLUX_URL`
is empty.

We compared FLUX.1-schnell and FLUX.2 klein 4B on the same dishes. Klein was
about twice as fast at half the memory, but it got 2 of 4 dishes visibly wrong,
so schnell is the default and klein the low-memory fallback.

## Consequences

- No GPU is needed on the Docker host, and the Mac only spends memory while
  drawing.
- A laptop host sleeps and moves. `/health` reports `offline`, clients hide
  their button, and the fill job retries.
- Users with an NVIDIA box can point `FLUX_URL` at any compatible server
  instead.
