"""Mealie auto-tagger: gives untagged recipes a category and tags from a fixed list.

Mealie's own AI (v3.33) imports photos, parses ingredients and rescues failed
web imports, but never suggests categories or tags. This fills that gap with any
OpenAI-compatible LLM (by default your Ollama, through the stack's
ollama-nothink pass-through).

Rules:
  - The model may only pick from taxonomy.json. The request carries a JSON schema
    with enums, and every answer is validated again here, so nothing outside the
    list is ever written.
  - A recipe is a candidate only if it has no tag that starts with one of the
    taxonomy prefixes ("Protein: ", "Cuisine: "...) and no marker tag. Tags a
    site import copied in (plain keywords) don't block it; anything tagged by
    hand with the taxonomy does. Remove the marker tag to get a recipe retagged.
  - Writes only ADD, through Mealie's bulk-action endpoints. Existing tags and
    categories are never removed. A category is only added if the recipe has none.
  - The Time tag comes from Mealie's total time when the recipe has one.

Stdlib only. Env:
  MEALIE_URL (default http://mealie:9000), MEALIE_TOKEN (required, API token),
  LLM_URL (default http://ollama-nothink:8080/v1), LLM_MODEL
  (required), LLM_API_KEY (default "ollama"), TAXONOMY (default
  /app/taxonomy.json), INTERVAL_MINUTES (default 60), MAX_PER_RUN (default 25),
  DRY_RUN (default true: log what it would write, write nothing).

CLI: autotag.py [--once] [--dry-run] [--limit N] [--slug SLUG]
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

MEALIE_URL = os.environ.get("MEALIE_URL", "http://mealie:9000").rstrip("/")
MEALIE_TOKEN = os.environ.get("MEALIE_TOKEN", "")
LLM_URL = os.environ.get("LLM_URL", "http://ollama-nothink:8080/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "ollama")
TAXONOMY = os.environ.get("TAXONOMY", "/app/taxonomy.json")
INTERVAL = int(os.environ.get("INTERVAL_MINUTES", "60"))
MAX_PER_RUN = int(os.environ.get("MAX_PER_RUN", "25"))
DRY_RUN = os.environ.get("DRY_RUN", "true").lower() not in ("0", "false", "no")
HTTP_TIMEOUT = int(os.environ.get("HTTP_TIMEOUT", "300"))


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + msg, flush=True)


# ---------------------------------------------------------------- HTTP

def http_json(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else None


def mealie(method, path, body=None, **params):
    url = MEALIE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return http_json(method, url, body, {"Authorization": f"Bearer {MEALIE_TOKEN}"})


def mealie_all(path, **params):
    page = 1
    while True:
        res = mealie("GET", path, page=page, perPage=100, **params)
        items = res.get("items", [])
        yield from items
        total_pages = res.get("totalPages", res.get("total_pages", 1)) or 1
        if page >= total_pages or not items:
            return
        page += 1


# ---------------------------------------------------------------- taxonomy

def load_taxonomy(path):
    with open(path) as f:
        tax = json.load(f)
    tax.setdefault("marker_tag", "auto-tagged")
    for g in tax["tag_groups"]:
        g["full"] = {v: f'{g["prefix"]}: {v}' for v in g["values"]}
    return tax


def taxonomy_prefixes(tax):
    return tuple(f'{g["prefix"]}: ' for g in tax["tag_groups"])


def group_key(prefix):
    return prefix.lower().replace(" ", "_")


def tool_candidates(tax, text):
    """Tools from the taxonomy whose keywords (English or Spanish) appear in the recipe text.

    taxonomy "tools": {"max": N, "values": {"Oven": ["oven", "horno"], ...}}. Only these
    are offered to the model, so it can't invent a tool the recipe never mentions.
    """
    spec = tax.get("tools")
    if not spec:
        return []
    return [name for name, words in spec["values"].items()
            if any(re.search(r"\b" + re.escape(w), text, re.I) for w in words)]


def response_schema(tax, tool_names=(), tools_only=False):
    props = {}
    if not tools_only:
        props["category"] = {"type": "array", "items": {"type": "string", "enum": tax["category"]["values"]},
                             "minItems": tax["category"]["min"], "maxItems": tax["category"]["max"]}
        for g in tax["tag_groups"]:
            props[group_key(g["prefix"])] = {"type": "array", "items": {"type": "string", "enum": g["values"]},
                                             "minItems": g["min"], "maxItems": g["max"]}
    if tool_names:
        props["tools"] = {"type": "array", "items": {"type": "string", "enum": list(tool_names)},
                          "minItems": 0, "maxItems": min(tax["tools"].get("max", 6), len(tool_names))}
    return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}


def time_from_minutes(group, minutes):
    for limit, value in group.get("from_total_minutes", []):
        if limit is None or minutes <= limit:
            return value
    return None


def validate_tools(tax, answer, tool_names):
    """Keep only tools that were offered (the recipe mentions them), in list order, capped at max."""
    if not tool_names or not isinstance(answer, dict):
        return []
    raw = answer.get("tools")
    raw = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
    wanted = {str(x).strip().lower() for x in raw}
    return [n for n in tool_names if n.lower() in wanted][:tax["tools"].get("max", 6)]


def validate(tax, answer, tool_names=()):
    """Keep only allowed values, in list order, capped at max.

    Returns (category list, {prefix: [values]}, [tools])."""
    if not isinstance(answer, dict):
        raise ValueError(f"model answer is not an object: {answer!r}")

    def pick(raw, allowed, lo, hi, name):
        raw = raw if isinstance(raw, list) else ([raw] if isinstance(raw, str) else [])
        wanted = {str(x).strip().lower() for x in raw}
        out = [v for v in allowed if v.lower() in wanted][:hi]
        if len(out) < lo:
            raise ValueError(f"{name}: got {raw!r}, need at least {lo} from the list")
        return out

    cat = tax["category"]
    cats = pick(answer.get("category"), cat["values"], cat["min"], cat["max"], "category")
    groups = {}
    for g in tax["tag_groups"]:
        groups[g["prefix"]] = pick(answer.get(group_key(g["prefix"])), g["values"], g["min"], g["max"], g["prefix"])
    # "None" protein only makes sense alone.
    if "Protein" in groups and len(groups["Protein"]) > 1 and "None" in groups["Protein"]:
        groups["Protein"].remove("None")
    if "Diet" in groups:
        groups["Diet"] = diet_implications(groups["Diet"])
    return cats, groups, validate_tools(tax, answer, tool_names)


def diet_implications(diet):
    """Vegan implies Vegetarian; Keto implies Low-carb."""
    diet = list(diet)
    if "Vegan" in diet and "Vegetarian" not in diet:
        diet.insert(0, "Vegetarian")
    if "Keto" in diet and "Low-carb" not in diet:
        diet.insert(diet.index("Keto"), "Low-carb")
    return diet


# ---------------------------------------------------------------- recipes

_ISO = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", re.I)
_NUM = r"(\d+(?:[.,]\d+)?|½|¼|¾)"
_RANGE = re.compile(_NUM + r"(?:\s*(?:-|–|to|a)\s*" + _NUM + r")?\s*"
                    r"(d[ií]as?|days?|d|horas?|hours?|hrs?|h|minutos?|minutes?|mins?|m)?(?![a-z])", re.I)
_FRAC = {"½": 0.5, "¼": 0.25, "¾": 0.75}


def parse_minutes(text):
    """Minutes in a free-text time like '40-45 min', '1 hour 30 minutes', '1h30', '1 hora', 'PT45M'.

    Imported recipes often only have these strings, not Mealie's *_seconds fields. A range
    counts as its upper end. A bare number counts as minutes. None if nothing parses."""
    if not text or not isinstance(text, str):
        return None
    t = text.strip()
    m = _ISO.match(t)
    if m and any(m.groups()):
        d, h, mi, sec = (int(x or 0) for x in m.groups())
        return round(d * 1440 + h * 60 + mi + sec / 60) or None
    # "1 ½ horas", "1 y ½ horas", "1 and ½ hours" -> 1.5
    t = re.sub(r"(\d+)\s*(?:y|and)?\s*([½¼¾])", lambda m: str(int(m[1]) + _FRAC[m[2]]), t)
    total, last_unit = 0.0, None
    for m in _RANGE.finditer(t):
        a, b, unit = m.groups()
        val = b or a
        n = _FRAC.get(val) or float(val.replace(",", "."))
        u = (unit or "").lower()
        if u.startswith("d"):
            total += n * 1440
            last_unit = "d"
        elif u.startswith("h"):
            total += n * 60
            last_unit = "h"
        else:
            total += n  # minutes, or a bare number ("1h30": the 30 after hours)
            last_unit = "m"
    return round(total) if total and last_unit else None


def total_minutes(r):
    secs = r.get("totalTimeSeconds")
    if not secs:
        parts = [r.get("prepTimeSeconds") or 0, r.get("performTimeSeconds") or 0]
        secs = sum(parts) or None
    if secs:
        return round(secs / 60)
    # Free-text times. totalTime on imported recipes is sometimes just the bake step,
    # so take whichever is larger: totalTime, or prep + cook.
    total = parse_minutes(r.get("totalTime"))
    parts = [parse_minutes(r.get(k)) for k in ("prepTime", "performTime", "cookTime")]
    summed = sum(p for p in parts if p) or None
    known = [x for x in (total, summed) if x]
    return max(known) if known else None


def is_candidate(tax, summary):
    names = [t.get("name", "") for t in summary.get("tags") or []]
    if tax["marker_tag"] in names:
        return False
    return not any(n.startswith(taxonomy_prefixes(tax)) for n in names)


def recipe_text(r, max_chars=6000):
    lines = [f'Title: {r.get("name", "")}']
    if r.get("description"):
        lines.append(f'Description: {r["description"]}')
    for k, label in (("totalTime", "Total time"), ("prepTime", "Prep time"), ("performTime", "Cook time")):
        if r.get(k):
            lines.append(f"{label}: {r[k]}")
    existing = [t["name"] for t in r.get("tags") or []] + [c["name"] for c in r.get("recipeCategory") or []]
    if existing:
        lines.append("Existing labels: " + ", ".join(existing))
    lines.append("Ingredients:")
    for ing in r.get("recipeIngredient") or []:
        txt = ing.get("display") or ing.get("originalText") or ing.get("note") or ""
        if ing.get("title"):
            lines.append(f'[{ing["title"]}]')
        if txt.strip():
            lines.append(f"- {txt.strip()}")
    lines.append("Instructions:")
    for i, step in enumerate(r.get("recipeInstructions") or [], 1):
        if (step.get("text") or "").strip():
            lines.append(f'{i}. {step["text"].strip()}')
    text = "\n".join(lines)
    return text[:max_chars]


def tools_rule(tool_names):
    return (f"- tools: from {list(tool_names)}, keep only the equipment this recipe actually uses. The recipe text "
            "mentions each of these, but a tool counts only if the cook uses it, not for a word in the title, a "
            "serving suggestion or an optional alternative. May be empty.")


def build_prompt(tax, r, minutes, tool_names=(), tools_only=False):
    if tools_only:
        system = ("You check which kitchen equipment a recipe really uses. Answer with JSON only, using exactly "
                  "the allowed values. Recipes may be written in Spanish or English; the tool names are always "
                  "the English values given. Judge from the ingredients and steps.")
        return system, "Allowed labels:\n" + tools_rule(tool_names) + "\n\nRecipe:\n" + recipe_text(r)
    rules = [f'- category: pick {tax["category"]["min"]}-{tax["category"]["max"]} from {tax["category"]["values"]}. '
             "The course or role the dish plays in a meal."]
    for g in tax["tag_groups"]:
        if g["prefix"] == "Time" and minutes is not None:
            continue
        rules.append(f'- {group_key(g["prefix"])}: pick {g["min"]}-{g["max"]} from {g["values"]}. {g.get("hint", "")}')
    if tool_names:
        rules.append(tools_rule(tool_names))
    note = ""
    if minutes is not None:
        note = f"\nTotal time is known ({minutes} min); for 'time' return {[time_from_minutes(next(g for g in tax['tag_groups'] if g['prefix'] == 'Time'), minutes)]}."
    system = ("You label recipes for a family meal-planning app. Answer with JSON only, using exactly the allowed values. "
              "Recipes may be written in Spanish or English; the labels are always the English values given. "
              "Judge from the ingredients and steps, not from the title alone. When unsure about an optional label, leave it out.")
    user = "Allowed labels:\n" + "\n".join(rules) + note + "\n\nRecipe:\n" + recipe_text(r)
    return system, user


def ask_llm(tax, system, user, tool_names=(), tools_only=False):
    body = {
        "model": LLM_MODEL,
        "temperature": 0,
        "reasoning_effort": "none",
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "response_format": {"type": "json_schema",
                            "json_schema": {"name": "recipe_labels", "strict": True,
                                            "schema": response_schema(tax, tool_names, tools_only)}},
    }
    auth = {"Authorization": f"Bearer {LLM_API_KEY}"}
    try:
        res = http_json("POST", LLM_URL + "/chat/completions", body, auth)
    except urllib.error.HTTPError as e:
        if e.code not in (400, 422):
            raise
        # Older Ollama builds reject json_schema; plain JSON mode plus validate() still keeps us on the list.
        log(f"json_schema refused ({e.code}), retrying with json_object")
        body["response_format"] = {"type": "json_object"}
        res = http_json("POST", LLM_URL + "/chat/completions", body, auth)
    content = res["choices"][0]["message"]["content"] or ""
    content = content.strip()
    if content.startswith("```"):
        content = content.strip("`").split("\n", 1)[-1]
    return json.loads(content)


class ModelDown(Exception):
    pass


class Organizers:
    """Find-or-create tags/categories by exact name (case-insensitive)."""

    def __init__(self, kind, dry_run):
        self.kind, self.dry_run = kind, dry_run
        self.by_name = {o["name"].lower(): o for o in mealie_all(f"/api/organizers/{kind}")}

    def get(self, name):
        o = self.by_name.get(name.lower())
        if o is None:
            if self.dry_run:
                o = {"id": None, "name": name, "slug": None}
            else:
                o = mealie("POST", f"/api/organizers/{self.kind}", {"name": name})
                log(f"created {self.kind[:-1]} {name!r}")
            self.by_name[name.lower()] = o
        out = {"id": o["id"], "name": o["name"], "slug": o["slug"]}
        if self.kind == "tools":
            out["householdsWithTool"] = o.get("householdsWithTool") or []
        return out


def add_tools(slug, r, tools, new_names):
    """Mealie has no bulk action for tools: patch the recipe with its current tools plus the new ones."""
    current = list(r.get("tools") or [])
    have = {t.get("name", "").lower() for t in current}
    add = [tools.get(n) for n in new_names if n.lower() not in have]
    if add:
        mealie("PATCH", f"/api/recipes/{slug}", {"tools": current + add})


def tag_recipe(tax, summary, tags, cats, tools, dry_run, tools_only=False):
    slug = summary["slug"]
    r = mealie("GET", f"/api/recipes/{slug}")
    minutes = total_minutes(r)
    # Tools the recipe text mentions and the recipe doesn't already have.
    have = {t.get("name", "").lower() for t in r.get("tools") or []}
    tool_names = [n for n in tool_candidates(tax, recipe_text(r, max_chars=20000)) if n.lower() not in have]
    if tools_only and not tool_names:
        log(f"{slug}: no new tools mentioned")
        return
    system, user = build_prompt(tax, r, minutes, tool_names, tools_only)
    t0 = time.time()
    try:
        answer = ask_llm(tax, system, user, tool_names, tools_only)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise ModelDown(e) from e
    took = time.time() - t0
    if tools_only:
        new_tools = validate_tools(tax, answer, tool_names)
        log(f"{slug}: tools {', '.join(new_tools) or '(none used)'}  ({took:.1f}s){'  [dry run]' if dry_run else ''}")
        if not dry_run:
            add_tools(slug, r, tools, new_tools)
        return
    time_group = next((g for g in tax["tag_groups"] if g["prefix"] == "Time"), None)
    if time_group is not None and minutes is not None:
        answer[group_key("Time")] = [time_from_minutes(time_group, minutes)]
    categories, groups, new_tools = validate(tax, answer, tool_names)
    tag_names = [f"{p}: {v}" for p, vals in groups.items() for v in vals] + [tax["marker_tag"]]
    add_cat = not r.get("recipeCategory")
    log(f"{slug}: {'category ' + categories[0] + ', ' if add_cat and categories else ''}"
        f"tags {', '.join(tag_names[:-1])}"
        f"{', tools ' + ', '.join(new_tools) if new_tools else ''}  ({took:.1f}s){'  [dry run]' if dry_run else ''}")
    if dry_run:
        return
    mealie("POST", "/api/recipes/bulk-actions/tag",
           {"recipes": [slug], "tags": [tags.get(n) for n in tag_names]})
    if add_cat and categories:
        mealie("POST", "/api/recipes/bulk-actions/categorize",
               {"recipes": [slug], "categories": [cats.get(c) for c in categories]})
    add_tools(slug, r, tools, new_tools)


def run_once(tax, dry_run, limit, only_slug=None, tools_only=False):
    if only_slug:
        summaries = [mealie("GET", f"/api/recipes/{only_slug}")]
    elif tools_only:
        # Backfill: every recipe, whether or not it was already tagged.
        summaries = list(mealie_all("/api/recipes", orderBy="created_at", orderDirection="asc"))
    else:
        summaries = [s for s in mealie_all("/api/recipes", orderBy="created_at", orderDirection="asc")
                     if is_candidate(tax, s)]
    if not summaries:
        log("nothing to tag")
        return 0
    log(f"{len(summaries)} recipe(s) to {'check for tools' if tools_only else 'tag'}, "
        f"doing up to {limit}{' (dry run)' if dry_run else ''}")
    tags, cats = Organizers("tags", dry_run), Organizers("categories", dry_run)
    tools = Organizers("tools", dry_run)
    done = 0
    for s in summaries[:limit]:
        try:
            tag_recipe(tax, s, tags, cats, tools, dry_run, tools_only)
            done += 1
        except ModelDown as e:
            log(f"model unreachable, stopping this run: {e}")
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            log(f'{s.get("slug")}: request failed: {e}')
        except (ValueError, KeyError) as e:
            log(f'{s.get("slug")}: skipped, bad model answer: {e}')
    return done


def backfill_group(tax, prefix, dry_run, limit, only_slug=None):
    """Re-ask one tag group on recipes the tagger already did, and ADD any values they lack.

    For when a value is added to the taxonomy (e.g. Diet: Keto): normal runs skip recipes
    that carry the marker, so they would never get it. Nothing is removed."""
    g = next((g for g in tax["tag_groups"] if g["prefix"].lower() == prefix.lower()), None)
    if g is None:
        sys.exit(f"no tag group {prefix!r} in the taxonomy")
    key = group_key(g["prefix"])
    if only_slug:
        summaries = [mealie("GET", f"/api/recipes/{only_slug}")]
    else:
        summaries = [s for s in mealie_all("/api/recipes", orderBy="created_at", orderDirection="asc")
                     if any(t.get("name") == tax["marker_tag"] for t in s.get("tags") or [])]
    log(f'backfill {g["prefix"]}: {len(summaries)} tagged recipe(s), doing up to {limit}{" (dry run)" if dry_run else ""}')
    tags = Organizers("tags", dry_run)
    system = ("You label recipes for a family meal-planning app. Answer with JSON only, using exactly the allowed "
              "values. Recipes may be written in Spanish or English; the labels are always the English values given. "
              "Judge from the ingredients and steps, not from the title alone. When unsure, leave a value out.")
    schema = {"type": "object", "additionalProperties": False, "required": [key],
              "properties": {key: {"type": "array", "items": {"type": "string", "enum": g["values"]},
                                   "minItems": 0, "maxItems": g["max"]}}}
    done = 0
    for s in summaries[:limit]:
        slug = s["slug"]
        try:
            r = mealie("GET", f"/api/recipes/{slug}")
            have = {t["name"] for t in r.get("tags") or []}
            user = (f'Allowed labels:\n- {key}: pick 0-{g["max"]} from {g["values"]}. {g.get("hint", "")}'
                    "\n\nRecipe:\n" + recipe_text(r))
            body = {"model": LLM_MODEL, "temperature": 0, "reasoning_effort": "none",
                    "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                    "response_format": {"type": "json_schema",
                                        "json_schema": {"name": "recipe_labels", "strict": True, "schema": schema}}}
            try:
                res = http_json("POST", LLM_URL + "/chat/completions", body, {"Authorization": f"Bearer {LLM_API_KEY}"})
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                raise ModelDown(e) from e
            content = (res["choices"][0]["message"]["content"] or "").strip()
            if content.startswith("```"):
                content = content.strip("`").split("\n", 1)[-1]
            raw = json.loads(content).get(key) or []
            wanted = {str(x).strip().lower() for x in (raw if isinstance(raw, list) else [raw])}
            vals = [v for v in g["values"] if v.lower() in wanted][:g["max"]]
            if g["prefix"] == "Diet":
                vals = diet_implications(vals)
            new = [f'{g["prefix"]}: {v}' for v in vals if f'{g["prefix"]}: {v}' not in have]
            log(f'{slug}: {"add " + ", ".join(new) if new else "nothing new"}{"  [dry run]" if dry_run else ""}')
            if new and not dry_run:
                mealie("POST", "/api/recipes/bulk-actions/tag", {"recipes": [slug], "tags": [tags.get(n) for n in new]})
            done += 1
        except ModelDown as e:
            log(f"model unreachable, stopping: {e}")
            break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            log(f"{slug}: request failed: {e}")
        except (ValueError, KeyError) as e:
            log(f"{slug}: skipped, bad model answer: {e}")
    return done


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--once", action="store_true", help="one pass, then exit")
    ap.add_argument("--dry-run", action="store_true", help="log only (overrides DRY_RUN=false)")
    ap.add_argument("--write", action="store_true", help="write tags (overrides DRY_RUN=true)")
    ap.add_argument("--limit", type=int, default=MAX_PER_RUN)
    ap.add_argument("--slug", help="tag just this recipe (ignores the candidate rules)")
    ap.add_argument("--tools-only", action="store_true",
                    help="only add tools, to every recipe including already-tagged ones (backfill)")
    ap.add_argument("--backfill-group", metavar="PREFIX",
                    help="re-ask one tag group (e.g. Diet) on already-tagged recipes and add missing values")
    a = ap.parse_args()
    if not MEALIE_TOKEN:
        sys.exit("MEALIE_TOKEN is not set")
    if not LLM_MODEL:
        sys.exit("LLM_MODEL is not set (e.g. gemma4:12b, qwen3:8b, gpt-4o-mini)")
    dry = (DRY_RUN or a.dry_run) and not a.write
    tax = load_taxonomy(TAXONOMY)
    if a.backfill_group:
        backfill_group(tax, a.backfill_group, dry, a.limit, a.slug)
        return
    if a.once or a.slug:
        run_once(tax, dry, a.limit, a.slug, a.tools_only)
        return
    log(f"autotag: every {INTERVAL} min, up to {MAX_PER_RUN} per run, model {LLM_MODEL}{', DRY RUN' if dry else ''}")
    while True:
        try:
            run_once(tax, dry, a.limit)
        except Exception as e:  # keep the loop alive across Mealie restarts
            log(f"run failed: {e!r}")
        time.sleep(INTERVAL * 60)


if __name__ == "__main__":
    main()
