import asyncio
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from time import monotonic
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from fdu_mcp import __main__ as entry, academic, browser, grab, parsers, performance, runtime


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "chromium").mkdir()
        browser.save_routes(self.root, {"jwgl": browser.JWGL})
        scope = patch.object(browser, "state_dir", return_value=self.root)
        scope.start()
        self.addCleanup(scope.stop)
        self.server = entry.server
        await self.server.prepare(serving=True)
        self.addAsyncCleanup(self.server.prepare)

    async def test_shared_semester_expiry_and_clear(self):
        name = "fudan_jw_semesters"
        sample = academic.Result(status="ok", message="ok", fetched_at=datetime.now(parsers.TZ))
        with patch.object(academic, "query", return_value=sample) as fetch:
            await self.server.call_tool(name, {})
            await self.server.prepare(serving=True)
            await self.server.call_tool(name, {})
            self.assertEqual(fetch.await_count, 1)
            await self.server.call_tool(name, {"refresh": True})
            browser.clear_browser(self.root)
            await self.server.call_tool(name, {})
            self.assertEqual(fetch.await_count, 3)

    async def test_cooldown_is_per_tool_and_expires(self):
        name = "fudan_jw_semesters"
        fail = academic.Result(status="request_failed", message="timeout")
        with patch.object(academic, "query", return_value=fail) as fetch:
            for _ in range(3):
                await self.server.call_tool(name, {})
            with self.assertRaisesRegex(Exception, "20"):
                await self.server.call_tool(name, {})
            self.assertEqual(fetch.await_count, 3)
            self.assertFalse(self.server._backoff.blocked("other"))
            with patch.object(runtime, "monotonic", return_value=monotonic() + 30):
                await self.server.call_tool(name, {})
            self.assertEqual(fetch.await_count, 4)

    @unittest.skipUnless(os.name == "posix", "flock")
    async def test_slot_releases_on_cancel(self):
        ready = asyncio.Event()
        async def own():
            async with runtime.slot(self.root, "check"):
                ready.set()
                await asyncio.Event().wait()
        first = asyncio.create_task(own())
        await ready.wait()
        with self.assertRaises(TimeoutError):
            async with asyncio.timeout(.12), runtime.slot(self.root, "check"):
                self.fail()
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        async with asyncio.timeout(1), runtime.slot(self.root, "check"):
            pass

    async def test_low_resource_guard(self):
        with patch.object(runtime, "available_mib", return_value=90):
            self.assertTrue(runtime.low())
            runtime.allow_launch()
            token = runtime.managed.set(True)
            try:
                with self.assertRaises(parsers.SourceError):
                    runtime.allow_launch()
            finally:
                runtime.managed.reset(token)

    async def test_cancelled_browser_is_released(self):
        context = SimpleNamespace(close=AsyncMock(), cookies=AsyncMock(return_value=[]),
                                  set_extra_http_headers=AsyncMock())
        pw = AsyncMock()
        pw.__aenter__.return_value = SimpleNamespace(chromium=SimpleNamespace(
            launch_persistent_context=AsyncMock(return_value=context)))
        with patch.object(browser, "async_playwright", return_value=pw), \
                patch.object(browser, "prepare_browser", return_value=self.root):
            async with browser.idle_browser_pool() as pool:
                with self.assertRaises(asyncio.CancelledError):
                    async with browser.browser(self.root, reusable=True):
                        raise asyncio.CancelledError()
                self.assertIsNone(pool.context)
                context.close.assert_awaited_once()
                pw.__aexit__.assert_awaited_once()

    async def test_low_memory_serializes_public_reads(self):
        from fdu_mcp import notices
        running = peak = 0
        async def fetch(*args):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(.05)
            running -= 1
            return notices.Result(status="empty", message="empty")
        with patch.object(runtime, "available_mib", return_value=180), patch.object(notices, "query", side_effect=fetch):
            await asyncio.gather(*(self.server.call_tool("fudan_jw_notices", {"limit": n}) for n in [1, 2]))
        self.assertEqual(peak, 1)

    def test_task_counts_reads_legacy_json_readonly(self):
        grab_root = self.root / "grab"
        grab_root.mkdir()
        later = grab._stamp(grab.now() + timedelta(days=1))
        items = [
            grab.Task(id="g-1", day="2042-09-08", venue_name="mock", times=["08:00-09:00"],
                      phone="13800138000", status="scheduled", fire_at=later).model_dump(mode="json"),
            grab.Task(id="g-2", day="2042-09-08", venue_name="mock", times=["09:00-10:00"],
                      phone="13800138000", status="failed", fire_at=later).model_dump(mode="json"),
        ]
        legacy = grab_root / "tasks.json"
        raw = json.dumps(items, ensure_ascii=False)
        legacy.write_text(raw, encoding="utf-8")
        self.assertEqual(performance.task_counts(grab_root), {"scheduled": 1, "failed": 1})
        self.assertEqual(legacy.read_text(encoding="utf-8"), raw)
        self.assertFalse((grab_root / "tasks.sqlite3").exists())
