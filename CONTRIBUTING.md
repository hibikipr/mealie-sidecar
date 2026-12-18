# Contributing

Issues and pull requests are welcome. Use the issue templates. Mealie's own
bugs belong in [Mealie's tracker](https://github.com/mealie-recipes/mealie/issues).

## Ground rules

- **Standard library only** ([ADR 0002](docs/adr/0002-stdlib-single-image.md)).
- **Never remove or overwrite user data.** Add-only tags, and back up pictures
  before replacing them ([ADR 0003](docs/adr/0003-fixed-taxonomy-add-only.md)).
- **Mealie's public API only**, no database access ([ADR 0001](docs/adr/0001-sidecar-not-fork.md)).
- Every setting is an environment variable, documented in `.env.example`,
  `docker-compose.yml` and the README.
- New design decisions get an ADR in `docs/adr/`.

## Developing

```sh
python3 -m py_compile app/*.py
docker build -t mealie-sidecar:dev .
# against a test Mealie, writing nothing:
MEALIE_URL=http://localhost:9925 MEALIE_TOKEN=... LLM_URL=http://localhost:11434/v1 LLM_MODEL=... \
  python3 app/autotag.py --once --dry-run --limit 3
```

`main` is protected: changes go in through pull requests, and CI must pass.

## Releasing

1. Update `CHANGELOG.md` in a PR and merge it.
2. Create a GitHub release with a tag `vX.Y.Z` on `main`. CI publishes
   `ghcr.io/hibikipr/mealie-sidecar:X.Y.Z`, `:X.Y` and `:latest`.
