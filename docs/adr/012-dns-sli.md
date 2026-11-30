# ADR 012: DNS availability measured with real queries

- Date: 2026-11-25
- Status: Accepted

## Context
The DNS SLO (99.9 %) had no SLI: the Gatus "DNS" check fetched the AdGuard admin page over HTTP and Unbound was not checked.

## Decision
Gatus checks AdGuard's local, recursive, and blocking paths. Unbound is a separate
diagnostic. Grafana reports the lowest of the three AdGuard success rates only
when all three have at least 99% of the expected scrapes. Missing data is not
reported as either success or downtime.

## Consequences
The on-host dashboard still cannot measure a Pi-wide outage or the modem's
DNS2. Schedule `bash scripts/mac/probe-lan-dns.sh <Pi-IP> <local-record>
<expected-IPv4>` on a different, always-on LAN host to measure the direct Pi
path independently. The result exits nonzero on failure and prints one line per
check. Keep the log on that host.
