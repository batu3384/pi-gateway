# Operations Guide

Pi Gateway homelab — daily use, deploy, and troubleshooting.

## Storage (hybrid — default)

Production: **SD = boot + root**, **SSD = data** (`/mnt/ssd`). Details: `docs/tutorials/ssd-install.md`.

```bash
findmnt -n -o SOURCE /          # mmcblk0p2 (SD root)
findmnt -n -o SOURCE /mnt/ssd    # /dev/sda1
readlink -f ~/pi-gateway/data    # /mnt/ssd/pi-gateway-data
docker info | grep "Docker Root Dir"   # /var/lib/docker (default) or /mnt/ssd/docker (ENABLE_DOCKER_SSD=true)
grep '^root' /etc/containerd/config.toml   # /var/lib/containerd (default); CONTAINERD_ON_SSD=true → /mnt/ssd/containerd
cat /var/lib/pi-gateway/state.json     # export-gateway-state (health timer)
cat /var/lib/pi-gateway/metrics/pi_gateway.prom   # Prometheus textfile
cat /var/lib/pi-gateway/metrics/pi_gateway_adguard.prom
```

SSD image / hybrid boot: `scripts/mac/restore-hybrid-boot.sh`  
Experimental ssd-root: `docs/how-to/ssd-root.md`

### SSD dropped — what happens

1. **Detect** — udev (`SYSTEMD_WANTS=pi-ssd-watch.service`) + `PathChanged` on by-label, or health timer (`ssd-health` write-probe).
2. **Soft-reset** — JMicron USB authorize cycle / remount (rate-limited). See `docs/how-to/ssd-jmicron-fix.md`.
3. **Degraded** — flag `/run/pi-gateway/storage-degraded`; optional apps stop; Unbound+AdGuard (core-dns) on SD.
4. **Restore** — disk healthy again → remount → symlink → full stack (no reboot required if bus responds).
5. **Deploy / restic** — while degraded: compose stays core-dns; restic **skips** (no ephemeral SSD-repo lie).

Manual trigger: `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/ssd-health.sh`

### SSD SMART (wear)

Weekly timer `pi-gateway-ssd-smart.timer` (Sun 04:30) → `check-ssd-smart.sh`. Needs `smartmontools` (`setup-ssd-smart-timer.sh` installs). Journal: `journalctl -t pi-gateway-ssd-smart`. Wear ≥90% or realloc ≥10 → `notify_disk_warn`. JMicron USB: SMART via `-d sat` if `-d auto` empty; wear/realloc ATA kolon parse (USB köprü attribute vermezse `n/a` — health PASSED yine geçerli). Hardware flap (`152d:0583`) ≠ SMART wear — enclosure still ops decision (`docs/how-to/ssd-jmicron-fix.md`).

Manual: `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/check-ssd-smart.sh`

## Quick access (Mac)

| Command | Description |
|---------|-------------|
| `ssh pi` | SSH to Pi over LAN |
| `ssh pi-ts` | SSH to Pi over Tailscale |
| `pi-open` | Open `https://gateway.home` in browser (`http://` if TLS off) |
| `pi-logs` | `https://logs.home` |
| `pi-status` | `https://status.home` |
| `make test-remote` | Health check + smoke test on the Pi |

Setup: `make pi-access`

## Panels (`*.home`)

Visibility stack (Path B): `docs/explanation/visibility.md` — Grafana, VictoriaMetrics, Glance widget, Gatus.

With `ENABLE_TLS=true` (default), all panels use **HTTPS** (`https://*.home`). HTTP only with `WEAK_TLS_OK=yes`.

### Unified login (`UNIFIED_LOGIN=true`, default)

`AGH_ADMIN_USER` + `AGH_ADMIN_PASSWORD` = **tek sifre** Caddy ve servis GUI'leri icin. Deploy `sync-service-passwords` ile Dozzle, NetAlertX ve Grafana sifrelerini esitler.

Caddy basic_auth her yerde `AGH_ADMIN_USER`.

