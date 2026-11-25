"""The wiki generated from docs/ has no dangling internal page links."""
from __future__ import annotations

import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "lib" / "wiki-build.py"
spec = importlib.util.spec_from_file_location("wiki_build", SCRIPT)
wiki = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(wiki)


class WikiBuildTest(unittest.TestCase):
    def test_pages_and_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            names = set(wiki.build(out, "https://github.com/example/repo"))
            self.assertIn("Home", names)
            self.assertIn("How-To-Restore", names)
            dangling = []
            for page in out.glob("*.md"):
                for target in re.findall(r"\]\(([^)\s]+)\)", page.read_text(encoding="utf-8")):
                    if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                        continue
                    if target.split("#", 1)[0] not in names:
                        dangling.append(f"{page.name} -> {target}")
            self.assertEqual(dangling, [])


if __name__ == "__main__":
    unittest.main()
