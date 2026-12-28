"""Offline tests for the actual booking worker's failure paths."""
import asyncio
from contextlib import asynccontextmanager
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fdu_mcp import browser, grab, venue


class BookingOutcomeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        state = patch.object(grab.browser, "state_dir", return_value=self.root)
        state.start()
        self.addCleanup(state.stop)
        moment = grab.now()
        self.task = grab.Task(id="test", day=moment.date().isoformat(), venue_name="示例馆",
                              times=["19:00-20:00"], status="running")
        self.target = venue.Venue(id="123", name="示例馆")
        self.prep = grab._Prepared(self.task, self.target, [], object(), self.task.times[0],
                                    moment.timestamp())
        grab.save_tasks([self.task])
        self.addCleanup(grab._batch_limit.reset, grab._batch_limit.set(asyncio.Event()))

    async def test_no_replay_after_lost_reply(self):
        api = AsyncMock()
        api.post.side_effect = TimeoutError()
        with self.assertRaises(venue.BookingUnknown):
            await venue.SessionAPI(api).post(venue.LAUNCH_PATH, {}, timeout=1)
        api.post.assert_awaited_once()

    async def test_worker_uses_api_without_browser(self):
        @asynccontextmanager
        async def light(root):
            yield object()
        (self.root / "chromium").mkdir()
        task = grab.Task(id="a", day="2030-08-01", venue_name="测试", times=["08:00-09:00"])
        with (patch.object(venue, "lightweight", light),
              patch.object(venue, "list_venues", return_value=[venue.Venue(id="1", name="测试")]),
              patch.object(venue, "calendar", return_value=([], [])) as calendar,
              patch.object(grab, "_run_prepared") as run,
              patch.object(grab, "_fast_book") as submit,
              patch.object(browser, "browser", side_effect=AssertionError)):
            task.fire_at = grab.now().isoformat()
            await grab._execute(self.root, [task], 0, True)
            calendar.assert_awaited_once()
            run.assert_awaited_once()
            submit.assert_not_awaited()

    async def test_rate_limit_on_first_submit_stops_all_new_writes_in_batch(self):
        with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_pace_post", new_callable=AsyncMock),
              patch.object(grab, "_fast_book", side_effect=venue.RateLimited) as first,
              patch.object(grab, "_attempt", new_callable=AsyncMock) as retry):
            result = await grab._run_prepared(None, self.prep, 0, 0, 0)
        first.assert_awaited_once()
        retry.assert_not_awaited()
        self.assertIn("429", result.reason)
        with self.assertRaises(venue.RateLimited):
            grab._before_submit()

    async def test_unknown_first_submit_with_exact_record_confirms_goal_without_retry(self):
        record = venue.Appointment(id="1", venue=self.target.name, status="已预约",
                                   periods=[venue.Period(detail_id=1, date=self.task.day,
                                                        label="", starts_at="19:00", ends_at="20:00")])
        with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_pace_post", new_callable=AsyncMock),
              patch.object(grab, "_fast_book", return_value=("booking_unknown", "", "")) as post,
              patch.object(grab, "_attempt", new_callable=AsyncMock) as retry,
              patch.object(venue, "list_appointments", return_value=[record]) as records):
            result = await grab._run_prepared(None, self.prep, 0, 0, 0)
        self.assertEqual(result.status, "booked")
        post.assert_awaited_once()
        records.assert_awaited_once()
        retry.assert_not_awaited()

    async def test_unknown_retry_and_failed_lookup_stops_without_further_writes(self):
        with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_pace_post", new_callable=AsyncMock),
              patch.object(grab, "RETRY_SCHEDULE", (0, 0)),
              patch.object(grab, "_fast_book", return_value=("rejected", "未放号", "")),
              patch.object(grab, "_attempt", return_value=("booking_unknown", "", self.prep.slot_text)) as retry,
              patch.object(venue, "list_appointments", side_effect=TimeoutError()) as records):
            result = await grab._run_prepared(None, self.prep, 0, 0, 0)
        self.assertEqual(result.status, "unknown")
        retry.assert_awaited_once()
        records.assert_awaited_once()

    async def test_real_response_parser_distinguishes_rate_limit_and_ambiguous_writes(self):
        page = AsyncMock()
        for status, body, raises in [(429, "", venue.RateLimited), (0, "timeout", venue.BookingUnknown),
                                     (502, "", venue.BookingUnknown), (200, "[]", venue.BookingUnknown)]:
            with self.subTest(status=status, body=body):
                page.evaluate.return_value = [status, body]
                with self.assertRaises(raises):
                    await venue.booking_response(page, {})
        page.evaluate.return_value = [200, '{"e":"OK"}']
        self.assertEqual(await venue.booking_response(page, {}), {"e": "OK"})

    async def test_rate_limit_on_read_does_not_fall_through_to_more_probes(self):
        page = AsyncMock()
        page.evaluate.return_value = [429, ""]
        with self.assertRaises(venue.RateLimited):
            await venue.auth_state(page)
        page.reset_mock()
        page.evaluate.return_value = -429
        with self.assertRaises(venue.RateLimited):
            await grab.browser_rtt(page)
        page.evaluate.assert_awaited_once()

    async def test_ambiguous_first_submit_exception_resolves_without_retry(self):
        for err in (
            RuntimeError("socket reset"),
            venue.RequestRejected("request_failed", "HTTP 403", status_code=403),
        ):
            with self.subTest(err=type(err).__name__):
                grab.save_tasks([self.task.model_copy(update={"status": "running"})])
                with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
                      patch.object(grab, "_pace_post", new_callable=AsyncMock),
                      patch.object(grab, "_fast_book", side_effect=err) as post,
                      patch.object(grab, "_attempt", new_callable=AsyncMock) as retry,
                      patch.object(venue, "list_appointments", return_value=[]) as records):
                    result = await grab._run_prepared(None, self.prep, 0, 0, 0)
                self.assertEqual(result.status, "unknown")
                post.assert_awaited_once()
                records.assert_awaited_once()
                retry.assert_not_awaited()

    async def test_waf_412_on_first_submit_allows_retry(self):
        waf = venue.RequestRejected("request_failed", "HTTP 412", status_code=412)
        with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_pace_post", new_callable=AsyncMock),
              patch.object(grab, "RETRY_SCHEDULE", (0,)),
              patch.object(grab, "_fast_book", side_effect=waf) as post,
              patch.object(grab, "_attempt", return_value=("ok", "已预约", self.prep.slot_text)) as retry):
            result = await grab._run_prepared(None, self.prep, 0, 0, 0)
        self.assertEqual(result.status, "booked")
        post.assert_awaited_once()
        retry.assert_awaited_once()

    async def test_ambiguous_retry_book_exception_resolves_without_further_writes(self):
        slot = venue.Slot(
            id="1", label="19:00-20:00",
            starts_at=grab.datetime.fromisoformat(f"{self.task.day}T19:00+08:00"),
            ends_at=grab.datetime.fromisoformat(f"{self.task.day}T20:00+08:00"),
            free_courts=["1"], free_count=1, total=1, bookable=True,
        )
        err = venue.RequestRejected("request_failed", "HTTP 400", status_code=400)
        with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_pace_post", new_callable=AsyncMock),
              patch.object(grab, "RETRY_SCHEDULE", (0, 0)),
              patch.object(grab, "_fast_book", return_value=("rejected", "未放号", "")),
              patch.object(venue, "calendar", return_value=([], [slot])),
              patch.object(venue, "book", side_effect=err) as book,
              patch.object(venue, "list_appointments", return_value=[]) as records):
            result = await grab._run_prepared(None, self.prep, 0, 0, 0)
        self.assertEqual(result.status, "unknown")
        book.assert_awaited_once()
        records.assert_awaited_once()

    async def test_closed_task_skips_first_submit(self):
        grab.save_tasks([self.task.model_copy(update={"status": "cancelled"})])
        with (patch.object(grab, "_wait_for", new_callable=AsyncMock),
              patch.object(grab, "_pace_post", new_callable=AsyncMock),
              patch.object(grab, "_fast_book", new_callable=AsyncMock) as post):
            result = await grab._run_prepared(None, self.prep, 0, 0, 0)
        self.assertEqual(result.status, "cancelled")
        post.assert_not_awaited()

    async def test_dispatch_base_exception_after_preparing_marks_interrupted(self):
        task = self.task.model_copy(update={"status": "running", "fire_at": grab.now().isoformat()})
        grab.save_tasks([task])

        async def boom(page, prep, *args):
            grab.update_task(prep.task.id, status="preparing", reason="正在提交首发预约")
            raise asyncio.CancelledError()

        with (patch.object(grab, "_prepare", return_value=self.prep),
              patch.object(grab, "_run_prepared", side_effect=boom),
              self.assertLogs(grab.LOG, "ERROR")):
            await grab._dispatch(None, [task], [], 0, False, 0.1)
        saved = grab.overview(task.id).tasks[0]
        self.assertEqual(saved.status, "interrupted")
        self.assertIn("未重试", saved.reason)