| URL | Service | Caddy | App (unified) |
|-----|---------|-------|---------------|
| https://gateway.home | Glance + gateway widget | `AGH_ADMIN_*` | — |
| https://panel.home | Glance (alias) | same | — |
| https://status.home | Gatus | same | — |
| https://logs.home | Dozzle | same | same |
| https://dns.home | AdGuard | same | `AGH_ADMIN_*` |
| https://grafana.home | Grafana | same | `AGH_ADMIN_*` |
| https://devices.home | NetAlertX | — (API dongusu) | `AGH_ADMIN_*` |

Glance **Gateway durumu** widget: `state.json` (SSD, DNS gecikmesi, yedek, drill metrikleri).

`UNIFIED_LOGIN=false` ise eski dual-login: her servis icin ayri `.env` sifresi.

Status & SLO page: `https://status.home` (after Caddy auth).

Mac HTTPS cert warning: `make trust-ca`.

Remote access (telefon): Tailscale **Connected** — paneller `http://100.x/p/…` (MagicDNS şart değil). **Filtre ev dışı:** Use Tailscale DNS + admin global NS=`100.x` + Override (`docs/how-to/tailscale.md`). Private DNS / iCloud Relay / Chrome Secure DNS kapalı. Pi: `setup-caddy-lan-ip` / Tailscale Serve → `127.0.0.1:8088` (yalnız loopback authless vhost; LAN `:80/:443` Basic Auth korunur).

## DNS rollout

1. ZTE LAN/DHCP DNS1’i Pi IP’ye ayarla; DNS2’yi boş bırak; lease’i yenile.
2. Mac’te `make mac-dns`, sonra `make dns-test` çalıştır.
3. Android’de Private DNS’i, iOS’ta Private Relay/Limit IP Tracking’i, tarayıcıda Secure DNS’i kapat.
4. TV/konsol manuel DNS kullanıyorsa Pi IP’sini yaz; public resolver veya modem `.1` ekleme.
5. Yayılımı `make rollout-dns-wait` ile bekle; sonucu `make audit-dns` ile doğrula.
6. `WARN`, `UNKNOWN` veya `POSSIBLE_BYPASS` cihazları reklam listesi sorunu sayma; cihaz DNS/IPv6 ayarını düzelt, sonra auditi tekrarla.

ZTE H3600P aynı Layer-2 ağda modem `.1:53` erişimini Pi’ye göndermez. Bu nedenle yalnız Pi DNS kullanan cihazlar kanıtlı korunur; tüm kablolu cihazları Pi’ye zorlamak mevcut ZTE + Pi donanımıyla mümkün değildir.

## Daily commands (Mac)

| Command | Description |
|---------|-------------|
| `make status` | Pi uptime, docker, health |
| `make dns-test` | DNS block + rewrite test |
| `make test-remote` | health + smoke (16+ checks) |
| `make audit-dns` | LAN DNS kapsam auditi (ARP vs query log) |
| `make remediate-dns` | Kapsam audit + bypass cihaz/modem remediation adımları |
| `make verify-data` | Hybrid SSD symlink validation |
| USB SSD power | Direct USB3 + ≥3A PSU; if drops use powered **480M+** hub (not 12M Full-Speed) |
| `make backup-pull` | Restic + config offsite copy |
| `make backup-cron` | Weekly backup-pull (Sunday 03:00) |
| `make backup-restore-drill` | Restore latest offsite snapshot to temp + verify |
| `make config-drift` | Rendered config hash Mac vs Pi |
| `make restore-check` | `restic check` Pi + Mac offsite |

`make config-drift` generated bcrypt salt and trailing newline farklarını normalize eder; gerçek config değişikliği yine `DRIFT` olarak kalır.

## Deploy

```bash
# Full: bootstrap + compose canary + post-deploy + smoke (~dakikalar)
make deploy

# Code: rsync + privileged + OpenBot/notify (günlük script/metin)
make deploy-code   # alias: make deploy-code

# Full ama imaj pull yok
DEPLOY_SKIP_PULL=true make deploy

# Code + smoke
DEPLOY_SMOKE=true make deploy-code
```

| Mode | Ne yapar | Ne atlar |
|------|----------|----------|
| `full` (default) | validate → rsync → bootstrap → canary → post-deploy → smoke | — |
| `code` | validate → rsync → `post-deploy-code` | bootstrap, compose recreate, UFW/CrowdSec |

