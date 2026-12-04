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
| `pi-open`, `pi-logs`, `pi-status` | Open `gateway.home`, `logs.home`, `status.home` |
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
| https://logs.home | Dozzle | yes | same |
| https://dns.home | AdGuard Home | yes | same |
| https://grafana.home | Grafana | yes | same |
| https://devices.home | NetAlertX | no (API loop) | same |

The Glance "Gateway Durumu" widget reads `state.json` (SSD, DNS latency, backup and
drill metrics). Panel structure: [Visibility](../explanation/visibility.md).

Remote access: with Tailscale connected, panels are at `http://100.x/p/…` (MagicDNS not
required). Ad filtering away from home needs Tailscale DNS
([Tailscale](tailscale.md)). On the Pi, Tailscale Serve forwards to Caddy's loopback
listener `127.0.0.1:8088` (no basic auth there; LAN `:80/:443` keep basic auth).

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
Pi is not possible with this modem.

## Daily commands (Mac)

| Command | Description |
|---------|-------------|
| `make status` | Uptime, containers, health |
| `make dns-test` | Blocking and rewrite test |
| `make test-remote` | Health check + smoke test |
| `make audit-dns` / `make remediate-dns` | LAN DNS coverage (ARP vs query log) / with remediation steps |
| `make verify-data` | Hybrid SSD symlink check |
| `make backup-pull` / `make backup-cron` | Offsite copy to the Mac / weekly (Sunday 03:00) |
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
`fix-config-perms`, SSD SMART timer, OpenBot fleet sync and
verify/heal.

Deploys refuse uncommitted changes (`ALLOW_DIRTY_DEPLOY=1` overrides) and record the
commit in `/var/lib/pi-gateway/deployed-version`. The rsync filter
(`scripts/lib/deploy-rsync.filter`) never touches `.env`, `data/`, rendered configs or
`user-rules.local.txt`. If a deploy fails, `make verify-data` checks the data symlink.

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
3. Mac copy with `make backup-pull` (weekly cron recommended); it runs `restic check`
   with the same image.
4. Optional B2/R2 copy with `RESTIC_OFFSITE_ENABLED=true`.
5. Monthly `make backup-restore-drill`.

Health SLOs: `local-backup-failed` / `local-backup-stale` (26 h), offsite age, drill age;
a failed `pi-gateway-backup.service` is an SLO failure. A failed drill sets
`/var/lib/pi-gateway/last-backup-restore-drill-failure` and
`pi_gateway_backup_restore_drill_failed=1`.

Deploys do not repair the backup repository. A failed backup reports its exit
status without repair or retention. Diagnose repository failures separately
according to [Restore](restore.md).

## NetAlertX maintenance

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
until OpenBot completes the delivery. With `OPENBOT_ALERT_MODE=routine`,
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

### OpenBot fleet (Jarvis + five Gemini agents)

All system chat and alerts go through the native `openbot.service`.

- **Jarvis** (`hermes`, `zai:glm-5.3`; fallbacks `hermes/zai:glm-5-turbo` →
  `antigravity/gemini-4-hydrogen`): receives every host alert; diagnoses and repairs through
  `pi-gateway-ops` (`status`, `snapshot`, `brief`, `report dns|ssd|backup`, `logs`,
  `journal`, `restart`, `recover-stack`, `recover confirm`, `health-check`).
- **Fleet agents** (`hermes` z.ai Coding Plan + `antigravity` `gemini-4-hydrogen`, cross-provider fallback): Falcon (news,
  07:30 / 19:00), Spider (career, 07:45), Ultron (culture monographs as PDF, Tue 20:30 /
  Sat 18:00, `render-ultron-pdf.sh`), Cipher (English practice, 13:00), Iron (chief of
  staff, 08:15 / 21:45 / Sunday 20:00). Jarvis's own routine: 08:00 system summary.
- **Sandbox:** `openbot.service.d/50-pi-gateway-sandbox.conf` — no new privileges, no
  Docker socket, repository and `.env` hidden, gateway state read-only.
- **Resources:** `openbot.service.d/pi-gateway.conf` (`MemoryHigh=1800M`,
  `MemoryMax=2200M`, `MemorySwapMax=1024M`, `OOMScoreAdjust=300`) so DNS always wins.
- **Shared memory:** `fleet/shared/user_profile.md` (Pi only) + `fleet-shared-rotate.sh`.
- **Secrets:** z.ai and Tavily keys in `/mnt/ssd/openbot/{zai,tavily}.env` (0600,
  included encrypted in Restic, never in the repo).
- **Prompts and skills:** `make deploy-code` runs `setup-openbot-fleet.sh --files-only`
  (renders `__REMOTE_DIR__` and `__OWNER_NAME__`); routines are kept in sync by
  `sync-fleet-routines.py`.

| Command | Description |
|---------|-------------|
| `sudo openbot status` | Server, memory and connection state |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/verify-openbot-fleet.sh` | Six agents, ten routines, backup models, runtimes, skills |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/heal-openbot-fleet.sh` | Runtime and fleet repair (`OPENBOT_HEAL_PROBE_AGENTS=true` adds a Falcon smoke test) |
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
