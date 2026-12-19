from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

LIB = Path(__file__).resolve().parents[1] / "scripts/lib"
OPS = runpy.run_path(str(LIB / "personal-ops.py"))
INTEL = runpy.run_path(str(LIB / "personal_intel.py"))
NOW = "2026-12-12T10:00:00Z"
LATER = "2026-12-12T11:00:00Z"
INFRA = runpy.run_path(str(LIB / "infra_intel.py"))
CAREER = runpy.run_path(str(LIB / "career_intel.py"))
INSTALLER = runpy.run_path(str(LIB.parent / "pi/install-intel-skills.py"))


class Rollout(unittest.TestCase):
    def test_custom_skill_blocks_entire_install_before_first_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            state = root / "config/OpenBot"
            state.mkdir(parents=True)
            with closing(sqlite3.connect(state / "openbot.db")) as db, db:
                db.execute("CREATE TABLE projection_agents(agent_json)")
                for name, skill in INSTALLER["SKILLS"].items():
                    workspace = root / ("OpenBot/Agents" if name == "dijitalüni" else "fleet") / name
                    for tree in (".agents", ".claude"):
                        (workspace / tree / "skills").mkdir(parents=True)
                    db.execute(
                        "INSERT INTO projection_agents VALUES(?)",
                        (json.dumps({"name": name, "workspacePath": str(workspace)}),),
                    )
            last = workspace / ".agents/skills" / skill / "SKILL.md"
            last.parent.mkdir()
            last.write_text("custom")
            with self.assertRaises(ValueError):
                INSTALLER["install"](root, True)
            self.assertEqual(list(root.rglob("SKILL.md")), [last])
            self.assertEqual(last.read_text(), "custom")

    def test_optional_database_recovery_and_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "OpenBot/Shared/Data/personal-ops.db"
            path.parent.mkdir(parents=True)
            with closing(OPS["connect"](path)):
                INTEL["run"](path, "observe", {}, NOW)
            stage = root / "stage"
            stage.mkdir()
            rel = "openbot-user/Shared/Data/personal-intel.db"
            subprocess.run(
                [
                    sys.executable,
                    LIB / "recovery-sqlite.py",
                    "stage",
                    root,
                    "--stage",
                    stage,
                    "--native",
                    root,
                    "--require",
                    rel,
                ],
                check=True,
                capture_output=True,
            )
            self.assertIn(rel, (stage / "sqlite-manifest.txt").read_text().splitlines())
            with closing(sqlite3.connect(stage / rel)) as copy:
                self.assertEqual(copy.execute("PRAGMA quick_check").fetchone()[0], "ok")


