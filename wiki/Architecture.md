# Architecture

Single-node home DNS + dev server on Raspberry Pi 4B. Infrastructure-as-code: rendered configs, contract tests, systemd health timers.

## Design goals

- Zero manual AdGuard/Unbound edits after deploy
- Self-healing stack (`recover-stack.sh`, healthchecks)
- **Hybrid storage** — SD root, SSD data; degraded mode keeps DNS alive
- TLS on by default (`ENABLE_TLS=true`)
- Offsite backup SLA (`make backup-pull`, Restic)

## Traffic flow

```
Client DHCP (modem)
  DNS1=Pi .50 | DNS2=.1 (ZTE inject) | IPv6 RDNSS fe80::1
       │               │
       ▼               ▼
 AdGuard :53     Modem INPUT :53 (aynı L2 — Pi gormez)
       │
 Unbound :5335 DoT :853  (WAN dest:53 drop)
```

Pi gateway değil. Kutu/elle DNS yoksa tavan: availability-first, block best-effort. Detay: repo `docs/explanation/architecture.md`.

HTTP(S) panels: **Caddy** terminates TLS for `*.home` → Docker services.

## Compose tiers

| Tier | Services | Role |
|------|----------|------|
| **dns-core** | unbound, adguard | Always up — even SSD degraded (+ host DoT fallback) |
| **panels** | caddy, glance, gateway-state, gatus, dozzle | `*.home` UI (`docker-socket-proxy` isolates Docker API) |
| **security & lan** | netalertx, crowdsec | SSD data |
| **monitoring** | victoriametrics, grafana, node-exporter | Profile `monitoring` (`128MB` VM cap) |
| **edge** | cloudflare tunnel | Opt-in |

Profiles: `ENABLE_*` in `.env` → `scripts/lib/compose-profiles.sh`.

## Storage FSM (SSD)

```
healthy ──drop──► degraded (core-dns on SD)
    ▲                    │
    └── remount + hotplug restore ──┘
```

Software path: `ssd-health.sh` → port cycle / xHCI / ghost cleanup → `ssd-hotplug-handler.sh`.

Runbook detail: repo `docs/how-to/ssd-incident-runbook.md`.

## Health & notify

| Timer | Script | Role |
|-------|--------|------|
| `pi-gateway-health.timer` | `health-check.sh` | DNS, disk, SLA (soft-fail for backup) |
| `pi-ssd-health.timer` | `ssd-health.sh` | SSD liveness / soft-reset |
| `pi-ssd-watch.path` | hotplug handler | udev SSD add/remove |

Alerts: edge-triggered transitions via the durable outbox to OpenBot Jarvis (`scripts/lib/notify.sh`).

## ADRs

Architecture decisions: [docs/adr/](https://github.com/batu3384/pi-gateway/tree/master/docs/adr).

| ADR | Topic |
|-----|--------|
| 001 | Hybrid storage |
| 002 | DNS modes |
| 003 | Security layers |
| 004 | Backup 3-2-1 |
| 005 | Remote access |

Script map: repo `docs/reference/scripts.md`.
