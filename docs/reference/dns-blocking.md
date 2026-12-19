# DNS blocking reference

What the AdGuard Home + Unbound stack blocks, how the lists are governed, which
DNS knobs are set, and how the modem and clients must be configured so that every
device actually uses the Pi.

## What DNS blocking can and cannot do

| Layer | AdGuard app on a phone | Pi AdGuard Home |
|-------|------------------------|-----------------|
| DNS host blocking | Yes | Yes (this project) |
| HTTPS content (path / query) | Yes (local VPN / proxy) | **No** |
| CSS element hiding | Yes | **No** |
| Scriptlet / JS injection | Yes | **No** |

Ads served from the same domain as the content (YouTube `googlevideo.com`, many
in-app ads, server-side inserted ads) cannot be blocked by DNS. That is a limit of
DNS-only filtering, not a misconfiguration.

## Filter lists

Profile: `ADGUARD_FILTER_PROFILE=balanced` (default: HaGeZi TIF Medium + AdGuard CNAME
original trackers) or `aggressive` (TIF Full; more RAM). `make validate` rejects
`aggressive` unless `ADGUARD_ALLOW_AGGRESSIVE=true`, and `apply-adguard-filters.sh`
falls back to `balanced` when `MemAvailable` drops below 400 MiB.

1. **HaGeZi Pro++** — primary ad / tracker list (already contains OISD, the fake list
   and popup hosts, so **AdGuard DNS Popup Hosts** (`filter_59`) is not stacked).
2. **HaGeZi TIF Medium** (balanced) or **TIF Full** (`adblock/tif.txt`, aggressive,
   AdGuard needs ≥ 2 GB RAM) — malware / phishing. Never stack both. There is no
   `tif.full.txt`; jsDelivr answers 403 for that name.
3. **HaGeZi DoH/DoT bypass** (`adblock/doh.txt`) — known encrypted-DNS hosts.
4. **Apple / Windows / Samsung tracker lists** — device telemetry.
5. **Perflyst/Dandelion Smart TV** (`filter_7`) + **native.lgwebos** — connected TVs.
6. **AWAvenue Ads Rule** — Android advertising SDKs (DNS level).
7. **User rules** — `config/adguard/user-rules.txt` (`$important` pins, sniper rules,
   `@@` allowlist for WhatsApp / Instagram graph, ColorOS app-config hosts).
   Pi-local additions go to `config/adguard/user-rules.local.txt`
   (copy `user-rules.local.txt.example`; deploy never overwrites it).
8. **AdGuard CNAME original trackers** — `combined_original_trackers.txt` (~4 KB).
   AdGuard already follows CNAMEs in answers; this list adds the original tracker
   host names. `combined_disguised_trackers.txt` is **not** used (first-party alias
   names cause false positives).

Deliberately not used: OISD Big and the AdGuard DNS filter (`filter_1`) duplicate
Pro++; the AdGuard browser "Mobile Ads" filter is CSS/path based; HaGeZi Multi
Ultimate breaks Meta / Xbox services; NRD, abused-TLD and IP-in-DNS lists cause
false positives. HaGeZi TIF (threat intelligence) and Multi Ultimate (ads) are
different products.

A missed ad is handled with one sniper line in `user-rules.txt`, found via the query
log. `make suggest-ad-sniper` lists ad candidates from the last 24 hours. New mega
lists are not added.

### List governance

`config/adguard/filter-lists.json` carries, per URL, a category, a minimum/maximum
rule budget and a maximum age, plus a total rule budget per profile. HaGeZi and
CNAME URLs are pinned to a commit SHA (`pins`); a new HaGeZi release is a SHA bump.

Before changing anything `apply-adguard-filters.sh` checks HTTPS, the allowed source
host, redirects and a bounded content/syntax preflight (ETag / If-Modified-Since and
a sample hash; a large sample change or a budget overrun stops the refresh). After
applying it verifies each list's `enabled`, `rules_count` and `last_updated`, and a
regression set: `googlevideo.com`, `ytimg.com`, Instagram CDN, `whatsapp.net`,
ColorOS app-config and `lgappstv.com` must resolve; `lgads.tv` must be blocked.
(`videooplayer.xyz` serves player and ads from one host, so it is not blocked.)

