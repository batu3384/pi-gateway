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
| Metrics & charts | VictoriaMetrics + Grafana (`grafana.home`) + `node-exporter` |
| Logs | Dozzle (`logs.home`, via `docker-socket-proxy`) |
| Backup | Restic (encrypted on SSD + Mac offsite pull) |
| Network inventory | NetAlertX (`devices.home`) |
| Security & remote | UFW + CrowdSec (SSH/kernel journald + `DOCKER-USER`) + Tailscale |
| Assistant & alerts | OpenBot native 6-agent fleet (Jarvis + 5 Gemini) + low-noise state-transition `notify.sh` |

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

After install (router-dns): set router **DHCP DNS1** to the Pi static IP. ZTE H3600P still injects DNS2=`192.168.1.1` (modem **INPUT** `:53`, ads leak). IP filter is FORWARD — dest `.1:53` drop does **not** stop the resolver. Mac: `make mac-dns` only on home LAN (Pi + ULA; hotspot'a yazmaz). LAN-wide IPv4 lock: `NETWORK_MODE=adguard-dhcp` — this ZTE relay swallows DISCOVER; see [docs/how-to/adguard-dhcp.md](docs/how-to/adguard-dhcp.md).

Full walkthrough: **[docs/tutorials/install.md](docs/tutorials/install.md)**

## Documentation

| Doc | Topic |
|-----|--------|
| [docs/tutorials/install.md](docs/tutorials/install.md) | Install & first boot |
| [docs/explanation/architecture.md](docs/explanation/architecture.md) | Design & traffic flow |
| [docs/adr/](docs/adr/README.md) | Architecture decisions |
| [docs/reference/scripts.md](docs/reference/scripts.md) | Script tiers (core/ops/experimental) |
| [docs/reference/environment.md](docs/reference/environment.md) | Environment variables |
| [docs/how-to/operations.md](docs/how-to/operations.md) | Day-to-day ops |
| [docs/explanation/security.md](docs/explanation/security.md) | Security model |
| [docs/how-to/cloudflare-tunnel.md](docs/how-to/cloudflare-tunnel.md) | Optional public tunnel |
| [docs/reference/dns-blocking.md](docs/reference/dns-blocking.md) | Ad blocking |
| [docs/how-to/tailscale.md](docs/how-to/tailscale.md) | Remote access |
| [docs/how-to/restore.md](docs/how-to/restore.md) | Restic restore |
| [docs/tutorials/ssd-install.md](docs/tutorials/ssd-install.md) | Storage / SSD setup |

## Useful commands

```bash
make doctor      # local prerequisite checks
make validate    # render + contract tests (Pi can be offline)
make test        # alias for validate (CI / runtime-check)
make discover    # network discovery → writes .env
make deploy      # full stack to Pi (bootstrap+compose+post+smoke)
make deploy-code # daily: rsync + privileged + OpenBot/notify (alias: deploy-code)
make dns-test    # DNS checks from Mac
make backup-pull # offsite restic copy to Mac
make restore-check # restic check (Pi + Mac offsite)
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
