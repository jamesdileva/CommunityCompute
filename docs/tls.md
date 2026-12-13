# TLS (Sprint 41 hardening)

Transport security is **fail-closed**: the coordinator refuses to serve
plaintext HTTP on any non-loopback bind, and workers refuse plaintext
coordinator URLs off-loopback. Loopback development stays zero-config.

## Serving the coordinator over HTTPS

Set both halves of the serving certificate (env or `.env`):

```text
COORDINATOR_HOST=0.0.0.0
COORDINATOR_PORT=8443
COORDINATOR_SSL_CERTFILE=/path/to/cert.pem
COORDINATOR_SSL_KEYFILE=/path/to/key.pem
```

Then serve with the launcher (it applies the same fail-closed guard before
binding):

```powershell
python scripts/serve_coordinator.py
```

Rules enforced at startup (app lifespan + launcher):

| Configuration | Result |
| --- | --- |
| Loopback host (`127.0.0.0/8`, `localhost`, `::1`), no cert | Plain HTTP allowed (dev) |
| Non-loopback host, no cert | **Refused** (exit 2 / startup error) |
| Non-loopback + `ALLOW_INSECURE_HTTP=true` | Plain HTTP serving (explicit dev override, trusted LAN only) |
| Only one of cert/key set | **Refused** (must be set together) |
| Cert/key files missing | **Refused** |

`GET /beta/readiness` derives the `tls_enforced` public blocker from this
configuration: `met=true` when cert+key are configured, with the detail
pointing at this runbook. (The other public blockers remain unmet; the
public decision is still NO-GO.)

## Worker side

Workers verify TLS by default (`--ca-bundle <pem>` for a private CA, or the
platform trust store for a public CA). The WebSocket control socket derives
`wss://` from an `https://` coordinator URL automatically.

```powershell
worker --loop --coordinator-url https://<host>:8443 --ca-bundle cert.pem
```

Fail-closed transport guard: `http://` to any non-loopback host is refused
before registration/enrollment/status work unless `--insecure` is passed
(dev self-signed on a trusted LAN only — never across the open internet).
Loopback `http://127.0.0.1` dev flow is unaffected.

## Certificates

* **Dev/self-signed (loopback proof):** `python scripts/gen_dev_cert.py
  --out dev-tls --host 127.0.0.1` writes `dev-tls.pem` + `dev-tls.key`;
  serve with those paths and trust the cert in workers via `--ca-bundle`.
* **Real deployments:** use a publicly trusted or private-CA certificate
  for the coordinator hostname; workers trust it via their platform store
  or `--ca-bundle`. Never commit private keys (`*.key`/`*.pem` stay out of
  git; only `.env.example` is tracked).

## Dashboard

The dashboard API client uses relative URLs, so it inherits the scheme of
whatever origin serves it. Serve the built dashboard from an HTTPS origin
(same host/port as the coordinator, or any HTTPS static host pointed at the
coordinator) — an HTTPS page cannot call a plaintext HTTP API anyway
(mixed content), which is the desired behavior.

## Exit proof

```powershell
python scripts/tls_demo.py
```

Generates a dev cert, serves the coordinator over HTTPS, registers a real
worker over TLS with `--ca-bundle`, verifies plaintext HTTP to the TLS port
fails, and verifies a non-loopback bind without TLS is refused (exit 2).
Exit 0 only when all four checks pass.

## Out of scope (sequenced hardening items)

Rate limiting/abuse detection, operator-endpoint auth, network-isolated
real workloads, Linux sandbox parity, and the cross-network contributor
test remain separate sprints — TLS does not by itself flip the public
enrollment decision.
