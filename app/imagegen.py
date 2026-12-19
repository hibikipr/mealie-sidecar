"""Recipe picture API: makes a FLUX picture for one Mealie recipe and uploads it.

An app (for example ListNudge) or anything holding a household member's Mealie
API token asks for a picture; this service writes a prompt with your LLM
(through ollama-nothink by default), asks an OpenAI-compatible image server
(FLUX via mlx-openai-server on a Mac, see ../mac/README.md) for the image, and
PUTs it to Mealie as the recipe's picture. This container only queues, prompts
and relays; it needs no GPU.

HTTP contract (JSON in, JSON out, errors are {"error": "..."}):

  POST /generate-image   {"slug": "...", "replace": false}
       Authorization: Bearer <the caller's Mealie API token>
       202 {"job": id, "status": "queued"}   (same job again if one is pending for the slug)
       400 bad body · 401 bad token · 404 unknown slug
       409 recipe already has a picture and "replace" is not true
       503 FLUX host or Mealie unreachable, or the queue is full
  GET  /jobs/<id>        same Authorization
       200 {"job", "slug", "status": queued|running|done|failed, "stage", "error", "image"}
       "stage" while running: prompt | generate | backup | upload. "image" is
       Mealie's new image version when done. 404 unknown job (jobs live 1 h
       and are lost on restart).
  GET  /health           no auth: {"ok", "pictures": disabled|offline|ready, "flux", "queue"}
       "disabled": no FLUX host is set up (FLUX_URL empty); apps should hide
       the button. "offline": set up but not answering (the Mac is asleep).

Picture generation is optional. With FLUX_URL empty, POST /generate-image
answers 503 {"error", "disabled": true} and nothing else runs.

Fill job: every FILL_INTERVAL_MINUTES (0 = off), if the FLUX host answers and
the queue is empty, queue up to FILL_MAX_PER_RUN recipes that have no picture.
A Mac that is asleep or away just means the next run tries again.

Rules:
  - The caller's token is checked with GET /api/users/self (cached 5 min). The
    upload uses this service's own token (MEALIE_TOKEN), which can edit recipes.
  - With "replace": true, the current picture is first saved to the recipe as an
    asset ("Previous picture <date>"), so an original is never lost.
  - One job at a time: the Mac has one FLUX. Every job uses a new random seed,
    so a retry gives a different picture.

Stdlib only. Env:
  MEALIE_URL (default http://mealie:9000), MEALIE_TOKEN (required),
  FLUX_URL (e.g. http://192.168.1.50:8000, empty = off), FLUX_MODEL (default flux-schnell),
  FLUX_STEPS (default 4), FLUX_GUIDANCE (default 1.0), FLUX_TIMEOUT (default 300),
  FLUX_API_KEY (optional Bearer key for the image server),
  LLM_URL (default http://ollama-nothink:8080/v1), LLM_MODEL (required),
  PORT (default 8090), MAX_QUEUE (default 20),
  FILL_INTERVAL_MINUTES (default 0 = off), FILL_MAX_PER_RUN (default 10).

CLI: imagegen.py [--slug SLUG [--replace]]  (one job in the foreground, no server)
"""
import argparse
import base64
import hashlib
import http.server
import json
import os
import queue
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MEALIE_URL = os.environ.get("MEALIE_URL", "http://mealie:9000").rstrip("/")
MEALIE_TOKEN = os.environ.get("MEALIE_TOKEN", "")
FLUX_URL = os.environ.get("FLUX_URL", "").rstrip("/")
FLUX_MODEL = os.environ.get("FLUX_MODEL", "flux-schnell")
FLUX_STEPS = int(os.environ.get("FLUX_STEPS", "4"))
FLUX_GUIDANCE = float(os.environ.get("FLUX_GUIDANCE", "1.0"))
FLUX_TIMEOUT = int(os.environ.get("FLUX_TIMEOUT", "300"))
FLUX_API_KEY = os.environ.get("FLUX_API_KEY", "")
FLUX_HEADERS = {"Authorization": f"Bearer {FLUX_API_KEY}"} if FLUX_API_KEY else {}
LLM_URL = os.environ.get("LLM_URL", "http://ollama-nothink:8080/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "ollama")
PORT = int(os.environ.get("PORT", "8090"))
MAX_QUEUE = int(os.environ.get("MAX_QUEUE", "20"))
FILL_INTERVAL = int(os.environ.get("FILL_INTERVAL_MINUTES", "0"))
FILL_MAX = int(os.environ.get("FILL_MAX_PER_RUN", "10"))
JOB_TTL = 3600
AUTH_TTL = 300

STYLE = ("Professional food photograph, the finished dish plated and ready to eat, "
         "on a rustic wooden table, soft natural window light, shallow depth of field, "
         "appetizing, realistic, high detail. No text, no labels, no hands, no people.")


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + msg, flush=True)


