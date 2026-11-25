"""Relative links in the Markdown docs must point to files that exist."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


class DocsLinksTest(unittest.TestCase):
    def test_relative_links_resolve(self) -> None:
        broken = []
        for md in sorted(ROOT.glob("*.md")) + sorted((ROOT / "docs").rglob("*.md")) + sorted((ROOT / "wiki").glob("*.md")):
            if "archive" in md.parts:
                continue
            for target in LINK.findall(md.read_text(encoding="utf-8")):
                if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                    continue
                path = target.split("#", 1)[0]
                if not path:
                    continue
                if md.parent.name == "wiki" and not path.endswith(".md") and "/" not in path:
                    path += ".md"  # GitHub wiki page links
                if not (md.parent / path).exists():
                    broken.append(f"{md.relative_to(ROOT)} -> {target}")
        self.assertEqual(broken, [], "broken links:\n" + "\n".join(broken))


if __name__ == "__main__":
    unittest.main()
