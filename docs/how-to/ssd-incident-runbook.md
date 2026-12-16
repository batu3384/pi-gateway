# SSD incident runbook

What to do when the gateway is degraded or the SSD misbehaves.

## Quick diagnosis

```bash
# on the Pi
cat /var/lib/pi-gateway/state.json
cat /run/pi-gateway/storage-degraded 2>/dev/null && echo DEGRADED || echo OK
mountpoint /mnt/ssd && df -h /mnt/ssd
docker info --format '{{.DockerRootDir}}'
```

| Symptom | Likely state |
|---------|--------------|
| `storage_degraded: 1` | SSD missing or stale — core-DNS mode |
| `ssd_mount_healthy: 0` | Not mounted, or the write probe fails |
| `docker_root_on_ssd: 0` | Docker still on the SD card, or the SSD restore is incomplete |
| `containerd_on_ssd: 1` | Experimental — overlay corruption risk behind JMicron; the default is 0 (SD) |
| DNS works, panels do not | Expected in degraded mode |

## Degraded mode (automatic)

When the SSD is lost the stack keeps running with Unbound, AdGuard, Glance and Caddy.
Application data is never written to the SD card instead. The alert is queued on the SD
card before services are stopped, so it is delivered once OpenBot is reachable again.

Do not:

- run `docker compose up` for the full stack (it would create data on the SD card);
- force-start services that need the SSD while it is absent.

Do:

1. Check the SSD cable and power.
2. `mountpoint /mnt/ssd` — if it is not mounted, fix the hardware first.
3. Recovery is automatic (`ssd-hotplug-handler.sh` or `recover-readonly-root.sh`).
4. Manual: `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/recover-readonly-root.sh`
   (Jarvis can run the same through `pi-gateway-ops recover confirm`).

## SSD is back but the gateway stays degraded

```bash
# the SSD must be healthy and the Docker SSD root OK
bash ~/pi-gateway/scripts/pi/recover-readonly-root.sh
```

`clear_storage_degraded` only clears the flag when `ssd_mount_healthy` **and**
`docker_ssd_root_ok` hold.

## ext4 journal / htree errors (after JMicron I/O errors)

Kernel log: `JBD2 Invalid checksum`, `journal recovery failed`, `htree_dirblock_to_tree`,
`Buffer I/O error on dev sdX`.

```bash
# check
REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/ssd-fsck.sh --check
# planned repair (~2–3 minutes without DNS from the SSD stack; the host fallback answers)
REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/ssd-fsck.sh --run
```

An AdGuard bbolt panic (`sessions.db` / `stats.db`) is repaired by
`repair-adguard-bbolt.sh`; the health check tries it automatically.

### fsck safety contract

Order: **backup → stable USB/SSD → offline fsck → mount → stack restore →
health/smoke**. `pi-ssd-health.service` calls the root-owned copy
`/usr/local/lib/pi-gateway/scripts/pi/ssd-fsck.sh`; after a deploy both copies must match:

```bash
sha256sum ~/pi-gateway/scripts/pi/ssd-fsck.sh /usr/local/lib/pi-gateway/scripts/pi/ssd-fsck.sh
```

`ssd-fsck-state.json` stores the last successful fsck; `--check` only evaluates kernel
messages after that time so old boot entries do not trigger again. fsck holds a `flock`;
a stale lock file without a running fsck does not block.

The USB reset and remount helpers share an operations lock with fsck.
Backups use a separate maintenance lock shared with fsck so a stuck backup
cannot prevent USB recovery. The `.operations` and `.maintenance` directories
are persistent lock targets, not signs of a running process. Never remove
them while the system is running. Check that the old `ssd-usb-reset.lock`
directory is absent before switching versions. Do not mix old and new workers.

`/var/lib/pi-gateway/ssd-fsck-state.json.hold` means the offline check has
not completed with a verified remount. The health and hotplug workers defer
automatic recovery. Inspect the fsck exit code, kernel logs, expected UUID,
mounted filesystems and backup before any intervention. A reboot-required
result is not a successful recovery. Only clear the empty hold directory
after independent operator verification. This marker does not override fstab.

If consecutive passes keep finding new inode/directory checksum errors or USB/I/O
errors, stop running `-y` passes. Take the SSD out of write traffic, verify the backup,
and replace power, cable, bridge or port and run SMART / media tests before repairing
again.

## Commands (Mac)

| Command | Description |
|---------|-------------|
| `make status` | Pi summary |
| `make test-remote` | Health check + smoke test |
| `make recover-stack` | Trigger a stack recovery remotely |
| `make chaos-drill` | Storage state-machine dry run on the Pi |

## Live chaos drill (rare)

```bash
ssh pi 'CHAOS_DRY_RUN=false CHAOS_CONFIRM=yes REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/chaos-storage-drill.sh'
```

With a healthy SSD it simulates the degraded flag → core-DNS mode → DNS test → full
recovery. Panels are unavailable for a few minutes; DNS keeps working.

## Related files

- `scripts/lib/stack-health.sh` — state flags
- `scripts/pi/recover-readonly-root.sh` — main recovery
- `scripts/pi/ssd-hotplug-handler.sh` — hotplug
- `scripts/pi/recover-compose-up.sh` — compose modes
