# Prometheus observer v1

**Status: local protocol implementation, not deployed.** This is separate from the
OpenBot operations broker. The observer itself does not install an account,
accept network connections, read credentials, run subprocesses, or expose any
mutation.

`scripts/lib/prometheus-observer.py` accepts one UTF-8 JSON request terminated by
LF (maximum 1,024 bytes, including LF). Only `version` (integer) and `operation`
(string) are allowed; duplicate or additional fields are invalid. The process
answers once on stdout and exits. The `--ssh` entry point additionally accepts
only the exact `SSH_ORIGINAL_COMMAND` value `prometheus-observer` and has a
five-second deadline; the caller's command is never executed.

| Operation | Successful response fields, in addition to `version` and `operation` |
|---|---|
| `capabilities` | `readOnly: true`, `operations`: supported operation names |
| `host.health` | `source: "linux.procfs"`, `sampledAt`: UTC ISO 8601 time, `sample`: `uptimeSeconds`, `load1`, and `memory` (`totalBytes` and `availableBytes`) |

An unavailable metric is `null`, not zero. `load1` is the one-minute load
average, not CPU utilization. `sampledAt` is the Pi's sampling time, not a check
of clock synchronization or client-to-service latency. The command exposes no
hostnames, logs or network addresses. An error response contains only
`version` and a fixed `error` code; process exit zero is not enough to call it
successful. Clients check version, operation, capability and result bounds
before accepting a sample.

Run the local protocol tests with:

```sh
python3 -B -m unittest discover -s tests -p 'test_prometheus_observer.py'
```

`host/prometheus-observer.sshd_config` is a **stand-alone** listener template,
not a drop-in for the administrative SSH service. It defaults to loopback:2224,
requires a separate host key and permits only the observer identity and a fixed
server-side command. The Mac client uses a dedicated identity and an
out-of-band Ed25519 host key. It does not read system or user SSH configuration,
use an agent, multiplex sessions or fall back to the administrative identity.
Pairing must supply the exact endpoint port.

CI exercises this template in a disposable Linux container. The test uses
temporary keys and a root-owned observer entry point, checks that the account
has no supplementary groups, reads real `/proc` metrics, and requires
shell, PTY, forwarding, unknown-key and wrong-host-pin attempts to fail.
It must not be run directly on a live host. The staging test does not establish
that a specific Pi's firewall or separate administrator account is correct.

The first Linux staging deployment still needs a dedicated unprivileged
account, root-owned configuration/entry point/key records, a bind on the
approved management interface, and a successful authorized handshake. Verify
the observer account has no Docker, sudo, administrative SSH keys or
OpenBot-broker access. Verify shell, PTY, forwarding, unknown identity and
different host-key attempts are rejected. The Mac access card can pair and
read manually using its configured Pi IP; no background polling uses this
endpoint. The pin and path to the dedicated client key stay in local
preferences, outside application backup and diagnostic exports. The private
key itself stays at its original path.
