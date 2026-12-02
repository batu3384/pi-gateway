# Caddy TLS staging and rollback

`scripts/lib/caddy-tls-transaction.py` implements the activation and recovery
sequence for a **directory** mount. It is not invoked by `make tls-certs` or
the current Compose deployment. Do not point it at the current single-file
bind mount: Docker pins that inode and would not follow an atomic replacement.

Prepare a candidate in an existing private staging directory. The command
reads only the supplied files; it does not start Caddy or switch `active`:

```sh
python3 scripts/lib/caddy-tls-transaction.py "$staging" "$release" home \
  "$rendered_caddyfile" "$previous_caddyfile" "$certificate" "$private_key"
```

Pass trusted local files. The prepared Caddyfile keeps the previous
direct-IP and Tailscale panel blocks, rejects duplicate or incomplete
markers, and references the certificate and key under its own release at
`/etc/caddy/tls-releases`. Both candidate and private key remain inside the
staging directory. Preparation does not replace Caddy validation.

## Staging contract

- Restrict the release root and its contents to the deployment identity. The
  transaction assumes an authenticated, immutable candidate. Do not accept a
  release path or Caddyfile from the Mac UI or from an untrusted user.
- Mount the parent root read-only inside Caddy. The `active` relative symlink
  selects one `releases/<id>` package; the Caddyfile inside each release must
  use certificate and key paths inside that same immutable release.
- Validate `Caddyfile`, certificate, key and imports with the exact deployed
  Caddy version and equivalent mount paths. The caller must supply a fixed
  reload target and TLS/HTTP verifier; each callback raises on failure.
- Establish the previous release's health before activation. Keep both
  releases. Persist a journal before atomically switching `active`; reload
  and require the expected certificate and route responses without bypassing
  trust or hostname checks. On failure, restore and reload the previous release
  and verify it independently. A failed rollback leaves a pending journal and
  blocks further activation. After an interrupted operation, run recovery
  before any new activation; an unfinished candidate is not a known-good release.

## Tests and migration gate

```sh
CADDY_TEST_BIN=/path/to/caddy python3 -B -m unittest discover -s tests -p 'test_caddy_tls_transaction.py'
```

The optional loopback test uses a real Caddy with synthetic certificates and
temporary files. It rejects an invalid cert/key pair before activation, then
checks that an HTTP 503 from a valid candidate restores the previous certificate
and HTTP 200 response. Unit tests cover reload failure and interrupted recovery.
`test_caddy_prometheus_probes.py`, with the same `CADDY_TEST_BIN`, also checks the
five restricted probe routes and negative method, path and hostname cases
against real Caddy using synthetic upstreams.
CI renders the configuration in a temporary copy, validates both the legacy
and directory mounts with the Compose-pinned image, and starts an isolated
container with the read-only directory mount and no network or published
ports. An in-container loopback check distinguishes a loaded candidate from
the previous release, requires the direct-IP and Tailscale fixture routes,
and checks that an actual HTTP 503 triggers a reload of the previous release.
CI also runs the native Caddy HTTPS and probe tests with the executable from
that image. It does not use the host's `.env` or exercise the live Pi.

Before migrating the live mount, stage the actual Compose layout with the
existing direct-IP and Tailscale fragments, and verify all five Caddy health
paths and negative authorization checks. Move every Caddyfile writer to the
same transaction boundary. This includes `setup-tls-certs.sh`,
`sync-rendered-configs.sh`, `setup-caddy-lan-ip.sh`, and
`setup-tailscale-serve.sh`. The mount migration and any reload on the live Pi
require a separate maintenance window and approval.
