# Operations guide

Daily use, deploys, monitoring and the first steps when something breaks.

## Storage (hybrid, default)

Production layout: **SD card = boot + root**, **SSD = data** (`/mnt/ssd`). Installation:
[SSD install](../tutorials/ssd-install.md).

```bash
findmnt -n -o SOURCE /          # mmcblk0p2 (SD root)
findmnt -n -o SOURCE /mnt/ssd    # /dev/sdX1
readlink -f ~/pi-gateway/data    # /mnt/ssd/pi-gateway-data
docker info | grep "Docker Root Dir"   # /var/lib/docker, or /mnt/ssd/docker with ENABLE_DOCKER_SSD=true
grep '^root' /etc/containerd/config.toml   # /var/lib/containerd (CONTAINERD_ON_SSD=true → /mnt/ssd/containerd)
cat /var/lib/pi-gateway/state.json                 # written by export-gateway-state (health timer)
cat /var/lib/pi-gateway/metrics/pi_gateway.prom   # textfile metrics
```

Re-image the hybrid boot: `scripts/mac/restore-hybrid-boot.sh`. Experimental SSD
root: [SSD root](ssd-root.md).

### When the SSD drops

1. **Detect** — udev starts `pi-ssd-watch.service` on add and remove; the path unit
   watches the label; `ssd-health` (every 90 s) runs a write probe.
2. **Soft reset** — rate-limited JMicron USB recovery and remount
   ([JMicron fix](ssd-jmicron-fix.md)).
3. **Degraded** — `/run/pi-gateway/storage-degraded` is set, optional apps stop,
   Unbound + AdGuard keep serving from the SD card. The alert is queued on the SD card
   before anything is stopped.
4. **Restore** — once the disk is healthy: remount → data symlink → full stack (no
   reboot needed if the bus responds).
5. While degraded, deploys keep the core-DNS compose set and Restic skips backups
   (it never writes a temporary repository to the SD card).

Manual check: `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/ssd-health.sh`.
Incident procedures: [SSD incident runbook](ssd-incident-runbook.md).

### SSD SMART (wear)

`pi-gateway-ssd-smart.timer` (Sundays 04:30) runs `check-ssd-smart.sh` (needs
`smartmontools`; `setup-ssd-smart-timer.sh` installs it). Journal:
`journalctl -t pi-gateway-ssd-smart`. Wear ≥ 90 % or ≥ 10 reallocated sectors raise a
disk warning. Behind the JMicron bridge SMART is read with `-d sat` when `-d auto` is
empty; attributes the bridge does not expose show as `n/a` (the overall health result
still counts). USB link flaps (`152d:0583`) are not SMART wear.

Manual: `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/check-ssd-smart.sh`.

## Quick access from the Mac

| Command | Description |
|---------|-------------|
| `ssh pi` / `ssh pi-ts` | SSH over the LAN / over Tailscale (connections are multiplexed, see `~/.ssh/config`) |
| `pi-open`, `pi-logs`, `pi-status` | Open enabled panels. Without Dozzle or Gatus, the corresponding shortcut runs the log digest or status report over SSH. |
| `make test-remote` | Health check and smoke test on the Pi |
| `make help` | All main make targets |

Set up the shortcuts with `make pi-access`.

## Panels (`*.home`)

With `ENABLE_TLS=true` (default) every panel is HTTPS; HTTP requires `WEAK_TLS_OK=yes`.
Trust the local CA on the Mac with `make trust-ca`.

With `UNIFIED_LOGIN=true` (default) `AGH_ADMIN_USER` / `AGH_ADMIN_PASSWORD` is the
single login for Caddy basic auth and the service UIs; deploy syncs the Dozzle,
NetAlertX and Grafana passwords. With `UNIFIED_LOGIN=false` each service has its own
password in `.env`.