class Career(unittest.TestCase):
    def test_documents_require_explicit_selection_and_refuse_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cv = root / "one.pdf"
            cv.write_bytes(b"%PDF-1.4\n%%EOF")
            docs = CAREER["documents"]
            args = dict(
                selected={"cv": {"name": cv.name}}, required={"cv": "old"}, max_bytes=1024, package="out.zip"
            )
            self.assertEqual(docs(root, self.today, **args)["issues"]["cv"], "version_mismatch")
            self.assertFalse((root / "out.zip").exists())
            args["required"]["cv"] = None
            self.assertTrue(docs(root, self.today, **args)["packed"])
            (root / "other.pdf").symlink_to(cv)
            args["selected"]["cv"]["name"] = "other.pdf"
            with self.assertRaises(OSError):
                docs(root, self.today, **args)

    def test_rehearsal_does_not_invent_cv_or_store_answers(self):
        result = CAREER["rehearsal"](
            self.db, self.today, platform="a", job="1", english=True, answer="private answer"
        )
        self.assertIsNone(result["cv_reference"])
        self.assertNotIn("private answer", str(result))
        self.assertEqual(result["feedback"]["delivery"], "add_evidence")
        self.assertIn("sql", result["questions"][1]["question"])

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.today = datetime.fromisoformat(NOW.replace("Z", "+00:00")).date()
        self.db.executescript("""
            CREATE TABLE ilan(platform,ilan_id,baslik,sirket,ozet,ilan_aktif);
            CREATE TABLE basvuru(platform,ilan_id,tarih,cv_eksen,cv_dosya);
            CREATE TABLE basvuru_olay(platform,ilan_id,olay_turu,olay_zamani,zaman_bilinmiyor);
            INSERT INTO ilan VALUES('a','1','Backend','Example','SQL',1),('b','2','Backend','Example','SQL',1);
            INSERT INTO basvuru VALUES('a','1','2026-10-01','backend',NULL),
                ('a','3','2026-10-02','backend',NULL),('b','2','2026-12-11','backend',NULL);
            INSERT INTO basvuru_olay VALUES('a','1','mulakat','2026-10-05',0),('a','1','mulakat','2026-10-05',0),
                ('a','3','red','2026-10-03',1),('a','3','mesaj','2026-11-20',0);
        """)

    def test_cohort_counts_observed_outcomes_once(self):
        report = CAREER["cohort"](self.db, self.today)
        self.assertEqual(report["immature"], 1)
        group = report["groups"]["a"]
        self.assertEqual((group["response_pct"], group["interview"], group["incomplete_dates"]), (50, 1, 1))
        self.assertNotIn("rejection", group)

    def test_skill_roi_requires_exactly_one_gap(self):
        item = dict(
            platform="a", job="1", canonical_id="one", required=["Python", "SQL"], other_conditions_met=True
        )
        rows = [item, dict(item, platform="b", job="2")]
        roi = CAREER["skills"]
        self.assertFalse(roi(self.db, self.today, reviewed=rows, known=[])["opportunities"])
        result = roi(self.db, self.today, reviewed=rows, known=["SQL"], hours={"python": 10})
        self.assertEqual(result["opportunities"][0]["per_hour"], 0.1)
        self.assertEqual(result["reviewed"], 1)


class Infrastructure(unittest.TestCase):
    def test_blackbox_partial_target_and_reset(self):
        def sample(q, start, end, step):
            if "timestamp_seconds" in q:
                return {start: start, end: end}
            if "quality" in q:
                return {start: 5, end: 4}
            if "targets_total" in q:
                return {start: 2}
            return {start: 1, start + step: 0}

        box = INFRA["blackbox"]
        with patch.dict(box.__globals__, series=sample):
            result = box(1800000000, 1800000000)
        self.assertTrue(result["preliminary"])
        self.assertEqual(result["samples"][0]["state"], "partial_target_failure")
        self.assertIsNone(result["samples"][1]["tx_delta_bytes"])
        self.assertEqual(result["samples"][-1]["state"], "unknown")

    def test_failed_deploy_cannot_replace_a_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "release-history").write_text(
                f"deployed-version good {NOW} code\ndeploy-attempted bad {LATER} full\n"
            )
            compare = INFRA["performance"]
            with patch.dict(compare.__globals__, series=lambda *a: {}, routine_delay=lambda *a: {}):
                result = compare(1800000000, path)
            self.assertEqual(result["version"], "good")
            self.assertEqual(result["windows"]["24h"]["status"], "interrupted")
            self.assertIsNone(result["windows"]["1h"]["dns_ms"]["delta"])

    def test_trends_require_two_windows_and_no_gaps(self):
        trend = INFRA["trend"]
        self.assertEqual(trend([1] * 13 + [300], 2)["status"], "stable")
        self.assertEqual(trend([1] * 13 + [None], 2)["status"], "insufficient")
        self.assertEqual(trend([1] * 8 + [4] * 3 + [8] * 3, 2)["status"], "rising")


