# Enforce DNS with OpenWrt

A cutover design for full DNS enforcement. It does not change the ZTE H3600P; lasting
enforcement requires that OpenWrt is the only DHCP and IPv6 RA source for the clients.

## Target flow

```text
ZTE (bridge/ONT or isolated upstream)
  -> OpenWrt LAN DHCP + a single IPv6 RA
  -> LAN clients
  -> TCP/UDP 53 redirected -> Pi AdGuard Home
  -> Unbound DoT upstream
```

If the ZTE cannot bridge, put the OpenWrt WAN on the ZTE LAN and first verify the
double-NAT / DMZ effects on a separate test VLAN. Clients that stay on the ZTE LAN are
not protected by OpenWrt rules.

## Steps

1. Record the Pi's IPv4 DNS address and its stable `PI_IPV6_ULA`; verify that `:53`
   and the ULA answer on the Pi.
2. On an OpenWrt test LAN/VLAN, announce DHCP option 6 with only the Pi's IPv4
   address. No second resolver.
3. Announce RA/RDNSS with only the Pi ULA. The ZTE's own RA/DNS announcements must
   not reach this LAN; otherwise the result is best effort only.
4. Allow direct DNS from the LAN to the Pi first, then enable the redirect.
5. DNAT LAN TCP/UDP `53` to the Pi and reject direct `53` and `853` to the WAN. Unbound
   uses DoT `853`, so do not reject WAN `53` before Unbound is on DoT.
6. Grow the VLAN step by step only after `make audit-dns` and real device tests pass.

The firewall redirect target is the Pi's LAN address:

```text
LAN -> TCP/UDP 53  DNAT  PI_STATIC_IP:53
LAN -> TCP/UDP 53  WAN   REJECT
LAN -> TCP/UDP 853 WAN   REJECT
```

These rules do not change the DHCP or `radvd` source; a single DHCP/RA source must be
ensured separately. Known DoH hosts are blocked by AdGuard's `doh.txt`; unknown HTTPS
resolvers, resolvers built into apps and anything that would require MITM cannot be
guaranteed.

## Repository gates before cutover

This project never writes to the ZTE or OpenWrt. Before every cutover run the
read-only gates on the Pi:

```bash
make validate
make diagnose-dns
make audit-dns
```

After the leases are renewed, check the real DHCP offer and the modem snapshot again
with `make rollout-dns-wait`. Devices with positive modem traffic deltas remain in the
coverage denominator even when ARP is `STALE`; only idle devices with no traffic or
activity evidence are labeled `STALE`. A missing, stale or incomplete modem snapshot
(`all_clients_complete=false`), an unmatched device, or a malformed API response makes
the audit fail closed to `UNKNOWN`. Do not extend the redirect/reject rules to the whole
LAN until these results are clean.

## Verification gate

- DHCP offer: DNS is only the Pi's IPv4 address.
- Client RA/RDNSS: the Pi ULA; no second RA/DNS.
- `dig @PI_STATIC_IP example.com A` succeeds.
- A client's attempt to use a public `:53` fails while Pi DNS works.
- TCP/UDP `853` fails.
- Every active device appears in the AdGuard query log.
- The YouTube / Instagram media regression set passes.
- When Pi DNS stops, the default policy is fail-closed; the modem fallback is used only
  with an explicit opt-in.

## Rollback

If Pi DNS or the staged VLAN test fails, remove the OpenWrt redirect/reject rules, leave
the previous DHCP/RA source as the only one, and renew the client leases. This project
does not write to the ZTE panel.
