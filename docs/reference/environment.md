# Environment reference (`.env`)

`.env` lives on the Mac (gitignored, mode 0600). Deploy merges it into the Pi copy,
keeping Pi-local keys. `make secrets` generates machine secrets; `make doctor` warns
about keys that `.env.example` does not know. Values below are the defaults.

## Required before the first deploy

| Variable | Description |
|----------|-------------|
| `PI_HOST` / `PI_STATIC_IP` | Pi LAN address (service binds, DNS) |
| `PI_DEPLOY_HOST` | Optional SSH/deploy host (e.g. Tailscale `100.x` when the LAN is unreachable) |
| `AGH_ADMIN_PASSWORD` | AdGuard admin password (≥ 12 characters; also the unified panel login) |
| `LAN_GATEWAY`, `LAN_SUBNET_CIDR`, `PI_IPV6_ULA` | Filled in by `discover-remote.sh` |
| `LAN_PREFIX` | Prefix length for the dhcpcd static profile (default `24`) |
| `OPENBOT_OWNER_NAME` | Operator's first name used in the OpenBot agent prompts (kept out of the repo) |

## DNS and AdGuard

| Variable | Default | Notes |
|----------|---------|-------|
| `ADGUARD_BOOT_WAIT_SEC` | `180` | Wait for AdGuard after a restart |
| `ADGUARD_MIN_FILTER_RULES` | `100000` | Below this the health check fails |
| `ADGUARD_MIN_REWRITES` | `7` | Expected local `*.home` rewrites |
| `ADGUARD_UPSTREAM_TIMEOUT` | `2` | A dead name must not stall 5 s (Unbound DoT behind it) |
| `ADGUARD_RATELIMIT` | `0` | Off; see [DNS blocking](dns-blocking.md#dns-settings) |
| `ADGUARD_RATELIMIT_SUBNET_IPV4` / `IPV6` | `32` / `128` | One bucket per device if rate limiting is enabled (AdGuard's /24 and /56 make the whole home one bucket) |
| `ADGUARD_CACHE_SIZE` | `16777216` | 16 MiB answer cache (Unbound: 8 MiB messages, 16 MiB RRsets) |
| `ADGUARD_CACHE_TTL_MIN` | `60` | `300` pins a wrong CDN address for 5 min; `0` makes YouTube shards cold |
| `ADGUARD_AAAA_DISABLED` | `true` | AdGuard `disable_ipv6`; set `false` only for IPv6-only hosts |
| `ADGUARD_BLOCKED_TTL` | `300` | |
| `DNS_HOST_FALLBACK` | `true` | Host `:53` DoT proxy when AdGuard/Docker is down (USB SSD loss) |
| `ADGUARD_AUTO_HEAL` | `false` | Filter drift → `apply-adguard-filters.sh` + global cache flush |
| `ADGUARD_DNS_AUTO_HEAL` | `true` | DNS drift → `apply-adguard-dns.sh` only (no cache flush) |
| `ADGUARD_FILTER_PROFILE` | `balanced` | `balanced` (TIF Medium + CNAME original), `balanced-core` (Pro++ + TIF Medium + DoH; low RAM), `aggressive` (TIF Full; needs `ADGUARD_ALLOW_AGGRESSIVE=true` and ≥ 2 GB for AdGuard). The effective profile is recorded in the filter state. |
| `ADGUARD_FILTER_PREFLIGHT` / `_TIMEOUT_SEC` | `true` / `20` | HTTPS, allowed host, redirect and syntax checks before applying |
| `ADGUARD_FILTER_FORCE_REFRESH` | `false` | Manual forced refresh only |
| `ADGUARD_FILTER_SCHEDULED_SLA_SEC` | `93600` | Maximum age (26 h) of the last verified scheduled apply |
| `ADGUARD_FILTER_MAX_SOURCE_BYTES` | `134217728` | 128 MiB cap per downloaded list |
| `ADGUARD_FILTER_POLL_SEC` / `_POLL_INTERVAL_SEC` | `180` / `5` | Governance poll after a refresh |
| `ADGUARD_FILTER_LOCK_WAIT_SEC` | `120` | `flock` wait in `apply-adguard-filters.sh` |
| `ADGUARD_FILTER_API_READY_WAIT_SEC` | `120` | Wait for the filtering API after a stack restart |
| `ADGUARD_FILTER_STATE_PATH` | `/var/lib/pi-gateway/adguard-filter-state.json` | |
| `ADGUARD_FILTER_SOURCE_CACHE_PATH` | `/var/lib/pi-gateway/adguard-filter-source-cache.json` | ETag / If-Modified-Since cache |
| `filter-lists.json` → `budgets` | | Total rule ceiling per profile; a pinned list growing past it fails the apply and keeps the previous lists |
| `ADGUARD_COVERAGE_AUDIT_ENABLED` | `false` | `true` runs the 2,000-line audit on every health tick; `make audit-dns` is enough |
| `ADGUARD_DNS_COVERAGE_STATE_PATH` | `/var/lib/pi-gateway/dns-coverage-state.json` | Also records `modem_connected_devices`, `modem_inventory_complete` and `traffic_bypass_suspect_count` |
| `ADGUARD_DNS_COVERAGE_CACHE_PATH` | `<state_dir>/dns-coverage-cache.json` | Mode `0600`; stores 24 h `IPv6 -> MAC`, `ip_mac_since` ownership and idempotent `mac_bytes` baselines |
| `ADGUARD_IPV6_CACHE_TTL_SEC` | `86400` | TTL for cached `IPv6 -> MAC` mappings (`STALE` entries do not extend TTL) |
| `ADGUARD_TRAFFIC_WINDOW_SEC` | `21600` | Max elapsed window for modem byte-delta correlation (6 h) |
| `ADGUARD_AUDIT_TRAFFIC_BYPASS_MB` | `10` | Byte-delta threshold flagging unverified devices as `TRAFFIC_BYPASS_SUSPECT` |
| `ADGUARD_SESSION_CACHE` | `/run/pi-gateway/agh-session.cookie` | Shared loopback session cookie (mode `0600`) reused by curl and Python to avoid HTTP 429 |
| `ADGUARD_DNS_COVERAGE_STATE_MAX_AGE_SEC` | `1200` | Older evidence becomes UNKNOWN; must exceed the 15-minute audit cycle |
| `ADGUARD_AUDIT_QUERY_RECENCY_SEC` | `NETALERTX_RECENCY_SEC` | Older query-log entries do not prove a device is active |
| `ADGUARD_METRICS_TOP_N` | `12` (max 25) | Grafana top clients / blocked / queried domains |

### Mac and modem

| Variable | Default | Notes |
|----------|---------|-------|
| `MAC_DNS_GATEWAY_FALLBACK` | `false` | `make mac-dns` sets only the Pi (Ethernet and Wi-Fi with a LAN address; never a hotspot — use `make mac-dns-clear`). `true` adds the modem as a fallback, which lets ads through. |
| `ROUTER_DNS_SECONDARY` | empty | Only with `MAC_DNS_GATEWAY_FALLBACK=true`: empty or `LAN_GATEWAY`. A public resolver fails because WAN `:53` is dropped. |
| `DHCP_RANGE_START` / `_END` / `LAN_SUBNET_MASK` | | Only for `NETWORK_MODE=adguard-dhcp` (e.g. `192.168.1.50`–`200`, `255.255.255.0`) |
| `MODEM_IPV6_DNS_LL` | `fe80::1` | radvd announces this RDNSS with lifetime 0 (un-advertise the modem) |
| `MODEM_INVENTORY_ENABLED` | `false` | Enable after creating the credential file (below) |
| `MODEM_URL` | `https://192.168.1.1` | |
| `MODEM_ALLOW_HTTP` | `false` | Explicit opt-in for modems without HTTPS; the login is then unencrypted on the LAN |
| `MODEM_TLS_CA_FILE` | empty | CA/certificate PEM for the modem; empty uses the system store |
| `MODEM_TLS_INSECURE` | `false` | Only for a self-signed modem certificate; authenticity is not verified |
| `MODEM_INVENTORY_PATH` | `${REMOTE_DIR}/data/modem-inventory.json` | |
| `MODEM_INVENTORY_STALE_SEC` | `900` | Older snapshots are not used for IP matching |
| `MODEM_INVENTORY_REQUIRED` | `false` | When true (or inventory enabled) a missing/stale snapshot makes the strict audit UNKNOWN |
| `NETALERTX_RECENCY_SEC` | `900` | NetAlertX `devLastConnection` activity window |
| `VIDEO_QUERY_RECENCY_SEC` | `300` | Query-log window for `make diagnose-video` |
| `VIDEO_CLIENT_MAX_LOSS_PERCENT` / `VIDEO_CLIENT_MAX_JITTER_MS` | `20` / `30` | Device loss / jitter above these is WARN |
| `VIDEO_HTTP_PROBE_URL` / `_TIMEOUT_SEC` | `https://www.youtube.com/generate_204` / `8` | Pi → internet HTTPS evidence (1–60 s) |

Modem credentials never go into `.env`. Create `/etc/pi-gateway/modem-inventory.env`
owned by root with mode 0600 (`MODEM_USERNAME=...`, `MODEM_PASSWORD=...`):

```bash
sudo install -d -m 755 /etc/pi-gateway
sudoedit /etc/pi-gateway/modem-inventory.env
sudo chown root:root /etc/pi-gateway/modem-inventory.env
sudo chmod 600 /etc/pi-gateway/modem-inventory.env
```

systemd passes it to the service with `LoadCredential`. The adapter only uses GET data
endpoints plus login/logout; on a response or session error the previous snapshot is
kept. Then enable the inventory in `.env`, run `make modem-inventory`, and rotate the
modem password after the first successful check.

## Notifications and OpenBot

| Variable | Default | Notes |
|----------|---------|-------|
| `NOTIFY_BACKEND` | `openbot` | Alerts are queued in `/var/lib/pi-gateway/notify/outbox` and delivered to Jarvis |
| `OPENBOT_ALERT_MODE` | `routine` | Requires the paused `Heimdall olayları` routine; missing placement keeps events queued |
| `OPENBOT_JARVIS` / `OPENBOT_JARVIS_AUTOMATION` | `true` | Jarvis agent and its automation API |
| `NOTIFY_BACKUP_OK` / `NOTIFY_DNS_WEEKLY_OK` | `false` | Routine success messages off; only failures and recoveries are sent |
| `NOTIFY_BOOT_MIN_DOWN_SEC` | `90` | Silences "system started" after short restarts |
| Notify state | `/var/lib/pi-gateway/notify` | Survives reboots; boot downtime via `pi-gateway-boot-notify.service` + `last-alive` |

## Tailscale

| Variable | Description |
|----------|-------------|
| `TAILSCALE_AUTHKEY` | Device join during bootstrap (passed as `file:`, never in argv) |
| `TAILSCALE_ACL_OWNER` | Tailscale login e-mail used in the ACL template |
| `TAILSCALE_API_KEY` | `tskey-api-…` from the [admin keys page](https://login.tailscale.com/admin/settings/keys). `make tailscale-dns` sets the global nameserver to the Pi's `100.x`, enables override and publishes the ACL; the key is passed through a curl config file. |

## Services and security

| Variable | Default | Notes |
|----------|---------|-------|
| `UNIFIED_LOGIN` | `true` | `AGH_ADMIN_*` is also the Caddy, Dozzle, NetAlertX and Grafana login |
| `SYNC_SERVICE_PASSWORDS` | `true` | Re-sync the GUI passwords after deploy |
| `ENABLE_GATUS` / `GATUS_PORT` | `true` / `3001` | Status and SLO page (`status.home`) |
| `GATUS_PUSH_TOKEN_STORAGE` / `_OFFSITE` / `_DRILL` | generated | Created by `make secrets` |
| `ENABLE_MONITORING` | `true` | VictoriaMetrics + node-exporter |
| `ENABLE_GRAFANA` | `false` | Optional charts (`grafana.home`); disabling does not delete dashboard data |
| `ENABLE_DOZZLE` | `false` | Optional live logs (`logs.home`) and Docker socket proxy |
| `GATUS_TS_PORT` / `GRAFANA_TS_PORT` / `DOZZLE_TS_PORT` | `8444` / `8445` / `8446` | Tailscale Serve HTTPS ports for enabled panels, not raw admin ports |
| `ENABLE_CANARY_COMPOSE_UPDATE` | `true` | Deploy brings DNS up first, waits, then edge and apps. Keep it on in this home (Unbound recreate + WAN `:53` drop). |
| `CANARY_DNS_WAIT_SEC` | `10` | Extra wait after `wait_dns_core` |
| `UFW_ADMIN_EXPOSURE` | `caddy-only` | `caddy-only` (panels only through `*.home` / Tailscale) or `full` |
| `CROWDSEC_BOUNCER_KEY` | generated | Written on first setup |

## Storage (SSD)

| Variable | Default | Description |
|----------|---------|-------------|
| `STORAGE_TYPE` | `hybrid` | Production: SD root + SSD data (`/mnt/ssd`); `ssd-data` is an alias |
| `DNS_DEGRADED_ON_SSD_LOSS` | `true` | On SSD loss Unbound + AdGuard keep running from the SD card (core DNS) |
| `STORAGE_FALLBACK_SD` | `false` | Legacy alias for the same degraded path; the full stack still needs the SSD |
| `SSD_PROBE_TIMEOUT_SEC` | `3` | Write-probe timeout for a hung `/mnt/ssd` |
| `SSD_USB_RESET_MAX` / `SSD_USB_RESET_WINDOW_SEC` | `3` / `900` | Soft resets per window (JMicron `152d:0583`) |
| `SSD_USB_HOST_PORT` | `0` | `0` = remembered port, then USB3 ports; `>0` = try this port first |
| `SSD_USB_PORT_SCAN_MAX` | `8` | Extra USB3 ports scanned per tick after the remembered one |
| `SSD_USB_PORT_FORGET_FAILS` | `2` | Bus dropout plus this many failed scans forgets the remembered port |
| `SSD_USB_PORT_ROTATE` | `true` | Rotate USB3 candidates per tick when no port is remembered |
| `SSD_USB_CYCLE_ON_HANG` | `true` | Power-cycle the port when the device enumerates but I/O hangs |
| `SSD_USB_STORAGE_REBIND` | `true` | Unbind/bind usb-storage before port power |
| `SSD_USB_XHCI_REBIND` | `false` | Force an xHCI PCI rebind (affects every USB3 device) |
| `SSD_USB_XHCI_AUTO_ON_DROPOUT` | `true` | Allow the xHCI rebind on a bus dropout |
| `SSD_USB_XHCI_RESET_MAX` / `_WINDOW_SEC` | `2` / `900` | xHCI rebinds per window |
| `SSD_HOTPLUG_DEBOUNCE_SEC` | `30` | Debounce after the SSD returns |
| `SSD_USB_RESET_REBOOT` | `false` | Reboot when the reset budget is exhausted (last resort) |
| `SSD_USB_AUTHORIZED_RESET` | `false` | USB `authorized` 0 → 1 cycle (risky on the JMS583) |
| `ENABLE_DOCKER_SSD` / `DOCKER_SSD_ROOT` | `false` / `/mnt/ssd/docker` | Docker data-root on the SSD; degraded mode falls back to the SD |
| `CONTAINERD_ON_SSD` / `CONTAINERD_SSD_ROOT` | `false` / `/mnt/ssd/containerd` | Experimental (JMicron USB risk) |
| `ENSURE_FSTAB_MAX_ATTEMPTS` | `15` | fstab repair retries (boot recovery uses 3) |
| `STACK_RECOVER_COOLDOWN_SEC` | `180` | Wait between automatic stack recoveries |
| `STACK_BOOT_GRACE_SEC` | `120` | No recovery right after boot |

Experimental SSD root: [SSD root](../how-to/ssd-root.md) and `scripts/mac/migrate-sd-boot-ssd-root.sh`.

## Backup

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_RESTIC` | `true` | |
| `POST_DEPLOY_RESTIC` | `false` | Deploy skips the full backup (the timer runs it); an empty repo still gets a first snapshot |
| `RESTIC_PASSWORD` | | Repository password |
| `RESTIC_REPOSITORY` | SSD path | Not offsite by itself |
| `RESTIC_IMAGE` | compose `tools` profile | Pinned `restic/restic` tag@digest (0.19.1), same version on Pi and Mac |
| `LOCAL_BACKUP_MAX_AGE_HOURS` | `26` | `0` disables the local snapshot age SLO |
| `DISK_PRUNE_PCT` / `DISK_PRUNE_FORCE_PCT` | `65` / `70` | SD root prune (`prune-sd-space.sh`); the force level ignores the 24 h cooldown |
| `MAC_BACKUP_DEST` | `~/Backups/pi-gateway` | `make backup-pull` destination |
| `MAC_BACKUP_KEEP_PREVIOUS` | `2` | Previous repositories retained after a successful automated `latest` drill; minimum 1 |
| `RESTIC_AUTO_DRILL` | `true` | `false` skips the automated restore and previous-generation pruning |
| `RESTIC_AUTO_DRILL_INTERVAL_SEC` | `2160000` | Minimum interval between automated drills (25 days) |
| `BACKUP_INCLUDE_DEVIN_SESSIONS` | `true` | Include the native Devin session database in the encrypted SQLite backup |
| `OFFSITE_BACKUP_MAX_AGE_DAYS` | `7` | `0` disables the check |
| `BACKUP_DRILL_MAX_AGE_DAYS` | `30` | Restore drill SLA (`make backup-restore-drill`); `0` off |
| `WEAK_BACKUP_OK` | unset | `yes` lets `make doctor` accept a stale offsite copy |
| `RESTIC_OFFSITE_ENABLED` | `false` | Copy the repo to B2/R2 after each backup |
| `RESTIC_OFFSITE_REPOSITORY` | | e.g. `s3:https://s3...backblazeb2.com/bucket/pi-gateway` |
| `RESTIC_OFFSITE_ACCESS_KEY_ID` / `_SECRET_ACCESS_KEY` | | S3-compatible credentials |

The SSD repository alone is not 3-2-1: run `make backup-pull`, `make backup-cron` and
`make backup-restore-drill`. See [ADR 004](../adr/004-backup-3321.md) and the
[SLO reference](slo.md).

## TLS

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_TLS` | `true` | Caddy HTTPS for `*.home` (certificates from `make tls-certs`) |
| `WEAK_TLS_OK` | unset | Required to run with `ENABLE_TLS=false` |

## NetAlertX (network inventory)

| Variable | Default | Description |
|----------|---------|-------------|
| `ENABLE_NETALERTX` | `true` | Container and setup |
| `NETALERTX_PORT` | `20211` | UI (reached through Caddy `devices.home`) |
| `NETALERTX_LISTEN_ADDR` | `172.17.0.1` | docker0 address for the host-network container; Caddy proxies via `host.docker.internal`. Avoid `0.0.0.0`. |
| `NETALERTX_SCAN_SUBNETS` | empty | ARP scan; empty means `LAN_SUBNET_CIDR` on `PI_INTERFACE` |
| `NETALERTX_PASSWORD` | `AGH_ADMIN_PASSWORD` | UI password |
| `NETALERTX_GID` | `1000` | Container PGID; must match the host user's group |
| `NETALERT_NOTIFY_VIA` | `openbot` | New-device alerts go through the outbox to Jarvis |

## Home data (Grafana, İBB air quality)

| Variable | Default | Description |
|----------|---------|-------------|
| `IBB_AQI_STATION_ID` | empty | İBB station UUID; empty picks the nearest station to `IBB_HOME_*` / `QUAKE_HOME_*` (mobile stations skipped) |
| `IBB_HOME_LAT` / `IBB_HOME_LON` | `QUAKE_HOME_*` | Location for the nearest-station search |
| `IBB_HKI_WARN` | `101` | Alert threshold (İBB sensitive groups / orange band); a failed scrape sends no alert |
| `NOTIFY_IBB_REPEAT_SEC` | `21600` | Repeat interval while the index stays bad (6 h) |
| `IBB_HTTP_TIMEOUT_SEC` | `20` | İBB API timeout |
