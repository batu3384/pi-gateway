# Service Level Objectives — Pi Gateway

Operational targets (reliability track). Verified by `health-check`, `export-gateway-state`, and Gatus external-endpoint PUSH monitors.

## SLO table

| SLO | Target | Signal | Alert |
|-----|--------|--------|-------|
| **DNS availability** | 99.9% / 30d | `stack_dns_core_ok`, dig tests | health-check, Gatus DNS/Unbound |
| **Storage healthy** | degraded < 0.1% uptime | `storage_degraded` flag, `ssd_mount_healthy` | PUSH `slo_storage-healthy` |
| **Offsite backup** | age ≤ 7 days | `/var/lib/pi-gateway/last-offsite-backup` | Jarvis backup SLA alert (health exit 0), PUSH offsite |
| **Local config backup** | age ≤ 26 h | `~/pi-gateway/backups/20*` + `pi-gateway-backup.service` | health `local-backup-*` SLO |
| **Restore drill** | age ≤ 30 days | `last-backup-restore-drill` | health `backup-restore-drill-*`, PUSH drill |
| **SSD restore time** | < 120s (manual) | hotplug + recover journal | runbook `docs/how-to/operations.md` |
| **Docker SSD consistency** | 100% when enabled | `docker_ssd_root_ok` | post-deploy-integration, smoke |

## Escape hatches

- `WEAK_BACKUP_OK=yes` — offsite/drill SLA health fail → warn only (doctor/health)
- `OFFSITE_BACKUP_MAX_AGE_DAYS=0` — disable offsite age check
- `BACKUP_DRILL_MAX_AGE_DAYS=0` — disable drill SLA

## Verification commands

`last-offsite-backup` is dated to the newest copied snapshot, not the transfer.
`last-offsite-pull` records the transfer time. The latter cannot establish
freshness on its own. A failed export or stale state must not refresh the Gatus
heartbeat. The offline Mac drill does not change Pi or Mac markers.

```bash
# Mac
make backup-pull
make backup-restore-drill   # monthly
make restore-check
make config-drift

# Pi
cat /var/lib/pi-gateway/state.json
cat /var/lib/pi-gateway/metrics/pi_gateway.prom
systemctl list-timers pi-gateway-ssd-smart.timer
```

## Gatus PUSH monitors

Rendered via `config/gatus/config.yaml.template` (`render-config.sh`). Tokens are derived deterministically from `.env` (`chmod 600` on rendered `config/gatus/config.yaml`, gitignored).

Heartbeats: `push-slo-heartbeat.sh` (health timer, every 5 min). Gatus sends no alerts of its own; `notify.sh` (outbox → OpenBot Jarvis) is the sole notification channel.

## Related

- [ADR-004](../adr/004-backup-3321.md) — 3-2-1 backup
- [OPERATIONS.md](../how-to/operations.md) — SSD degraded runbook
- [RESTORE.md](../how-to/restore.md) — disaster recovery