The result is written to `/var/lib/pi-gateway/adguard-filter-state.json`. A
successful scheduled apply must be at most 26 hours old; a list at most 168 hours.
API or network failures do not advance `last_success_at`, raise a filter-service
alert and trigger a membership / user-rule rollback. User rules are compared on disk
**and** in AdGuard (`user_rules`), so a hash-only skip cannot hide dropped rules;
`set_rules` is followed by `cache_clear`. This is not a full supply-chain guarantee:
the upstream lists are not signed.

Daily refresh: `pi-gateway-adguard-filters.timer` (~04:15). An unchanged source
(304 / same digest) skips the refresh.

### Self-healing

- `ADGUARD_DNS_AUTO_HEAL=true` — DNS-setting drift (TTL, upstream) is fixed by
  `apply-adguard-dns.sh`, without a cache flush.
- `ADGUARD_AUTO_HEAL=false` (default) — filter drift is only reported; set `true` to
  re-apply filters (this flushes the cache).

The health check runs the home copies in `REMOTE_DIR/scripts/pi/`
(`ensure-adguard-blocking.sh --fix-light`, `apply-adguard-filters.sh`,
`apply-adguard-dns.sh`), so the root-owned snapshot in `/usr/local/lib` cannot
re-apply a stale state; the same three scripts are installed there as a fallback.

## DNS settings

Applied by `apply-adguard-dns.sh` from `.env` (the fresh-install template is identical):

| Setting | Value | Why |
|---------|-------|-----|
| `ADGUARD_RATELIMIT=0` | off | `:53` is reachable only from the LAN and Tailscale (UFW). A page load exceeds 50 q/s and silent drops push clients to the modem's DNS2. If enabled, `ADGUARD_RATELIMIT_SUBNET_IPV4=32` / `IPV6=128` give one bucket per device. |
| `ADGUARD_CACHE_SIZE=16777216` | 16 MiB | AdGuard answer cache in front of Unbound (8 MiB message / 16 MiB RRset cache, persistent DoT connections). |
| `ADGUARD_CACHE_TTL_MIN=60` | 60 s | Avoids cold DoT lookups for short-TTL CDN shards (YouTube). |
| `ADGUARD_AAAA_DISABLED=true` | on | AdGuard `disable_ipv6`; avoids slow Happy Eyeballs over the IPv6 WAN. |
| `ADGUARD_BLOCKED_TTL=300` | 5 min | Blocked names are cached by clients. |
| `ADGUARD_QUERYLOG_INTERVAL_DAYS=7`, `ADGUARD_STATS_INTERVAL_DAYS=7` | 7 days | |

Unbound uses `serve-expired` with `serve-expired-client-timeout: 1800` (a stale CDN
address is served at most 1.8 s before a fresh lookup) and forwards over DoT to
Cloudflare malware-blocking (`1.1.1.2` / `1.0.0.2`). AdGuard's fallback DoT servers
are Cloudflare malware-blocking, Quad9 and `dns.adguard-dns.com` (no unfiltered
`1.1.1.1`). If Docker or the USB SSD dies, `DNS_HOST_FALLBACK=true` serves `:53` from
the host (`dns-dot-proxy.py`, DoT with connection reuse and a TTL cache). No TLD/IDN
blanket blocks (false positives).

One-shot tuning from the Mac: `make adguard-tune` (deploys the code first). Unbound is
recreated with `--force-recreate` only when `unbound.conf` is newer than the
container start, so a filter-only change never opens a DNS gap.

## Metrics

`export-adguard-metrics.sh` (health timer, textfile exporter) publishes the blocked
ratio, top clients and blocked domains, per-list `rules_count` and `last_updated` age,
filter apply / rollback failures and the last verified apply. A silent 403 on one list
shows as that series going stale.