| URL | Service | Caddy auth | App login |
|-----|---------|------------|-----------|
| https://gateway.home (`panel.home`) | Glance + gateway widget | yes | — |
| https://status.home | Gatus (status, SLO) | yes | — |
| https://logs.home | Dozzle (`ENABLE_DOZZLE=true`) | yes | same |
| https://dns.home | AdGuard Home | yes | same |
| https://grafana.home | Grafana (`ENABLE_GRAFANA=true`) | yes | same |
| https://devices.home | NetAlertX (`ENABLE_NETALERTX=true`) | no (API loop) | same |

The Glance "Gateway Durumu" widget reads `public/state.json` (SSD, DNS latency, backup and
drill metrics). Panel structure: [Visibility](../explanation/visibility.md).

Remote access: use the tailnet-only HTTPS URL from `tailscale serve status`.
`/p/status/` redirects to Gatus on `:8444` by default. Ad filtering away from home needs Tailscale DNS
([Tailscale](tailscale.md)). On the Pi, Tailscale Serve forwards to Caddy's loopback
listener `127.0.0.1:8088` (no basic auth there; LAN `:80/:443` keep basic auth).

## Network inventory and modem

Run these on the Pi or ask Jarvis for the equivalent report:

```bash
pi-gateway-ops report modem
pi-gateway-ops report network
pi-gateway-ops report dns
```

The modem report reads the latest snapshot. It never opens a router session or
changes settings. A failed sync can coexist with a usable previous snapshot;
check both `systemctl show pi-gateway-modem-inventory.service -p Result` and the
reported age. The smoke test checks both, plus the timer. A panel value of
`0.0.0.0` for DNS2 is unset, not evidence about the actual DHCP offer.

