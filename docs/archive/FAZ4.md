# Phase 4 — Network visibility (NetAlertX)

LAN device inventory and Telegram alert on new MAC.

## Panel

| URL | Description |
|-----|-------------|
| https://devices.home | NetAlertX UI (NetAlertX app password; no Caddy basic auth) |

`.env`:

```bash
ENABLE_NETALERTX=true
NETALERTX_PORT=20211
NETALERTX_LISTEN_ADDR=172.17.0.1
# Optional — if empty, LAN_SUBNET_CIDR + PI_INTERFACE are used
NETALERTX_SCAN_SUBNETS=
# Default false (avoids random privacy-MAC notification spam on iOS/Android)
NETALERTX_TELEGRAM_NEW_DEVICE=false
```

## Setup

Automatic during deploy:

1. `netalertx` container (`--profile netalert`, host network bound to `172.17.0.1`)
2. `setup-netalertx.sh` — ARP + AdGuard names; new-device alerts (historically Telegram, now the OpenBot outbox)
3. Panel: `devices.home` — a Gatus monitor watches the same service

Manual:

```bash
ssh pi 'REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/setup-netalertx.sh'
```

## First run

First ARP scan may take **5–10 minutes**. After that, LAN devices appear in **Devices**.

## Notifications

Historical: with `NETALERTX_TELEGRAM_NEW_DEVICE=true` the NetAlertX Telegram plugin reported new MAC addresses (default `false`, because phones' random MAC addresses cause alert fatigue). The device list is always visible at `https://devices.home`. Telegram has since been retired.

Test:

```bash
make telegram-test
python3 scripts/lib/netalert-devices.py --self-check
```

## Difference from Gatus

| Tool | Question |
|------|----------|
| Gatus | Is the service / SLO healthy? |
| NetAlertX | Which devices are on the network? |

## Disable

```bash
# .env
ENABLE_NETALERTX=false
make deploy-fast
```

Data remains under `data/netalertx/`.
