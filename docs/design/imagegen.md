# imagegen design

## Goal

Recipes without a picture, such as photo imports, which keep no image, get a
believable photo of the finished dish. Apps can also offer a "make a picture"
button. It's optional: with no image server configured, the service only
answers `/health` with `disabled`.

## Pipeline (one job)

| Stage | What happens | Failure |
|---|---|---|
| — | `GET /api/recipes/<slug>` | 404 unknown slug |
| `prompt` | LLM writes ≤40 words describing the plated dish, faithful to the recipe (soup in a bowl, drink in a glass), no text or people, plus a fixed photo style | falls back to "name, made with …" |
| `generate` | `POST {FLUX_URL}/v1/images/generations`, 1024×1024, `FLUX_STEPS`, random seed, `b64_json` | 502/503 |
| `backup` | only if the recipe now has a picture and `replace` is true: the current picture is saved as a recipe asset "Previous picture YYYY-MM-DD" | job fails, nothing replaced |
| `upload` | `PUT /api/recipes/<slug>/image` (multipart PNG) | job fails |

If a recipe gained a picture while its job waited and `replace` is false, the
job fails with 409 instead of overwriting it. **An existing picture is never
lost.**

## Concurrency and state

- One worker thread: the image server is one GPU, and parallel jobs would only
  queue there.
- Queue cap `MAX_QUEUE` (20). A second request for a slug that already has a
  pending job returns that job.
- Jobs live in memory for an hour after they finish, and a restart loses them.
  This is deliberate: there is no database to migrate or back up. Clients poll
  and resubmit.
- Caller-token checks are cached for 5 minutes, keyed by SHA-256 of the token.

## Fill job

Every `FILL_INTERVAL_MINUTES`, if FLUX answers `/v1/models` and the queue is
empty, it queues up to `FILL_MAX_PER_RUN` recipes with no picture. A recipe
whose fill job failed is skipped for a day, so one bad recipe can't loop. A
laptop that is asleep or away just means the next run tries.

## Why the API takes the user's token

The client (a phone app) already holds the user's Mealie token. Checking it
against Mealie means imagegen needs no user database and no second login, and
a revoked Mealie token stops working here within 5 minutes. Writes still use
the service token, so a read-only user can request a picture, which matches
"anyone in the household can see a missing picture and ask for one".

## Contract

See the API table in the [README](../../README.md#api). Clients should show a
button only when `/health` returns `"flux": true`.

## Non-goals

Choosing among several candidates, editing pictures, other sizes, and running
FLUX in the container ([ADR 0004](../adr/0004-flux-native-on-mac.md)).
