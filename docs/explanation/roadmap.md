# Roadmap

Status legend: **Done** | **Now** | **Next** | **Later**

Tracked work lives here and in [GitHub Issues](https://github.com/batu3384/pi-gateway/issues). Security: [Security](security.md) / [Security Advisories](https://github.com/batu3384/pi-gateway/security/advisories).

> Milestones only — not a feature wishlist.

## Now

| Item | Status | Notes |
|------|--------|-------|
| JMicron SSD hardware stability | Now | `152d:0583` enumerate flaps; software FSM hardened Aug 2026 — ASMedia enclosure or USB2/power still ops decision |
| Wiki generated from `docs/` | Done | `scripts/sync-wiki.sh` + `scripts/lib/wiki-build.py` |
| Offsite backup SLA monitoring | Done | `make backup-pull`, local backup SLO, restic 0.19.1 pin |

## Next

| Item | Status | Notes |
|------|--------|-------|
| OpenBot and gateway automation | Next | [Observation runbook](../how-to/openbot-intel.md) and [acceptance criteria](openbot-rollout.md); verify coverage before enabling any new delivery path |
| ADR/docs Docker SSD matrix | Next | Audit CA-002 (`docs/adr/001-storage-hybrid.md`) — document `ENABLE_DOCKER_SSD` restore paths |
| Issue triage backlog | Next | Use GitHub Issues for bugs; no open issues baseline Aug 2026 |

## Later

| Item | Status | Notes |
|------|--------|-------|
| Optional SSD-root migration | Later | Experimental `docs/how-to/ssd-root.md` — not default hybrid |
| Cloudflare Tunnel hardening | Later | Hostname allowlist only (`docs/how-to/cloudflare-tunnel.md`) |
| ssd-root boot without SD | Later | EEPROM `BOOT_ORDER=0xf14` — hardware-dependent |

## Done (recent)

| Item | Status | Notes |
|------|--------|-------|
| SSD SMART wear visibility | Done | `pi-gateway-ssd-smart.timer` + smartmontools; runbook OPERATIONS.md |
| Hybrid storage FSM + degraded core-dns | Done | ADR-001, `ssd-hotplug-handler`, Aug 2025–2026 |
| SSD recovery hardening CA-001..007 | Done | notify split, xhci auto on dropout, ghost block, Aug 2026 |
| Path B monitoring & lightweight upgrade | Done | VictoriaMetrics (`128MB` cap), Grafana, Glance, Gatus — `docs/explanation/visibility.md` |
| DNS & Kernel network tuning | Done | Cloudflare Security ~5ms DoT + Quad9, TCP BBR + `fq`, `eth0`↔`wlan0` failover |
| CI validate + gitleaks | Done | `fetch-depth: 0` for multi-commit scans |
| Unified login + TLS default | Done | `UNIFIED_LOGIN`, mkcert pipeline |
| 3-2-1 backup + restore drill | Done | ADR-004, `make backup-restore-drill` |
| Low-noise alerts + OpenBot Jarvis assistant | Done | `notify.sh` state-transition dedup, modern pinned card & `/menu /dns /ssd /backup /recover` |

## Timeline (summary)

| Period | Milestone | Status |
|--------|-----------|--------|
| 2025–2026 | ADR set 001–005, Hybrid FSM + hotplug, 3-2-1 Backup SLA | Done |
| Aug–Nov 2026 | Glance + Gatus + VictoriaMetrics migration, 5ms DoT + TCP BBR, low-noise alerts/Jermes UX | Done |
| Ongoing | JMicron enclosure / hardware monitoring (`pi-ssd-health.timer`) | Active |

## Where to propose changes

| Type | Channel |
|------|---------|
| Bug / feature | [Issues](https://github.com/batu3384/pi-gateway/issues) |
| Security | [Security Advisories](https://github.com/batu3384/pi-gateway/security/advisories) |
| Architecture | PR + update `docs/adr/` |
