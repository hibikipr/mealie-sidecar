# Architecture

mealie-sidecar is a set of small services that run **next to** Mealie, not
inside it. They read and write recipes only through Mealie's public REST API,
with an API token, so a Mealie upgrade never needs a sidecar rebuild unless the
API itself changes.

## Overview

```mermaid
flowchart LR
  subgraph docker["Docker host (compose network: mealie_default)"]
    mealie["Mealie<br/>:9000"]
    nothink["ollama-nothink<br/>:8080"]
    autotag["autotag<br/>(hourly loop)"]
    imagegen["imagegen<br/>:8090 → host :9926"]
  end
  ollama[("Ollama or any<br/>OpenAI-compatible LLM")]
  flux[("FLUX on a Mac<br/>mlx-openai-server :8000")]
  client["App or script<br/>(e.g. ListNudge)"]

  mealie -- "AI provider<br/>(photo import, parser)" --> nothink
  autotag -- "chat/completions" --> nothink
  imagegen -- "chat/completions" --> nothink
  nothink -- "adds reasoning_effort: none" --> ollama
  autotag -- "REST API<br/>read recipes, add tags" --> mealie
  imagegen -- "REST API<br/>read recipe, upload picture" --> mealie
  imagegen -- "images/generations" --> flux
  client -- "POST /generate-image<br/>Bearer = user's Mealie token" --> imagegen
```

## Components

| Component | Kind | Talks to | State |
|---|---|---|---|
| `ollama-nothink` | HTTP reverse proxy | Ollama (`OLLAMA_URL`) | none |
| `autotag` | Batch loop (every `INTERVAL_MINUTES`) | Mealie, LLM | none: Mealie's tags are the state |
| `imagegen` | HTTP API + worker thread + fill loop | Mealie, LLM, FLUX | in-memory job table (1 h) |
| FLUX server | Native macOS LaunchAgent, not part of the image | none | model loaded on demand |

All three containers run the same image with a different `command`. Each
script is one file of standard-library Python: no dependencies to install,
patch or audit beyond Python itself.

## Data flows

**Tagging** ([design](design/autotag.md)): list recipes → skip any that
already carry a taxonomy tag or the `auto-tagged` marker → fetch the full
recipe → build a prompt with the allowed values → the LLM answers against a
JSON schema → validate → create missing organizers → bulk-add tags and
category → add the marker.

**Pictures** ([design](design/imagegen.md)): client `POST /generate-image` →
check the caller's token with Mealie → queue → worker: the LLM describes the
plated dish → FLUX draws 1024×1024 → back up the existing picture as an asset
→ `PUT /api/recipes/<slug>/image`. The client polls `GET /jobs/<id>`.

**Thinking off:** Mealie → `ollama-nothink` → Ollama. JSON POST bodies get
`"reasoning_effort": "none"` unless they already set it. Streams pass through
untouched.

## Trust boundaries and credentials

- **One service token** (`MEALIE_TOKEN`) for writes. Use a dedicated Mealie
  user with *Can organize* and recipe edit rights, so every change shows that
  user and the token can be revoked alone.
- **Caller tokens** on the `imagegen` API are users' own Mealie tokens. They
  are only checked against `/api/users/self`, and the result is cached for
  5 minutes by SHA-256 hash. They are never stored or logged. The upload
  itself uses the service token.
- **Nothing is exposed but `imagegen`.** `ollama-nothink` and `autotag` publish
  no ports. Put `imagegen` behind your reverse proxy for TLS. It has no rate
  limiting beyond the queue cap (20).
- **Containers** run as a non-root user (uid 10001), with a read-only root
  filesystem, `no-new-privileges`, and a 64 MB memory limit.

## Failure modes

| What fails | Effect | Recovery |
|---|---|---|
| Mealie down | autotag logs and retries next interval; imagegen answers 503 | automatic |
| LLM down | autotag skips the run; imagegen falls back to a "name, made with …" prompt | automatic |
| FLUX Mac asleep or away | `/health` says `offline`, the API answers 503, the fill job waits | next fill run |
| Model answers outside the list | answer rejected, recipe skipped, nothing written | retried next run |
| imagegen restarts | queued and finished jobs are lost; clients get 404 on poll | client resubmits |
| Bad tag written | add-only, so nothing is lost | remove tag + marker in Mealie; it is retagged |

## Decisions

Recorded as ADRs in [`docs/adr/`](adr/):

1. [Sidecar over API, not a Mealie fork](adr/0001-sidecar-not-fork.md)
2. [Standard library only, one image](adr/0002-stdlib-single-image.md)
3. [Fixed taxonomy, add-only writes](adr/0003-fixed-taxonomy-add-only.md)
4. [FLUX runs natively on a Mac, outside Docker](adr/0004-flux-native-on-mac.md)
5. [A proxy to turn model thinking off](adr/0005-ollama-nothink-proxy.md)