`audit-dns-coverage.sh` writes `/var/lib/pi-gateway/dns-coverage-state.json` and keeps
bounded correlation state in `/var/lib/pi-gateway/dns-coverage-cache.json` (mode `0600`).
The dashboard shows `pi_gateway_dns_coverage_percent`, `pi_gateway_dns_coverage_status`
(1 = OK, 2 = WARN, 3 = FAIL, 4 = UNKNOWN), `pi_gateway_dns_coverage_protocol_unknown`
and `pi_gateway_ipv6_rdnss_configured`. Evidence older than
`ADGUARD_DNS_COVERAGE_STATE_MAX_AGE_SEC` (default 1200 s) turns the status UNKNOWN.
Queries must have a timezone-aware timestamp within the audit window and must not
predate the device's current `online_duration_sec` or `ip_mac_since` ownership window.
Online direct-LAN Tailscale peers (`tailscale status --json`, `100.x` / `fd7a::`) map
back to their LAN IPv4; offline or DERP-relayed peers are excluded. Fresh/active IPv6
neighbors populate the 24 h `IPv6 -> MAC` cache without `STALE` NDP entries inflating
TTL, and AdGuard `/control/clients` IPv6 mappings with conflicting MACs are ignored.
Modem-connected devices with positive byte deltas stay in `active_ips` even when ARP
is `STALE`, and `traffic_bypass_suspect_count` tracks unverified devices exceeding
`ADGUARD_AUDIT_TRAFFIC_BYPASS_MB` (idempotent per modem `fetched_at`; cache saved only
after `/control/querylog` succeeds). Conflicting modem and neighbor MACs, incomplete
modem snapshots (`all_clients_complete=false`), malformed API/runtime responses, or
AdGuard login failures (e.g. `HTTP 429`) fail closed to `status="unknown"`; local
AdGuard API calls share `/run/pi-gateway/agh-session.cookie` (`0600`, curl + Python
`#HttpOnly_` reader) to avoid repeated login throttling. State JSON also records
`modem_connected_devices` and `modem_inventory_complete`. DNS availability itself is
measured by Gatus DNS probes ([SLO reference](slo.md)).

## DNSSEC

`diagnose-dns-bypass.sh` and the smoke test require a successful `cloudflare.com`
A response with the AD flag from Unbound `:5335`, and an empty `SERVFAIL`
response for `dnssec-failed.org` (`+time=8`; the first miss can exceed 3 s).
The health timer tests the positive response only. A successful `dig` exit
code, a truncated or empty response, and a blocking address do not count as
successful positive resolution. The smoke and IPv6 ULA checks also require a
positive A response from AdGuard, without requiring AD. These checks observe
the resolver's response; they do not prove which validator generated AD or
SERVFAIL, or independently verify the DoT session to its upstream.

## Modem and router DNS (critical)

Setting DNS in the modem panel does **not** by itself move every device to the Pi.

| Do | Do not |
|----|--------|
| LAN / DHCP DNS = `<PI_STATIC_IP>` | WAN / Internet DNS = Pi |
| Secondary DNS empty | DNS2 = 8.8.8.8 or 1.1.1.1 |
| Let devices renew their lease | Save in the modem and expect instant change |

**Fast rollout without rebooting phones:** in the modem's LAN group set the lease time
to **300 s**, apply, power-cycle the modem; devices renew within 5–15 minutes. Watch
with `make rollout-dns-wait`. Afterwards set the lease back to 3600 s or 86400 s.

**ZTE H3600P secondary DNS:** even when DNS2 is empty, `0.0.0.0` or the Pi, the modem
adds its own address (`.1`) to the DHCP offer. Setting the modem's `LocalDNS` upstream
(`dns_localdns_lua.lua`) to AdGuard Public DNS (`94.140.14.14` / `94.140.15.15`) via
`scripts/pi/modem-ctl.sh local-dns` blocks common ad domains on `192.168.1.1` and
`fe80::1` (`doubleclick.net` -> `0.0.0.0` / `::`) without changing PPPoE. Private LAN
IPs are rejected there (pointing `LocalDNS` at the Pi stalls ZTE `NXDOMAIN` replies),
and the CLI exits non-zero if read-back verification is not `verified`. Measured limit:
the modem's secondary resolver still does **not** enforce Pi custom rules,
`mask.icloud.com`, `use-application-dns.net`, or empty `_dns.resolver.arpa SVCB` (it
advertises `dns.adguard-dns.com` DoH/DoT/DoQ via DDR), and bypassed queries do not
appear in Pi AdGuard logs (`diagnose-dns-bypass.sh` warns on each gap). DHCP relay on
this model swallows LAN DISCOVER packets, so `adguard-dhcp` mode cuts the home network
off; the working setup is modem DHCP on + DNS1 = Pi + `LocalDNS` ad-filtering fallback
+ `make mac-dns` on Macs.

