# autotag design

## Goal

Every recipe gets a consistent set of organizers (one category, tags in
fixed groups, kitchen tools) so meal planners and filters can rely on them,
whatever language or source the recipe came from. Mealie's own AI only
suggests organizers during *Import with AI*, and only ones the recipe names
outright.

## Taxonomy

`app/taxonomy.json` is the only source of values:

- `category`: exactly one (Main, Side, Dessert…), set only when the recipe has none.
- `tag_groups`: each has a `prefix` (`Protein`, `Cuisine`, `Time`, `Diet`,
  `Method`, `Plan`), its `values`, how many it takes (`min`/`max`), and a
  `hint` that goes into the prompt. The hints carry the judgment calls, such as
  "the recipe's language says nothing about its cuisine" and "Keto is about
  20 g net carbs or less". Written as `"<prefix>: <value>"`.
- `tools`: tool name → keywords (English and Spanish). A tool is offered to the
  model only if a keyword appears in the recipe text.
- `marker_tag`: `auto-tagged`, added after a successful run.

## Selecting candidates

A recipe is a candidate when it has **no** tag starting with any taxonomy
prefix **and** no marker tag. That means:

- Keyword tags copied in by a site import don't block tagging.
- A recipe tagged by hand with the taxonomy is left alone.
- To retag, remove the marker (and old taxonomy tags).

Oldest first (`orderBy=created_at`), at most `MAX_PER_RUN` per run.

## Asking the model

One recipe per request: name, description, ingredients, steps, truncated to
6,000 characters. The request carries a `response_format` JSON schema whose
enums are the allowed values, and `temperature: 0`. Every answer is validated
again in code (`validate()`), because not every server enforces the schema.
An invalid answer skips the recipe; nothing partial is written.

**Time is not the model's job** when the recipe has times: `total_minutes()`
reads Mealie's seconds fields, or else parses free text ("40-45 min",
"1 hora 30 min", ISO 8601). A range counts as its upper end, and the larger of
total and prep + cook wins. ≤30 Quick, ≤60 Weeknight, else Project.

**Implied values:** `Diet: Keto` always adds `Diet: Low-carb` (`diet_implications()`).

## Writing

- Organizers are found by case-insensitive name or created (`Organizers`).
- Tags and category go through Mealie's bulk actions
  (`/api/recipes/bulk-actions/tag`, `/categorize`), which only add.
- Tools have no bulk action, so it is one `PATCH /api/recipes/<slug>` with the
  existing tools plus the new ones.
- `DRY_RUN=true` (the default) logs the plan and writes nothing.

## Maintenance commands

| Command | Use |
|---|---|
| `--once --dry-run --limit 5` | preview |
| `--slug <slug> --write` | one recipe, ignoring candidate rules |
| `--tools-only` | add tools to already-tagged recipes |
| `--backfill-group <Prefix>` | re-ask one group on tagged recipes after adding values (add-only) |

## Non-goals

Removing or renaming tags, free-form tags, and translating recipes.
