# ADR index

Architecture Decision Records for Pi Gateway.

| ADR | Title |
|-----|--------|
| [001](001-storage-hybrid.md) | Hybrid SD root + SSD data |
| [002](002-dns-modes.md) | DNS modes (router-dns / adguard-dhcp) |
| [003](003-security-layers.md) | Security layers (UFW, TLS, Tailscale) |
| [004](004-backup-3321.md) | Backup 3-2-1 (restic + offsite pull) |
| [005](005-remote-access.md) | Remote access (Tailscale vs Cloudflare) |

Format: Context → Decision → Consequences.
- [ADR 006: Durable alert outbox in front of OpenBot](006-durable-alert-outbox.md)
- [ADR 007: Sandboxed agents and an allowlisted ops broker](007-agent-sandbox-ops-broker.md)
- [ADR 008: C ctype for system services](008-service-ctype.md)
- [ADR 009: Images pinned as tag@digest, updated by Dependabot](009-image-pinning.md)
- [ADR 010: IPv6 DNS limited to the LAN /64](010-ipv6-dns-firewall.md)
- [ADR 011: Traceable deploys with release snapshots](011-deploy-releases.md)
- [ADR 012: DNS availability measured with real queries](012-dns-sli.md)
