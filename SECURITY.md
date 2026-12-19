# Security

## Reporting

Please report vulnerabilities privately through GitHub's
[security advisories](https://github.com/hibikipr/mealie-sidecar/security/advisories/new),
not in a public issue.

## Scope and expectations

- `imagegen` is the only service that publishes a port. Expose it only
  through a reverse proxy with TLS, on your LAN or VPN. It accepts any valid
  Mealie token from your instance.
- `MEALIE_TOKEN` can edit recipes. Use a dedicated Mealie user, keep `.env`
  out of version control, and rotate the token if it leaks.
- Tokens are never logged. Caller tokens are cached only as SHA-256 hashes,
  for 5 minutes.
- Containers run as non-root with a read-only filesystem and `no-new-privileges`.

Architecture and trust boundaries: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