`post-deploy-code`: privileged scripts, DNS perf, AdGuard DNS/filters, IPv6 ULA/RDNSS, `fix-config-perms`, SSD SMART timer, `restic-repair`, OpenBot fleet verify/heal.

Order (full): pre-check → rsync (excluding data) → bootstrap → docker compose → post-deploy → smoke test.

If deploy fails: run `make verify-data` to check `data/` symlink; `data/` must never be deleted by rsync.

## Security (defaults)

- **UFW:** `caddy-only` — admin panels only via `*.home` (ports 80/443)
- **Passwords:** per-service (`.env`, not in git). `.env` mode 600. Restic şifresi `.env` içinde (aynı disk; ciphertext tek başına açılmaz)
- **SSH:** key-only (`/etc/ssh/sshd_config.d/00-pi-gateway-ssh.conf`, sshd first-wins vs cloud-init). `pi` sudo parola ister; ilk bootstrap/post-deploy SSH PTY ile çalışır.
- **VictoriaMetrics:** Grafana PromQL uyumlu metrik deposu (`127.0.0.1:9090`). Uyarı = yalnız `health-check` + `notify.sh` (Gatus bildirim göndermez — tek kanal: outbox → OpenBot Jarvis).
- **Tailscale:** UFW `tailscale0` `22/80/443/8088` TCP + `:53` UDP+TCP (AdGuard). ACL `group:owners` / `tag:owner-device`. WAN `:53` kapalı; LAN `:853` (DoT) ve `:22000` (Syncthing) `REJECT` ile 15s istemci beklemesi ve UFW log fırtınası önlenir.

SSH şifre geri (key kaybı): Pi HDMI/konsol veya SD `userconf`; sonra `sudo rm /etc/ssh/sshd_config.d/00-pi-gateway-ssh.conf && sudo systemctl reload ssh`

Reapply firewall (Pi):

```bash
ssh -tt pi 'REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/setup-firewall.sh'
```

## After Pi reboot

1. Wait 2–3 minutes (AdGuard filter loading)
2. `make dns-test` or `dig google.com @PI_STATIC_IP`
3. `pi-gateway-recover-ro.service` attempts root and stack recovery

## DNS not working

1. `docker ps` → are `adguard`, `unbound` healthy?
2. `journalctl -t pi-gateway-health -n 20`
3. `bash ~/pi-gateway/scripts/pi/configure-adguard.sh`
4. Mac DNS: Pi IP; router primary DNS should be Pi

## Disk full

In hybrid mode: **SD** = OS + containerd image store (Docker 29+); **SSD** = app data + Docker `data-root` when `ENABLE_DOCKER_SSD=true`. Do not set `CONTAINERD_ON_SSD=true` on JMicron USB — overlay segfault risk (homepage).

```bash
df -h / /mnt/ssd
docker info | grep "Docker Root Dir"
```

`prune-sd-space.sh` (health ≥65%): apt/journal; unused Docker image prune when **containerd is on SD** (Docker 29+ overlayfs snapshotter). Docker `data-root` on SSD does **not** skip this — layers still live in `/var/lib/containerd`. Skip image prune only if containerd root is already on `/mnt/ssd/*` or storage is degraded.

`docker system prune` (careful). Restic `forget --prune` runs daily.

## Gateway state (observability)

Health timer writes:

- `/var/lib/pi-gateway/state.json` — human JSON (`make status`)
- `/var/lib/pi-gateway/public/state.json` — `gateway-state` nginx tarafından yansıtılan salt-okunur özet (`modem-inventory.json` hariç)
- `/var/lib/pi-gateway/metrics/pi_gateway.prom` — Prometheus textfile
- `/var/lib/pi-gateway/metrics/pi_gateway_adguard.prom` — AdGuard stats / per-list rules / top clients+blocked
- `/var/lib/pi-gateway/metrics/pi_gateway_ibb.prom` — İBB HKI (en yakın istasyon, 30 dk)

SLO PUSH heartbeats → Gatus external endpoints (`docs/reference/slo.md`).

## Backup confidence (3-2-1)

