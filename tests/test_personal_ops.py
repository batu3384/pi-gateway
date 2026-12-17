import importlib.util
from pathlib import Path
import tempfile
import unittest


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

    def test_mail_dedup_read_tracking_otp_redaction_and_shadow_mode(self):
        with MOD.connect(self.db) as con:
            # 1. Read-in-Gmail interview mail STILL creates an actionable task and redacts OTP/token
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
                summary="Perşembe 14:30 Meet; doğrulama kodu 482910 bearer=secret123",
                due_at="2026-12-19T14:30:00+03:00",
                now_str="2026-12-18T09:00:00+03:00",
            )
            self.assertFalse(res1["deduplicated"])
            self.assertEqual(res1["mail"]["was_read_in_gmail"], 1)
            self.assertNotIn("482910", res1["mail"]["summary"])
            self.assertNotIn("secret123", res1["mail"]["summary"])
            self.assertIsNotNone(res1["task"])
            self.assertEqual(res1["task"]["owner_agent"], "spider")

            # 2. Same message_id deduplicates cleanly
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

            # 3. DijitalUni mail is shadow-suppressed while shadow_mode=1 (no double notify)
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
            self.assertTrue(res3["shadow_suppressed"])
            self.assertEqual(res3["mail"]["routed_to"], "dijitaluni")
            self.assertEqual(res3["mail"]["state"], "shadow_logged")
            self.assertIsNone(res3["task"])

    def test_reminders_advance_and_cancel_on_done_and_reschedule_on_due_change(self):
        with MOD.connect(self.db) as con:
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
            # First reminder should fire 24h before: 2026-12-18T14:30+03:00 (11:30Z)
            self.assertEqual(t["next_remind_at"], "2026-12-18T11:30:00Z")

            due_early = MOD.get_due_reminders(con, now_str="2026-12-18T14:00:00+03:00")
            self.assertEqual(len(due_early), 0)

            due_24h = MOD.get_due_reminders(con, now_str="2026-12-18T14:35:00+03:00", mark_reminded=True)
            self.assertEqual(len(due_24h), 1)
            # Next reminder advances to 2h before: 2026-12-19T12:30+03:00 (09:30Z)
            row = con.execute("SELECT next_remind_at, remind_count FROM tasks WHERE task_id=?", (t["task_id"],)).fetchone()
            self.assertEqual(row["next_remind_at"], "2026-12-19T09:30:00Z")
            self.assertEqual(row["remind_count"], 1)

            # Date change recalculates reminder
            updated = MOD.upsert_task(
                con,
                title="Teknik mülakat",
                source="gmail",
                source_ref="thr-int-1",
                owner_agent="spider",
                priority="critical",
                category="interview",
                due_at="2026-12-20T16:00:00+03:00",
                now_str="2026-12-18T15:00:00+03:00",
            )["task"]
            self.assertEqual(updated["next_remind_at"], "2026-12-19T13:00:00Z")

            # Completing task cancels all remaining reminders
            done = MOD.set_task_status(con, t["task_id"], "done", evidence="user confirmed", now_str="2026-12-18T16:00:00+03:00")
            self.assertIsNone(done["next_remind_at"])
            self.assertEqual(MOD.get_due_reminders(con, now_str="2026-12-20T15:50:00+03:00"), [])

    def test_calendar_conflicts_and_subscription_price_change_and_sync_health(self):
        with MOD.connect(self.db) as con:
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
            self.assertEqual(conflicts[0]["kind"], "task_event_overlap")

            MOD.upsert_subscription(con, vendor="CloudPro", amount=199.0, currency="TRY", next_renewal_at="2026-12-25T10:00:00+03:00", now_str="2026-12-21T10:00:00+03:00")
            sub2 = MOD.upsert_subscription(con, vendor="CloudPro", amount=279.0, currency="TRY", next_renewal_at="2026-12-25T10:00:00+03:00", now_str="2026-12-21T11:00:00+03:00")
            self.assertEqual(sub2["price_changed"], 1)
            self.assertEqual(sub2["last_amount"], 199.0)

            brief = MOD.build_brief(con, hours=48, now_str="2026-12-21T12:00:00+03:00")
            self.assertEqual(len(brief["conflicts"]), 1)
            self.assertEqual(len(brief["subscription_alerts"]), 1)

            # Sync health detects stale gmail tracking
            MOD.set_state(con, "gmail_last_ok_at", "2026-12-21T06:00:00Z")
            health = MOD.sync_health(con, max_age_min=90, now_str="2026-12-21T12:00:00Z")
            self.assertEqual(health["gmail_status"], "stale")
            self.assertGreater(health["gmail_age_min"], 300)


if __name__ == "__main__":
    unittest.main()