**IPv6 DNS:** the Pi has a fixed ULA (`PI_IPV6_ULA`); the ZTE has no LAN IPv6 DNS
setting. `setup-rdnss-ra.sh` announces the ULA /64 on-link (SLAAC off) with RDNSS and
sets the modem's link-local router lifetime to 0 (RA every 3–4 s; the modem sends
`fe80::1` RAs with a 900 s lifetime). The default route stays on the modem.
`make mac-dns` writes only the IPv4 Pi address if the ULA is unreachable (no dead
resolver timeouts).

**Encrypted DNS:** the HaGeZi bypass list blocks known DoH/DoT hosts; unknown private
DoH hosts can still escape. `config/adguard/user-rules.txt` blocks browser/OS bypass
canaries (`use-application-dns.net`, `mask.icloud.com`, `mask-h2.icloud.com`,
`mask-canary.icloud.com`) and pins `||_dns.resolver.arpa^$dnsrewrite=NXDOMAIN,important`
alongside AdGuard's built-in empty `NOERROR` DDR response so clients do not silently
upgrade to external DoH/DoT (`make diagnose-dns` checks the canary and modem DDR gap).

**DoT on port 853:** LAN clients could bypass the Pi with `1.1.1.1:853`. Unbound itself
needs WAN `:853`, so **never drop 853 for the whole LAN**. On the ZTE H3600P use
"WAN → Güvenlik → IP Filtre" (WAN → Security → IP filter): drop dest port **853**
TCP+UDP **with the Pi (`PI_STATIC_IP`) excluded as source**. Without such an exception
do not add the rule (Unbound would break); rely on `doh.txt` and the device's private
DNS being off instead. The Pi itself rejects `:853` from LAN clients so Android falls
back to plain DNS immediately.

`make diagnose-dns` probes the explicitly configured IPv4 DoT peers in the
root forward zone. On each peer it checks trust, the configured TLS hostname,
and a matching `cloudflare.com` A response over that connection. A peer that
fails is reported as a warning, not hidden by retrying a different provider.
This is a direct probe from the Pi host, not capture of Unbound's own upstream
traffic or evidence of the modem's client-side filtering.

**No "force DNS" on the H3600P** (no NAT 53 / DNS hijack in its 78 menus). The closest
measure is "WAN → Güvenlik → Filtre Kriterleri → IP Filtresi" (WAN → Security → Filter
criteria → IP filter): target = drop, dest port 53, protocol 257, `IPVersion=-1`, and
**dest IP empty (dest boş)** = every public `:53` (1.0.0.1, 9.9.9.9, IPv6 resolvers).
It sits on the WAN chain, so LAN → Pi `:53` is unaffected. Order matters: Unbound must
already use DoT (`forward-tls-upstream`, `:853`) — dropping recursive UDP 53 first kills
Unbound. There are three rule slots; edit the existing instance rather than adding new
ones (a new entry overwrites the old). DROP is not a redirect.

The Unbound compose health check is disabled: `unbound-host` recursion over `:53` is
dropped at the WAN, which would mark it unhealthy forever and loop auto-recovery.
AdGuard uses `depends_on: service_started`; health probes Unbound with a real host
`dig` on `:5335`, and fails if the container started before the last `unbound.conf`
change (deploy recreates it via `canary-compose-update.sh`).

**Wired and Wi-Fi:** the OS prefers Ethernet. If that interface has DNS = 8.8.8.8 the
WAN drop looks like "no internet on cable, Wi-Fi works". `make mac-dns` sets Ethernet
and Wi-Fi to the Pi (plus ULA), with no public fallback. An empty Wi-Fi DNS lets RDNSS
`fe80::1` win — internet works but ads go through the modem.

