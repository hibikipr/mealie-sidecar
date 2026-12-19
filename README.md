# mealie-sidecar

Add-ons for a self-hosted [Mealie](https://github.com/mealie-recipes/mealie)
that run next to it, talk to it only through its REST API, and never change
Mealie itself:

| Service | What it does |
|---|---|
| `autotag` | Every hour, gives untagged recipes a category and tags (`Protein: Chicken`, `Cuisine: Mexican`, `Time: Quick`, `Diet: Vegetarian`, `Method: One-pot`, `Plan: Freezer-friendly`…) and kitchen tools, chosen by an LLM from a fixed list you control. Works for recipes in any language; tags stay in English. |
| `imagegen` | Optional AI recipe pictures. An HTTP API an app can call ("make a picture for this recipe"), plus a job that fills in recipes that have none, such as photo imports. Pictures come from FLUX on a Mac. Old pictures are kept as recipe assets. |
| `ollama-nothink` | A tiny pass-through to Ollama's OpenAI API that turns "thinking" off for models like gemma4 or qwen3, so Mealie's own AI features (photo import, ingredient parser) answer in seconds instead of timing out. |

One small Alpine image (Python standard library only, `linux/amd64` and
`linux/arm64`) runs all three: `ghcr.io/hibikipr/mealie-sidecar`.

Built for, and used by, the meal-planning features of
[ListNudge](https://listnudge.townsville.cc), but nothing here depends on it.

## How it fits together

```mermaid
flowchart LR
  client["App or script"] -->|"POST /generate-image"| imagegen
  autotag -->|"add tags"| mealie[Mealie]
  imagegen -->|"upload picture"| mealie
  mealie -->|"AI provider"| nothink[ollama-nothink]
  autotag --> nothink
  imagegen --> nothink
  nothink --> llm[("Ollama / LLM")]
  imagegen --> flux[("FLUX on a Mac")]
```

**Where things run:** the sidecar is light and needs no GPU, so it runs on
the same Docker host as Mealie. The LLM can be Ollama on any machine or a
hosted API. The picture model runs on **a separate machine with a GPU**. The
reference setup is FLUX on an Apple Silicon laptop, which only gets pictures
made while it's awake on the home network. See
[Configuration](docs/CONFIGURATION.md) for topologies, firewall notes and
every variable.

Details: [Configuration](docs/CONFIGURATION.md) · [Architecture](docs/ARCHITECTURE.md) · [autotag design](docs/design/autotag.md) ·
[imagegen design](docs/design/imagegen.md) · [Decisions (ADRs)](docs/adr/) ·
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)

## Quick start

You need Mealie running in Docker Compose and an LLM: Ollama on any machine,
or any OpenAI-compatible API.

```sh
git clone https://github.com/hibikipr/mealie-sidecar && cd mealie-sidecar
cp .env.example .env      # set MEALIE_TOKEN and LLM_MODEL at least
docker compose up -d
docker logs -f mealie-autotag
```

1. **A Mealie user for the sidecar.** Create a user (e.g. `autotag`) in your
   household with *Can organize* on and permission to edit recipes, log in as
   it, and make an API token under Profile -> API Tokens. Put it in
   `MEALIE_TOKEN`.
2. **Mealie's network.** The sidecar joins Mealie's compose network so it can
   reach `http://mealie:9000`. Check the name with `docker network ls` and set
   `MEALIE_NETWORK` (default `mealie_default`, i.e. a compose project called
   `mealie`).
3. **The model.** Set `LLM_MODEL` to a model your Ollama has (`ollama list`),
   and `OLLAMA_URL` if Ollama isn't on the Docker host. A 7-12B instruct model
   is plenty. To use another OpenAI-compatible API instead, set `LLM_URL` and
   `LLM_API_KEY`; `ollama-nothink` then sits idle.
4. **Dry run first.** `autotag` writes nothing while `AUTOTAG_DRY_RUN=true`:
   ```sh
   docker exec mealie-autotag python /app/autotag.py --once --dry-run --limit 5
   ```
   When the tags look right, set `AUTOTAG_DRY_RUN=false` and
   `docker compose up -d`.
5. **Mealie's own AI (optional).** In Mealie's admin settings, point its
   OpenAI provider at `http://ollama-nothink:8080/v1` with any API key, so
   photo import and the AI ingredient parser skip the model's thinking.

## autotag

- **Which recipes:** any with no tag that starts with a taxonomy prefix
  (`Protein: `, `Cuisine: `…) and no `auto-tagged` marker. Plain keyword tags
  from a site import don't count. To retag one, remove its `auto-tagged` tag.
- **Only adds.** It uses Mealie's bulk tag and categorize actions, never removes
  a tag, and sets a category only when the recipe has none.
- **Only from the list.** The model answers against a JSON schema of the
  allowed values, and every answer is checked again before anything is written.
- **Time** comes from the recipe's own times when it has them (≤30 min Quick,
  ≤60 Weeknight, else Project), including free text like "40-45 min" or
  "1 hora 30 min". The model guesses only when there is no time.
