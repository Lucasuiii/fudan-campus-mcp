"""预约任务调度的纯逻辑测试：不启动浏览器、不发任何请求。"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