| Do | Do not |
|----|--------|
| Modem LAN DHCP DNS1 = Pi, DNS2 empty (the offer may still add `.1`) | WAN / Internet DNS = Pi |
| H3600P: empty-destination `:53` drop, with Unbound on DoT | `iptables REDIRECT :53` on the Pi — LAN traffic never reaches it |
| Pi UFW: `:53` from LAN + `tailscale0` (`setup-firewall.sh`, routed deny) | WAN `:53` drop before Unbound uses DoT |
| LAN group "apply" only for DNS / lease — leave SSID options alone | Guest SSID (`Misafir_*`) left enabled |

### Tailscale (owner's phone / Mac away from home)

Outside the home the ISP resolver is used unless Tailscale DNS points at the Pi.
Order: UFW `tailscale0` `:53` UDP+TCP → ACL `tag:pi-gateway:53` (`group:owners`) →
test from the Mac/phone with `dig @100.x` (a `dig` on the Pi does not test UFW) → in
the admin console set the **global nameserver = Pi Tailscale IPv4** (not the LAN IP)
and enable override. No second global nameserver; the Pi runs `--accept-dns=false`.
Chrome Secure DNS, Android Private DNS and iCloud Private Relay bypass Tailscale DNS.
Details: [Tailscale](../how-to/tailscale.md).

## Coverage audit and bypass

`make audit-dns` compares active clients with recent query evidence. Missing
queries are not proof of bypass. `make remediate-dns` runs a strict audit
and prints unverified devices and the modem steps; `dns-coverage-weekly.sh` sends a
weekly summary.

Typical reasons for a bypass:

1. **Old DHCP lease** — the device still uses the previous DNS.
2. **Secondary DNS** — `.1` in the ZTE offer, a hard-coded DNS on the device (without
   the empty-destination `:53` drop), DoH, or IPv6 RDNSS.
3. **Android Private DNS** — Settings → Network → Private DNS → Off.
4. **iOS** — iCloud Private Relay / Limit IP Address Tracking.
5. **IPv6 RDNSS** — another IPv6 DNS server is announced.
6. **Smart TV / console** — DNS set manually in the device's network settings.

On other modems `NETWORK_MODE=adguard-dhcp` (modem DHCP off) gives full coverage;
not on the ZTE H3600P (see [AdGuard DHCP](../how-to/adguard-dhcp.md)).

**Device inventory:** to get the names from the H3600P DHCP/WLAN tables set
`MODEM_INVENTORY_ENABLED=true` and create `/etc/pi-gateway/modem-inventory.env`
(root, `0600`). `pi-gateway-modem-inventory.timer` takes a read-only snapshot every
5 minutes; MAC matches win over IP. A missing or stale snapshot makes the audit
`UNKNOWN`/`STALE` instead of treating an old ARP entry as a bypass; stale devices
leave the coverage denominator. NetAlertX and the audit share
`scripts/lib/modem_inventory.py` (`source`, `inventory_confidence`, `privacy_mac`,
`inventory_last_seen`). An unreadable NetAlertX database is reported separately
(`netalert_db_readable=0`). Manual run: `make modem-inventory`.

