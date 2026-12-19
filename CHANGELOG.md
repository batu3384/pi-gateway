# Changelog

## Unreleased — DNS audit hardening & OpenBot intelligence (2026-12-19)

### DNS & Modem
- Added ZTE H3600P `LocalDNS` read/write control (`zte-h3600p.py`, `modem-ctl.sh local-dns`), rejecting private LAN IPs to avoid NXDOMAIN stalls and failing closed when read-back verification is not `verified`.
- Added `||_dns.resolver.arpa^$dnsrewrite=NXDOMAIN,important` to `config/adguard/user-rules.txt` alongside existing iCloud Private Relay and browser DoH canary rewrites.
- Updated `diagnose-dns-bypass.sh` to warn explicitly when the modem secondary DNS does not block `mask.icloud.com`, `use-application-dns.net`, or advertises external DDR (`_dns.resolver.arpa SVCB`).
- Hardened `audit-dns-coverage.sh`: direct-LAN Tailscale peer mapping, active-only 24 h `IPv6 -> MAC` cache, traffic-first `active_ips` inclusion with idempotent per-`fetched_at` byte deltas (`traffic_bypass_suspect_count`), cache writes gated on successful `/control/querylog`, pre-join IP reuse guard (`online_duration_sec` + `ip_mac_since`), AdGuard `/control/clients` IPv6 MAC consistency check, and fail-closed `status="unknown"` on incomplete snapshots (`all_clients_complete=false`), malformed API/runtime responses, or AdGuard login failures.
- Shared loopback AdGuard session cookie (`/run/pi-gateway/agh-session.cookie`, mode `0600`) across `adguard-api.sh`, `sync-adguard-clients.py` (Netscape `#HttpOnly_` reader), and `smoke-test.sh` to prevent repeated `/control/login` HTTP `429` lockouts.
- Surfaced `modem_connected_devices` and `traffic_bypass_suspect_count` in `dns-coverage-state.json` and `ops-report.sh dns`.

### Network Intelligence & OpenBot Fleet
- Added native Network Intelligence (`network_intel.py`) and full ZTE H3600P telemetry/control (`modem-inventory.json`, `lan_dhcp`, `wifi`, `security`, `local_dns`).
- Added isolated `personal-intel.db` planning observer (`personal_intel.py`, `career_intel.py`, `infra_intel.py`), additive specialist skills (`install-intel-skills.py`), and fixed P1/P2 handoff versioning, retry bounds, date-only due handling, refund receipts, forecast classification (`step_shift` / `critical_plateau`), and backup/audit integration.

### Earlier baseline (2026-11-25)

### Security
- OpenBot agents are sandboxed (no sudo, no Docker socket, repo and `.env` hidden); privileged work goes through the allowlisted `pi-gateway-ops` broker (ADR 007).
- Secret scanning actually runs: gitleaks extends the default rules; CI uses a pinned binary and a canary token.
- Images pinned as `tag@digest` with Dependabot (`docker-compose`); Grafana 12.4.15; automatic Debian security updates (ADR 009).
- IPv6 DNS only from the LAN /64 (was all of `2000::/3`) (ADR 010); CrowdSec metrics on loopback; DNS fallback proxy unprivileged; containers run with `no-new-privileges`.
- Installers use apt repositories with verified key fingerprints instead of `curl | sh`; downloads are checksum-pinned.

### Reliability
- Alerts are queued durably on the SD card and retried (ADR 006); SSD-loss notifications no longer abort recovery.
- Deploys record the running commit, refuse dirty trees and keep release snapshots; `make rollback` (ADR 011).
- Fixed: Tailscale Serve panel (missing Caddy :8088 block), AdGuard drift check (environment never reached python), `systemctl reload docker` under the Turkish locale (ADR 008), deploy deleting `user-rules.local.txt`, WeasyPrint 70 PDF rendering, restic "repair packs" without ids.
- Restore runbook rewritten with a staging-directory helper (`restic-restore.sh`).
- SSD auto-format only on a provably blank disk.

### Observability and performance
- DNS availability measured with real Gatus DNS queries and charted against the SLO (ADR 012).
- Health check CPU per run roughly halved; SSD health check ~50 % cheaper; far fewer sudo calls and journal lines.

### Removed
- n8n, Hermes/Telegram leftovers, Docker-OpenBot migration scripts, log2ram, legacy `scripts/*.sh` entry points, `deploy-fast`.
