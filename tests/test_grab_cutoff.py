"""Offline integration checks for grab cutoff, contact reuse, and recovery."""
import asyncio
import contextlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from fdu_mcp import browser, grab, venue


class GrabCutoff(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(browser, "state_dir", return_value=self.root))
        self.enterContext(patch.object(browser, "browser", side_effect=AssertionError))
        self.early = datetime(2042, 9, 1, 6, 56, tzinfo=grab.SHANGHAI)
        self.cutoff = self.early + timedelta(seconds=30)
        self.fire = self.early.replace(hour=7, minute=0)
        self.clock = self.enterContext(patch.object(grab, "now", return_value=self.early))

    def register(self, number="00000000000", day="2042-09-03"):
        return grab.schedule(day, "测试场馆", ["19:00-20:00"], number)

    def seed(self, status="scheduled", phone=""):
        task = grab.Task(id="old", venue_name="测试场馆", day="2042-09-03",
                         times=["19:00-20:00"], phone=phone, status=status,
                         resolved_venue="测试场馆", fire_at=grab._stamp(self.fire))
        grab.save_tasks([task])
        return task

    def test_patch_empty_phone_once_and_preserve_other_number(self):
        task = self.seed()
        plan = self.register()
        self.assertEqual((plan.status, plan.task_id), ("ok", task.id))
        self.assertIn("补填", plan.message)
        self.assertEqual(self.register().task_id, task.id)
        conflict = self.register("00000000001")
        self.assertEqual(conflict.status, "invalid_input")
        self.assertNotIn("000000", conflict.message)
        self.assertEqual([(t.id, t.phone) for t in grab.load_tasks()], [(task.id, "00000000000")])
        self.assertEqual(grab.claim_tasks({task.id})[0].phone, "00000000000")

    def test_legacy_unique_reuse_rotation_and_immutable_existing_tasks(self):
        self.seed("cancelled", "00000000000")
        a = self.register(None, "2042-09-04")
        self.assertEqual(a.status, "ok")
        self.assertEqual(self.register("00000000001", "2042-09-05").status, "ok")
        self.assertEqual(self.register(None, "2042-09-04").task_id, a.task_id)
        self.assertEqual(self.register("00000000002", "2042-09-04").status, "invalid_input")
        self.assertEqual(self.register(None, "2042-09-06").status, "ok")
        self.assertEqual([t.phone for t in grab.load_tasks()],
                         ["00000000000", "00000000000", "00000000001", "00000000001"])

    def test_no_guess_or_reuse_after_clear(self):
        old = self.seed("cancelled", "00000000000")
        grab.save_tasks([old.model_copy(update={"id": "other", "phone": "00000000001"})])
        self.assertEqual(self.register(None).status, "invalid_input")
        self.assertEqual(self.register().status, "ok")
        grab.clear_history()
        self.assertEqual(self.register(None, "2042-09-04").status, "invalid_input")
        self.assertEqual(grab.load_tasks()[0].phone, "00000000000")

    def test_cannot_mutate_claimed_task(self):
        self.seed("running")
        self.register()
        self.assertEqual(grab.load_tasks()[0].phone, "")

    def test_clock_rechecked_after_lock_wait(self):
        self.seed()
        times = iter([self.cutoff - timedelta(milliseconds=1), self.cutoff])
        self.clock.side_effect = lambda: next(times, self.cutoff)
        self.assertEqual(self.register().status, "invalid_input")
        self.assertEqual(grab.load_tasks()[0].phone, "")

    def test_early_scan_closes_only_this_release_even_without_tasks(self):
        self.assertEqual(grab._scan_due(), [])
        self.clock.return_value += timedelta(seconds=15)
        self.assertEqual(self.register().status, "invalid_input")
        self.assertEqual(grab.load_tasks(), [])
        future = self.register(day="2042-09-04")
        self.assertEqual(future.status, "ok")
        self.assertNotIn("没有检测到", future.message)

    def test_early_scan_and_concurrent_registration_have_one_order(self):
        barrier = Barrier(2)
        def race(call):
            barrier.wait(timeout=5)
            return call()
        with ThreadPoolExecutor(max_workers=2) as pool:
            plan = pool.submit(race, self.register)
            picked = pool.submit(race, grab._scan_due)
            result, batch = plan.result(), picked.result()
        if result.status == "ok":
            self.assertEqual([t.id for t in batch], [result.task_id])
        else:
            self.assertEqual(result.status, "invalid_input")
            self.assertEqual(batch, [])
            self.assertEqual(grab.load_tasks(), [])

    def test_first_registration_does_not_assert_timer_is_off(self):
        message = self.register().message
        self.assertIn("没有检测到", message)
        self.assertNotIn("不会自动开抢", message)

    def test_unknown_orders_remain_reconcilable_without_phone_or_reason(self):
        task = self.seed("unknown", "00000000000")
        task.reason = "private"
        grab.save_tasks([task])
        self.assertEqual(grab.clear_history(), (0, 1))
        saved = grab.load_tasks()[0]
        self.assertEqual((saved.status, saved.phone), ("unknown", ""))
        self.assertNotIn("private", saved.reason)
        self.assertEqual(grab.claim_tasks({task.id}), [])
        period = venue.Period(detail_id=1, date=task.day, label="", starts_at="19:00", ends_at="20:00")
        grab.recover([venue.Appointment(id="one", venue=task.resolved_venue,
                                        status="已预约", periods=[period])])
        self.assertEqual(grab.load_tasks()[0].status, "booked")

    def test_no_false_failure_after_preparation(self):
        task = self.seed(phone="00000000000")
        async def interrupted(*args):
            grab.update_task(task.id, status="preparing")
            raise OSError("private")
        with (patch.object(grab, "clock_offset", return_value=0),
              patch.object(grab, "_profile", return_value=contextlib.nullcontext(self.root)),
              patch.object(grab, "_execute", side_effect=interrupted),
              self.assertLogs(grab.LOG, "ERROR"), self.assertRaises(grab.SourceError)):
            asyncio.run(grab.execute([task]))
        self.assertEqual(grab.load_tasks()[0].status, "interrupted")
        self.assertEqual(grab.claim_tasks({task.id}), [])
