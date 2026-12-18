import contextlib
import importlib.util
import io
import json
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.error


def _load_module():
    path = Path(__file__).resolve().parents[1] / "scripts/lib/personal-ops.py"
    spec = importlib.util.spec_from_file_location("personal_ops", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


MOD = _load_module()


class PersonalOpsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "personal-ops.db"

    def test_mail_dedup_read_tracking_otp_magic_link_redaction_and_shadow_mode(self):
        fake_jwt_head = "eyJ" + ("a" * 12)
        fake_jwt = f"{fake_jwt_head}.{'b' * 12}.{'c' * 12}"
        with contextlib.closing(MOD.connect(self.db)) as con:
            res1 = MOD.ingest_mail(
                con,
                message_id="msg-1",
                thread_id="thr-1",
                received_at="2026-12-18T08:00:00+03:00",
                sender="HR <hr@example.com>",
                subject="Mülakat Daveti - Network Engineer",
                category="interview",
                priority="critical",
                was_read=True,
                routed_to="spider",
                summary=(
                    "Meet 14:30; Tek kullanımlık şifreniz: 482910; "
                    "Giriş kodunuz 991 224; bearer=secret123; "
                    f"{fake_jwt}; "
                    "https://app.example.com/login?token=magicXYZ99&next=/home"
                ),
                due_at="2026-12-19T14:30:00+03:00",
                now_str="2026-12-18T09:00:00+03:00",
            )
            self.assertFalse(res1["deduplicated"])
            self.assertEqual(res1["mail"]["was_read_in_gmail"], 1)
            for leaked in ("482910", "991 224", "secret123", fake_jwt_head, "magicXYZ99"):
                self.assertNotIn(leaked, res1["mail"]["summary"])
            self.assertIsNotNone(res1["task"])
            self.assertEqual(res1["task"]["owner_agent"], "spider")

            # Individual writes cannot certify a complete scan.
            res2 = MOD.ingest_mail(
                con,
                message_id="msg-1",
                thread_id="thr-1",
                received_at="2026-12-18T08:00:00+03:00",
                sender="HR <hr@example.com>",
                subject="Mülakat Daveti - Network Engineer",
                category="interview",
                priority="critical",
                was_read=True,
                routed_to="spider",
                now_str="2026-12-18T09:10:00+03:00",
            )
            self.assertTrue(res2["deduplicated"])
            self.assertFalse(MOD.get_state(con, "gmail_last_ok_at"))

            # A matching sender is not proof of prior delivery.
            res3 = MOD.ingest_mail(
                con,
                message_id="msg-du-1",
                thread_id="thr-du-1",
                received_at="2026-12-18T09:00:00+03:00",
                sender="Dijital Üniversite <account@account.dijitaluniversiteplatformu.org>",
                subject="İstatistik Quiz Duyurusu",
                category="academic",
                priority="high",
                routed_to="iron",
                now_str="2026-12-18T09:05:00+03:00",
            )
            self.assertFalse(res3["shadow_suppressed"])
            self.assertEqual(res3["mail"]["routed_to"], "dijitaluni")
            self.assertEqual(res3["mail"]["state"], "task_created")
            self.assertIsNotNone(res3["task"])

    def test_raw_synced_mail_upgrades_on_iron_classification(self):
        with contextlib.closing(MOD.connect(self.db)) as con:
            raw = MOD.ingest_mail(
                con,
                message_id="msg-99",
                thread_id="thr-99",
                received_at="2026-12-18T08:10:00+03:00",
                sender="Recruiting <jobs@acme.io>",
                subject="Interview Invitation",
                category="general",
                priority="low",
                raw_sync=True,
                now_str="2026-12-18T08:10:00+03:00",
            )
            self.assertEqual(raw["mail"]["state"], "raw_synced")
            self.assertIsNone(raw["task"])
            brief_before = MOD.build_brief(con, now_str="2026-12-18T08:15:00+03:00")
            self.assertEqual(len(brief_before["pending_raw_mails"]), 1)

            # Iron classifies msg-99 -> must upgrade and create task instead of dropping!
            upgraded = MOD.ingest_mail(
                con,
                message_id="msg-99",
                thread_id="thr-99",
                received_at="2026-12-18T08:10:00+03:00",
                sender="Recruiting <jobs@acme.io>",
                subject="Interview Invitation",
                category="interview",
                priority="critical",
                routed_to="spider",
                due_at="2026-12-19T14:00:00+03:00",
                create_task=True,
                now_str="2026-12-18T08:30:00+03:00",
            )
            self.assertFalse(upgraded["deduplicated"])
            self.assertTrue(upgraded["upgraded"])
            self.assertEqual(upgraded["mail"]["state"], "task_created")
            self.assertIsNotNone(upgraded["task"])
            self.assertEqual(upgraded["task"]["owner_agent"], "spider")

    def test_terminal_task_preserved_unless_reopen_and_empty_source_ref_safe(self):
        with contextlib.closing(MOD.connect(self.db)) as con:
            t = MOD.upsert_task(
                con,
                title="Teknik mülakat",
                source="gmail",
                source_ref="thr-int-1",
                owner_agent="spider",
                priority="critical",
                category="interview",
                due_at="2026-12-19T14:30:00+03:00",
                now_str="2026-12-18T10:00:00+03:00",
            )["task"]
            self.assertEqual(t["next_remind_at"], "2026-12-18T11:30:00Z")

            MOD.set_task_status(con, t["task_id"], "done", evidence="completed", now_str="2026-12-18T12:00:00+03:00")

            # Follow-up upsert on same thread MUST NOT resurrect a done task without reopen=True
            res = MOD.upsert_task(
                con,
                title="Teknik mülakat - teşekkür",
                source="gmail",
                source_ref="thr-int-1",
                owner_agent="spider",
                priority="high",
                category="interview",
                status="action_needed",
                due_at="2026-12-19T14:30:00+03:00",
                now_str="2026-12-18T13:00:00+03:00",
            )
            self.assertEqual(res["action"], "preserved_terminal")
            self.assertEqual(res["task"]["status"], "done")
            self.assertIsNone(res["task"]["next_remind_at"])

            # Explicit reopen=True reopens cleanly
            reopened = MOD.upsert_task(
                con,
                title="Teknik mülakat 2. tur",
                source="gmail",
                source_ref="thr-int-1",
                owner_agent="spider",
                priority="critical",
                category="interview",
                status="action_needed",
                due_at="2026-12-20T16:00:00+03:00",
                reopen=True,
                now_str="2026-12-18T14:00:00+03:00",
            )
            self.assertEqual(reopened["task"]["status"], "action_needed")
            self.assertEqual(reopened["task"]["next_remind_at"], "2026-12-19T13:00:00Z")

            # Multiple tasks with empty source_ref="" must NOT fail UNIQUE constraint
            a = MOD.upsert_task(con, title="Ad-hoc 1", source="iron", source_ref="", now_str="2026-12-18T15:00:00+03:00")
            b = MOD.upsert_task(con, title="Ad-hoc 2", source="iron", source_ref="   ", now_str="2026-12-18T15:01:00+03:00")
            self.assertNotEqual(a["task"]["task_id"], b["task"]["task_id"])

    def test_calendar_all_day_ignored_for_conflicts_and_mode_aware_sync_health(self):
        with contextlib.closing(MOD.connect(self.db)) as con:
            # All-day holiday should NOT conflict with timed interview
            MOD.upsert_calendar_event(
                con,
                event_id="ev-holiday",
                title="Resmî Tatil",
                start_at="2026-12-22",
                end_at="2026-12-23",
                source="google_calendar",
                now_str="2026-12-21T10:00:00+03:00",
            )
            # Timed live class SHOULD conflict with timed interview
            MOD.upsert_calendar_event(
                con,
                event_id="ev-stat",
                title="İstatistiğe Giriş Canlı Ders",
                start_at="2026-12-22T14:00:00+03:00",
                end_at="2026-12-22T17:00:00+03:00",
                source="dijitaluni",
                now_str="2026-12-21T10:00:00+03:00",
            )
            MOD.upsert_task(
                con,
                title="ABC Teknoloji Mülakatı",
                source="gmail",
                source_ref="thr-abc",
                owner_agent="spider",
                priority="critical",
                category="interview",
                due_at="2026-12-22T15:30:00+03:00",
                now_str="2026-12-21T10:00:00+03:00",
            )
            conflicts = MOD.find_calendar_conflicts(con, hours=48, now_str="2026-12-21T10:00:00+03:00")
            self.assertEqual(len(conflicts), 1)
            self.assertEqual(conflicts[0]["event"]["id"], "ev-stat")

            # Mode-aware sync-health: 11.5h overnight gap is OK in MCP mode, STALE in API mode
            MOD.record_sync(con, source="gmail", mode="mcp", now_str="2026-12-21T20:30:00+03:00")
            h_mcp = MOD.sync_health(con, now_str="2026-12-22T08:00:00+03:00")
            self.assertEqual(h_mcp["gmail_status"], "ok")
            self.assertEqual(h_mcp["max_age_min"], MOD.MCP_SYNC_MAX_AGE_MIN)

            MOD.record_sync(con, source="gmail", mode="api", now_str="2026-12-21T20:30:00+03:00")
            h_api = MOD.sync_health(con, now_str="2026-12-22T08:00:00+03:00")
            self.assertEqual(h_api["gmail_status"], "stale")
            self.assertEqual(h_api["max_age_min"], MOD.API_SYNC_MAX_AGE_MIN)

    def test_gmail_api_sync_404_fallback_promo_triage_and_calendar_sync(self):
        oauth = Path(self.tmp.name) / "oauth.json"
        oauth.write_text(json.dumps({"client_id": "c", "client_secret": "s", "refresh_token": "r"}), encoding="utf-8")

        def fake_get(url, _token):
            if "/history?" in url:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            if "/messages?" in url:
                return {"messages": [{"id": "m-promo"}, {"id": "m-real"}]}
            if url.endswith("/profile"):
                return {"historyId": "9001"}
            if "/messages/m-promo" in url:
                return {"id": "m-promo", "threadId": "t-p", "labelIds": ["CATEGORY_PROMOTIONS"], "snippet": "Sale!"}
            if "/messages/m-real" in url:
                return {
                    "id": "m-real",
                    "threadId": "t-r",
                    "labelIds": ["INBOX", "UNREAD"],
                    "internalDate": "1766000000000",
                    "snippet": "Meeting tomorrow",
                    "payload": {"headers": [{"name": "From", "value": "boss@co.com"}, {"name": "Subject", "value": "Sync"}]},
                }
            if "/calendar/v3/" in url:
                return {
                    "items": [
                        {"id": "c1", "summary": "Holiday", "start": {"date": "2026-12-25"}, "end": {"date": "2026-12-26"}},
                        {"id": "c2", "summary": "Standup", "start": {"dateTime": "2026-12-25T10:00:00+03:00"}, "end": {"dateTime": "2026-12-25T10:30:00+03:00"}},
                    ]
                }
            raise AssertionError(f"unexpected url: {url}")

        with contextlib.closing(MOD.connect(self.db)) as con:
            MOD.set_state(con, "gmail_history_id", "1000")
            with mock.patch.object(MOD, "_refresh_google_token", return_value="tok"), mock.patch.object(MOD, "_google_get", side_effect=fake_get):
                g_res = MOD.gmail_api_sync(con, oauth)
                c_res = MOD.calendar_api_sync(con, oauth)
            self.assertEqual(g_res["status"], "ok")
            self.assertEqual(g_res["mode"], "full_fallback_404")
            self.assertEqual(g_res["ingested"], 2)
            self.assertEqual(g_res["skipped"], 0)
            self.assertEqual(MOD.get_state(con, "gmail_history_id"), "9001")
            self.assertEqual(MOD.get_state(con, "gmail_sync_mode"), "api")
            self.assertEqual(c_res["synced"], 2)
            hol = con.execute("SELECT is_all_day FROM calendar_events WHERE event_id='c1'").fetchone()
            std = con.execute("SELECT is_all_day FROM calendar_events WHERE event_id='c2'").fetchone()
            self.assertEqual(hol["is_all_day"], 1)
            self.assertEqual(std["is_all_day"], 0)

    def test_partial_page_and_timeout_resume_after_restart(self):
        oauth = Path(self.tmp.name) / "mock"
        oauth.touch()
        with contextlib.closing(MOD.connect(self.db)) as con:
            MOD.set_state(con, "gmail_history_id", "1")
            con.commit()
            first = {"historyId": "10", "nextPageToken": "b",
                     "history": [{"messagesAdded": [{"message": {"id": "m"}}]}]}
            with mock.patch.object(MOD, "_google_get", side_effect=[first, TimeoutError()]):
                self.assertEqual(MOD.gmail_api_sync(con, oauth, token="mock")["status"], "error")
        with contextlib.closing(MOD.connect(self.db)) as con:
            self.assertEqual(MOD.get_state(con, "gmail_history_id"), "1")
            with mock.patch.object(MOD, "_google_get", side_effect=[{"id": "m"}, {"historyId": "12"}]) as get:
                self.assertEqual(MOD.gmail_api_sync(con, oauth, token="mock")["status"], "pending")
                self.assertEqual(MOD.gmail_api_sync(con, oauth, token="mock")["status"], "ok")
                self.assertIn("pageToken=b", get.call_args_list[1].args[0])
            self.assertEqual(MOD.get_state(con, "gmail_history_id"), "12")
            self.assertEqual(con.execute("SELECT count(*) FROM mail_ledger").fetchone()[0], 1)

    def test_reminder_retries_and_only_advances_after_receipt(self):
        with contextlib.closing(MOD.connect(self.db)) as con:
            args = dict(title="test", source="gmail", source_ref="thread", category="interview",
                        now_str="2026-12-01T10:00Z")
            due = "2026-12-02T12:00:00Z"
            MOD.upsert_task(con, **args, due_at=due)
            task = MOD.upsert_task(con, **args)["task"]
            self.assertEqual(task["due_at"], due)
            con.commit()
            factory = mock.Mock()
            client = factory.return_value
            client.send.side_effect = [TimeoutError(), "delivery"]
            client.status.side_effect = ["running", "completed"]
            with self.assertRaises(TimeoutError):
                MOD.dispatch_reminders(con, factory, "2026-12-01T12:00Z")
            MOD.dispatch_reminders(con, factory, "2026-12-01T12:01Z")
            self.assertEqual(client.send.call_args_list[0], client.send.call_args_list[1])
            self.assertEqual(len(MOD.get_due_reminders(con, "2026-12-01T12:02Z")), 1)
            MOD.dispatch_reminders(con, factory, "2026-12-01T12:04Z")
            self.assertEqual(client.send.call_count, 2)
            self.assertEqual(con.execute("SELECT next_remind_at FROM tasks").fetchone()[0], "2026-12-02T10:00:00Z")
            MOD.set_task_status(con, task["task_id"], "done", "proof")
            self.assertEqual(MOD.upsert_task(con, **args, evidence="new")["task"]["evidence"], "proof")
            with self.assertRaises(ValueError):
                MOD.set_task_status(con, task["task_id"], "action_needed")

    def test_calendar_cancel_and_cli_failure(self):
        oauth = Path(self.tmp.name) / "mock"
        oauth.touch()
        with contextlib.closing(MOD.connect(self.db)) as con:
            event = {"id": "c", "start": {"date": "2026-12-20"}, "end": {"date": "2026-12-21"}}
            pages = [{"items": [], "nextPageToken": "b"}, {"items": [event]},
                     {"items": [{"id": "c", "status": "cancelled"}]}]
            with mock.patch.object(MOD, "_google_get", side_effect=pages):
                self.assertEqual(MOD.calendar_api_sync(con, oauth, token="mock")["synced"], 1)
                MOD.calendar_api_sync(con, oauth, token="mock")
            self.assertEqual(con.execute("SELECT status FROM calendar_events").fetchone()[0], "cancelled")
        with mock.patch.object(MOD, "_refresh_google_token", side_effect=TimeoutError()), contextlib.redirect_stdout(io.StringIO()):
            self.assertNotEqual(MOD.main(["--db", str(self.db), "google-sync", "--oauth", str(oauth)]), 0)

    def test_plan_alerts_and_academic_actions(self):
        with contextlib.closing(MOD.connect(self.db)) as con:
            stamp = "2026-12-01T12:00Z"
            for plan in ("storage", "compute"):
                MOD.upsert_subscription(con, vendor="Example", plan=plan, amount=10,
                                        trial_ends_at="2024-01-01")
            self.assertFalse(MOD.build_brief(con, now_str=stamp)["subscription_alerts"])
            MOD.upsert_subscription(con, vendor="Example", plan="compute", amount=12)
            self.assertEqual(len(MOD.build_brief(con, now_str=stamp)["subscription_alerts"]), 1)
            for action in ("quiz", "essay", "quiz"):
                result = MOD.ingest_mail(con, message_id="m", thread_id="t", sender="a@example.edu",
                                         subject="class", received_at=stamp, category="exam", priority="critical",
                                         routed_to="dijitaluni", action_ref=action)
                self.assertFalse(result["shadow_suppressed"])
            self.assertEqual(con.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)

    def test_cli_main_validation_mark_notified_and_record_sync(self):
        def run_cli(*argv):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = MOD.main(["--db", str(self.db), *argv])
            return rc, json.loads(buf.getvalue())

        rc, out = run_cli("init")
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "ok")

        rc, out = run_cli("record-sync", "--source", "gmail", "--mode", "mcp")
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "ok")

        rc, out = run_cli("mark-mail-notified", "--message-id", "does-not-exist")
        self.assertEqual(rc, 0)
        self.assertFalse(out["updated"])

        # Bad ISO date returns clean JSON error (rc=1), not raw traceback
        rc, out = run_cli("task-upsert", "--title", "Bad date", "--due-at", "yarın akşam")
        self.assertEqual(rc, 1)
        self.assertIn("ValueError", out["error"])

        # CLI dispatch-events, record-observation, shared-digest, fleet-report succeed cleanly
        rc, out = run_cli("dispatch-events")
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "idle")

        rc, out = run_cli("record-observation", "--source", "dijitaluni", "--status", "watching", "--detail", "ok")
        self.assertEqual(rc, 0)
        self.assertEqual(out["status"], "watching")

        rc, out = run_cli("shared-digest")
        self.assertEqual(rc, 0)
        self.assertIn("files", out)

        rc, out = run_cli("fleet-report", "--days", "7")
        self.assertEqual(rc, 0)
        self.assertEqual(out["window_days"], 7)

    def test_event_driven_spider_handoff_receipt_and_cancel(self):
        stamp = "2026-12-17T10:00:00Z"
        sent: list[tuple[str, str]] = []
        states = ["pending", "completed"]

        class FakeSpider:
            def send(self, text, client_id):
                sent.append((text, client_id))
                return "del-spider-1"

            def status(self, delivery_id):
                self.last = delivery_id
                return states.pop(0)

        with contextlib.closing(MOD.connect(self.db)) as con:
            # Low priority or non-gmail spider task must NOT trigger immediate handoff
            MOD.upsert_task(con, title="Rutin tarama", source="user", source_ref="m1",
                            owner_agent="spider", priority="high", category="career", now_str=stamp)
            self.assertEqual(MOD.dispatch_handoffs(con, FakeSpider, now_str=stamp)["status"], "idle")
            # Critical gmail spider task triggers handoff
            MOD.ingest_mail(con, message_id="m-int-1", thread_id="th-1", sender="hr@acme.com",
                            subject="Teknik Mülakat Daveti", received_at=stamp, category="interview",
                            priority="critical", routed_to="spider", due_at="2026-12-18T11:00:00+03:00",
                            now_str=stamp)
            first = MOD.dispatch_handoffs(con, FakeSpider, now_str=stamp)
            self.assertEqual(first["status"], "pending")
            self.assertEqual(len(sent), 1)
            # Retry after backoff checks receipt without re-sending
            second = MOD.dispatch_handoffs(con, FakeSpider, now_str="2026-12-17T10:05:00Z")
            self.assertEqual(second["status"], "completed")
            self.assertEqual(len(sent), 1)
            # Already completed -> idle forever
            self.assertEqual(MOD.dispatch_handoffs(con, FakeSpider, now_str="2026-12-17T10:10:00Z")["status"], "idle")

            # Closing task obsoletes pending handoff
            res2 = MOD.ingest_mail(con, message_id="m-int-2", thread_id="th-2", sender="hr@beta.com",
                                   subject="Mülakat 2", received_at=stamp, category="interview",
                                   priority="high", routed_to="spider", now_str=stamp)
            MOD.set_task_status(con, res2["task"]["task_id"], "done", "tamamlandi", now_str=stamp)
            self.assertEqual(MOD.dispatch_handoffs(con, FakeSpider, now_str=stamp)["status"], "idle")

            # Repeated delivery failures dead-letter after MAX_DELIVERY_GENERATIONS instead of spamming forever
            class FailingSpider:
                calls = 0
                def send(self, text, client_id):
                    FailingSpider.calls += 1
                    return f"del-fail-{FailingSpider.calls}"
                def status(self, delivery_id):
                    return "failed"

            MOD.ingest_mail(con, message_id="m-int-3", thread_id="th-3", sender="hr@gamma.com",
                            subject="Mülakat 3", received_at=stamp, category="interview",
                            priority="critical", routed_to="spider", now_str=stamp)
            t_cursor = MOD.parse_dt(stamp)
            last_res = None
            for _ in range(MOD.MAX_DELIVERY_GENERATIONS):
                last_res = MOD.dispatch_handoffs(con, FailingSpider, now_str=MOD.now_iso(t_cursor.isoformat()))
                t_cursor += MOD.timedelta(hours=1)
            self.assertEqual(last_res["status"], "failed")
            self.assertEqual(FailingSpider.calls, MOD.MAX_DELIVERY_GENERATIONS)
            # No further retries after dead-letter
            self.assertEqual(
                MOD.dispatch_handoffs(con, FailingSpider, now_str=MOD.now_iso(t_cursor.isoformat()))["status"],
                "idle",
            )

    def test_observation_shared_digest_and_fleet_report(self):
        stamp = "2026-12-17T14:00:00Z"
        with contextlib.closing(MOD.connect(self.db)) as con:
            obs = MOD.record_observation(con, "dijitaluni", "watching", "canli oda acik", now_str=stamp)
            self.assertEqual(obs["status"], "watching")
            h = MOD.sync_health(con, now_str=stamp)
            self.assertEqual(h["dijitaluni_observation"]["status"], "watching")
            self.assertEqual(h["dijitaluni_observation"]["observed_at"], stamp)

            shared = Path(self.tmp.name) / "shared"
            real_dir = Path(self.tmp.name) / "real"
            shared.mkdir()
            real_dir.mkdir()
            real_tech = real_dir / "tech_radar.md"
            real_tech.write_text("# Radar\n\n## 2026-12-10\nold\n\n## 2026-12-17\nnew item\n", encoding="utf-8")
            (shared / "tech_radar.md").symlink_to(real_tech)
            (shared / "career_pipeline.md").write_text("# Career\n\n## 2026-12-17\n1412 basvuru\n", encoding="utf-8")
            dig = MOD.shared_digest(shared_dir=shared, now_str=stamp)
            self.assertIn("new item", dig["files"]["tech_radar.md"]["excerpt"])
            self.assertNotIn("old", dig["files"]["tech_radar.md"]["excerpt"])
            self.assertEqual(dig["files"]["system_health.md"]["status"], "missing")
            # Symlink preserved untouched
            self.assertTrue((shared / "tech_radar.md").is_symlink())

            ob_db = Path(self.tmp.name) / "openbot.db"
            with contextlib.closing(sqlite3.connect(ob_db)) as ob, ob:
                ob.executescript("""
                    CREATE TABLE projection_agents(agent_id TEXT, agent_json TEXT);
                    CREATE TABLE projection_routine_runs(
                        agent_id TEXT, status TEXT, created_at TEXT, updated_at TEXT,
                        scheduled_for TEXT, missed_count INTEGER
                    );
                    INSERT INTO projection_agents VALUES ('a1', '{"name":"Iron"}');
                    INSERT INTO projection_routine_runs VALUES ('a1','succeeded','2026-12-17T08:30:00Z','2026-12-17T08:31:00Z','2026-12-17T08:30:00Z',0);
                    INSERT INTO projection_routine_runs VALUES ('a1','failed','2026-12-16T08:30:00Z','2026-12-16T08:30:30Z','2026-12-16T08:30:00Z',1);
                """)
            sp_db = Path(self.tmp.name) / "spider.db"
            with contextlib.closing(sqlite3.connect(sp_db)) as sp, sp:
                sp.executescript("""
                    CREATE TABLE basvuru(ilan_id TEXT, platform TEXT, durum TEXT);
                    CREATE TABLE ilan(ilan_id TEXT, platform TEXT, sirket TEXT, konum_acik TEXT);
                    CREATE TABLE firma(ad TEXT, adres_guven TEXT);
                    INSERT INTO basvuru VALUES ('1','kariyer','basvuruldu');
                    INSERT INTO ilan VALUES ('1','kariyer','Acme','');
                """)
            rep = MOD.fleet_report(con, openbot_db=ob_db, spider_db=sp_db, days=14, now_str=stamp)
            self.assertEqual(rep["agents"]["Iron"]["success_rate"], 0.5)
            self.assertEqual(rep["agents"]["Iron"]["p95_duration_sec"], 60.0)
            self.assertEqual(rep["spider"]["total_applications"], 1)
            self.assertEqual(rep["spider"]["missing_applied_addresses"], 1)


if __name__ == "__main__":
    unittest.main()
