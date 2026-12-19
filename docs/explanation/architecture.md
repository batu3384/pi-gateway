# Architecture

A single-node home DNS gateway and service host on a Raspberry Pi 4B (4 GB). It is
availability-first: DNS must keep answering through SSD, Docker and agent failures;
ad blocking is best effort within what the modem allows.

## Design goals

- No manual configuration after deploy: configs are rendered from templates (IaC).
- Self-healing: container health checks, `recover-stack.sh`, a host DNS fallback.
- Monitoring independent of the monitored stack (systemd health timer, not Gatus).
- Hybrid storage: SD card for boot and root, USB SSD for application data.
- Least privilege: sandboxed agents behind an allowlisted broker, unprivileged DNS
  fallback, containers with `no-new-privileges`, firewall rules scoped to the LAN.
- Traceable changes: pinned images, committed deploys, release snapshots and rollback.
- Host network tuning: TCP BBR + `fq`, ARP flux protection, `eth0` ↔ `wlan0` failover.

## Compose tiers

| Tier | Services | Role |
|------|----------|------|
| **dns-core** | `unbound`, `adguard` (always on) | LAN DNS; stays up from the SD card when the SSD is degraded (plus the host DoT fallback on `:53`) |
| **panels** | `caddy`, `glance`, `gateway-state`, `gatus` | `*.home` UIs behind Caddy + TLS; optional Dozzle starts with `docker-socket-proxy` |
| **monitoring** | `victoriametrics`, `node-exporter` | Low-RAM metrics store (128 MB cap); optional Grafana depends on this tier |
| **security & LAN** | `netalertx`, `crowdsec` | LAN device inventory; SSH/service ban engine |
| **edge** | `cloudflared` (token) | Optional public edge |
| **tools** | `restic`, `htpasswd` | One-shot tool images used by scripts |

`ENABLE_*` flags in `.env` select compose profiles (`scripts/lib/compose-profiles.sh`).
Every image is pinned as `tag@digest` and updated through Dependabot PRs. Decisions:
[ADRs](../adr/README.md). Script map: [scripts reference](../reference/scripts.md).

## Traffic flow

```
Client (DHCP from the modem .1)
  DNS1 = Pi              DNS2 = .1 (added by the ZTE firmware)
  IPv6 RDNSS = Pi ULA    (modem RDNSS lifetime forced to 0)
       |                      |
       v                      v
 AdGuard :53              Modem resolver :53  <- same L2 segment, the Pi never sees it
   | block lists              (LocalDNS 94.140.14.14/15: basic ads blocked;
   v                           Pi custom policies/DDR/canaries not enforced)
 Unbound :5335  -- DoT :853 -->  Cloudflare malware-blocking (1.1.1.2 / 1.0.0.2)
                 (WAN dest :53 dropped at the modem)

Owner phone / Mac over Tailscale (DNS override):
  DNS   -> Pi 100.x:53 (UFW tailscale0) -> the same AdGuard
  Panel -> Pi 100.x:80/443 -> Tailscale Serve -> Caddy loopback 127.0.0.1:8088
           (LAN :80/:443 keep basic auth)
```

The Pi is **not** the LAN gateway and does not carry client traffic, so it cannot slow
down Wi-Fi or internet throughput; it only answers DNS. On one L2 segment traffic to
`192.168.1.1:53` never passes the Pi, so `iptables REDIRECT` or "make the Pi the
gateway" cannot remove the modem's DNS2. Without another device or per-device DNS this
is the ceiling.

## Hardware ceiling (current modem, no extra box)

| Decision | Reason |
|----------|--------|
| `NETWORK_MODE=router-dns` | `adguard-dhcp` was measured on this ZTE: its relay swallows DISCOVER and the home loses IP addresses. |
| Modem DHCP + DNS1 = Pi | The only automatic distribution; DNS2 = `.1` is firmware behaviour (`LocalDNS` filters basic ads, not Pi custom rules or DDR). |
| WAN dest `:53` drop + Unbound DoT | Public resolvers on `:53` are closed; the Pi leaves via `:853`. |
| No IP forwarding on the Pi | A single point of failure that would still leave on-link `.1:53` open. |
| `make mac-dns` on the Mac | Per-client lock (LAN addresses only); phones/TVs/IoT follow DHCP. |
| Tailscale global nameserver (`100.x`) | Owner devices keep filtering away from home; TV/IoT are not covered. |

A complete lock needs a separate L2 (e.g. OpenWrt, see
[OpenWrt DNS enforcement](../how-to/openwrt-dns-enforcement.md)) or DNS settings on
every device.

## Reliability evidence

- **Filters:** source preflight → AdGuard reconcile → refresh / status / regression set.
  The last success is kept in `last_success_at`; API or network failures leave the
  working lists in place, and partial membership or user-rule changes are rolled back
  with the result written to state and metrics.
- **Coverage:** DHCP offer, a fresh modem inventory, ARP, Tailscale direct-LAN peers,
  idempotent traffic-byte deltas and the AdGuard query log are separate evidence.
  Modem-connected devices with traffic deltas stay in `active_ips` even when ARP is
  `STALE`; pre-join IP reuse and conflicting IPv6 MAC records are excluded. A disabled
  inventory is not an error; an enabled/required stale or incomplete snapshot
  (`all_clients_complete=false`), or a failed/malformed API response, fails closed to
  `UNKNOWN`. The modem's `.1` secondary (including canary/DDR policy gaps) and positive
  IPv6 RDNSS lifetimes stay `WARN`.
