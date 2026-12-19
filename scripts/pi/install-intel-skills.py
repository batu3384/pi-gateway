"""Check or add only missing rollout skills; never replace live agent customizations."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3

SKILLS = {
    "iron": "personal-planning",
    "spider": "career-evidence",
    "jarvis": "gateway-history",
    "cipher": "interview-practice",
    "dijitalüni": "academic-preflight",
}
SOURCES = Path(__file__).resolve().parents[2] / "config/openbot/fleet/skills"


def install(root, apply=False):
    root = root.resolve(strict=True)
    if not apply:
        print("Read-only check")
    database = root / "config/OpenBot/openbot.db"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
        agents = [json.loads(a) for (a,) in db.execute("SELECT agent_json FROM projection_agents")]
    missing = {}
    for name, skill in SKILLS.items():
        matches = [a for a in agents if a.get("name", "").lower() == name]
        if len(matches) != 1:
            raise ValueError(f"{skill}: missing or ambiguous agent")
        workspace = Path(matches[0]["workspacePath"]).resolve(strict=True)
        valid = (
            workspace.parent == root / "OpenBot/Agents"
            if name == "dijitalüni"
            else workspace == root / "fleet" / name
        )
        if not valid or workspace.stat().st_uid != os.getuid():
            raise ValueError(f"{skill}: unexpected workspace")
        content = (SOURCES / skill / "SKILL.md").read_bytes()
        for tree in (".agents", ".claude"):
            base = workspace / tree / "skills"
            target = base / skill / "SKILL.md"
            if not base.is_dir() or target.resolve() != target or target.is_symlink():
                raise ValueError(f"{skill}: unexpected path")
            if target.exists():
                if target.read_bytes() != content:
                    raise ValueError(f"{skill}: customized copy preserved")
            else:
                missing[target] = content
    if apply:
        for target, content in missing.items():
            target.parent.mkdir(exist_ok=True)
            with target.open("xb") as file:
                file.write(content)
    print(f"agents={len(SKILLS)} missing_before={len(missing)} created={len(missing) if apply else 0}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    install(Path(os.getenv("OPENBOT_DATA_ROOT", "/mnt/ssd/openbot-native")), args.apply)