class HTTPFail(Exception):
    def __init__(self, status, msg):
        super().__init__(msg)
        self.status = status


class Disabled(HTTPFail):
    def __init__(self):
        super().__init__(503, "picture generation is turned off (no FLUX host set up)")


# ---------------------------------------------------------------- HTTP clients

def request(method, url, body=None, headers=None, timeout=60, raw=False):
    """JSON (or raw bytes) request. Raises urllib.error.HTTPError / OSError."""
    data = body
    hdrs = dict(headers or {})
    if body is not None and not isinstance(body, (bytes, bytearray)):
        data = json.dumps(body).encode()
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        out = resp.read()
    if raw:
        return out
    return json.loads(out) if out else None


def mealie(method, path, body=None, token=None, timeout=60, raw=False, headers=None):
    hdrs = {"Authorization": f"Bearer {token or MEALIE_TOKEN}", "Accept": "application/json"}
    hdrs.update(headers or {})
    return request(method, MEALIE_URL + path, body, hdrs, timeout, raw)


def multipart(fields, files):
    """fields: {name: str}; files: {name: (filename, bytes, content_type)} -> (body, content_type)."""
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (fname, data, ctype) in files.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; filename="{fname}"\r\n'
                     f"Content-Type: {ctype}\r\n\r\n".encode() + data + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def pictures_state():
    if not FLUX_URL:
        return "disabled"
    return "ready" if flux_up() else "offline"


def flux_up():
    if not FLUX_URL:
        return False
    try:
        request("GET", FLUX_URL + "/v1/models", headers=FLUX_HEADERS, timeout=3)
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


# ---------------------------------------------------------------- the job

