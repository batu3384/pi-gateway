# Tailscale Remote Access

## Two jobs (same app)

1. **Panels** — use the HTTPS hostname from `tailscale serve status`.
2. **DNS filter away from home** — Tailscale tunnel to Pi AdGuard `:53`. Without this, cellular DNS is the ISP; ads return.

Pi itself: `--accept-dns=false` (MagicDNS would break Pi `resolv.conf`). Clients: Use Tailscale DNS **on**.

## Setup (Pi)

`setup-tailscale-remote.sh` runs during deploy. Manual:

```bash
ssh pi 'REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/setup-tailscale-remote.sh'
```

UFW `tailscale0` `:53` UDP+TCP comes from `setup-firewall.sh` (runs **after** remote.sh on deploy — do not put INPUT `:53` only in remote.sh).

## Mac / iPhone

1. Install the Tailscale app
2. Sign in to the same tailnet
3. Approve Pi: subnet route `192.168.1.0/24`
4. Tag Pi `tag:pi-gateway`. Phones/Mac: untagged (`group:owners`) **or** `tag:owner-device`
5. Connected + **Use Tailscale DNS**. Off: Android Private DNS, iCloud Private Relay, Chrome Secure DNS (they bypass Tailscale DNS)

## DNS (AdGuard as global nameserver)

Do **not** flip Override first. Same lesson as WAN `:53` drop: listen + ACL + proof, then cut.

1. UFW: `tailscale0` `:53/udp` + `:53/tcp` (`setup-firewall.sh`, Tailscale up)
2. ACL: `group:owners` + `tag:owner-device` → `tag:pi-gateway:53` (`make tailscale-acl`)
3. **Proof from Mac/phone** (not from Pi — `dig @100.x` on the Pi is local delivery, skips UFW):

   ```bash
   dig @"$(ssh pi 'tailscale ip -4 | head -1')" cloudflare.com +short
   dig @"$(ssh pi 'tailscale ip -4 | head -1')" doubleclick.net +short
   ```

   Expect block (`0.0.0.0` / NXDOMAIN) for `doubleclick.net`.

4. Admin → [DNS](https://login.tailscale.com/admin/dns) **or** automate:

   ```bash
   # Pi .env once: TAILSCALE_API_KEY=tskey-api-…  (Keys → Generate API access token; AUTHKEY yetmez)
   make tailscale-dns
   ```

   Manual equivalent:
   - **Global nameserver** = Pi Tailscale IPv4 (`100.x`). **Not** LAN `.50`
   - Keep split DNS `home` → same `100.x`
   - **No second global NS**
   - **Override DNS servers** on

5. Cellular: Wi-Fi off, `doubleclick.net` blocked; AdGuard query log shows client `100.x`
6. Pi `/etc/resolv.conf` stays `127.0.0.1`. Health-check does **not** fail the house if Tailscale is down.

Exit node later: enable **Use with exit node** on this nameserver or DNS bypasses AdGuard.

AdGuard rate limiting is off by default (`ADGUARD_RATELIMIT=0`) because UFW limits `:53` to the LAN and Tailscale. If an app misbehaves after enabling the override, check the AdGuard query log instead of adding a public nameserver.

## Tailscale Serve (recommended — remote panel links)

On phone, `https://gateway.home` does not trust mkcert certs. Instead:

1. Enable Serve in Admin: `/f/serve` link from deploy or ACL
2. On Pi: `bash scripts/pi/setup-tailscale-serve.sh`
3. Panel links default to **`https://<panel>.home`** (works seamlessly on LAN and over Tailscale when Global DNS + subnet route are active), or **`http://100.x.x.x:PORT/`** when `TS_PANEL_DIRECT_PORTS=true`.

```bash
make test-remote
REMOTE_DIR=~/pi-gateway bash scripts/pi/diagnose-remote-access.sh
```

**Serve routes:** `/` is Glance, `/panel/` is Spider, `/p/dns/` is AdGuard and
`/p/devices/` is NetAlertX. Vaultwarden uses `:8443`. `/p/status/` redirects to
`:8444` so Gatus can load its root-relative scripts and stylesheets. Grafana
(`:8445`) and Dozzle (`:8446`) are off by default. Check the ACL, UFW and real
assets from an owner device after enabling a panel. Pi-local probes alone do
not verify access from another tailnet device.

**Security:** Keep `TS_PANEL_DIRECT_PORTS=false` unless direct HTTP ports are
explicitly needed. Serve uses HTTPS and forwards to loopback; direct DNAT
ports bypass Caddy authentication. `:53` is AdGuard DNS, not an admin UI.

**Auth tradeoff:** `http://100.x.x.x` Caddy block has **no basic_auth** (in-app browsers cannot do Basic Auth). LAN `192.x` keeps basic_auth. Anyone on your tailnet who can reach the Pi can open panels without a password — **ACL is the only gate**. Direct ports and Serve stay disabled until the ACL has been published (verified marker). Do not invite untrusted devices.

Phone tips: Tailscale **Connected**; open links in **Safari** (in-app browsers often break).

Diagnostics: `bash scripts/pi/diagnose-remote-access.sh`

## ACL (recommended)

`make tailscale-acl` — requires `TAILSCALE_ACL_OWNER` in `.env` (Tailscale email).
Serve is not enabled without the marker that proves the ACL was published through the API.
After a manual ACL update, `TS_SERVE_ALLOW_UNVERIFIED_ACL=true` allows Serve
only. It does not authorize direct HTTP panel ports. The base ACL template
contains no direct panel ports. The renderer adds only enabled services and
rejects port collisions. If a dedicated Serve port already points to another
backend, resolve ownership before rollout; setup will not reset that listener.
Template: `config/tailscale/acl.hujson.example` → local `config/tailscale/acl.hujson` (gitignored, do not commit).

Manual: copy template to [Access Controls](https://login.tailscale.com/admin/acls).

- Tag Pi: `tag:pi-gateway` (dst `:53` / `:80` / `:443` will not match otherwise)
- Your login’s devices: `group:owners` (no tag required) or `tag:owner-device`
- Guest devices cannot reach Pi. Override + untagged non-owner device = no DNS while Tailscale is up.

## SSH

```bash
ssh pi-ts          # Tailscale IP
ssh "$PI_USER@100.x.x.x"
```

## Security note

UFW on `tailscale0`: `22/80/443` TCP, `:53` UDP+TCP (AdGuard), and if `TS_PANEL_DIRECT_PORTS=true` the direct panel TCP ports. WAN `:53` stays closed.
