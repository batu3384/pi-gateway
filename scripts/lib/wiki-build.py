#!/usr/bin/env python3
"""Generate the GitHub Wiki from the repository docs (the docs are the single source).

    wiki-build.py OUT_DIR [REPO_URL]

Every Markdown file under docs/ (except docs/archive) becomes one wiki page named after
its path (docs/how-to/restore.md -> "How-to-Restore"); README.md becomes Home. Links
between docs are rewritten to wiki page names, links to other repository files point at
the repository on GitHub, and _Sidebar.md lists the pages by section.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECTIONS = ("tutorials", "how-to", "reference", "explanation", "adr")
LINK = re.compile(r"(\[[^\]]*\]\()([^)\s]+)(\))")


def page_name(rel: Path) -> str:
    if rel == Path("README.md"):
        return "Home"
    parts = list(rel.with_suffix("").parts[1:])  # drop "docs"
    if parts[-1] == "README":
        parts[-1] = "index"
    words = "-".join(parts).replace("_", "-").split("-")
    return "-".join(w[:1].upper() + w[1:] for w in words if w)


def sources() -> list[Path]:
    docs = [p.relative_to(ROOT) for p in sorted((ROOT / "docs").rglob("*.md")) if "archive" not in p.parts]
    return [Path("README.md"), *docs]


def title(path: Path) -> str:
    for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return page_name(path)


def render(rel: Path, pages: dict[Path, str], repo_url: str) -> str:
    text = (ROOT / rel).read_text(encoding="utf-8")

    def fix(m: re.Match[str]) -> str:
        target = m.group(2)
        if re.match(r"^[a-z]+:", target) or target.startswith("#"):
            return m.group(0)
        path, _, anchor = target.partition("#")
        resolved = Path(os.path.normpath(rel.parent / path))
        if resolved in pages:
            new = pages[resolved] + (f"#{anchor}" if anchor else "")
        else:
            kind = "tree" if (ROOT / resolved).is_dir() else "blob"
            new = f"{repo_url}/{kind}/master/{resolved.as_posix()}" + (f"#{anchor}" if anchor else "")
        return m.group(1) + new + m.group(3)

    note = f"<!-- Generated from {rel.as_posix()} by scripts/lib/wiki-build.py; edit the repository file. -->\n"
    return note + LINK.sub(fix, text)


def build(out: Path, repo_url: str) -> list[str]:
    out.mkdir(parents=True, exist_ok=True)
    pages = {src: page_name(src) for src in sources()}
    for src, name in pages.items():
        (out / f"{name}.md").write_text(render(src, pages, repo_url), encoding="utf-8")
    side = ["**Pi Gateway**", "", "* [Home](Home)"]
    for section in SECTIONS:
        items = [(src, name) for src, name in pages.items() if len(src.parts) > 2 and src.parts[1] == section]
        if items:
            side += ["", f"**{section.replace('-', ' ').capitalize()}**", ""]
            side += [f"* [{title(src)}]({name})" for src, name in items]
    (out / "_Sidebar.md").write_text("\n".join(side) + "\n", encoding="utf-8")
    return sorted(pages.values())


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__.strip(), file=sys.stderr)
        sys.exit(2)
    names = build(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "https://github.com/batu3384/pi-gateway")
    print(f"[wiki-build] {len(names)} pages")