1. Pi SSD restic (encrypted, Docker `restic/restic` **0.19.1** pin) — daily timer (`pi-gateway-backup.service` → `backup.sh` → `restic-backup.sh`)
2. Config snapshot — same timer: `~/pi-gateway/backups/<stamp>/` (compose + config; `.env` / `caddy/certs` / runtime `AdGuardHome.yaml` yok — restore: `render-config` + `apply-adguard-*`)
3. Mac `make backup-pull` — weekly cron recommended (`backup-pull` Pi ile aynı restic imajı ile `check`; reinit sonrası remote daha küçükse check geçerse offsite yenilenir)
4. Optional B2/R2 — `RESTIC_OFFSITE_ENABLED=true` (after local backup)
5. Monthly `make backup-restore-drill` — proves restore works

Health SLO: `local-backup-failed` / `local-backup-stale` (`LOCAL_BACKUP_MAX_AGE_HOURS`, default 26h), offsite marker, drill age. `systemctl is-failed pi-gateway-backup.service` → SLO fail.

Bozuk repo: `restic-repair.sh` (deploy-code + post-deploy); `check` hâlâ fail → repo `/mnt/ssd/pi-gateway-recovery/restic.corrupt.*` altına taşı, `RESTIC_ALLOW_REINIT=true` veya boş repo + `restic-backup.sh`, sonra `make backup-pull`.

Başarısız restore drill `/var/lib/pi-gateway/last-backup-restore-drill-failure` marker’ı ve `pi_gateway_backup_restore_drill_failed=1` metric’i üretir; son başarılı drill yaşı tek başına güven kanıtı sayılmaz.

## Notifications

`.env`: `NOTIFY_BACKEND=openbot` (Jarvis automation). Alerts go through the durable outbox (`pi-gateway-notify-outbox.timer`); `jarvis-send --wait` (tur bitince iOS/Android push).

| Source | What it sends |
|--------|---------------|
| `health-check` timer | Çekirdek sağlık hatası (OnFailure), disk/inode 80%+, düşük RAM, SD/izleme uyarıları (durum-geçişli + debounce) |
| `restic-backup` | Yalnız hata olursa uyarı (`NOTIFY_BACKUP_OK=false` varsayılan sessiz) |
| `health-check` / SSD hotplug | Gerçek kesinti sonrası kurtarma bildirimi |
| `pi-gateway-quake.timer` (60s) | AFAD v2 + Kandilli poll → `notify.sh` → OpenBot Jarvis (REVIZE tekilleştirmeli; EEW değil) |
| `pi-gateway-ibb.timer` (30 dk) | İBB HKI ≥ `IBB_HKI_WARN` (101) → OpenBot Jarvis; iyileşince bir kez OK. API fail = sessiz |
| OpenBot filo rutinleri (`config/openbot/ROUTINES.md`) | Jarvis (08:00 sistem), Falcon (07:30/19:00 gündem), Iron (08:15/21:45/Pazar plan), Spider (09:30 kariyer), Cipher (13:00 İngilizce) |

**Deprem:** yayın sonrası bildirim. Gecikme ≈ kaynak sayfası + ≤60s poll. İlk koşu bootstrap (tarihî liste spam yok). Eşik/konum: `.env` `QUAKE_*` (bkz. `.env.example`).

**Hava (İBB):** en yakın sabit istasyon (varsayılan Aksaray civarı). HKI eşik geçiş bildirimi; tekrar `NOTIFY_IBB_REPEAT_SEC`. Ev bahçesi ölçümü değil — istasyon açık veri.

### OpenBot Native Fleet (Jarvis + 5 Gemini Ajanı)

Sistem sohbeti ve tüm uyarılar native `openbot.service` (`Heimdall`) üzerinden yürür (`HERMES_TELEGRAM_GATEWAY=false`, `NOTIFY_BACKEND=openbot`, `OPENBOT_JARVIS_AUTOMATION=true`).

