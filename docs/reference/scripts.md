# Scripts reference

Not every script under `scripts/` is an entry point. Prefer the `make` targets (`make help`).

## core (day-to-day / deploy)

| Area | Scripts |
|------|---------|
| Mac pipeline | `install.sh`, `doctor.sh`, `discover-remote.sh`, `render-config.sh`, `validate.sh`, `ensure-secrets.sh`, `deploy.sh` (`DEPLOY_MODE=full|code`), `pre-deploy-check.sh`, `restore-check.sh`, `backup-restore-drill.sh`, `config-drift-check.sh`, `test-smoke-contract.sh` |
| Pi post-deploy | `post-deploy.sh` (full), `post-deploy-code.sh` (code), `deploy-release.sh` (snapshots, rollback), `install-privileged-scripts.sh` |
| Pi lifecycle | `bootstrap.sh`, `post-deploy.sh`, `smoke-test.sh`, `health-check.sh` → `recover-stack.sh`, `export-gateway-state.sh`, `export-adguard-metrics.sh`, `ssd-health.sh`, `ssd-hotplug-handler.sh`, `check-ssd-smart.sh` |
| Lib | `common.sh`, `stack-health.sh`, `ssd-alive.sh`, `notify.sh`, `adguard-api.sh`, `password-policy.sh`, `compose-profiles.sh`, `systemd-units.sh`, `apt-repo.sh`, `panel-links.py`, `zte-h3600p.py`, `personal-ops.py`, `personal_intel.py`, `career_intel.py`, `infra_intel.py`, `network_intel.py` + the other `scripts/lib/*.py` (bash CLIs; no relative Python imports) |
| Security | `setup-firewall.sh` + `lib/ufw-reconcile.py`, `sync-ipv6-dns-firewall.sh`, `harden-host.sh`, `setup-unattended-upgrades.sh` |
| Alerts and agents | `lib/notify.sh`, `lib/notify-outbox.py` (+ `notify-outbox-flush.sh`), `lib/ops-broker.py` + `pi-gateway-ops` client, `jarvis-send.sh`, `pi-fleet-watchdog.sh`, `verify-openbot-fleet.sh`, `heal-openbot-fleet.sh` |
| DNS fallback | `dns-host-fallback.sh`, `lib/dns-dot-proxy.py` |
| Backup | `backup.sh`, `restic-backup.sh`, `restic-repair.sh`, `backup-pull.sh`, `restore-check.sh`, `install-backup-cron.sh` |
| Independent LAN DNS probe | `bash scripts/mac/probe-lan-dns.sh <Pi-IP> <local-record> <expected-IPv4>` |

Recover path: callers → `recover-stack.sh` → `stack-health.trigger_stack_recover` → `recover-readonly-root.sh`.

SSD path: udev (`SYSTEMD_WANTS` on add, `RUN` on remove) + `pi-ssd-watch.path` (`PathChanged`) / `ssd-health.sh` → soft-reset (`ssd-alive.sh`) → remount or degraded core-dns.

## ops (enabled features)

Setup helpers: `setup-*.sh` (netalertx, crowdsec, dozzle, tailscale-*, caddy-lan-ip, openbot-*).

Staging only: [Caddy TLS activation and recovery](caddy-tls-staging.md) and the
[Prometheus read-only observer](prometheus-observer-v1.md). Neither is installed
by the current deployment.

DNS: `apply-adguard-*.sh`, `configure-adguard.sh`, `wait-adguard-dns.sh`, `diagnose-dns-bypass.sh`, `audit-dns-coverage.sh`, `remediate-dns-coverage.sh`, `sync-modem-inventory.sh`, `modem-ctl.sh`, `audit-modem-performance.sh`, `observe-rdnss-ra.sh`, `diagnose-video-path.sh`, `diagnose-remote-access.sh`, `adguard-tune.sh`, `lib/modem_inventory.py`, `lib/unbound-dnssec.sh`.

Make: `diagnose-remote`, `diagnose-dns`, `audit-dns`, `remediate-dns`, `modem-inventory`, `diagnose-video`, `recover-stack`, `restore-check`.

## experimental (SSD-root / cutover — footguns)

Prefer hybrid (ADR-001). Touch only with `docs/how-to/ssd-root.md`:

- Mac: `migrate-sd-boot-ssd-root.sh`, `flash-ssd.sh`, `harden-ssd-boot.sh`, `repair-cutover-bootfs.sh`, `rollback-to-sd-root.sh`, `verify-ssd-root.sh`, `restore-hybrid-boot.sh`, `setup-hybrid.sh`, `fix-ssd-pi-boot.sh`
- Pi: `setup-docker-ssd.sh`, `ssd-root-harden.sh`, `neutralize-legacy-sd-root.sh`, `fix-eeprom-usb-ssd.sh`

## CI

`.github/workflows/validate.yml`: shellcheck, Python compile, `ci-secret-scan.sh` (pinned gitleaks + canary), `ci-compose-config.sh` (fixture `.env`), full `validate.sh`, `ci-tls-validate.sh` (HTTPS Caddyfile with a throwaway certificate). Unit tests: `tests/` (stdlib `unittest`, run by `make test`).

SSD recovery regression (Mac): `scripts/mac/test-ssd-alive.sh` (via `validate-recovery-contract.sh`).  
Smoke contract (Mac/CI): `scripts/mac/test-smoke-contract.sh`.
