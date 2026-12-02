# Prometheus restart pilot v1

The pilot includes a durable operation contract, an SSH-to-local-socket relay,
and an opt-in systemd socket worker. It is not installed by normal deployment.
The administrative SSH service and OpenBot broker stay separate.

`host/prometheus-restart.sshd_config` is a standalone listener template. It binds
`127.0.0.1:2225` and accepts only the dedicated `prometheus-restart` account.
Provision exactly one dedicated client key for this pilot: keys sharing the
account would share its operation history and authority. The account needs no
sudo, Docker, or OpenBot group membership. The listener config, host key, authorized keys and forced
entry point must be root-owned and outside the login user's writable paths.
Do not use this template as an administrative SSH drop-in.

The forced entry point accepts the exact command `prometheus-restart`, no
arguments, and one LF-terminated frame of at most 1,024 bytes. It requires
EOF before dispatch; pipelined or incomplete frames do not reach the broker.
The only destination is `/run/prometheus-restart/broker.sock`. The relay
requires Linux `SO_PEERCRED` to report UID 0 on that endpoint. The local
handler likewise requires the dedicated, non-root login UID from trusted
server configuration, then calls `RestartPilot.respond` with the fixed
principal. The request cannot choose a command, principal or service.

`host/systemd/prometheus-restart.socket` gives the dedicated group access to a
root-owned socket. The worker still checks the exact account UID. The worker
owns a private operation journal and uses the local Docker socket itself; it
never grants Docker access to the SSH account. Install the three
`scripts/lib/prometheus-restart-{broker,pilot,ssh}.py` files together in the
root-owned `/usr/local/lib/prometheus-restart` directory during approved
staging only.

Without a root-owned `0600` policy at `/etc/prometheus-restart/policy.json`
the worker denies access. For staging, fill in the actual Compose labels and
use a new revision each time access is re-enabled:

```json
{"project":"compose","workingDirectory":"/home/operator/pi-gateway/compose","revision":"staging-1"}
```

The only supported service is `gateway-state` on its project's default network.
The worker checks the project, working directory, service, instance ID and
policy again before Docker dispatch. A restart is verified only if the same
container has a new start time and answers `/state.json` with the expected
HTTP 200 JSON shape. This does not prove that the exported snapshot is fresh
or that unrelated services are healthy.

The relay never retries a request. If a confirmation reply is missing, read
`status` using the same operation ID. A successful Docker command without a
successful readiness check returns `not_ready`; an ambiguous dispatch returns
`unknown` and blocks new writes. Stop accepting new connections and revoke
the policy to suspend the pilot. Neither action undoes a restart already
dispatched to Docker.

Local tests cover framing, denied peers, target changes, revocation, repeat
confirmation, and HTTP readiness without restarting a real service. The
GitHub-hosted Linux acceptance step starts the actual systemd units, loopback
OpenSSH listener and a disposable Compose project using the pinned
`gateway-state` image. It refuses an existing pilot account, unit, path or
container rather than modifying it. The test checks the socket UID boundary,
host pin and login restrictions before accepting the pilot as working. The
production management-network bind, firewall and key provisioning are not
validated by this fixture. Do not run it on a live host.
