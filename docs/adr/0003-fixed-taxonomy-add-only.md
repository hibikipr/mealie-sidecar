# 3. Fixed taxonomy, add-only writes

Status: accepted

## Context

Letting an LLM invent tags produces near-duplicates ("Chicken", "chicken
dishes", "Pollo") that make filtering useless, and an automated tool that
removes tags can destroy hand-curated data.

## Decision

- The model may only choose values from `taxonomy.json`, enforced by a JSON
  schema in the request **and** validation in code.
- Tags are prefixed (`Cuisine: Mexican`) so they're distinguishable from
  import keywords and can drive candidate selection.
- Writes only add (Mealie bulk actions). The category is set only if empty.
- A marker tag records "done", so the recipe's own data is the only state.

## Consequences

- Filters and meal planners can rely on a closed vocabulary in English for
  recipes in any language.
- Changing the vocabulary later needs a rename in Mealie or a backfill
  (`--backfill-group`).
- A wrong tag must be removed by hand, but nothing is ever lost.
