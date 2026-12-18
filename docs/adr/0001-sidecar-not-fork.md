# 1. Sidecar over the API, not a Mealie fork

Status: accepted

## Context

Mealie had no auto-tagging for existing recipes and no picture generation. We
could add them to Mealie (fork or upstream PR) or build them beside it.

## Decision

Separate containers that use only Mealie's REST API with an API token.

## Consequences

- Mealie upgrades independently. The sidecar breaks only on API changes.
- No AGPL code is copied, so the sidecar can carry its own license (MIT).
- Some operations cost more round-trips than they would inside Mealie (tools
  have no bulk action, so it's one PATCH per recipe).
- Features Mealie may later add natively can make a service redundant. That's
  fine: each one is optional.