class Intelligence(unittest.TestCase):
    def test_partial_refund_price_and_item_isolation(self):
        line = dict(
            order="order-12",
            item="one",
            total=10000,
            currency="TRY",
            vendor="merchant",
            variant="blue",
            delivered="2026-12-01",
            return_days=14,
            refund_due=LATER,
        )
        self.op("purchase", **line)
        self.op("purchase", **dict(line, item="two"))
        item = dict(order="order-12", item="one")
        with self.assertRaises(ValueError):
            self.op(
                "purchase", **item, price_watch=True, quote=dict(variant="red", total=8000, currency="TRY")
            )
        report = self.op(
            "purchase", **item, price_watch=True, quote=dict(variant="blue", total=8000, currency="TRY")
        )
        self.assertIn("price_drop", report["flags"])
        self.assertIn("return_until", report["flags"])
        self.assertFalse(self.op("purchase", **item, seller_notice=10000)["fully_refunded"])
        self.assertFalse(self.op("purchase", **item, verified=9999, receipt="part")["fully_refunded"])
        self.assertEqual(len(self.op("expectations")), 2)
        self.assertTrue(self.op("purchase", **item, verified=10000, receipt="full")["fully_refunded"])
        self.assertEqual(len(self.op("expectations")), 1)
        self.assertFalse(self.op("purchases")[1]["fully_refunded"])

    def test_work_model_requires_coverage_and_category_improvement(self):
        self.assertEqual(self.op("capacity")["model"], "user_estimates")
        for i in range(12):
            self.op(
                "work",
                category="lab" if i % 2 else "mail",
                actual=90 if i % 2 else 15,
                id=f"s{i}",
                finished=(
                    datetime.fromisoformat(NOW.replace("Z", "+00:00")) - timedelta(days=2 * i)
                ).isoformat(),
            )
        self.assertEqual(self.op("capacity")["model"], "category")
        self.assertEqual(self.op("simulate", categories=["lab"])["assumptions"]["movable"], 90)

    def test_simulation_fragmented_foreign_currency_and_no_writes(self):
        with closing(OPS["connect"](self.path)) as db, db:
            for code in ("TRY", "USD"):
                db.execute(
                    "INSERT INTO subscriptions(sub_key,vendor,amount,currency,updated_at) VALUES(?,?,12,?,?)",
                    (code, "example", code, NOW),
                )
        fixed = []
        for day in range(12, 19):
            for hour in range(9, 24, 2):
                fixed.append({"start": f"2026-12-{day}T{hour:02}:00", "end": f"2026-12-{day}T{hour:02}:59"})
        original = self.path.read_bytes()
        self.assertEqual(self.op("simulate", fixed=fixed, added_minutes=90)["verdict"], "fragmented")
        self.assertIsNone(self.op("simulate")["budget"]["try_at_supplied_rates"])
        result = self.op("simulate", rates={"USD": 35}, monthly_changes={"USD": -2})
        self.assertEqual(result["budget"]["try_at_supplied_rates"], "362.00")
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(self.path.with_name("personal-intel.db").exists())

    def test_shadow_is_not_a_transport_switch(self):
        for shadow in ("0", "1"):
            with self.subTest(shadow=shadow), closing(OPS["connect"](self.path)) as db, db:
                OPS["set_state"](db, "shadow_mode", shadow, NOW)
                args = dict(
                    message_id="academic-" + shadow,
                    thread_id="course-" + shadow,
                    received_at=NOW,
                    sender="account@account.dijitaluniversiteplatformu.org",
                    subject="Class",
                    category="academic",
                    priority="high",
                    now_str=NOW,
                )
                OPS["ingest_mail"](db, **args)
                db.execute(
                    "UPDATE mail_ledger SET notified_at=? WHERE message_id=?", (NOW, args["message_id"])
                )
                result = OPS["ingest_mail"](db, **args, reopen=True)
                self.assertEqual(result["shadow_suppressed"], shadow == "1")
                self.assertEqual(db.execute("SELECT count(*) FROM task_handoffs").fetchone()[0], 0)
                calls = []

                class Transport:
                    def send(self, text, key):
                        calls.append(key)
                        return key

                    def status(self, delivery):
                        return "completed"

                db.execute("UPDATE tasks SET next_remind_at=? WHERE source_ref=?", (NOW, args["thread_id"]))
                db.commit()
                OPS["dispatch_reminders"](db, Transport, now_str=NOW)
                self.assertEqual(len(calls), 1)

    def test_preflight_rechecks_changes_and_cancellation(self):
        with closing(OPS["connect"](self.path)) as db, db:
            OPS["upsert_calendar_event"](
                db,
                event_id="1",
                title="class",
                source="dijitaluni",
                start_at="2026-12-12T10:30:00Z",
                end_at=LATER,
            )
        card = self.op("observe")["preflight"][0]
        self.assertEqual(card["equipment"], "unchecked")
        self.op("readiness", id=card["id"], field="link", status="missing")
        self.assertFalse(self.op("observe")["changes"])
        self.assertEqual(self.op("observe", "2026-12-12T10:26:00Z")["changes"], [card["id"]])
        with closing(OPS["connect"](self.path)) as db, db:
            db.execute("UPDATE calendar_events SET status='cancelled'")
        self.assertFalse(self.op("observe")["decisions"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "personal-ops.db"
        with closing(OPS["connect"](self.path)) as db, db:
            OPS["record_sync"](db, source="gmail", now_str=NOW)

    def op(self, name, now=NOW, **data):
        return INTEL["run"](self.path, name, data, now)

    def test_coverage_version_and_late_resolution(self):
        event = dict(id="reply", source="gmail", owner="spider", proof="response")
        deadline = "2026-12-12T08:00:00Z"
        for _ in range(2):
            self.assertEqual(self.op("expect", **event, deadline=deadline)["version"], 1)
        self.assertEqual(self.op("expectations")[0]["verdict"], "unverified")
        check = dict(**event, version=1, checked=NOW, receipt="check1", since=deadline)
        self.op("evidence", **check, result="absent")
        self.assertEqual(self.op("observe")["changes"], ["missed:reply:1"])
        self.assertFalse(self.op("observe")["changes"])
        self.assertEqual(self.op("expect", **event, deadline=LATER)["version"], 2)
        self.assertFalse(self.op("observe")["decisions"])
        with self.assertRaises(ValueError):
            self.op("evidence", **check, result="found")
        self.op("evidence", **dict(check, version=2), result="found")
        self.assertFalse(self.op("expectations"))

    def test_attention_does_not_claim_delivery_or_trigger_real_queues(self):
        self.op("focus", mode="class", until=LATER)
        self.op("notice", id="one")
        self.op("notice", id="one")
        self.op("notice", id="two", due=LATER)
        self.op("notice", id="four", priority="critical")
        self.op("notice", id="three", expires=LATER)
        d = self.op("observe")["decisions"]
        self.assertEqual(len(d), 4)
        self.assertEqual(d["notice:one"][0], "defer")
        self.assertEqual(d["notice:two"][0], "immediate")
        self.assertEqual(d["notice:four"][0], "immediate")
        d = self.op("observe", LATER)["decisions"]
        self.assertEqual(d["notice:one"][0], "digest")
        self.assertEqual(d["notice:three"][0], "suppress")
        self.op("notice", id="one", status="uncertain", receipt="receipt1")
        self.op("notice", id="one")
        self.assertEqual(self.op("observe")["decisions"]["notice:one"][0], "reconcile")
        with closing(sqlite3.connect(self.path)) as db:
            for table in ("task_handoffs", "reminder_outbox"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_cli_observer_and_read_only_base(self):
        args = [sys.executable, LIB / "personal-ops.py", "--db", self.path]
        original = self.path.read_bytes()
        subprocess.run([*args, "intel", "overview"], capture_output=True, check=True)
        self.assertFalse(self.path.with_name("personal-intel.db").exists())
        subprocess.run(
            [*args, "intel", "notice", "--stdin"], input=b'{"id":"test"}', check=True, capture_output=True
        )
        self.assertFalse(self.op("tick")["enabled"])
        self.op("observer", enabled=True)
        self.assertEqual(json.loads(subprocess.check_output([*args, "dispatch-events"]))["status"], "idle")
        self.assertEqual(self.path.read_bytes(), original)
        with closing(sqlite3.connect(self.path.with_name("personal-intel.db"))) as db:
            self.assertEqual(db.execute("SELECT decision FROM observations").fetchone()[0], "digest")
