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

    def test_preflight_conflicts_ownership_and_date_only_guards(self):
        # P1-04, P2-06, P2-08
        with closing(sqlite3.connect(self.path)) as db, db:
            # Ongoing class 09:45-10:45, interview 10:10-10:50, meeting 10:35-10:55 (now=10:00)
            db.execute(
                "INSERT INTO calendar_events(event_id,title,start_at,end_at,source,status,updated_at,is_all_day) "
                "VALUES('cls-1','Ders','2026-12-12T09:45:00Z','2026-12-12T10:45:00Z','dijitaluni','confirmed',?,0)",
                (NOW,),
            )
            db.execute(
                "INSERT INTO calendar_events(event_id,title,start_at,end_at,source,status,updated_at,is_all_day) "
                "VALUES('int-1','Mulakat','2026-12-12T10:10:00Z','2026-12-12T10:50:00Z','google','confirmed',?,0)",
                (NOW,),
            )
            db.execute(
                "INSERT INTO calendar_events(event_id,title,start_at,end_at,source,status,updated_at,is_all_day) "
                "VALUES('mtg-1','Toplanti','2026-12-12T10:35:00Z','2026-12-12T10:55:00Z','google','confirmed',?,0)",
                (NOW,),
            )
            # Same source_ref as a DijitalUni calendar event, but from Gmail for Spider -> must NOT merge!
            db.execute(
                "INSERT INTO calendar_events(event_id,title,start_at,end_at,source,status,updated_at,is_all_day) "
                "VALUES('shared-ref','Akademik','2026-12-12T10:20:00Z','2026-12-12T11:00:00Z','dijitaluni','confirmed',?,0)",
                (NOW,),
            )
            db.execute(
                "INSERT INTO tasks(task_id,title,category,owner_agent,status,priority,due_at,next_remind_at,source,source_ref,created_at,updated_at) "
                "VALUES('t-gmail-int','Mulakat','interview','spider','open','critical','2026-12-12T10:20:00Z',NULL,'gmail','shared-ref',?,?)",
                (NOW, NOW),
            )
            # Date-only academic task at midnight Istanbul (2026-12-12T21:00:00Z = 2026-12-13T00:00:00+03:00)
            db.execute(
                "INSERT INTO tasks(task_id,title,category,owner_agent,status,priority,due_at,next_remind_at,source,source_ref,created_at,updated_at,due_is_date_only) "
                "VALUES('t-dateonly','Odev','academic','dijitaluni','open','high','2026-12-12T21:00:00Z',NULL,'dijitaluni','du-1',?,?,1)",
                (NOW, NOW),
            )
        cards = self.op("preflight")
        int_cards = [c for c in cards if c["start"] == "2026-12-12T10:10:00Z"]
        self.assertEqual(len(int_cards), 1)
        # Interview overlaps ongoing class (09:45-10:45), meeting (10:35-10:55), and the 10:20 cards
        self.assertGreaterEqual(int_cards[0]["conflicts"], 2)
        owners_1020 = sorted(c["owner"] for c in cards if c["start"] == "2026-12-12T10:20:00Z")
        self.assertEqual(owners_1020, ["dijitaluni", "spider"])
        # Date-only task must NOT emit a midnight preflight card at 20:45Z (23:45 Istanbul)
        self.assertEqual(self.op("preflight", now="2026-12-12T20:45:00Z"), [])

    def test_notice_priority_preservation_and_expectation_order(self):
        # P2-01 + P2-05
        self.op("focus", mode="focus", until="2026-12-12T14:00:00Z")
        self.op("notice", id="crit-1", priority="critical", expires="2026-12-12T16:00:00Z")
        replayed = self.op("notice", id="crit-1")
        self.assertEqual(replayed["priority"], "critical")
        self.assertEqual(replayed["expires"], "2026-12-12T16:00:00Z")
        downgrade_attempt = self.op("notice", id="crit-1", priority="medium")
        self.assertEqual(downgrade_attempt["priority"], "critical")
        self.assertEqual(self.op("overview")["decisions"]["notice:crit-1"][0], "immediate")
        # Explicit downgrade allowed when requested
        self.assertEqual(self.op("notice", id="crit-1", priority="low", allow_downgrade=True)["priority"], "low")

        # Zero-length absence interval rejected; late-arriving found proof accepted
        exp = self.op(
            "expect", id="late-1", owner="iron", source="gmail", proof="reply",
            deadline="2026-12-12T08:00:00Z", grace=60,
        )
        with self.assertRaises(ValueError):
            self.op(
                "evidence", id="late-1", owner="iron", source="gmail", proof="reply",
                version=exp["version"], result="absent", receipt="r0",
                since="2026-12-12T08:00:00Z", checked="2026-12-12T08:00:00Z",
            )
        self.op(
            "evidence", id="late-1", owner="iron", source="gmail", proof="reply",
            version=exp["version"], result="absent", receipt="r1",
            since="2026-12-12T07:00:00Z", checked="2026-12-12T10:00:00Z",
        )
        found = self.op(
            "evidence", id="late-1", owner="iron", source="gmail", proof="reply",
            version=exp["version"], result="found", receipt="r-late-found",
            checked="2026-12-12T09:30:00Z",
        )
        self.assertEqual(found["status"], "found")

    def test_simulator_deficit_work_overlap_and_refund_ledger(self):
        # P2-02: oversubscription deficit + out-of-window fixed events ignored
        sim = self.op(
            "simulate", added_minutes=0, block=60, rest=120, movable=10080,
            fixed=[
                {"start": "2027-06-01T10:00:00Z", "end": "2027-06-01T12:00:00Z"},
                {"start": "2027-06-01T11:00:00Z", "end": "2027-06-01T13:00:00Z"},
            ],
        )
        self.assertEqual(sim["verdict"], "deficit")
        self.assertLess(sim["remaining_minutes"], 0)
        self.assertEqual(sim["fixed_conflicts"], 0)
        self.assertEqual(sim["out_of_window_fixed"], 2)

        # P2-03: overlapping work sessions rejected; 2 days of 10 sessions stays insufficient
        self.op("work", id="w1", category="code", actual=60, finished="2026-11-15T10:00:00Z")
        with self.assertRaises(ValueError):
            self.op("work", id="w2", category="code", actual=60, finished="2026-11-15T10:30:00Z")
        for i in range(1, 5):
            self.op("work", id=f"d1-{i}", category="code", actual=30, finished=f"2026-11-15T{11 + i:02d}:00:00Z")
        for i in range(5):
            self.op("work", id=f"d2-{i}", category="code", actual=30, finished=f"2026-12-05T{10 + i:02d}:00:00Z")
        cap = self.op("capacity")
        self.assertEqual(cap["model"], "user_estimates")

        # P2-04: refund receipt immutability + pre-delivery full refund cancels delivery expectation
        self.op(
            "purchase", order="ord-rf", item="it-1", vendor="shop", currency="TRY", total=1000,
            ordered="2026-12-01", delivery_due="2026-12-20", refund_due="2026-12-25",
        )
        self.op("purchase", order="ord-rf", item="it-1", verified=150, receipt="rec-1")
        with self.assertRaises(ValueError):
            self.op("purchase", order="ord-rf", item="it-1", verified=1000, receipt="rec-1")
        with self.assertRaises(ValueError):
            self.op("purchase", order="ord-rf", item="it-1", verified=150, receipt="rec-other")
        self.op("purchase", order="ord-rf", item="it-1", verified=1000, receipt="rec-2")
        self.assertEqual(self.op("expectations"), [])
        with closing(sqlite3.connect(self.path.with_name("personal-intel.db"))) as idb:
            exps = dict(idb.execute("SELECT proof, status FROM expectations").fetchall())
        self.assertEqual(exps["delivery"], "cancelled")
        self.assertEqual(exps["refund"], "found")

    def test_career_dedup_and_infra_step_shift_and_mixed_baseline(self):
        # P2-07 + H18
        spider_path = self.path.with_name("spider-dedup.db")
        with closing(sqlite3.connect(spider_path)) as db, db:
            db.execute(
                "CREATE TABLE ilan(platform TEXT, ilan_id TEXT, baslik TEXT, sirket TEXT, "
                "ozet TEXT, ilan_aktif INTEGER)"
            )
            db.execute("INSERT INTO ilan VALUES('kariyer','dup-1','Dev','Acme','python',1)")
        with closing(sqlite3.connect(spider_path)) as db:
            with self.assertRaises(ValueError):
                CAREER["skills"](
                    db,
                    NOW,
                    known=[],
                    reviewed=[
                        {"platform": "kariyer", "job": "dup-1", "canonical_id": "c1", "required": ["python"], "other_conditions_met": True},
                        {"platform": "kariyer", "job": "dup-1", "canonical_id": "c2", "required": ["python"], "other_conditions_met": True},
                    ],
                )
        docs_dir = self.path.with_name("docs_dedup")
        docs_dir.mkdir()
        (docs_dir / "cv.pdf").write_bytes(b"%PDF-1.7\n%%EOF\n")
        with self.assertRaises(ValueError):
            CAREER["documents"](
                docs_dir,
                NOW,
                required={"CV": None, "cv": None},
                selected={"CV": {"name": "cv.pdf"}, "cv": {"name": "cv.pdf"}},
                max_bytes=10000,
            )

        # H21 + H22
        self.assertEqual(INFRA["trend"]([5] * 8 + [10] * 6, 2)["status"], "step_shift")
        self.assertEqual(INFRA["trend"]([92] * 14, 2, high_limit=90)["status"], "critical_plateau")
        base_dt = datetime.fromisoformat("2026-12-10T10:00:00+00:00")
        base = int(base_dt.timestamp())
        state = self.path.with_name("state_attempt")
        state.mkdir()
        (state / "release-history").write_text(
            "deploy-attempted v0 2026-12-03T10:30:00Z code\n"
            "deployed-version v1 2026-12-10T10:00:00Z code\n"
        )
        perf = INFRA["performance"](base + 4000, root=state)
        self.assertEqual(perf["windows"]["1h"]["status"], "mixed_baseline")
