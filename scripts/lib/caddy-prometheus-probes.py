from pathlib import Path
import re
import sys


ACCOUNT_FILE = ".prometheus-health.bcrypt"
PROBES = {
    "gateway.home": ("/", "HEAD"),
    "status.home": ("/", "HEAD"),
    "dns.home": ("/login.html", "HEAD"),
    "logs.home": ("/healthcheck", "HEAD GET"),
    "grafana.home": ("/api/health", "HEAD"),
}
MARKER = "# BEGIN PROMETHEUS HEALTH AUTH"
OPTIONAL_SITES = {
    "logs": ("ENABLE_DOZZLE", "false"),
    "grafana": ("ENABLE_GRAFANA", "false"),
    "status": ("ENABLE_GATUS", "true"),
    "devices": ("ENABLE_NETALERTX", "false"),
}


def filter_panel_sites(config: str, domain: str, env) -> str:
    for label, (flag, default) in OPTIONAL_SITES.items():
        if (env.get(flag) or default) == "true":
            continue
        host = f"{label}.{domain}"
        # Only top-level closing braces are unindented in both templates.
        site = rf"(?m)^(?:http://)?{re.escape(host)} \{{\n(?:[ \t].*\n|\n)*\}}$"
        config, count = re.subn(site, f"# Disabled panel: {host}", config)
        if count != 1:
            raise ValueError(f"Expected exactly one optional Caddy site: {host}")
    return config


def add_probe_policy(config: str, account_file: Path) -> str:
    if not account_file.exists() and not account_file.is_symlink():
        return config
    if account_file.is_symlink() or not account_file.is_file() or account_file.stat().st_mode & 0o077:
        raise ValueError("Prometheus health verifier must be a private regular file")
    verifier = account_file.read_text().strip()
    if not re.fullmatch(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}", verifier):
        raise ValueError("Invalid Prometheus health verifier")
    if MARKER in config or re.search(r"(?m)^[ \t]*prometheus[ \t]+", config):
        raise ValueError("Unexpected pre-existing Prometheus auth policy")

    for host, (path, methods) in PROBES.items():
        if host.split(".")[0] in OPTIONAL_SITES and f"# Disabled panel: {host}" in config.splitlines():
            if re.search(rf"(?m)^{re.escape(host)}[ ,]", config):
                raise ValueError("Disabled Caddy site still present")
            continue
        aliases = r"(?:, panel\.home)?" if host == "gateway.home" else ""
        site = re.compile(
            r"(?ms)^(" + re.escape(host) + aliases + r" \{\n(?:(?!^\}).)*?)"
            r"^  basic_auth \{\n([ \t]+[^ \t\r\n]+[ \t]+[^ \t\r\n]+)\n[ \t]*\}"
        )
        def restrict(match: re.Match) -> str:
            if not re.search(r"(?m)^  tls ", match[1]):
                raise ValueError("Prometheus probe credentials require TLS")
            admin = match[2].strip()
            if admin.split()[0] == "prometheus":
                raise ValueError("Prometheus health account must be distinct from the administrator")
            # LAN IP provisioning copies the first literal basic_auth block.
            rule = (
                "  @notPrometheusProbe {\n    not {\n"
                f"      host {host}\n      method {methods}\n      path {path}\n"
                "    }\n  }\n"
                "  @prometheusProbe {\n"
                f"    host {host}\n    method {methods}\n    path {path}\n"
                "  }\n"
                "  route {\n"
                "    handle @notPrometheusProbe {\n"
                f"      basic_auth {{\n        {admin}\n      }}\n"
                "    }\n"
                "    handle @prometheusProbe {\n"
                f"      basic_auth {{\n        {admin}\n        prometheus {verifier}\n      }}\n"
                "    }\n"
                "  }"
            )
            return match[1] + rule

        config, count = site.subn(restrict, config)
        if count != 1:
            raise ValueError("Expected exactly one Caddy HTTPS health site")

    return config.rstrip() + "\n\n" + MARKER + "\n"


if __name__ == "__main__":
    try:
        config = sys.stdin.read()
        result = add_probe_policy(config, Path(sys.argv[1]))
        sys.stdout.write(result)
    except (OSError, ValueError) as error:
        sys.exit(str(error))
