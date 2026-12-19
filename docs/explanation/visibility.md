# Visibility

How the current state and the history of the gateway are shown, at a glance and over time.

## Layers

| Layer | URL / path | Shows |
|-------|------------|-------|
| Glance widget | https://gateway.home | `public/state.json`: Internet Quality Center (DNS/modem/WAN + 24h/30d SLI), Network Intelligence 2.0 (online/signal/WAN traffic/15m+24h DNS breakdown), Backup Passport (Pi→Mac→Drill snapshot IDs), and separated fault/missing-evidence/info status |
| Gatus | https://status.home | Service health, DNS probes (AdGuard and Unbound), SLO push heartbeats |
| VictoriaMetrics | `127.0.0.1:9090` (loopback) | Lightweight PromQL store (128 MB memory cap) |
| Grafana (optional) | https://grafana.home | DNS availability (24 h / 30 d SLI), CPU, disk, DNS latency, AdGuard, backup and SLO panels |
| Dozzle (optional) | https://logs.home | Live container logs (through `docker-socket-proxy`) |

## Enable or disable

```bash
# .env
ENABLE_MONITORING=true   # VictoriaMetrics + node-exporter
ENABLE_GRAFANA=false     # optional chart UI
ENABLE_DOZZLE=false      # optional live logs + Docker socket proxy
GRAFANA_ADMIN_PASSWORD=  # empty -> AGH_ADMIN_PASSWORD with UNIFIED_LOGIN
make deploy              # apply Compose profile changes
```

Grafana requires `ENABLE_MONITORING=true`. Disabling Grafana leaves metrics
collection and existing dashboard data intact.
Log Digest and Network Intelligence run from the gateway jobs, without separate
long-running containers. Run `make test-remote` after changing profiles.

## Evidence and privacy

Glance reads `public/state.json`, not the operator's `state.json`. Device
names and free-form SSD incident details stay private. The dashboard reads
OpenBot and Personal Ops counts from the watchdog textfile, not a second
connection to the live application databases. Missing or expired readings are
unknown (`-1` for numeric values), not successful checks.

| Evidence | Validity | Interpretation |
|----------|----------|----------------|
| OpenBot watchdog | 6 minutes | Service state, agent memory and delivery counters |
| Inventory and log summaries | 12 minutes | Inventory also needs a fresh source. Log counts are bounded samples, not a complete 24-hour total. |
| DNS coverage | `ADGUARD_DNS_COVERAGE_STATE_MAX_AGE_SEC` (default 1200) | Matches IP+MAC (plus direct-LAN Tailscale peers, 24 h active IPv6 cache and idempotent modem byte deltas); fails closed to `UNKNOWN` on stale/incomplete snapshots or API errors. A missing match is not proof of bypass. |

Only explicit MAC aliases count as trusted. Names and previous IP assignments
are not authorization. The modem timer writes observations; the gateway exporter
merges them with NetAlertX and local neighbor evidence. The notification timer
acknowledges at most five inventory candidates per batch after durable enqueue.
That acknowledgement prevents repeat alerts; **it is not a delivery receipt**.
The OpenBot outbox tracks delivery and retries independently.

## Inventory comparison

`network-intel.db` records aggregate MAC-set overlap before aliases and stored
device labels are applied. A pair requires a fresh modem snapshot and NetAlertX
scan at most ten minutes apart. Each source timestamp is used at most once.
The seven-day report counts paired scans and distinct UTC hours, not days of
continuous coverage. No paired scans or no reference observations means unknown
coverage, not 100%. The historical counters count observations, not distinct
people or devices.

Compare `pi_gateway_net_intel_netalert_only_7d` (missing from the modem)
with `pi_gateway_net_intel_missed_after_arp_7d` (also absent from the active
neighbor cache). The stricter modem comparison matters: a running NetAlertX
scan can populate the cache. `pi_gateway_net_intel_modem_only_7d` counts the
opposite difference. Neither source establishes ground truth. The dashboard
shows counts only. `pi_gateway_hosts_online` uses the same fresh inventory
summary when LAN Watch is on, without another database query.

## Grafana

- Login: `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` (unified login = `AGH_ADMIN_*`),
  behind Caddy basic auth as a second layer.
- Provisioned dashboard **Pi Gateway**: DNS availability against the SLO, SSD state,
  CPU, backup age, AdGuard blocked ratio / top clients / top blocked domains / rules per
  list, İBB air quality, USB SSD link health.

## Metric sources

| Source | Job | Notes |
|--------|-----|-------|
| `node-exporter` | `node` | CPU, disk, host |
| Textfiles in `/var/lib/pi-gateway/metrics/*.prom` | `node` (textfile collector) | `export-gateway-state.sh`, `export-adguard-metrics.sh`, `ibb-air-quality.sh` |
| Gatus | `gatus` | `gatus_results_endpoint_success` and durations (DNS SLI) |
| VictoriaMetrics | `victoriametrics` | Self-monitoring |

## Canary compose updates

A full deploy updates DNS first, waits, then the edge, then the remaining services;
`make deploy-code` does not recreate containers.

```bash
ENABLE_CANARY_COMPOSE_UPDATE=true   # default — keep it on in this home
CANARY_DNS_WAIT_SEC=10
make deploy
```

## Drills

Maintenance drills: [SSD incident runbook](../how-to/ssd-incident-runbook.md) and
`make chaos-drill`.
