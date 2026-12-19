# Configuration reference

Everything is set with environment variables. The **.env name** column is what
you put in `.env` (read by `docker-compose.yml`). Variables marked *(direct)*
aren't wired into the compose file. To change one, add it to that service's
`environment:` list.

## Where things run

| Piece | Runs on | Needs |
|---|---|---|
| Mealie, `autotag`, `imagegen`, `ollama-nothink` | your Docker host (NAS, mini PC, server) | no GPU, ~64 MB RAM each |
| LLM (tagging, picture prompts, Mealie's AI) | Ollama on any machine, or a hosted OpenAI-compatible API | a 7–12B instruct model is enough |
| Image model (pictures, optional) | **a separate machine with a GPU**, e.g. an Apple Silicon Mac with mlx-openai-server | ~19 GB free memory while drawing (FLUX.1-schnell 4-bit) |

The Docker host must reach the LLM and image hosts over HTTP. That means fixed
IPs (DHCP reservations) and, across VLANs or firewalls, the ports open from
the Docker host: Ollama `11434` and the image server `8000` by default. Nothing
needs to reach the Docker host except clients of `imagegen` (port `9926`,
ideally through a reverse proxy).

## Image server compatibility

`imagegen` doesn't care what runs the model. It needs:

- `GET {FLUX_URL}/v1/models` answering 200. This is the health check, and any
  error counts as offline.
- `POST {FLUX_URL}/v1/images/generations` accepting
  `{"model", "prompt", "size": "1024x1024", "response_format": "b64_json"}`
  and answering `{"data": [{"b64_json": "..."}]}`. It also sends `steps`,
  `guidance_scale` and `seed`, which servers may ignore.

Tested with [mlx-openai-server](https://github.com/cubist38/mlx-openai-server)
on macOS ([`mac/README.md`](../mac/README.md)). Other servers that implement
this API, such as one on an NVIDIA box, should work the same way. They're
untested, so please report results in an issue. Set `FLUX_MODEL` to the model
name your server expects, and `FLUX_API_KEY` if it needs one.

**When the image host is asleep or away** (typical for a laptop): `/health`
says `"pictures": "offline"` and `"flux": false`, `POST /generate-image`
answers 503, and the fill job tries again at its next interval. Nothing is
lost or half-written.

## Shared

| .env name | Container variable | Default | Meaning |
|---|---|---|---|
| `SIDECAR_VERSION` | (image tag) | `latest` | Pin a release, e.g. `0.1.0` |
| `MEALIE_NETWORK` | (compose network) | `mealie_default` | Mealie's Docker network (`docker network ls`) |
| `MEALIE_URL` | `MEALIE_URL` | `http://mealie:9000` | Mealie, as seen from that network |
| `MEALIE_TOKEN` | `MEALIE_TOKEN` | **required** | API token of a user with *Can organize* who can edit recipes |
| `LLM_MODEL` | `LLM_MODEL` | **required** | Model name as your LLM server knows it |
| `LLM_URL` | `LLM_URL` | `http://ollama-nothink:8080/v1` | Any OpenAI-compatible `/v1` |
| `LLM_API_KEY` | `LLM_API_KEY` | `ollama` | Key for `LLM_URL` |
| `TZ` | `TZ` | `UTC` | Log timestamps |

## autotag

| .env name | Container variable | Default | Meaning |
|---|---|---|---|
| `AUTOTAG_DRY_RUN` | `DRY_RUN` | `true` | Log only, write nothing |
| `AUTOTAG_INTERVAL_MINUTES` | `INTERVAL_MINUTES` | `60` | Time between runs |
| `AUTOTAG_MAX_PER_RUN` | `MAX_PER_RUN` | `25` | Recipes per run |
| *(direct)* | `TAXONOMY` | `/app/taxonomy.json` | Tag list path. Mount your own over it instead |
| *(direct)* | `HTTP_TIMEOUT` | `300` | Seconds per Mealie or LLM call |

## imagegen

| .env name | Container variable | Default | Meaning |
|---|---|---|---|
| `FLUX_URL` | `FLUX_URL` | empty = off | Image server base URL, e.g. `http://192.168.1.50:8000` |
| `FLUX_API_KEY` | `FLUX_API_KEY` | empty | Bearer key for the image server, if it needs one |
| `FLUX_MODEL` | `FLUX_MODEL` | `flux-schnell` | Model name on the image server |
| `FLUX_STEPS` | `FLUX_STEPS` | `4` | Diffusion steps (schnell is distilled for 4) |
| *(direct)* | `FLUX_GUIDANCE` | `1.0` | Guidance scale |
| *(direct)* | `FLUX_TIMEOUT` | `300` | Seconds to wait for one picture |
| `FILL_INTERVAL_MINUTES` | `FILL_INTERVAL_MINUTES` | `30` (compose), `0` (script) | Fill job interval, 0 = off |
| `FILL_MAX_PER_RUN` | `FILL_MAX_PER_RUN` | `10` | Recipes per fill run |
| `IMAGEGEN_PORT` | (host port) | `9926` | Published port for the API |
| *(direct)* | `MAX_QUEUE` | `20` | Queue cap, beyond which requests get 503 |
| *(direct)* | `PORT` | `8090` | Port inside the container |

## ollama-nothink

| .env name | Container variable | Default | Meaning |
|---|---|---|---|
| `OLLAMA_URL` | `UPSTREAM` | `http://host.docker.internal:11434` | Your Ollama |
| *(direct)* | `UPSTREAM_TIMEOUT` | `600` | Seconds per proxied request |
| *(direct)* | `PORT` | `8080` | Port inside the container |

## Example setups

**Everything on one Mac** (Docker Desktop plus Ollama plus FLUX, natively):
`OLLAMA_URL=http://host.docker.internal:11434`,
`FLUX_URL=http://host.docker.internal:8000`.

**NAS plus a Mac on the LAN** (the reference setup): Mealie and the sidecar on
the NAS, with Ollama on one Mac and FLUX on a laptop.
`OLLAMA_URL=http://<mac-ip>:11434`, `FLUX_URL=http://<laptop-ip>:8000`.
Pictures appear whenever the laptop is home and awake.

**No pictures:** leave `FLUX_URL` empty. Tagging and Mealie's AI work as usual.

**Hosted LLM, no Ollama:** `LLM_URL=https://<provider>/v1`, `LLM_API_KEY=...`,
`LLM_MODEL=<their model>`. `ollama-nothink` sits idle (you can remove it from
the compose file, along with the `depends_on` lines).
