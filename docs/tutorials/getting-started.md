# Getting Started

## Requirements

| | |
|---|---|
| **Mac (or Linux)** | Docker, SSH key auth, `python3`, `rsync`, `gh` (wiki sync only) |
| **Pi 4B** | Ethernet, adequate PSU, **USB SSD** for hybrid data (`/mnt/ssd`) |
| **Secrets** | Strong passwords in `.env` — no `CHANGE_ME*` placeholders |

## Install (Mac → Pi)

```bash
git clone https://github.com/batu3384/pi-gateway.git
cd pi-gateway
cp .env.example .env
# Edit .env: PI_USER, passwords, LAN_DOMAIN
make tls-certs          # mkcert for *.home
# Attach USB SSD to Pi before install

make install            # doctor → discover → render → validate → deploy
make backup-cron        # optional offsite SLA
make status
```

Full walkthrough: [Install](install.md).

## After install

1. **Router DNS1** — Pi static IP (`PI_STATIC_IP`). The ZTE still adds itself as DNS2 in the DHCP offer (ads pass through its `:53`); an IP filter on the forward chain cannot stop the modem's own resolver. Mac: `make mac-dns` (home LAN only). On this ZTE `adguard-dhcp` fails (the relay swallows DISCOVER), so keep modem DHCP on. See [DNS blocking](../reference/dns-blocking.md).
2. **Panels** — `https://gateway.home` (Glance), `https://dns.home` (AdGuard), `https://status.home` (Gatus), `https://grafana.home` (Grafana), `https://logs.home` (Dozzle), `https://devices.home` (NetAlertX).
3. **Trust CA on Mac** — `make trust-ca` if browser warns on mkcert.
4. **Remote** — optional Tailscale: [Tailscale](../how-to/tailscale.md).

## Validate without Pi

```bash
make validate   # shellcheck + compose + contract tests
make test       # alias
```

## Hybrid storage (default)

- **SD** — boot + root OS
- **SSD** — application data (`/mnt/ssd/pi-gateway-data`)

If SSD drops, stack enters **degraded** (DNS on SD only). See [Troubleshooting](../how-to/troubleshooting.md).

## Next steps

| Goal | Doc |
|------|----------------|
| Backup and restore | [Restore](../how-to/restore.md) |
| Security model | [Security](../explanation/security.md) |
| Daily operations | [Operations](../how-to/operations.md) |
| Env reference | [Environment](../reference/environment.md) |