- **Jarvis (`opencode` / `zai-coding-plan/glm-5.3`):** Host üzerinde tam yetkili tanılama (`jarvis-snapshot.sh`, `jarvis-health-brief.sh`, `health-check.sh`, `/menu`, `/dns`, `/ssd`, `/backup`, `/recover`, `/recover onay`) + tüm host uyarılarının alıcısı (`jarvis-send.sh`). Otomatik yedek modeller: `glm-5-turbo` → `antigravity/gemini-3.8-flash`.
- **Gemini filosu (`antigravity` / `gemini-3.8-flash`):** Falcon (gündem), Spider (kariyer/eğitim), Ultron (Salı/Cmt editoryal PDF monograf — `render-ultron-pdf.sh`), Cipher (A0→B2 İngilizce + Spaced Repetition), Iron (Chief of Staff). Çapraz otomatik yedek: `opencode/zai-coding-plan/glm-5.3` → `glm-5-turbo`.
- **Ortak hafıza ve rotasyon:** `fleet/shared/user_profile.md` (yalnızca Pi'de, repoda şablon) + `fleet-shared-rotate.sh` (günlük rolling arşiv).
- **Bellek ve OOM koruması:** `openbot.service.d/pi-gateway.conf` (`MemoryHigh=1800M`, `MemoryMax=2200M`, `MemorySwapMax=1024M`, `OOMScoreAdjust=300`) — DNS çekirdeği (`OOMScoreAdjust=0`) her zaman korunur.
- **Sırlar:** z.ai ve Tavily anahtarları `/mnt/ssd/openbot/{zai,tavily}.env` (chmod 600, Restic yedeğine şifreli dahildir, repoya girmez).
- **Beceri ve prompt senkronu:** `make deploy-code` otomatik olarak `setup-openbot-fleet.sh --files-only` çalıştırır (`__REMOTE_DIR__` ikamesiyle).

| Command | Description |
|---------|-------------|
| `sudo openbot status` | OpenBot sunucu, bellek ve bağlantı durumu |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/verify-openbot-fleet.sh` | 6 ajan, 10 sıralı rutin, `backupModels`, provider runtime ve beceri doğrulaması |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/heal-openbot-fleet.sh` | Provider runtime ve filo onarımı (`OPENBOT_HEAL_PROBE_AGENTS=true` ile Falcon smoke) |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/jarvis-snapshot.sh` | Tek komut salt-okunur anlık sistem fotoğrafı |
| `REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/jarvis-health-brief.sh` | Anlık fotoğraf + VictoriaMetrics 7g trend + OpenBot 24s filo özeti |
| `make notify-test` | `notify.sh` → OpenBot Jarvis canlı uyarı testi |

## Passwords

1. **Pi SSD (encrypted data):** Restic via Docker (`pi-gateway-backup.timer` → `backup.sh` → `restic-backup.sh`). `backup.sh` önce `fix-config-perms` çalıştırır; runtime `AdGuardHome.yaml` snapshot’a alınmaz. Runs as `PI_USER` with `REMOTE_DIR=~/pi-gateway` — never as root (`/home/root/...` is wrong).
2. **Config snapshot:** same timer writes `~/pi-gateway/backups/<stamp>/` (compose + config + env key names; no plaintext secrets).
3. **Mac offsite:** `make backup-pull` or `make backup-cron` → `~/Backups/pi-gateway/`
4. **Pi OS login kilit:** eski `reset-pi-password.sh` yok. Konsol/HDMI veya SD’yi Mac’te mount → `userconf` / raspi-config; SSH key `~/.ssh/authorized_keys` ile kurtar.

Verify: `systemctl cat pi-gateway-backup.service | grep -E 'User=|REMOTE_DIR'` and `ls ~/pi-gateway/backups`.

## USB SSD power (hybrid)

- Prefer **direct Pi USB3 (blue)** with a solid **5V ≥3A** PSU.
- If undervolt / disconnect: use a **powered USB 3.x or High-Speed (480 Mbps) hub** — not Full-Speed (12 Mbps) “USB 2.0” hubs.
- SD root doluluk: health timer `DISK_PRUNE_PCT` (65%) üstünde `prune-sd-space.sh`; `%≥DISK_PRUNE_FORCE_PCT` (70) cooldown bypass.
- Check: `lsusb -t` (SSD line must show `480M` or `5000M`) and `vcgencmd get_throttled` (`0x0` ideal).

## Related docs

- `docs/reference/environment.md` — all environment variables
- `docs/explanation/security.md` — security model
- `docs/how-to/restore.md` — disaster recovery
- `config/tailscale/acl.hujson.example` — Tailscale ACL template
