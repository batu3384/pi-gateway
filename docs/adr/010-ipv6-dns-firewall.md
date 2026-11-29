# ADR 010: IPv6 DNS limited to the LAN /64

- Date: 2026-11-25
- Status: Accepted

## Context
Without a fixed IPv6 prefix the firewall accepted DNS from `2000::/3` on the LAN interface, which exposes the resolver on the Pi's public address whenever the modem passes inbound IPv6.

## Decision
`sync-ipv6-dns-firewall.sh` allows `:53` only from the global /64 prefixes configured on the LAN interface. `pi-gateway-dns6-firewall.timer` follows ISP prefix rotation, adding new rules before removing stale ones.

## Consequences
No open resolver over IPv6. After a prefix change, IPv6 DNS from the new prefix waits up to 10 minutes; IPv4 and ULA DNS are unaffected.
