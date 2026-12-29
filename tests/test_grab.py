"""预约任务调度的纯逻辑测试：不启动浏览器、不发任何请求。"""
import asyncio
import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fdu_mcp import browser, grab, venue


class GrabScheduleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self._state_dir = browser.state_dir
        browser.state_dir = lambda: Path(self.temp.name)
        self.addCleanup(lambda: setattr(browser, "state_dir", self._state_dir))

    def test_auto_after_release_targets_release_plus_two(self):
        moment = datetime(2026, 11, 30, 12, 0, tzinfo=grab.SHANGHAI)
        target, fire = grab.resolve_day("auto", moment)
        self.assertEqual(target.isoformat(), "2026-12-03")
        self.assertEqual(fire.isoformat(), "2026-12-01T07:00:00+08:00")

    def test_auto_before_release_uses_today(self):
        moment = datetime(2026, 11, 30, 6, 0, tzinfo=grab.SHANGHAI)
        target, fire = grab.resolve_day("auto", moment)
        self.assertEqual(target.isoformat(), "2026-12-02")
        self.assertEqual(fire.isoformat(), "2026-11-30T07:00:00+08:00")

    def test_explicit_day_uses_release_minus_two(self):
        moment = datetime(2026, 11, 30, 12, 0, tzinfo=grab.SHANGHAI)
        target, fire = grab.resolve_day("2026-12-05", moment)
        self.assertEqual(target.isoformat(), "2026-12-05")
        self.assertEqual(fire.isoformat(), "2026-12-03T07:00:00+08:00")

    def test_schedule_rejects_a_day_whose_release_already_passed(self):
        plan = grab.schedule("2026-11-01", "江湾 羽毛球", ["19:00-20:00"])
        self.assertEqual(plan.status, "invalid_input")
        self.assertIn("放号", plan.message)

    def test_schedule_rejects_bad_times(self):
        plan = grab.schedule("auto", "江湾 羽毛球", ["19:00~20:00", "25:00-26:00"])
        self.assertEqual(plan.status, "invalid_input")

    def test_bad_dates_conflicts_and_unique_venues(self):
        for day, slot in [("2030-02-30", "08:00-09:00"), ("2042-09-08", "20:00-19:00")]:
            self.assertEqual(grab.schedule(day, "test", [slot]).status, "invalid_input")
        phone = "13800138000"
        a = grab.schedule("2042-09-08", "test", ["08:00-09:00"], phone)
        self.assertEqual(a.status, "ok")
        self.assertEqual(a.task_id, grab.schedule("2042-09-08", "test", ["08:00-09:00"], phone).task_id)
        conflict = grab.schedule("2042-09-08", "test", ["08:30-09:30"], phone)
        self.assertEqual((conflict.status, conflict.task_id), ("invalid_input", a.task_id))
        with self.assertRaises(grab.SourceError):
            grab._pick([venue.Venue(id="1", name="test A"), venue.Venue(id="2", name="test B")], "test")

    def test_migration_and_recovery(self):
        grab.root_dir().mkdir()
        old = grab.Task(id="x", day="2030-01-02", times=["08:00-09:00"], venue_name="测试",
                        resolved_venue="测试", status="running", fire_at=(grab.now() - timedelta(hours=1)).isoformat())
        grab._store().write_text(json.dumps([old.model_dump()]))
        grab.recover()
        self.assertEqual(grab.load_tasks()[0].status, "interrupted")
        grab.recover([venue.Appointment(id="a", venue="测试", status="已预约", periods=[
            venue.Period(detail_id=1, date=old.day, label="", starts_at="08:00", ends_at="09:00")])])
        self.assertEqual(grab.load_tasks()[0].status, "booked")
        self.assertEqual(grab.claim_tasks({"x"}), [])

    def test_invalid_legacy_never_overwritten(self):
        grab.root_dir().mkdir()
        grab._store().write_text("{")
        with self.assertRaises(grab.SourceError):
            grab.load_tasks()
        self.assertEqual(grab._store().read_text(), "{")

    def test_schedule_then_status_then_cancel(self):
        plan = grab.schedule("auto", "江湾 羽毛球", ["19:00-20:00", "18:00-19:00"], "13800138000")
        self.assertEqual(plan.status, "ok")
        self.assertTrue(plan.task_id.startswith("g-"))

        overview = grab.overview(plan.task_id)
        self.assertEqual(overview.status, "ok")
        self.assertEqual(overview.tasks[0].status, "scheduled")
        self.assertEqual(overview.tasks[0].times, ["19:00-20:00", "18:00-19:00"])
        self.assertEqual(overview.tasks[0].phone, "13800138000")

        self.assertEqual(grab.cancel(plan.task_id).status, "ok")
        self.assertEqual(grab.overview(plan.task_id).tasks[0].status, "cancelled")
        self.assertEqual(grab.cancel(plan.task_id).status, "invalid_input")

    def test_cancel_unknown_task(self):
        self.assertEqual(grab.cancel("g-000000").status, "invalid_input")

    def test_schedule_requires_a_phone(self):
        for phone in ("", "138-0013", "12345"):
            with self.subTest(phone=phone):
                plan = grab.schedule("2042-09-08", "江湾 羽毛球", ["19:00-20:00"], phone)
                self.assertEqual(plan.status, "invalid_input")
                self.assertIn("手机号", plan.message)
        self.assertEqual(grab.load_tasks(), [])

    def test_schedule_warns_until_a_timer_has_run(self):
        warning = "没有检测到定时执行器"
        launch = datetime(2042, 9, 1, 6, 56, 30, tzinfo=grab.SHANGHAI)

        def register(moment, slot):
            with patch.object(grab, "now", return_value=moment):
                plan = grab.schedule("2042-09-08", "测试场馆", [slot], "13800138000")
            self.assertEqual(plan.status, "ok")
            return plan.message

        def run_due(moment, *extra):
            with patch.object(grab, "now", return_value=moment), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(grab.main(["--due", *extra]), 0)

        self.assertIn(warning, register(launch, "08:00-09:00"))
        run_due(launch.replace(hour=12))
        run_due(launch, "--dry")
        self.assertIn(warning, register(launch, "09:00-10:00"))
        run_due(launch)
        self.assertNotIn(warning, register(launch.replace(hour=20), "10:00-11:00"))
        self.assertNotIn(warning, register(launch.replace(hour=20), "08:00-09:00"))
        self.assertIn(warning, register(launch + timedelta(days=2), "08:00-09:00"))

    def test_status_says_when_nobody_ran_a_task(self):
        moment = grab.now()
        tasks = [grab.Task(id=name, day="2042-09-08", venue_name="测试场馆", times=["19:00-20:00"],
                           fire_at=grab._stamp(moment + shift))
                 for name, shift in (("g-late", timedelta(hours=-1)), ("g-soon", timedelta(hours=1)))]
        grab.save_tasks(tasks)
        message = grab.overview().message
        self.assertIn("g-late 已过放号时刻仍未执行", message)
        self.assertNotIn("g-soon", message)
        self.assertNotIn("未执行", grab.overview("g-soon").message)
        self.assertEqual(grab.load_tasks(), tasks)

    def _seed_due_task(self, status="scheduled", phone="13800138000"):
        moment = grab.now()
        task = grab.Task(id="g-race", day=moment.date().isoformat(), venue_name="测试场馆", phone=phone,
                         times=["19:00-20:00"], status=status, fire_at=grab._stamp(moment))
        grab.save_tasks([task])
        return task

    def test_saved_task_without_a_phone_fails_before_any_request(self):
        task = self._seed_due_task(phone="")
        with (patch.object(grab, "clock_offset") as clock,
              patch.object(grab, "_execute", new_callable=AsyncMock) as worker):
            asyncio.run(grab.execute([task]))
        clock.assert_not_called()
        worker.assert_not_awaited()
        saved = grab.overview(task.id).tasks[0]
        self.assertEqual(saved.status, "failed")
        self.assertIn("手机号", saved.reason)

    def test_startup_crash_fails_the_task_instead_of_leaving_it_running(self):
        for crash in (browser.BrowserError("Chromium distribution 'chrome' is not found"), OSError("disk")):
            with self.subTest(crash=crash):
                task = self._seed_due_task()
                with (patch.object(grab, "clock_offset", return_value=0),
                      patch.object(grab, "_profile", return_value=contextlib.nullcontext(Path(self.temp.name))),
                      patch.object(grab, "_execute", side_effect=crash),
                      self.assertLogs(grab.LOG, "ERROR"), contextlib.redirect_stdout(io.StringIO())):
                    self.assertEqual(grab.main(["--task", task.id]), 1)
                saved = grab.overview(task.id).tasks[0]
                self.assertEqual(saved.status, "failed")
                self.assertIn("未提交预约", saved.reason)
                self.assertIn(type(crash).__name__, saved.reason)
                self.assertNotIn(str(crash), saved.reason)

    def test_clear_history_forgets_finished_tasks_and_their_phones(self):
        self.assertEqual(grab.clear_history(), (0, 0))
        self.assertFalse(grab.root_dir().exists())

        moment = grab.now()
        rows = [grab.Task(id=name, day="2042-09-08", venue_name="测试场馆", times=["19:00-20:00"], phone=phone,
                          status=status, fire_at=grab._stamp(moment + timedelta(hours=shift)))
                for name, phone, status, shift in (
                    ("g-booked", "13900000001", "booked", -30), ("g-missed", "13900000002", "scheduled", -30),
                    ("g-stuck", "13900000003", "running", -30), ("g-next", "13900000004", "scheduled", 30))]
        grab.root_dir().mkdir()
        grab._store().write_text(json.dumps([row.model_dump() for row in rows]))
        self.assertEqual(grab.clear_history(), (1, 1))

        self.assertEqual([(task.id, task.status) for task in grab.load_tasks()],
                         [("g-stuck", "interrupted"), ("g-next", "scheduled")])
        self.assertFalse(grab._store().exists())
        left = b"".join(path.read_bytes() for path in grab.root_dir().iterdir())
        for phone in (b"13900000001", b"13900000002", b"13900000003"):
            self.assertNotIn(phone, left)
        self.assertIn(b"13900000004", left)

    def test_two_workers_only_execute_one_claim(self):
        self._seed_due_task()
        first, second = grab.due_tasks(), grab.due_tasks()

        async def run_workers():
            await asyncio.gather(grab.execute(first), grab.execute(second))

        with (patch.object(grab, "clock_offset", return_value=0) as clock,
              patch.object(grab, "_profile", return_value=contextlib.nullcontext(Path(self.temp.name))),
              patch.object(grab, "_execute", new_callable=AsyncMock) as worker):
            asyncio.run(run_workers())
        worker.assert_awaited_once()
        self.assertEqual(worker.await_args.args[1][0].status, "running")
        clock.assert_called_once()

    def test_cancel_after_selection_prevents_execution(self):
        task = self._seed_due_task()
        candidates = grab.due_tasks()
        self.assertEqual([item.id for item in candidates], [task.id])
        self.assertEqual(grab.cancel(task.id).status, "ok")
        with patch.object(grab, "clock_offset") as clock:
            asyncio.run(grab.execute(candidates))
        clock.assert_not_called()
        self.assertEqual(grab.overview(task.id).tasks[0].status, "cancelled")

    def test_cancel_and_claim_cannot_both_win(self):
        task = self._seed_due_task()
        barrier = Barrier(2)

        def claim():
            barrier.wait()
            return grab.claim_tasks({task.id})

        def cancel():
            barrier.wait()
            return grab.cancel(task.id)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claiming, cancelling = pool.submit(claim), pool.submit(cancel)
            claimed = bool(claiming.result())
            cancelled = cancelling.result().status == "ok"
        self.assertNotEqual(claimed, cancelled)
        self.assertEqual(grab.overview(task.id).tasks[0].status, "running" if claimed else "cancelled")

    def test_claim_first_makes_cancel_fail_and_results_immutable(self):
        task = self._seed_due_task()
        self.assertEqual(len(grab.claim_tasks({task.id})), 1)
        self.assertEqual(grab.cancel(task.id).status, "invalid_input")
        self.assertEqual(grab.update_task(task.id, status="booked").status, "booked")
        self.assertIsNone(grab.update_task(task.id, status="failed"))
        self.assertEqual(grab.claim_tasks({task.id}), [])
        self.assertEqual(grab.overview(task.id).tasks[0].status, "booked")

    def test_cli_task_cannot_execute_claimed_or_terminal_task(self):
        for status in ("running", "cancelled", "booked", "failed", "dry_ok"):
            with self.subTest(status=status):
                task = self._seed_due_task(status)
                with patch.object(grab, "clock_offset") as clock, contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(grab.main(["--task", task.id]), 0)
                clock.assert_not_called()
                self.assertEqual(grab.overview(task.id).tasks[0].status, status)

    def _events(self, task_id: str) -> list[str]:
        with contextlib.closing(sqlite3.connect(grab.root_dir() / "tasks.sqlite3")) as db:
            return [row[0] for row in db.execute(
                "SELECT state FROM events WHERE id=? ORDER BY rowid", (task_id,))]

    def _claimed_prep(self, slot=None, slot_text="", courts=None):
        moment = grab.now()
        fire_ts = moment.timestamp()
        task = grab.Task(id="g-dead", day=moment.date().isoformat(), venue_name="测试场馆",
                         resolved_venue="测试场馆", phone="13800138000", times=["19:00-20:00"],
                         status="scheduled", fire_at=grab._stamp(moment))
        grab.save_tasks([task])
        claimed = grab.claim_tasks({task.id})[0]
        target = venue.Venue(id="1", name="测试场馆")
        return grab._Prepared(claimed, target, courts or [], slot, slot_text, fire_ts), fire_ts

    def _make_slot(self, day: str):
        start = datetime.fromisoformat(f"{day}T19:00:00+08:00")
        end = datetime.fromisoformat(f"{day}T20:00:00+08:00")
        return venue.Slot(id="10", label="19:00-20:00", starts_at=start, ends_at=end,
                          free_count=1, total=1, bookable=True, free_courts=["1号"])

    def test_run_prepared_without_slot_after_deadline_fails_cleanly(self):
        prep, fire_ts = self._claimed_prep(slot=None)
        with (patch.object(grab.time, "time", return_value=fire_ts + grab.SOLD_OUT_SECONDS + 1),
              patch.object(grab, "_wait_for", new_callable=AsyncMock) as wait_for,
              patch.object(grab, "_attempt", new_callable=AsyncMock) as attempt):
            result = asyncio.run(grab._run_prepared(object(), prep, 0.0, 0.0, 0.0))
        wait_for.assert_awaited_once()
        attempt.assert_not_awaited()
        self.assertEqual(result.status, "failed")
        self.assertIn("尝试 0 次", result.reason)
        self.assertIn("已过重试窗口", result.reason)
        self.assertNotIn("preparing", self._events(prep.task.id))

    def test_run_prepared_first_shot_stops_when_wait_passes_deadline(self):
        for stage in ("wait_for", "pace_post"):
            with self.subTest(stage=stage):
                prep, fire_ts = self._claimed_prep()
                prep.slot = self._make_slot(prep.task.day)
                prep.slot_text = "19:00-20:00"
                prep.courts = [venue.Court(id="101", name="1号")]
                now_box = [fire_ts + grab.SOLD_OUT_SECONDS + 1 if stage == "wait_for" else fire_ts]

                async def fake_pace(*_args, **_kwargs):
                    if stage == "pace_post":
                        now_box[0] = fire_ts + grab.SOLD_OUT_SECONDS + 1

                with (patch.object(grab.time, "time", side_effect=lambda: now_box[0]),
                      patch.object(grab, "_wait_for", new_callable=AsyncMock),
                      patch.object(grab, "_pace_post", new_callable=AsyncMock, side_effect=fake_pace) as pace,
                      patch.object(grab, "_fast_book", new_callable=AsyncMock) as fast_book,
                      patch.object(grab, "update_task", wraps=grab.update_task) as spy_update):
                    result = asyncio.run(grab._run_prepared(object(), prep, 0.0, 0.0, 0.0))
                if stage == "wait_for":
                    pace.assert_not_awaited()
                fast_book.assert_not_awaited()
                preparing_calls = [c for c in spy_update.call_args_list if c.kwargs.get("status") == "preparing"]
                self.assertEqual(preparing_calls, [])
                self.assertEqual(result.status, "failed")
                self.assertIn("未提交", result.reason)
                self.assertNotIn("preparing", self._events(prep.task.id))

    def test_run_prepared_retry_wait_stops_when_deadline_exceeded(self):
        prep, fire_ts = self._claimed_prep(slot=None)
        now_box = [fire_ts + 0.1]

        async def fake_sleep(_seconds):
            now_box[0] = fire_ts + grab.SOLD_OUT_SECONDS + 0.1

        with (patch.object(grab.time, "time", side_effect=lambda: now_box[0]),
              patch.object(grab.asyncio, "sleep", side_effect=fake_sleep),
              patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_attempt", new_callable=AsyncMock) as attempt):
            result = asyncio.run(grab._run_prepared(object(), prep, 0.0, 0.0, 0.0))
        attempt.assert_not_awaited()
        self.assertEqual(result.status, "failed")
        self.assertIn("尝试 0 次", result.reason)
        self.assertNotIn("preparing", self._events(prep.task.id))

    def test_run_prepared_retry_breaks_without_sleeping_when_backoff_exceeds_deadline(self):
        prep, fire_ts = self._claimed_prep(slot=None)
        now_box = [fire_ts + 0.5]
        slept = []

        async def fake_sleep(seconds):
            slept.append(seconds)
            now_box[0] += seconds

        async def congested_attempt(*_args, **_kwargs):
            now_box[0] = fire_ts + 1.0
            return "rejected", "操作太频繁，请稍后再试", ""

        with (patch.object(grab, "RETRY_SCHEDULE", (0.5, 11.0)),
              patch.object(grab, "CONGESTION_BACKOFF", 5.0),
              patch.object(grab, "SOLD_OUT_SECONDS", 15),
              patch.object(grab.time, "time", side_effect=lambda: now_box[0]),
              patch.object(grab.asyncio, "sleep", side_effect=fake_sleep),
              patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_attempt", new_callable=AsyncMock, side_effect=congested_attempt) as attempt):
            result = asyncio.run(grab._run_prepared(object(), prep, 0.0, 0.0, 0.0))
        attempt.assert_awaited_once()
        self.assertEqual(slept, [])
        self.assertEqual(result.status, "failed")
        self.assertIn("尝试 1 次", result.reason)

    def test_attempt_stops_before_preparing_and_submit_when_deadline_exceeded(self):
        for stage in ("pace_post", "before_submit"):
            with self.subTest(stage=stage):
                prep, fire_ts = self._claimed_prep(slot=None)
                slot = self._make_slot(prep.task.day)
                courts = [venue.Court(id="101", name="1号")]
                now_box = [fire_ts + 0.5]
                posted = []

                async def fake_calendar(*_args, **_kwargs):
                    return courts, [slot]

                async def fake_pace(*_args, **_kwargs):
                    if stage == "pace_post":
                        now_box[0] = fire_ts + grab.SOLD_OUT_SECONDS + 0.1

                async def fake_book(_page, target_venue, chosen, _day, _phone, *, before_submit=None):
                    if stage == "before_submit":
                        now_box[0] = fire_ts + grab.SOLD_OUT_SECONDS + 0.1
                    if before_submit is not None:
                        before_submit()
                    posted.append(chosen.id)
                    return venue.Result(status="ok", message="booked", booked=True, venue=target_venue, slot=chosen)

                with (patch.object(grab.time, "time", side_effect=lambda: now_box[0]),
                      patch.object(grab, "_wait_for", new_callable=AsyncMock),
                      patch.object(grab.venue, "calendar", side_effect=fake_calendar),
                      patch.object(grab, "_pace_post", side_effect=fake_pace),
                      patch.object(grab.venue, "book", side_effect=fake_book),
                      patch.object(grab, "update_task", wraps=grab.update_task) as spy_update):
                    result = asyncio.run(grab._run_prepared(object(), prep, 0.0, 0.0, 0.0))
                self.assertEqual(posted, [])
                preparing_calls = [c for c in spy_update.call_args_list if c.kwargs.get("status") == "preparing"]
                self.assertEqual(preparing_calls, [])
                self.assertEqual(result.status, "failed")
                self.assertIn("尝试 0 次", result.reason)
                self.assertNotIn("preparing", self._events(prep.task.id))

    def test_update_task_preparing_not_duplicated(self):
        task = self._seed_due_task()
        grab.claim_tasks({task.id})
        first = grab.update_task(task.id, status="preparing", reason="正在提交首发预约")
        with patch.object(grab, "save_tasks", wraps=grab.save_tasks) as spy_save:
            same = grab.update_task(task.id, status="preparing", reason="正在提交首发预约")
        self.assertEqual(same, first)
        spy_save.assert_not_called()
        grab.update_task(task.id, status="preparing", reason="正在提交预约")
        events = self._events(task.id)
        self.assertEqual(events.count("preparing"), 1)
        self.assertEqual(events, ["scheduled", "running", "preparing"])


if __name__ == "__main__":
    unittest.main()
