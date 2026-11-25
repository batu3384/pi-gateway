# Pi Gateway Wiki

Production DNS / home-lab gateway for **Raspberry Pi 4B**: AdGuard + Unbound, Caddy, Glance, Gatus, VictoriaMetrics + Grafana, OpenBot Jarvis assistant — deployed from a Mac with one pipeline.

**Repo:** [github.com/batu3384/pi-gateway](https://github.com/batu3384/pi-gateway)

## Quick links

| Topic | Page |
|-------|------|
| Install & first boot | [Getting Started](../docs/tutorials/getting-started.md) |
| Design & traffic flow | [Architecture](Architecture.md) |
| SSD / degraded mode | [Troubleshooting](../docs/how-to/troubleshooting.md) |
| Common questions | [FAQ](../docs/explanation/faq.md) |
| Threat model & secrets | [Security](Security.md) |
| **Roadmap (Now / Next / Later)** | [Roadmap](../docs/explanation/roadmap.md) |

## Stack (summary)

| Layer | Component |
|-------|-----------|
| DNS filter | AdGuard Home |
| DNS resolver | Unbound (Cloudflare Security + Quad9 DoT `:853`) |
| Reverse proxy | Caddy (`*.home`) |
| Dashboard | Glance + gateway widget |
| Monitoring | Gatus, VictoriaMetrics, Grafana, systemd health timer |
| Backup | Restic (3-2-1 SLA) |
| Security | UFW, CrowdSec / Tailscale |

## Useful commands (Mac)

```bash
make install    # doctor → discover → render → validate → deploy
make validate   # contract tests (Pi can be offline)
make status     # Pi summary
make test-remote # health + smoke on Pi
```

## Repo docs (not duplicated on wiki)

Deep reference stays in git: `docs/adr/`, `docs/reference/environment.md`, `docs/tutorials/ssd-install.md`, `docs/runbooks/`.

## Report issues

- Bugs / features: [GitHub Issues](https://github.com/batu3384/pi-gateway/issues)
- Security: [Security](Security.md) — no public issues for vulns