To evaluate a NetAlertX retirement, leave both sources enabled for at least
seven days. Check the [paired observations](../explanation/visibility.md#inventory-comparison),
including periods with visitors, reconnects and short-lived devices. Investigate
unmatched sightings and gaps before switching. Confirm manual aliases have
been preserved, a modem-only notification reaches Jarvis, and the restored
inventory and `data/netalertx/db/app.db` both pass verification. Archive and
manual editing in the NetAlertX UI are not replaced by a read-only report.

For an approved trial, keep `LAN_WATCH_ENABLED=true` and
`MODEM_INVENTORY_ENABLED=true`, set `ENABLE_NETALERTX=false`, then use the
normal profile deployment. Verify panel removal, DNS coverage, the notification
timer and the network report. Keep the data directory and image. To roll back,
restore `ENABLE_NETALERTX=true`, reapply the profile and verify a fresh scan.
No comparison result switches profiles automatically.

## DNS rollout

1. Set the ZTE LAN/DHCP DNS1 to the Pi, leave DNS2 empty, renew leases.
2. On the Mac run `make mac-dns`, then `make dns-test`.
3. Turn off Android Private DNS, iOS Private Relay / Limit IP Address Tracking and the
   browsers' Secure DNS.
4. Devices with manual DNS (TV, console) get the Pi address only — no public resolver,
   no modem `.1`.
5. Wait for the rollout with `make rollout-dns-wait`; verify with `make audit-dns`.
6. `WARN`, `UNKNOWN` or `POSSIBLE_BYPASS` devices are DNS configuration problems on the
   device (or IPv6), not list problems; fix and re-run the audit.

On one Layer-2 network the ZTE H3600P cannot redirect `.1:53` to the Pi, so only devices
that use the Pi as resolver are provably protected; forcing every wired device onto the
Pi is not possible with this modem. `scripts/pi/modem-ctl.sh local-dns` sets the modem's
`LocalDNS` upstream to an ad-filtering public resolver (`94.140.14.14` / `94.140.15.15`,
rejecting private LAN IPs and exiting non-zero unless verified) as a safer fallback, though
it still does not enforce Pi custom rules, `mask.icloud.com`, `use-application-dns.net`,
or empty DDR (`_dns.resolver.arpa SVCB`). `ops-report.sh dns` shows `modem_connected_devices`
and `traffic_bypass_suspect_count` alongside verified coverage.

## Daily commands (Mac)

| Command | Description |
|---------|-------------|
| `make status` | Uptime, containers, health |
| `make dns-test` | Blocking and rewrite test |
| `make test-remote` | Health check + smoke test |
| `make audit-dns` / `make remediate-dns` | LAN DNS coverage (ARP vs query log) / with remediation steps |
| `make verify-data` | Hybrid SSD symlink check |
| `make backup-pull` / `make backup-cron` | Secondary Restic copy to the Mac / daily (`03:15`) |
| `make backup-restore-drill` | Restore the latest offsite snapshot into a temporary directory and verify |
| `make restore-check` | `restic check` of the Pi and Mac repositories |
| `make config-drift` | Rendered config hash, Mac vs Pi (bcrypt salt and trailing newlines normalized) |

## Deploy

```bash
make deploy                       # full: bootstrap, compose canary, post-deploy, smoke
make deploy-code                  # code only: rsync + post-deploy-code (daily changes)
DEPLOY_SKIP_PULL=true make deploy # full without image pulls
make releases                     # snapshots kept on the Pi
make rollback                     # restore the snapshot taken before the last deploy (RELEASE=<name> for older)
```

| Mode | Runs | Skips |
|------|------|-------|
| `full` | secrets → render → validate → snapshot → rsync → bootstrap → canary compose → post-deploy → smoke | — |
| `code` | secrets → render → validate → snapshot → rsync → `post-deploy-code` → smoke | bootstrap and full-stack upgrades |

`post-deploy-code`: privileged scripts and units, AdGuard DNS/filters, IPv6 ULA/RDNSS,
`fix-config-perms`, SSD SMART timer and read-only OpenBot fleet verification.
Neither deployment mode provisions agents or rewrites operator-managed routines.

Deploys refuse uncommitted changes (`ALLOW_DIRTY_DEPLOY=1` overrides) and record the
commit in `/var/lib/pi-gateway/deployed-version`. The rsync filter
(`scripts/lib/deploy-rsync.filter`) never touches `.env`, `data/`, rendered configs or
`user-rules.local.txt`. Both deploy modes and `make sync-configs` use a separate
environment merge after staging the rendered files. Missing, empty and placeholder
values do not clear preserved Pi credentials. Explicit nonempty replacements
still take effect; review them before rollout. If a deploy fails, `make verify-data`
checks the data symlink.

## Security defaults

- **UFW:** `caddy-only` — admin panels only through `*.home` (80/443) and Tailscale.
  Rules are reconciled without a gap (`ufw-reconcile.py`); re-apply with `make firewall`.
  IPv6 DNS is allowed only from the LAN /64 (`pi-gateway-dns6-firewall.timer`).
  LAN `:853` (DoT) and `:22000` (Syncthing) are rejected so clients fail fast.
- **Secrets:** `.env` mode 0600, not in git; the Restic password is in `.env` (the
  ciphertext alone cannot be opened).
- **SSH:** keys only (`/etc/ssh/sshd_config.d/00-pi-gateway-ssh.conf`), no X11 forwarding.
- **Agents:** OpenBot runs sandboxed; privileged work only through `pi-gateway-ops`.
- **Metrics:** VictoriaMetrics on `127.0.0.1:9090`. Alerts come only from the health
  checks via `notify.sh` (outbox → Jarvis); Gatus sends none.

Lost SSH key: use HDMI/console or the SD card's `userconf`, then
`sudo rm /etc/ssh/sshd_config.d/00-pi-gateway-ssh.conf && sudo systemctl reload ssh`.

## After a reboot

1. Wait 2–3 minutes (AdGuard loads its filters).
2. `make dns-test` or `dig google.com @PI_STATIC_IP`.
3. `pi-gateway-recover-ro.service` repairs a read-only root and recovers the stack.

## DNS not working

1. `docker ps` — are `adguard` and `unbound` up?
2. `journalctl -t pi-gateway-health -n 20`.
3. `bash ~/pi-gateway/scripts/pi/configure-adguard.sh`.
4. The Mac and the router's primary DNS must point at the Pi.

If Docker or the SSD is gone, the host fallback proxy answers on `:53` within seconds
(`systemctl status pi-gateway-dns-fallback`).

## Disk full

SD = OS + containerd image store (Docker 29+); SSD = app data (+ Docker data-root with
`ENABLE_DOCKER_SSD=true`). Do not set `CONTAINERD_ON_SSD=true` behind the JMicron bridge
(overlay corruption risk).

```bash
df -h / /mnt/ssd
docker info | grep "Docker Root Dir"
```

Above 65 % SD use the health check runs `prune-sd-space.sh` (apt, journal, unused
images while containerd is on the SD card); above 70 % it ignores the 24 h cooldown.
Restic `forget --prune` runs daily.

`make test` does not generate Python bytecode in the checkout. Release snapshot
staging is removed if the copy fails; published rollback snapshots are not
pruned by this cleanup. Files under `backups/` outside the scheduled
configuration snapshots may be manual recovery points, not disposable caches.

## Gateway state

The health timer writes:

- `/var/lib/pi-gateway/state.json` — full JSON (`make status`)
- `/var/lib/pi-gateway/public/state.json` — read-only summary served by `gateway-state`
  (no modem inventory)
- `/var/lib/pi-gateway/metrics/pi_gateway*.prom` — gateway, AdGuard and İBB metrics

SLO push heartbeats go to Gatus external endpoints ([SLO](../reference/slo.md)).

## Backups (3-2-1)

1. Restic on the SSD (encrypted, pinned `restic/restic` 0.19.1), daily
   (`pi-gateway-backup.timer` → `backup.sh` → `restic-backup.sh`), run as `PI_USER`.
2. Config snapshot by the same timer in `~/pi-gateway/backups/<stamp>/` (compose +
   config + env key names; no secrets, no certificates, no runtime `AdGuardHome.yaml`).
3. Mac secondary copy with `make backup-pull` (daily `03:15` via `make backup-cron`);
   it runs `restic check` with the pinned image or native Restic and records
   the actual snapshot timestamp separately from the transfer time.
4. Optional true offsite (different physical location) B2/R2 copy with `RESTIC_OFFSITE_ENABLED=true`.
5. Monthly `make backup-restore-drill`. If the Pi cannot record a successful
   drill, the command fails and the pull keeps earlier generations. A local
   failure marker forces a retry on the next automated pull, even within the
   normal 25-day interval.

## Manual OpenBot maintenance helpers (Pi)

These scripts are invoked manually by the operator rather than by a systemd timer:

- `scripts/pi/openbot-safe-restart.sh` — restart `openbot.service` cleanly and wait for local API readiness.
- `scripts/pi/repair-devin-sessions.sh` — archive a corrupted Devin `sessions.db` only after all Devin/OpenBot writers have stopped.
- `scripts/pi/setup-openbot-tavily.sh` — provision or update the Tavily search API environment file outside the Git repository.

Health SLOs: `local-backup-failed` / `local-backup-stale` (26 h), offsite age, drill age;
a failed `pi-gateway-backup.service` is an SLO failure. A failed drill sets
`/var/lib/pi-gateway/last-backup-restore-drill-failure` and
`pi_gateway_backup_restore_drill_failed=1`.

Deploys do not repair the backup repository. A failed backup reports its exit
status without repair or retention. Diagnose repository failures separately
according to [Restore](restore.md).

## NetAlertX maintenance

An integrity check failure can also mean a lock, unreadable file or storage
failure. The access helper leaves `app.db` and journal files in place and
returns an error instead of starting a new empty database. A recent SQLite
malformation log is an alert, not permission to stop the service or move its
history. Check storage and access first, then verify a staged backup before
planning recovery.

NetAlertX uses the pinned image's own cleanup script. A compatibility wrapper
supplies the missing application-event retention limit without loading the
Workflows plugin. The maintained limits do not enable automatic deletion of
device records. Before the first maintenance run after upgrading, verify a
SQLite backup and review existing event and history retention settings. Check
`Cleanup complete` in the verbose plugin log over two scheduled runs; HTTP
health alone cannot verify maintenance.

## Image security review

Run `bash scripts/mac/scan-arm64-images.sh <existing-private-report-directory>`
before an image rollout and repeat periodically on the operator workstation or
in CI. It checks ARM64 digest pins and produces a CycloneDX SBOM and a separate
high/critical advisory report. Review applicable fixes without automatically
changing or restarting a production service. Reports are written outside the
repository when the specified directory is outside it.

## Notifications

`NOTIFY_BACKEND=openbot`: alerts are written to the SD outbox
(`/var/lib/pi-gateway/notify/outbox`). `pi-gateway-notify-outbox.timer` retries
until delivery or expiry. Inventory events wait for this two-minute timer so
the two sources can share a Jarvis turn. Other alerts still attempt immediate
delivery. With `OPENBOT_ALERT_MODE=routine`,
alerts appear in Jarvis's **Heimdall olayları** routine thread instead of
as user messages. The routine must stay paused: that disables the calendar,
not the Local Scripts API.

For an existing installation, take a verified SQLite backup, stop OpenBot
during an authorized maintenance window and run `sync-fleet-routines.py
--apply-alert` as the OpenBot service user with `OPENBOT_FLEET_SYNC_APPLY=1`.
Start OpenBot, verify the paused routine is exposed via Local Scripts, then
set `OPENBOT_ALERT_MODE=routine` in the Pi's `.env`. Check the routine run
and outbox after an intentional test. OpenBot's server completion does not
confirm that a handset showed a banner.

| Source | Sends |
|--------|-------|
| `pi-gateway-health.timer` (5 min) | Core health failures, disk/inode ≥ 80 %, low RAM, SD and monitoring warnings (on state change, debounced) |
| `restic-backup` | Failures only (`NOTIFY_BACKUP_OK=false`) |
| Health / SSD hotplug | Recovery after a real outage |
| `pi-gateway-quake.timer` (60 s) | AFAD + Kandilli earthquakes (de-duplicated; not an early-warning system) |
| `pi-gateway-ibb.timer` (30 min) | İBB air-quality index ≥ `IBB_HKI_WARN`, once more when it recovers |
| `pi-fleet-watchdog.timer` | Temperature, OOM, throttling, failed OpenBot routines |

Earthquakes are reported after publication (source delay + ≤ 60 s poll); the first run
only records history. Thresholds and location: `QUAKE_*` in `.env.example`.

### OpenBot fleet

The operator owns every model, fallback, workspace and routine. The gateway
only depends on the Jarvis automation integration and a dedicated paused
Heimdall routine. A provider error is not permission to change agent settings.
See the [optional templates](../../config/openbot/ROUTINES.md).

`pi-gateway-ops report adguard` returns the panel link, a DNS answer check and
the systemd configuration status, never the login secret. `pi-gateway-ops report turns`
counts turns by state over seven days without reading message contents.
The watchdog writes its heartbeat under `/var/lib/pi-gateway`, not to agent workspaces.

The [optional OpenBot v0.89.0 source patch](../../config/openbot/devin-stall-v0.89.0.patch)
changes only the Devin ACP silence limit from five to fifteen minutes. This is
not a total task deadline. It can extend a genuine stall by ten minutes.
Gateway deploy does not build or install OpenBot. Validate the patch against
the exact upstream tag, test a quiet six-minute turn, cancellation, a genuine
stall and queue release in a separate build before considering a server change.
Do not edit the installed binary. Re-evaluate on every upstream update.

- **Sandbox:** `openbot.service.d/50-pi-gateway-sandbox.conf` — no new privileges, no
  Docker socket, repository and `.env` hidden, gateway state read-only.
  This profile is for **unmanaged** Hermes only. The service sees an empty,
  read-only user systemd tree, not the host's unit files or user bus. Before
  installing a separate Hermes service, stop and review ownership and profile
  binding first. The installer refuses known unit files, not future or transient
  registrations. It does not restart OpenBot. In a planned window, verify that
  no work is active, activate the drop-in, check the automation API and separately
  verify ACP `initialize`. If activation fails, restore the saved drop-in,
  reload systemd and restart only OpenBot; never roll back the user database.
- **Resources:** Native OpenBot setup provides `openbot.service.d/pi-gateway.conf`
  (`MemoryHigh=2300M`, `MemoryMax=2600M`, `MemorySwapMax=768M`, `OOMScoreAdjust=300`).
  Gateway updates report a missing or different drop-in without replacing it,
  clearing operator overrides or changing live memory limits. Check effective
  values with `systemctl show openbot.service -p MemoryHigh -p MemoryMax -p MemorySwapMax`.
- **Hermes low-RAM profile:** `scripts/pi/tune-hermes-memory.sh` (`--check` for
  drift verification) pins unmanaged Hermes on 4 GiB Pi to
  `runtime.malloc_arena_max=2`, `max_concurrent_sessions=2`,
  `max_live_sessions=3`, `gateway.unmanaged_idle_exit_seconds=180`,
  `kanban.max_in_progress=1`, `kanban.review_dispatch=false`,
  `code_execution.max_session_kernels=2`,
  `code_execution.kernel_idle_timeout=300`, `lsp.idle_timeout=180.0`,
  `terminal.container_memory=1024`, `browser.inactivity_timeout=60`, and
  `updates.check=false`.
- **Shared memory:** compare `fleet/shared` with `OpenBot/Shared` and restore both
  in isolation. Do not merge by modification time or truncate open tasks.
  For documents present in both directories, `verify-openbot-fleet.sh` requires
  both names to resolve to the same file inside one of the two directories.
  Archive stale copies before linking them to the current writer's file. Restore
  `openbot-fleet` as `fleet` and `openbot-user` as `OpenBot` under the same native
  root before checking relative links. Do not follow absolute links into the live
  system during an offline drill. If an editor replaces a link, compare both
  documents again; never repair the split by overwriting a newer version.
- **Deploy:** both deploy hooks verify the integration without writing agent
  files. Rollback refuses legacy hooks that would reinstall templates. Use
  `setup-openbot-fleet.sh --export NEW_DIRECTORY` to preview templates only.
- **Recovery:** only services stopped by storage recovery are eligible for
  automatic start. A running service is not restarted. Inspect the post-recovery
  unit and backup result if `/run/pi-gateway/openbot-resume` persists.

| Command | Description |
|---------|-------------|
| `sudo openbot status` | Server, memory and connection state |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/verify-openbot-fleet.sh` | Read-only Jarvis and Heimdall checks, not a model call |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/heal-openbot-fleet.sh` | Compatibility alias for the read-only check |
| `pi-gateway-ops snapshot` / `pi-gateway-ops brief` | Read-only system snapshot / snapshot + 7-day trend + fleet summary |
| `make notify-test` | Live alert through the outbox to Jarvis |

## Accounts and passwords

- Restic runs as `PI_USER` with `REMOTE_DIR=~/pi-gateway`, never as root. Verify with
  `systemctl cat pi-gateway-backup.service | grep -E 'User=|REMOTE_DIR'`.
- A locked Pi OS login is recovered from the console or by mounting the SD card on the
  Mac (`userconf` / raspi-config); SSH keys live in `~/.ssh/authorized_keys`.

## USB SSD power

- Prefer a direct USB3 (blue) port and a solid 5 V ≥ 3 A supply.
- On undervoltage or disconnects use a powered USB 3.x or 480 Mbps hub, never a
  12 Mbps full-speed hub.
- Check with `lsusb -t` (the SSD must show `480M` or `5000M`) and
  `vcgencmd get_throttled` (`0x0` is ideal).

## Related

- [Environment reference](../reference/environment.md)
- [Security model](../explanation/security.md)
- [Restore](restore.md)
- `config/tailscale/acl.hujson.example` — Tailscale ACL template
