"""Probe Tailscale Serve pages and their same-origin assets with TLS verification."""

from html.parser import HTMLParser
import os
import subprocess
import sys
from urllib.parse import urljoin, urlsplit


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            path = attrs.get("src")
        elif tag == "link" and "stylesheet" in (attrs.get("rel") or "").split():
            path = attrs.get("href")
        else:
            return
        if not path:
            return
        parsed = urlsplit(path)
        if parsed.netloc or parsed.scheme:
            return
        suffix = ".js" if tag == "script" else ".css"
        if parsed.path.endswith(suffix):
            self.files.setdefault(suffix, path)


def request(host, ip, port, path, types, *, redirect=None, disabled=False):
    base = f"https://{host}" + (f":{port}" if port != "443" else "")
    url = urljoin(base + "/", path)
    if not url.startswith(base + "/"):
        raise ValueError("Unexpected panel origin")
    result = subprocess.run(
        ["curl", "-q", "-gsS", "--max-time", "8", "--max-filesize", "16777216", "--resolve", f"{host}:{port}:{ip}",
         "-w", "\n%{http_code}\t%{content_type}\t%{redirect_url}", url],
        capture_output=True, check=True, timeout=10,
    )
    body, _, meta = result.stdout.rpartition(b"\n")
    status, mime, location = meta.decode().split("\t")
    if disabled:
        if status != "404":
            raise ValueError(f"Disabled panel reachable: {path}")
    elif redirect is not None:
        if status != "302" or location != redirect:
            raise ValueError("Unexpected panel redirect")
    elif status != "200" or not body or mime.split(";")[0].lower() not in types:
        raise ValueError("Unexpected panel response")
    return body


def probe(host, ip, spider):
    def page(path, port="443", assets=True):
        html = request(host, ip, port, path, {"text/html"})
        if not assets:
            return
        parser = Assets()
        parser.feed(html.decode("utf-8", errors="replace"))
        for suffix, types in ((".js", {"text/javascript", "application/javascript"}), (".css", {"text/css"})):
            if suffix not in parser.files:
                raise ValueError(f"Missing {suffix} reference")
            request(host, ip, port, urljoin(path, parser.files[suffix]), types)

    page("/")
    page("/p/dns/login.html")
    for flag, route, default in (("GATUS", "status", "true"), ("NETALERTX", "devices", "false"),
                                 ("GRAFANA", "grafana", "false"), ("DOZZLE", "logs", "false")):
        if (os.getenv(f"ENABLE_{flag}") or default) != "true":
            request(host, ip, "443", f"/p/{route}/", (), disabled=True)
    if (os.getenv("ENABLE_NETALERTX") or "false") == "true":
        page("/p/devices/")
    if (os.getenv("ENABLE_GATUS") or "true") == "true":
        port = os.getenv("GATUS_TS_PORT") or "8444"
        request(host, ip, "443", "/p/status/", (), redirect=f"https://{host}:{port}/")
        page("/", port, assets=False)
        request(host, ip, port, "/js/app.js", {"application/javascript", "text/javascript"})
        request(host, ip, port, "/css/app.css", {"text/css"})
    for service, route, default, path in (("GRAFANA", "grafana", "8445", "/login"), ("DOZZLE", "logs", "8446", "/")):
        if os.getenv(f"ENABLE_{service}") == "true":
            port = os.getenv(f"{service}_TS_PORT") or default
            request(host, ip, "443", f"/p/{route}/", (), redirect=f"https://{host}:{port}/")
            page(path, port)
    if os.getenv("ENABLE_VAULTWARDEN") == "true":
        request(host, ip, os.getenv("VAULTWARDEN_TS_PORT") or "8443", "/alive", {"application/json"})
    if spider:
        request(host, ip, "443", "/panel", (), redirect=f"https://{host}/panel/")
        page("/panel/", assets=False)
        request(host, ip, "443", "/panel/spider-web.js", {"application/javascript", "text/javascript"})
        request(host, ip, "443", "/panel/icon.svg", {"image/svg+xml"})
        request(host, ip, "443", "/panel/manifest.json", {"application/json", "application/manifest+json"})


if __name__ == "__main__":
    probe(sys.argv[1], sys.argv[2], sys.argv[3] == "true")
