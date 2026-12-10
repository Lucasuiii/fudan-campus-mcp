"""预约任务调度的纯逻辑测试：不启动浏览器、不发任何请求。"""
import asyncio
import contextlib
import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fdu_mcp import browser, grab


class GrabScheduleTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self._state_dir = browser.state_dir
        browser.state_dir = lambda: Path(self.temp.name)
        self.addCleanup(lambda: setattr(browser, "state_dir", self._state_dir))

    def test_auto_after_release_targets_release_plus_two(self):
        # 11-30 12:00 已经过了当天的 07:00，下一批是 12-01 07:00，放的是 12-03 的号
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
        # 已撤销的任务不能再撤销一次
        self.assertEqual(grab.cancel(plan.task_id).status, "invalid_input")

    def test_cancel_unknown_task(self):
        self.assertEqual(grab.cancel("g-000000").status, "invalid_input")

    def _seed_due_task(self, status="scheduled"):
        moment = grab.now()
        task = grab.Task(id="g-race", day=moment.date().isoformat(), venue_name="测试场馆",
                         times=["19:00-20:00"], status=status, fire_at=grab._stamp(moment))
        grab.save_tasks([task])
        return task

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


if __name__ == "__main__":
    unittest.main()
