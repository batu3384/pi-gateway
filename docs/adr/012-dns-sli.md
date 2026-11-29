# ADR 012: DNS availability measured with real queries

- Date: 2026-11-25
- Status: Accepted

## Context
The DNS SLO (99.9 %) had no SLI: the Gatus "DNS" check fetched the AdGuard admin page over HTTP and Unbound was not checked.

## Decision
Gatus queries AdGuard (local rewrite and a recursive name) and Unbound over DNS every minute and exports metrics. VictoriaMetrics scrapes them; Grafana shows 24-hour and 30-day availability against the SLO.

## Consequences
The SLO is measurable. The probes run from inside the stack, so they do not cover client-side paths such as the modem's DNS2.
