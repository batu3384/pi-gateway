# Changelog

## Unreleased — engineering baseline (2026-11-25)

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
