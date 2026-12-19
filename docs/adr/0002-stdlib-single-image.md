# 2. Standard library only, one image

Status: accepted

## Context

The services are small HTTP clients and servers. Typical choices (requests,
FastAPI, an OpenAI SDK) add dependencies to pin, scan and update.

## Decision

Python standard library only (`urllib`, `http.server`, `threading`, `json`).
One Alpine image runs all services, chosen by `command`.

## Consequences

- No dependency CVEs beyond Python itself, and an image of a few tens of MB
  that builds in seconds for amd64 and arm64.
- Multipart encoding and the HTTP server are hand-written. They're small,
  but contributors must not add pip dependencies without revisiting this ADR.
- `http.server` isn't built for heavy traffic. That's acceptable for a
  household-scale API sitting behind a reverse proxy.
