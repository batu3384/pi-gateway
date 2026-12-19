# Pi Gateway

Production DNS / home-lab gateway for **Raspberry Pi 4B**.

AdGuard + Unbound DNS, Caddy reverse proxy, monitoring — deployed from a Mac with one pipeline.

## Stack

| Layer | Component |
|-------|-----------|
| DNS filter | AdGuard Home |
| DNS resolver | Unbound (Cloudflare Security + Google DoT `:853`, DNSSEC) + host DoT fallback |
| Reverse proxy | Caddy (`*.home` TLS) |
| Dashboard | Glance (`gateway.home`) |
| Status & SLO | Gatus (`status.home`) + host health timer |
| Metrics & charts | VictoriaMetrics + `node-exporter`; optional Grafana (`ENABLE_GRAFANA=false`) |
| Logs | Log Digest; optional Dozzle + `docker-socket-proxy` (`ENABLE_DOZZLE=false`) |
| Backup | Restic (encrypted on SSD + Mac offsite pull) |
| Network inventory | NetAlertX (`devices.home`) + Network Intelligence (modem, NetAlertX and LAN neighbours) |
| Security & remote | UFW + CrowdSec (SSH/kernel journald + `DOCKER-USER`) + Tailscale |
| Assistant & alerts | OpenBot native specialist fleet (Jarvis + 6 specialist templates) + low-noise state-transition `notify.sh` |

## Requirements

- **Mac (or Linux):** Docker, SSH with key auth (`ssh-copy-id`), `python3`, `rsync`
- **Pi 4B:** Ethernet, adequate PSU; **USB SSD required** for default hybrid storage (`/mnt/ssd` data)
- Strong passwords in `.env` (min 12 chars; no `CHANGE_ME*` placeholders)

## Quick start

```bash
git clone https://github.com/batu3384/pi-gateway.git
cd pi-gateway
cp .env.example .env
# Edit .env: passwords, PI_USER; then: make tls-certs
# Plug USB SSD into the Pi before install

make install   # doctor → discover → render → validate → deploy
make backup-cron   # offsite SLA (3-2-1)
make status
```

After install (router-dns): set router **DHCP DNS1** to the Pi static IP. ZTE H3600P still injects DNS2=`192.168.1.1` (modem **INPUT** `:53`). IP filter is FORWARD — dest `.1:53` drop does **not** stop the resolver; configuring modem `LocalDNS` (`scripts/pi/modem-ctl.sh local-dns`) to `94.140.14.14` / `94.140.15.15` filters common ads on `.1` and `fe80::1`, but Pi custom policies, `mask.icloud.com`, `use-application-dns.net` and empty DDR are still not enforced on `.1`. Mac: `make mac-dns` only on the home LAN (Pi + ULA; never on a hotspot). LAN-wide IPv4 lock: `NETWORK_MODE=adguard-dhcp` — this ZTE relay swallows DISCOVER; see [docs/how-to/adguard-dhcp.md](docs/how-to/adguard-dhcp.md).

Full walkthrough: **[docs/tutorials/install.md](docs/tutorials/install.md)**

## Documentation

| Doc | Topic |
|-----|--------|
| [Documentation index](docs/README.md) | All docs by purpose |
| [Install](docs/tutorials/install.md) | Install and first boot |
| [Operations](docs/how-to/operations.md) | Day-to-day operations, deploy, rollback |
| [Restore](docs/how-to/restore.md) | Restic restore and SSD loss |
| [Architecture](docs/explanation/architecture.md) | Design and traffic flow |
| [Security](docs/explanation/security.md) | Security model |
| [DNS blocking](docs/reference/dns-blocking.md) | Lists, DNS settings, modem setup |
| [Environment](docs/reference/environment.md) | `.env` reference |
| [ADRs](docs/adr/README.md) | Architecture decisions |

## Useful commands

```bash
make doctor      # local prerequisite checks
make validate    # render + contract tests (Pi can be offline)
make test        # alias for validate (CI / runtime-check)
make discover    # network discovery → writes .env
make deploy      # full stack to Pi (bootstrap+compose+post+smoke)
make deploy-code # daily: rsync + privileged + OpenBot/notify (alias: deploy-code)
make dns-test    # DNS checks from Mac
make backup-pull # secondary restic copy to Mac (daily via make backup-cron; enable B2/R2 for true offsite)
make restore-check # restic check (Pi + Mac copy)
make audit-dns     # LAN DNS coverage audit
make remediate-dns # bypass remediation playbook
make diagnose-remote # Tailscale / SSH / UFW diagnosis
make recover-stack   # manuel stack kurtarma
```

## Security

- Never commit `.env`
- Report vulnerabilities via [.github/SECURITY.md](.github/SECURITY.md)
- Before making the repo public: rotate any credentials that ever leaked in chat/logs — see [docs/explanation/security.md](docs/explanation/security.md)

## License

MIT — see [LICENSE](LICENSE).