- **Availability:** Gatus sends real DNS queries to AdGuard (local rewrite and recursive)
  and Unbound every minute; optional Grafana charts the 24 h / 30 d SLI against the 99.9 % SLO.
- **Observability:** `netalert_db_readable` separates an unreadable NetAlertX database
  from zero online devices. The video probe uses the recent query window; ICMP RTT is
  not treated as HTTPS/video evidence.

## Components

| Layer | Component | Role |
|-------|-----------|------|
| DNS filter | AdGuard Home | Ad/tracker blocking, local `*.home` rewrites |
| DNS resolver | Unbound | DoT forward to Cloudflare malware-blocking (`1.1.1.2` / `1.0.0.2` `:853`); not recursive. DNSSEC validator (AD flag; `dnssec-failed.org` → SERVFAIL) |
| DNS fallback | `dns-dot-proxy.py` (systemd, dynamic user) | Host `:53` when AdGuard/Docker is down: DoT with session reuse and a TTL cache |
| Proxy | Caddy | `gateway`, `dns` and enabled panel sites under `.home`; Tailscale vhost only on `127.0.0.1:8088` |
| Dashboard | Glance + `gateway-state` | Dashboard and the read-only `public/state.json` widget (modem inventory excluded) |
| Logs | Log Digest, optional Dozzle | Grouped log signatures; only live viewing requires the socket proxy |
| Status and metrics | Gatus, VictoriaMetrics, node-exporter, health timer | Uptime, SLO heartbeats, DNS SLI, time series, optional Grafana charts |
| Inventory | NetAlertX + Network Intelligence | Merge modem, NetAlertX and LAN neighbour observations; discovery does not grant control of clients |
| Alerts | `notify.sh` → SD outbox → OpenBot Jarvis | State-transition alerts, delivered at least once |
| Assistant | OpenBot fleet (Jarvis + 6 specialist templates) | Sandboxed; privileged actions only through `pi-gateway-ops` |
| Recovery | `recover-stack.sh`, SSD hotplug handler, `recover-readonly-root.sh` | Stack, SSD and read-only-root recovery |
| Security | UFW + CrowdSec | LAN-scoped ports, gap-free rule reconcile, IPv6 DNS only from the LAN /64, immediate `REJECT` for `:853` and `:22000`, CrowdSec journald acquisition with `DOCKER-USER` + UFW bans |
| Host | journald cap, sysctl BBR + `fq`, JMicron `read_ahead_kb=0`, NetworkManager failover, unattended security updates, Docker live-restore | SD longevity, USB SSD integrity, network performance, patching |
| Remote | Tailscale | Remote panels via Serve; owner DNS to AdGuard |
| Storage | `/mnt/ssd/pi-gateway-data` (symlink `~/pi-gateway/data`) | AdGuard, Gatus, VictoriaMetrics, Grafana, NetAlertX, Restic |

## Network modes

### router-dns (default)

- The Pi has a static address (router reservation + dhcpcd drop-in).
- Router DHCP DNS1 = Pi; the ZTE still adds DNS2 = gateway (`LocalDNS` fallback blocks basic ads but not Pi custom policies/DDR).
- Mac: `make mac-dns` (Pi + ULA, home LAN addresses only); other clients renew DHCP and
  may still use DNS2. See [DNS blocking](../reference/dns-blocking.md).

### adguard-dhcp (other routers, not the ZTE H3600P)

Router DHCP off; AdGuard serves DHCP and DNS. See [AdGuard DHCP](../how-to/adguard-dhcp.md).

## Automation pipeline

```
Mac: make install
  -> discover-remote.sh   (find the Pi on the network)
  -> ensure-secrets.sh    (generate missing machine secrets)
  -> render-config.sh     (AdGuard, Caddy, dhcpcd, Glance, Gatus; no side effects)
  -> validate.sh          (config checks, contract and unit tests)
  -> deploy.sh            (snapshot, rsync, bootstrap, compose, post-deploy, smoke)
```

## Hybrid storage layout

```
SD (mmcblk):  /                      OS root
              /var/lib/containerd    containerd snapshotter
              /var/lib/pi-gateway    state, metrics, alert outbox, release snapshots
USB SSD:      /mnt/ssd/
                docker/              ENABLE_DOCKER_SSD=true
                pi-gateway-data/     <- ~/pi-gateway/data
                  adguard/work/  gatus/  victoriametrics/  grafana/  netalertx/
                  backups/restic/
                openbot-native/      OpenBot data and agent workspaces
```

Docker defaults to `/var/lib/docker` on the SD card; `ENABLE_DOCKER_SSD=true` moves the
data root to `/mnt/ssd/docker`. On SSD loss `setup-docker-fallback.sh` switches Docker
back to the SD card; when the SSD returns `setup-docker-ssd.sh` runs from the hotplug
handler and `recover-readonly-root.sh`. Experimental alternative: [SSD root](../how-to/ssd-root.md).

## Out of scope

High availability (a second Pi with a Keepalived VIP and adguardhome-sync) is not part
of the single-node design.