- **Tools** (Oven, Stand mixer, Baking pan…) are offered to the model only when
  one of their keywords (English or Spanish) appears in the recipe, and are
  added, never removed.
- **Your own list:** copy `app/taxonomy.json`, edit it, and mount it (see the
  commented `volumes` line in `docker-compose.yml`). Tags already written keep
  their names. After adding values to a group, backfill tagged recipes:
  `docker exec mealie-autotag python /app/autotag.py --backfill-group Diet --limit 1000 --dry-run`,
  then the same with `--write`.
- **One recipe:** `docker exec mealie-autotag python /app/autotag.py --slug <slug> --write`.
- Mealie's *Import with AI* can also create tags; leave its *Create new
  organizers* box unchecked or you'll get free-form tags next to these.

## imagegen (optional pictures)

`imagegen` doesn't run the image model itself. FLUX needs a GPU, and Docker on
macOS has no Metal, so the model runs natively on a separate machine.
The tested setup is a Mac with [mlx-openai-server](https://github.com/cubist38/mlx-openai-server)
([`mac/README.md`](mac/README.md)). Any server with the OpenAI
`/v1/images/generations` API should work too ([compatibility](docs/CONFIGURATION.md#image-server-compatibility)).
Set `FLUX_URL` to `http://<that machine's IP>:8000` and make sure the Docker
host can reach it. With `FLUX_URL` empty, pictures are off.

For each picture `imagegen` checks the caller's Mealie token, has the LLM write
one sentence describing the plated dish, asks the Mac for a 1024×1024 image,
saves any existing picture as a recipe asset ("Previous picture <date>"), and
uploads the new one. One job at a time, up to 20 queued.

**Fill job:** every 30 min (`FILL_INTERVAL_MINUTES`, 0 = off), when the Mac
answers and nothing is queued, it queues up to 10 recipes with no picture. A
sleeping laptop just means the next run tries again.

**By hand:** `docker exec mealie-imagegen python /app/imagegen.py --slug <slug> [--replace]`.

### API

Port `9926` on the host (`IMAGEGEN_PORT`). Put it behind your reverse proxy
for HTTPS. Every call except `/health` needs
`Authorization: Bearer <a Mealie API token>` (the caller's own; it is checked
against `/api/users/self`). Errors are JSON `{"error": "..."}`.

| Call | Answers |
|---|---|
| `POST /generate-image` `{"slug": "...", "replace": false}` | `202 {"job", "status": "queued"}` (the pending job, if one exists for the slug). `400` bad body, `401` bad token, `404` unknown slug, `409` already has a picture and `replace` isn't `true`, `503` image server or Mealie unreachable, queue full, or pictures off (`{"error", "disabled": true}`). |
| `GET /jobs/<id>` | `200 {"job", "slug", "status": "queued"/"running"/"done"/"failed", "stage", "error", "image"}`. `stage` is `prompt`/`generate`/`backup`/`upload` while running. Jobs live 1 h in memory. `404` unknown or expired. |
| `GET /health` | `{"ok": true, "pictures": "disabled"/"offline"/"ready", "flux": <true only when ready>, "queue": n}`. Apps should show a picture button only when `flux` is `true`. |

## ollama-nothink

Mealie can't add `reasoning_effort` to its AI requests (its provider "request
params" become URL query parameters, which Ollama ignores), and thinking models
think by default on Ollama's `/v1`, which can push a photo import or ingredient
parse past a proxy timeout. This service adds `"reasoning_effort": "none"` to
JSON POST bodies that don't set it and streams everything else through
unchanged. Upstream: `OLLAMA_URL`.

## Configuration

Everything is in [`.env.example`](.env.example); the full reference, with
defaults and example topologies, is [docs/CONFIGURATION.md](docs/CONFIGURATION.md).
Required: `MEALIE_TOKEN`, `LLM_MODEL`.

## Building it yourself

```sh
docker build -t mealie-sidecar:local .
SIDECAR_VERSION=local docker compose up -d   # after retagging, or edit the image line
```

Releases: pushing a tag `v1.2.3` builds and publishes
`ghcr.io/hibikipr/mealie-sidecar:1.2.3`, `:1.2` and `:latest` for amd64 and arm64
(`.github/workflows/release.yml`).

## License

MIT. Mealie is a separate project (AGPL-3.0); this repository contains none of
its code and only uses its public API.
