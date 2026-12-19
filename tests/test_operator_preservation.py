from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PI = ROOT / "scripts/pi"
LIB = ROOT / "scripts/lib"


class OperatorPreservation(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = dict(os.environ, REMOTE_DIR=str(self.root), OPENBOT_OWNER_NAME="Test",
                        OPENBOT_DATA_ROOT=str(self.root), OPENBOT_STATE_DIR=str(self.root))

    def test_panel_probe_rejects_stale_mount_and_invalid_http_without_restarting(self):
        docker = self.root / "docker"
        docker.write_text("""#!/bin/sh
echo "$*" >> "$REMOTE_DIR/calls"
case "$1:$2:$3" in
    exec:glance:cat) exit "$READ_RC" ;;
    exec:*:cat) exit 0 ;;
    exec:caddy:wget) echo "$REPLY"; exit "$HTTP_RC" ;;
    exec:glance:wget) echo '{"storage_degraded":0}' ;;
    *) exit 9 ;;
esac
""")
        docker.chmod(0o700)
        valid = '{"storage_degraded":0}'
        for read, http, reply, success in [(0, 0, valid, True), (1, 0, valid, False),
                                          (0, 1, valid, False), (0, 0, "storage_degraded", False),
                                          (0, 0, '{"storage_degraded":false}', False)]:
            env = dict(self.env, PATH=f"{self.root}:{os.environ['PATH']}",
                       READ_RC=str(read), HTTP_RC=str(http), REPLY=reply)
            result = subprocess.run(["bash", PI / "container-restart-watchdog.sh", "--check-panels"],
                                    env=env, capture_output=True, timeout=10)
            self.assertEqual(result.returncode == 0, success, result)
        self.assertTrue(all(line.startswith("exec ") for line in
                            (self.root / "calls").read_text().splitlines()))

    def test_netalert_failed_inspection_or_integrity_never_moves_the_database(self):
        db_dir = self.root / "data/netalertx/db"
        db_dir.mkdir(parents=True)
        db = db_dir / "app.db"
        db.write_bytes(b"invalid SQLite data" * 100)
        for name in ("docker", "sudo", "chown", "chmod", "setfacl"):
            tool = self.root / name
            tool.write_text("""#!/bin/sh
if [ "$1" = inspect ]; then echo false; exit "$INSPECT_RC"; fi
echo "$0 $*" >> "$REMOTE_DIR/unexpected"
exit 1
""")
            tool.chmod(0o700)
        for rc in ("0", "1"):
            env = dict(PATH=f"{self.root}:{os.environ['PATH']}", REMOTE_DIR=str(self.root), INSPECT_RC=rc)
            result = subprocess.run(["bash", PI / "ensure-netalert-db-access.sh"], env=env,
                                    capture_output=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((self.root / "unexpected").exists())
            self.assertEqual(db.read_bytes(), b"invalid SQLite data" * 100)
            self.assertEqual(list(db_dir.iterdir()), [db])

    def test_gateway_update_never_replaces_openbot_memory_policy(self):
        source = self.root / "host/systemd/openbot.service.d/pi-gateway.conf"
        source.parent.mkdir(parents=True)
        source.write_text("[Service]\nMemoryMax=2600M\n")
        script = (PI / "install-privileged-scripts.sh").read_text()
        block = script[script.index('  _mem_src='):script.index('  unset _mem_src')]
        harness = """
set -eu
_pi_state_user=fixture
log() { echo "$*"; }
run_root() {
    case "$1" in
        cmp) return 1 ;;
        test) return 0 ;;
        *) echo "$1" >> "$REMOTE_DIR/changes" ;;
    esac
}
"""
        env = dict(self.env, OPENBOT_DATA_ROOT=str(self.root / "not-installed"))
        subprocess.run(["bash", "-s"], input=harness + block, env=env, check=True, text=True, capture_output=True)
        self.assertFalse((self.root / "changes").exists())

    def test_existing_fleet_is_not_a_template_destination(self):
        workspace = self.root / "fleet/spider"
        workspace.mkdir(parents=True)
        prompt = workspace / "AGENTS.md"
        prompt.write_text("personal")
        for options in (["--files-only"], ["--export", str(workspace.parent)], []):
            result = subprocess.run(["bash", PI / "setup-openbot-fleet.sh", *options],
                                    env=self.env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        self.assertEqual(prompt.read_text(), "personal")
        self.assertEqual(list(workspace.iterdir()), [prompt])

    def test_config_sync_preserves_pi_only_values_without_printing_them(self):
        stage = self.root / "stage"
        stage.mkdir()
        current = self.root / ".env"
        current.write_text("TAILSCALE_API_KEY=pi-only\nOPENBOT_STATE_DIR=/saved\nENABLE_GRAFANA=true\n")
        (stage / "pi-gateway.env.new").write_text('TAILSCALE_API_KEY=""\nENABLE_GRAFANA=false\n')
        script = (ROOT / "scripts/mac/sync-rendered-configs.sh").read_text()
        remote = script.split("<<'REMOTE'\n", 1)[1].split('if [[ -f "${STAGE}/dhcpcd.conf"', 1)[0]
        result = subprocess.run(["bash", "-s"], input=remote, text=True, capture_output=True, check=True,
                                env=dict(PATH=os.environ["PATH"], REMOTE_DIR=str(self.root), CFG_STAGE=str(stage)))
        self.assertNotIn("pi-only", result.stdout + result.stderr)
        self.assertEqual(set(current.read_text().splitlines()),
                         {"TAILSCALE_API_KEY=pi-only", "OPENBOT_STATE_DIR=/saved", "ENABLE_GRAFANA=false"})
        self.assertEqual(current.stat().st_mode & 0o777, 0o600)

    def test_manual_rotation_preserves_shared_aliases(self):
        fleet = self.root / "fleet/shared"
        shared = self.root / "OpenBot/Shared"
        fleet.mkdir(parents=True)
        shared.mkdir(parents=True)
        content = "# History\n" + "- record\n" * 200
        canonical = shared / "tech_radar.md"
        canonical.write_text(content)
        (fleet / canonical.name).symlink_to("../../OpenBot/Shared/tech_radar.md")
        os.link(canonical, fleet / "culture_library.md")
        subprocess.run(["bash", PI / "fleet-shared-rotate.sh"], check=True, capture_output=True,
                       env=dict(self.env, OPENBOT_FLEET_ROOT=str(fleet.parent), FLEET_SHARED_MAX_LINES="10"))
        self.assertEqual(canonical.read_text(), content)
        self.assertTrue((fleet / "tech_radar.md").samefile(canonical))
        self.assertTrue((fleet / "culture_library.md").samefile(canonical))
        self.assertFalse((fleet / "archive").exists())

    def test_legacy_rollback_refused_before_sync(self):
        source = self.root / "releases/20260101-000000-abc/scripts/pi"
        source.mkdir(parents=True)
        (source / "post-deploy-code.sh").write_text('bash "$SCRIPT_DIR/heal-openbot-fleet.sh"')
        env = dict(self.env, PI_GATEWAY_RELEASES_DIR=str(self.root / "releases"))
        result = subprocess.run(["bash", PI / "deploy-release.sh", "rollback", "20260101-000000-abc"],
                                env=env, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"legacy rollback", result.stderr)

    def test_storage_recovery_only_resumes_a_service_it_stopped(self):
        subprocess.run(["bash", "-euc", """
            source "$1"
            PI_GATEWAY_RUNTIME_DIR="$REMOTE_DIR"
            STORAGE_DEGRADED_FLAG="$REMOTE_DIR/degraded"
            ensure_runtime_dir() { :; }
            ssd_mount_healthy() { return 0; }
            sudo() { shift; "$@"; }
            systemctl() {
                case "$1" in
                    is-active) test -e "$REMOTE_DIR/running" ;;
                    is-enabled) return 0 ;;
                    stop) mv "$REMOTE_DIR/running" "$REMOTE_DIR/stopped" ;;
                    start) mv "$REMOTE_DIR/stopped" "$REMOTE_DIR/running"; echo start >>"$REMOTE_DIR/log" ;;
                    *) exit 2 ;;
                esac
            }
            resume_openbot_after_storage
            test ! -e "$REMOTE_DIR/running"
            touch "$REMOTE_DIR/running"
            resume_openbot_after_storage
            stop_openbot_for_storage
            touch "$STORAGE_DEGRADED_FLAG"
            if resume_openbot_after_storage; then exit 3; fi
            mv "$STORAGE_DEGRADED_FLAG" "$REMOTE_DIR/cleared"
            resume_openbot_after_storage
            resume_openbot_after_storage
        """, "test", LIB / "stack-health.sh"], env=self.env, check=True)
        self.assertEqual((self.root / "log").read_text(), "start\n")

    def test_user_restore_requires_attachments_without_following_links(self):
        helper = [sys.executable, LIB / "recovery-sqlite.py"]
        live = self.root / "live"
        stage = self.root / "stage"
        stage.mkdir()
        state = live / "config/OpenBot"
        state.mkdir(parents=True)
        data = live / "OpenBot/Shared/Data"
        data.mkdir(parents=True)
        args = [*helper, "stage", live, "--stage", stage, "--openbot", state,
                "--native", live, "--require", "openbot/openbot.db"]
        self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
        with closing(sqlite3.connect(state / "openbot.db")) as db, db:
            db.executescript("""
                create table projection_agents(agent_json text);
                create table projection_agent_routines(routine_id text);
                create table projection_attachments(path text);
                insert into projection_attachments values('/home/test/OpenBot/Shared/Transfers/issue.pdf');
            """)
            db.execute("insert into projection_agents values(?)",
                       (json.dumps({"workspacePath": "/home/test/OpenBot/Agents/student"}),))
        with closing(sqlite3.connect(data / "agent-data.db")) as db, db:
            db.execute("create table openbot_metadata(id integer)")
        subprocess.run(args, capture_output=True, check=True)
        (stage / "recovery").mkdir()
        manifest = stage / "recovery/sqlite-manifest.txt"
        (stage / manifest.name).rename(manifest)
        workspace = stage / "openbot-user/Agents/student"
        workspace.mkdir(parents=True)
        (workspace / "note.md").write_text("note")
        verify = [*helper, "verify", stage]
        self.assertNotEqual(subprocess.run(verify, capture_output=True).returncode, 0)
        attachment = stage / "openbot-user/Shared/Transfers/issue.pdf"
        attachment.parent.mkdir()
        attachment.write_bytes(b"report")
        subprocess.run(verify, capture_output=True, check=True)
        attachment.rename(self.root / "external")
        attachment.symlink_to(self.root / "external")
        self.assertNotEqual(subprocess.run(verify, capture_output=True).returncode, 0)
        manifest.write_text("")
        self.assertIn(b"manifest", subprocess.run(verify, capture_output=True).stderr)

    def test_adguard_configuration_can_repair_missing_filters(self):
        for name, body in {
            "curl": """case "$*" in
                *dns_info*) echo '{}' ;;
                *filtering/status*) echo "$FILTER_STATUS" ;;
            esac""",
            "dig": """echo ';; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 32'
echo ';; flags: qr rd ra; QUERY: 1, ANSWER: 1, AUTHORITY: 0, ADDITIONAL: 0'
echo 'cloudflare.com. 60 IN A 104.16.132.229'""",
        }.items():
            path = self.root / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o700)
        env = dict(self.env, PATH=f"{self.root}:{os.environ['PATH']}", AGH_ADMIN_PASSWORD="",
                   ADGUARD_BOOT_WAIT_SEC="2", ADGUARD_MIN_FILTER_RULES="100000")
        cmd = ["bash", PI / "wait-adguard-dns.sh"]
        status = {"enabled": True, "filters": [{"rules_count": 200000, "enabled": False}]}
        env["FILTER_STATUS"] = json.dumps(status)
        subprocess.run([*cmd, "--api-only"], env=env, capture_output=True, check=True, timeout=6)
        self.assertNotEqual(subprocess.run(cmd, env=env, capture_output=True, timeout=6).returncode, 0)
        status["filters"][0]["enabled"] = True
        env["FILTER_STATUS"] = json.dumps(status)
        subprocess.run(cmd, env=env, capture_output=True, check=True, timeout=6)

    def test_dns_readiness_rejects_empty_answer(self):
        for name, body in {
            "curl": """echo '{"filters":[{"rules_count":150000}]}'""",
            "dig": """echo ';; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 32'
echo ';; flags: qr rd ra; QUERY: 1, ANSWER: 0, AUTHORITY: 0, ADDITIONAL: 0'""",
        }.items():
            path = self.root / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o700)
        env = dict(self.env, PATH=f"{self.root}:{os.environ['PATH']}", AGH_ADMIN_PASSWORD="",
                   ADGUARD_BOOT_WAIT_SEC="1")
        result = subprocess.run(["bash", PI / "wait-adguard-dns.sh"], env=env, capture_output=True, timeout=8)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"hazir olmadi", result.stdout)
