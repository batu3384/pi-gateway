# Use AdGuard as the DHCP server

> **Not on the ZTE H3600P.** Measured on 2026-08-27: the ZTE relay swallowed LAN
> DISCOVER packets, AdGuard handed out zero leases and the home lost its addresses. It
> was rolled back to modem DHCP on, DNS1 = Pi, relay off, `NETWORK_MODE=router-dns`,
> AdGuard DHCP off.
>
> Rollback order matters: turn the modem's DHCP server **on first**, then disable AdGuard
> DHCP. The reverse leaves devices without an address once their lease expires.

With `NETWORK_MODE=adguard-dhcp` the Pi serves DNS and DHCP, so new leases no longer
carry the modem as DNS2. Old modem leases keep DNS2 until they are renewed (reconnect or
toggle airplane mode).

## Prerequisites

1. Modem DHCP off (on the ZTE: "Yerel ağ → LAN → DHCP Sağlayıcısı", not the LAN group
   "apply" page).
2. A static Pi address (`dhcpcd` profile or reservation).
3. UFW UDP/67 on `eth0` (DISCOVER comes from `0.0.0.0`, so `from LAN_SUBNET` is not
   enough; `setup-firewall.sh` adds it in this mode).
4. The DHCP block from `render-config.sh` or AdGuard `POST /control/dhcp/set_config`
   (the YAML must keep `enabled: true`).

## `.env`

```env
NETWORK_MODE=adguard-dhcp
DHCP_RANGE_START=192.168.1.22
DHCP_RANGE_END=192.168.1.235
LAN_SUBNET_MASK=255.255.255.0
```

AdGuard never hands out its own address even if `PI_STATIC_IP` is inside the range.

## Setup

```bash
make render && make deploy
# On the Pi, AdGuard listens on :67:  ss -ulnp | grep :67
# Then on the modem: DHCP server off → apply
```

## Rollback

1. Modem DHCP server on → apply.
2. `NETWORK_MODE=router-dns`.
3. `make render && make deploy` (disables AdGuard DHCP).
4. Router DNS1 = Pi.

## Risk

If the Pi is down while modem DHCP is off, new devices get no address; existing leases
work until they expire. IPv6: the modem still announces `fe80::1` RDNSS for 900 s;
radvd counters it with lifetime 0 (RFC 8106, the last RA wins).