Transport: prefer `MODEM_URL=https://...` with a verified `MODEM_TLS_CA_FILE`. HTTP is
only used with an explicit `MODEM_ALLOW_HTTP=true` and logs a warning. An inventory
sync failure does not overwrite the last good snapshot. The smoke test checks
the last job result separately from snapshot freshness. See the
[operator reports](../how-to/operations.md#network-inventory-and-modem).

### NetAlertX device names and archive

When the router runs DHCP, the modem inventory timer also fills NetAlertX names
from fresh, exact MAC matches. Manual NetAlertX names are preserved. MAC entries
in the local `client-aliases.json` take precedence over modem labels. IP-only
aliases, conflicting names and placeholders are not imported. Unknown devices
remain unknown rather than being named after their vendor or address.

My Devices shows online and monitored-down devices. Favorites, new devices,
offline devices and the archive remain available as separate views. The `New`
flag expires after seven days; this does not delete device records.

Preview archival candidates on the Pi:

```bash
cd ~/pi-gateway
python3 scripts/lib/netalert_inventory.py archive \
  --db data/netalertx/db/app.db --snapshot data/modem-inventory.json
```

To apply the archive, add `--apply --backup "data/backups/netalertx-$(date -u +%Y%m%dT%H%M%SZ).db"`.
This verifies a private SQLite backup before updating any archive flags. Only
unidentified ARP records with locally administered MAC addresses that have been
offline for 30 days and are absent from the current modem inventory are candidates.
Names, favorites and down-alert devices are protected. Events and sessions are
not deleted. Use the Archived view to restore an individual device if needed.

## Browser, YouTube and server-side ads

DNS removes third-party ad **domains** (app SDKs, `doubleclick.net`). Same-origin and
server-side inserted ads remain (YouTube, Instagram in-feed, Netflix/Prime). Device-side
options if wanted: AdGuard for Safari or uBlock Origin Lite (Safari), uBlock Origin
(Chrome/Firefox), SponsorBlock (YouTube).

## Telling video stalls apart from DNS

```bash
VIDEO_TEST_IP=192.168.1.x make diagnose-video
```

Prints the device, a timestamp, the modem snapshot's `band` / `rssi` / `channel` (only if
fresh), Pi → device / gateway / internet loss and RTT, and the media domains the device
queried within `VIDEO_QUERY_RECENCY_SEC`. Compare 5 GHz and 2.4 GHz in separate windows.
No block in the query log does not prove the video transport is healthy; DoH/DoT/DoQ
and Wi-Fi radio conditions are separate evidence.

`VIDEO_PROBE_STATUS=OK|WARN|FAIL`: device loss above 20 % or RTT jitter (mdev) above
30 ms is `WARN` (exit 10); gateway/WAN loss or a failing Pi HTTPS probe is `FAIL`
(exit 1). The HTTPS probe only proves Pi → internet; client video does not pass through
the Pi. A client that drops 100 % of pings while `VIDEO_NEIGH` is
`REACHABLE|DELAY|PROBE` is filtering ICMP (Android/iOS), not disconnected. Repeat the
measurement while the video plays.

## Performance settings (Pi 4B, full stack)

- `ADGUARD_FILTER_PROFILE=balanced` — `aggressive` (~2.4 M rules) costs memory and lookup time.
- `ADGUARD_BLOCKED_TTL=300`.
- `ADGUARD_COVERAGE_AUDIT_ENABLED=false` — no 2,000-line audit per health tick; run `make audit-dns` manually.
- `ADGUARD_AUTO_HEAL=false`, `ADGUARD_DNS_AUTO_HEAL=true` (see above).
- `GATEWAY_VIDEO_DNS_PROBE=false` — no video DNS probe in the routine export.

The health timer runs every 5 minutes, the earthquake poll every 60 s. Run
`make adguard-tune` after changing the profile.

**Modem Wi-Fi and LAN (H3600P, as configured):** 5 GHz at **160 MHz** on channel
**44** (compatible with macOS `awdl0`), TX power 100 %; 2.4 GHz at **20 MHz** on channel
**6**. One SSID (band steering on), SSID isolation off (`PortIsolationEnable=0`, local
devices can see each other), DHCP lease 86400 s, **EDNS0 off** (`EDNS0Enable=0` — with
EDNS0 on, this ZTE firmware locks the custom LAN DNS1 and forces the ISP resolver),
guest SSID off. The Pi does not route client traffic; it only answers DNS, so it does
not limit Wi-Fi or internet throughput.

## Applying changes manually

```bash
ssh "$PI_USER@$PI_STATIC_IP" 'REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/apply-adguard-dns.sh'
ssh "$PI_USER@$PI_STATIC_IP" 'REMOTE_DIR=~/pi-gateway bash ~/pi-gateway/scripts/pi/apply-adguard-filters.sh'
```

`configure-adguard.sh` waits for the configuration API (`--api-only`), applies
DNS and filters, then checks the A response and the enabled filter count.
Requiring working filters before the repair would prevent a fresh or degraded
instance from recovering. The normal wait without flags remains strict.
Use `make dns-test` from the LAN for separate A and AAAA blocking checks.
An AAAA timeout is not a successful empty answer.

## After a reboot

Port 53 can take 30–90 seconds to open while the filters load. If the Mac uses the Pi
as its only resolver, wait for the Pi before troubleshooting.