def get_recipe(slug):
    try:
        return mealie("GET", "/api/recipes/" + urllib.parse.quote(slug, safe=""))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise HTTPFail(404, f"no recipe with slug {slug!r}")
        raise HTTPFail(503, f"Mealie answered {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise HTTPFail(503, f"Mealie unreachable: {e}")


def ingredient_names(recipe, n=12):
    out = []
    for ing in recipe.get("recipeIngredient") or []:
        food = (ing.get("food") or {}).get("name")
        text = food or ing.get("note") or ing.get("display") or ""
        text = re.sub(r"\s+", " ", text).strip()
        if text:
            out.append(text)
    return out[:n]


def describe_dish(recipe):
    """One sentence on how the finished dish looks, from the LLM. Falls back to the name + ingredients."""
    name = recipe.get("name") or recipe.get("slug")
    ings = ingredient_names(recipe)
    steps = " ".join((s.get("text") or "") for s in (recipe.get("recipeInstructions") or []))[:1500]
    user = (f"Recipe: {name}\nDescription: {recipe.get('description') or ''}\n"
            f"Ingredients: {', '.join(ings)}\nSteps: {steps}\n\n"
            "In one English sentence of at most 40 words, describe only what the finished dish looks "
            "like when served: its main visible components, colors, texture and the dish or bowl it is "
            "served in. Be faithful to the recipe (a soup is in a bowl, a drink is in a glass). "
            "No brand names, no text, no people.")
    try:
        res = request("POST", LLM_URL + "/chat/completions",
                      {"model": LLM_MODEL, "temperature": 0.4, "max_tokens": 120,
                       "messages": [{"role": "user", "content": user}]},
                      {"Authorization": f"Bearer {LLM_API_KEY}"}, timeout=180)
        text = res["choices"][0]["message"]["content"].strip().strip('"')
        if 10 < len(text) < 600:
            return f"{name}: {text}"
    except Exception as e:  # noqa: BLE001 - a weaker prompt beats a failed job
        log(f"prompt: LLM failed ({e}); using name + ingredients")
    return f"{name}, made with {', '.join(ings[:6])}" if ings else name


def generate(prompt):
    try:
        res = request("POST", FLUX_URL + "/v1/images/generations",
                      {"model": FLUX_MODEL, "prompt": prompt, "size": "1024x1024", "steps": FLUX_STEPS,
                       "guidance_scale": FLUX_GUIDANCE,
                       "seed": random.randint(1, 2**31 - 1), "response_format": "b64_json"},
                      FLUX_HEADERS, timeout=FLUX_TIMEOUT)
        return base64.b64decode(res["data"][0]["b64_json"])
    except urllib.error.HTTPError as e:
        raise HTTPFail(502, f"FLUX answered {e.code}: {e.read()[:200]!r}")
    except (urllib.error.URLError, OSError) as e:
        raise HTTPFail(503, f"FLUX host unreachable: {e}")


def backup_current_image(recipe):
    """Save the current picture as a recipe asset before it is replaced."""
    url = f"/api/media/recipes/{recipe['id']}/images/original.webp"
    data = mealie("GET", url, raw=True, headers={"Accept": "image/*"})
    body, ctype = multipart(
        {"name": "Previous picture " + time.strftime("%Y-%m-%d"), "icon": "mdi-image", "extension": "webp"},
        {"file": ("previous.webp", data, "image/webp")})
    mealie("POST", f"/api/recipes/{urllib.parse.quote(recipe['slug'], safe='')}/assets", body,
           headers={"Content-Type": ctype})


def upload(slug, png):
    body, ctype = multipart({"extension": "png"}, {"image": ("flux.png", png, "image/png")})
    res = mealie("PUT", f"/api/recipes/{urllib.parse.quote(slug, safe='')}/image", body,
                 headers={"Content-Type": ctype}, timeout=120)
    return (res or {}).get("image")


def run_job(job):
    slug = job["slug"]
    recipe = get_recipe(slug)
    job["stage"] = "prompt"
    prompt = describe_dish(recipe) + ". " + STYLE
    log(f"{slug}: prompt: {prompt}")
    job["stage"] = "generate"
    t = time.time()
    png = generate(prompt)
    log(f"{slug}: generated {len(png) // 1024} KB in {time.time() - t:.0f}s")
    if recipe.get("image"):
        if not job["replace"]:
            raise HTTPFail(409, "recipe got a picture while this job waited")
        job["stage"] = "backup"
        backup_current_image(recipe)
    job["stage"] = "upload"
    return upload(slug, png)


# ---------------------------------------------------------------- queue + state

JOBS = {}
LOCK = threading.Lock()
Q = queue.Queue()
AUTH = {}
FILL_FAILED = {}  # slug -> time of the last failed fill job; skipped for a day


def worker():
    while True:
        job = Q.get()
        job["status"] = "running"
        try:
            job["image"] = run_job(job)
            job["status"] = "done"
            log(f"{job['slug']}: done")
        except HTTPFail as e:
            job["status"], job["error"] = "failed", str(e)
        except urllib.error.HTTPError as e:
            job["status"], job["error"] = "failed", f"Mealie answered {e.code} at stage {job['stage']}"
        except Exception as e:  # noqa: BLE001
            job["status"], job["error"] = "failed", f"{type(e).__name__}: {e}"
        if job["status"] == "failed":
            log(f"{job['slug']}: failed: {job['error']}")
            if job.get("source") == "fill":
                FILL_FAILED[job["slug"]] = time.time()
        job["stage"], job["updated"] = None, time.time()


def prune():
    now = time.time()
    with LOCK:
        for jid in [j for j, v in JOBS.items() if v["status"] in ("done", "failed") and now - v["updated"] > JOB_TTL]:
            del JOBS[jid]


def check_token(header):
    if not header or not header.lower().startswith("bearer "):
        raise HTTPFail(401, "missing Bearer token")
    token = header[7:].strip()
    key = hashlib.sha256(token.encode()).hexdigest()
    if AUTH.get(key, 0) > time.time():
        return
    try:
        mealie("GET", "/api/users/self", token=token, timeout=10)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise HTTPFail(401, "Mealie rejected the token")
        raise HTTPFail(503, f"Mealie answered {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise HTTPFail(503, f"Mealie unreachable: {e}")
    AUTH[key] = time.time() + AUTH_TTL


def public(job):
    return {k: job.get(k) for k in ("job", "slug", "status", "stage", "error", "image")}


def enqueue(slug, replace, source):
    job = {"job": uuid.uuid4().hex[:12], "slug": slug, "replace": replace, "source": source, "status": "queued",
           "stage": None, "error": None, "image": None, "updated": time.time()}
    with LOCK:
        JOBS[job["job"]] = job
    Q.put(job)
    log(f"{slug}: queued as {job['job']} by {source} (replace={replace})")
    return job


def pending(slug):
    with LOCK:
        for j in JOBS.values():
            if j["slug"] == slug and j["status"] in ("queued", "running"):
                return j
    return None


def submit(body):
    if not FLUX_URL:
        raise Disabled()
    slug = body.get("slug") if isinstance(body, dict) else None
    if not isinstance(slug, str) or not slug.strip():
        raise HTTPFail(400, 'body must be JSON {"slug": "...", "replace": false}')
    slug = slug.strip()
    replace = body.get("replace") is True
    existing = pending(slug)
    if existing:
        return existing
    recipe = get_recipe(slug)
    if recipe.get("image") and not replace:
        raise HTTPFail(409, "recipe already has a picture; send \"replace\": true to make a new one")
    if not flux_up():
        raise HTTPFail(503, "FLUX host unreachable")
    if Q.qsize() >= MAX_QUEUE:
        raise HTTPFail(503, "queue full, try again later")
    return enqueue(recipe["slug"], replace, "api")


def fill_loop():
    """Queue recipes with no picture, a few at a time, whenever the FLUX host is up."""
    while True:
        try:
            if Q.empty() and flux_up():
                missing = []
                page = 1
                while len(missing) < FILL_MAX:
                    res = mealie("GET", "/api/recipes?" + urllib.parse.urlencode(
                        {"page": page, "perPage": 100, "orderBy": "created_at", "orderDirection": "asc"}))
                    items = res.get("items", [])
                    missing += [r["slug"] for r in items if not r.get("image") and not pending(r["slug"])
                                and time.time() - FILL_FAILED.get(r["slug"], 0) > 86400]
                    if page >= (res.get("total_pages") or res.get("totalPages") or 1) or not items:
                        break
                    page += 1
                for slug in missing[:FILL_MAX]:
                    enqueue(slug, False, "fill")
        except Exception as e:  # noqa: BLE001 - try again next round
            log(f"fill: {type(e).__name__}: {e}")
        time.sleep(FILL_INTERVAL * 60)


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def handle_safely(self, fn):
        try:
            fn()
        except HTTPFail as e:
            self.reply(e.status, {"error": str(e), **({"disabled": True} if isinstance(e, Disabled) else {})})
        except Exception as e:  # noqa: BLE001
            log(f"{self.command} {self.path}: {type(e).__name__}: {e}")
            self.reply(500, {"error": "internal error"})

    def do_GET(self):
        def go():
            path = urllib.parse.urlsplit(self.path).path.rstrip("/")
            if path == "/health":
                state = pictures_state()
                return self.reply(200, {"ok": True, "pictures": state, "flux": state == "ready", "queue": Q.qsize()})
            m = re.fullmatch(r"/jobs/([0-9a-f]{1,32})", path)
            if not m:
                raise HTTPFail(404, "not found")
            check_token(self.headers.get("Authorization"))
            prune()
            job = JOBS.get(m.group(1))
            if not job:
                raise HTTPFail(404, "unknown job")
            self.reply(200, public(job))
        self.handle_safely(go)

    def do_POST(self):
        def go():
            # Read the body before any early answer, or its bytes would be
            # parsed as the next request on this keep-alive connection.
            length = int(self.headers.get("Content-Length") or 0)
            if length > 10000:
                self.close_connection = True
                raise HTTPFail(400, "body too large")
            raw = self.rfile.read(length) if length else b""
            if urllib.parse.urlsplit(self.path).path.rstrip("/") != "/generate-image":
                raise HTTPFail(404, "not found")
            check_token(self.headers.get("Authorization"))
            try:
                body = json.loads(raw or b"null")
            except ValueError:
                raise HTTPFail(400, "body is not JSON")
            prune()
            self.reply(202, {"job": submit(body)["job"], "status": "queued"})
        self.handle_safely(go)

    def log_message(self, fmt, *args):
        if "/health" not in self.path:
            print(f"{self.command} {urllib.parse.urlsplit(self.path).path} -> " + (fmt % args), flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--slug", help="make one picture in the foreground and exit")
    ap.add_argument("--replace", action="store_true", help="with --slug: replace an existing picture (backed up first)")
    args = ap.parse_args()
    if not MEALIE_TOKEN:
        raise SystemExit("MEALIE_TOKEN is not set")
    if args.slug:
        job = {"slug": args.slug, "replace": args.replace, "stage": None}
        print(json.dumps({"image": run_job(job)}))
        return
    threading.Thread(target=worker, daemon=True).start()
    if FLUX_URL and FILL_INTERVAL > 0:
        threading.Thread(target=fill_loop, daemon=True).start()
        log(f"fill: every {FILL_INTERVAL} min, up to {FILL_MAX} recipes without a picture")
    log(f"imagegen :{PORT}, FLUX {FLUX_URL or '(FLUX_URL not set)'} model {FLUX_MODEL}, Mealie {MEALIE_URL}")
    http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
