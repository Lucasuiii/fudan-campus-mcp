import asyncio
import httpx
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from mcp.server.fastmcp.exceptions import ToolError

from fdu_mcp import __main__ as entry, runtime, browser, dispatch, notices, parsers, performance, public_cache, schema


class PerformanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        state = patch.object(browser, "state_dir", return_value=self.root)
        state.start()
        self.addCleanup(state.stop)
        self.server = entry.server
        await self.server.prepare(serving=True)
        self.addAsyncCleanup(self.server.prepare)
        self.name = "fudan_jw_notices"
        self.notice = notices.Result(status="ok", message="public", fetched_at=datetime.now(parsers.TZ))
        self.page = notices.Page(fetched_at=self.notice.fetched_at, items=[
            notices.Notice(date="2026-12-01", title="公开通知", url=notices.INDEX + "a.htm")])

    async def test_no_writes_by_default(self):
        await self.server.prepare()
        with patch.object(notices, "query", return_value=self.notice):
            await self.server.call_tool(self.name, {})
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_cross_connection_refresh_and_private_inputs(self):
        args = {"keyword": "sensitive-term"}
        with patch.object(notices, "_fetch_page", return_value=self.page) as upstream:
            first = await self.server.call_tool(self.name, args)
            await self.server.prepare(serving=True)
            second = await self.server.call_tool(self.name, args)
            self.assertEqual(first[1], second[1])
            self.assertEqual(upstream.await_count, 1)
            await self.server.call_tool(self.name, dict(args, refresh=True))
            self.assertEqual(upstream.await_count, 2)
            with self.assertRaises(Exception):
                await self.server.call_tool(self.name, dict(args, refresh="yes"))
            self.assertEqual(upstream.await_count, 2)
        for path in self.root.glob("*.sqlite3"):
            self.assertNotIn(b"sensitive-term", path.read_bytes())
        _, brief = await self.server.call_tool("fudan_system_status", {})
        self.assertNotIn("diagnostics", brief)
        _, detail = await self.server.call_tool("fudan_system_status", {"days": 7})
        self.assertEqual(detail["diagnostics"]["days"], 7)
        self.assertEqual(detail["recent"][self.name]["cache_hits"], 1)
        self.assertEqual(detail["recent"][self.name]["live_calls"], 2)

    async def test_refresh_empty_invalidates_old_list(self):
        with patch.object(notices, "_fetch_page", side_effect=[
                self.page, self.page.model_copy(update={"items": []}), self.page]) as upstream:
            await self.server.call_tool(self.name, {})
            await self.server.call_tool(self.name, {"refresh": True})
            await self.server.call_tool(self.name, {})
            self.assertEqual(upstream.await_count, 3)

    async def test_failure_keeps_old_cache_without_extending_it(self):
        failed = httpx.ReadTimeout("timeout")
        with patch.object(notices, "_fetch_page", side_effect=[self.page, failed, self.page]) as fetch, \
                patch.object(public_cache, "time", return_value=100) as clock:
            original = await self.server.call_tool(self.name, {})
            clock.return_value = 150
            _, error = await self.server.call_tool(self.name, {"refresh": True})
            self.assertEqual(error["status"], "request_failed")
            with patch.object(public_cache, "key_slot", side_effect=AssertionError):
                self.assertEqual(original, await self.server.call_tool(self.name, {}))
            self.assertEqual((await self.server.health(None)).cached, 1)
            clock.return_value = 191
            self.assertEqual((await self.server.health(None, 7)).cached, 0)
            await self.server.call_tool(self.name, {})
            self.assertEqual(fetch.await_count, 3)

    async def test_cancelled_refresh_does_not_block_valid_reads(self):
        ready = asyncio.Event()
        async def stalled(*args):
            ready.set()
            await asyncio.Event().wait()
        with patch.object(notices, "_fetch_page", return_value=self.page):
            before = await self.server.call_tool(self.name, {})
        with patch.object(notices, "_fetch_page", side_effect=stalled):
            task = asyncio.create_task(self.server.call_tool(self.name, {"refresh": True}))
            try:
                await asyncio.wait_for(ready.wait(), 2)
                self.assertEqual(before, await asyncio.wait_for(self.server.call_tool(self.name, {}), 1))
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(before, await self.server.call_tool(self.name, {}))

    async def test_oversized_refresh_invalidates(self):
        large = self.page.model_copy(deep=True)
        large.items[0].title = "超" * 12000
        with patch.object(notices, "_fetch_page", side_effect=[self.page, large]):
            await self.server.call_tool(self.name, {})
            await self.server.call_tool(self.name, {"refresh": True})
        self.assertEqual(public_cache.count(self.root), 0)

    async def test_filter_changes_read_only_missing_pages(self):
        head = self.page.model_copy(update={"next_url": notices.INDEX + "list2.htm"})
        tail = self.page.model_copy(deep=True)
        tail.items[0].title = "第二页公告"
        tail.items[0].url += "2"
        with patch.object(notices, "_fetch_page", side_effect=[head, tail]) as fetch:
            _, first = await self.server.call_tool(self.name, {"limit": 1})
            _, filtered = await self.server.call_tool(self.name, {"keyword": "二页"})
            self.assertEqual(filtered["items"][0]["title"], "第二页公告")
            self.assertEqual(filtered["pages_scanned"], 2)
            with patch.object(notices.http_session, "direct_client", side_effect=AssertionError):
                _, result = await self.server.call_tool(self.name, {"since": "2026-12-02", "pages": 1})
                self.assertEqual(result["status"], "empty")
                self.assertEqual(result["fetched_at"], first["fetched_at"])
            self.assertEqual(fetch.await_count, 2)

    async def test_new_front_page_invalidates_older_continuation(self):
        old = self.page.model_copy(update={"next_url": notices.INDEX + "list2.htm"})
        new = old.model_copy(update={"fetched_at": old.fetched_at + timedelta(seconds=1)})
        with patch.object(notices, "_fetch_page", side_effect=[old, self.page, new, self.page]) as fetch:
            for args in ({}, {"refresh": True, "pages": 1}, {}):
                await self.server.call_tool(self.name, args)
            self.assertEqual(fetch.await_count, 4)

    async def test_invalid_cached_next_link_is_never_followed(self):
        bad = self.page.model_copy(update={"next_url": "https://example.org/gzdt/list2.htm"})
        key = (self.name, "index-v1:" + notices.INDEX + "list.htm")
        public_cache.exchange(self.root, key, bad.model_dump_json(), 90)
        with patch.object(notices, "_fetch_page", return_value=self.page) as fetch:
            await self.server.call_tool(self.name, {})
            fetch.assert_awaited_once()
            self.assertEqual(fetch.await_args.args[1], notices.INDEX + "list.htm")

    async def test_cooldown_accepts_only_complete_fresh_public_pages(self):
        head = self.page.model_copy(update={"next_url": notices.INDEX + "list2.htm"})
        with patch.object(public_cache, "time", return_value=100) as clock, \
                patch.object(notices, "_fetch_page", side_effect=[
                    head, *[httpx.ReadTimeout("fixture") for _ in range(3)], self.page]) as fetch:
            await self.server.call_tool(self.name, {"pages": 1})
            for _ in range(3):
                _, result = await self.server.call_tool(self.name, {"pages": 1, "refresh": True})
                self.assertEqual(result["status"], "request_failed")
            with patch.object(notices.http_session, "direct_client", side_effect=AssertionError):
                clock.return_value = 189
                _, hit = await self.server.call_tool(self.name, {"pages": 1, "limit": 1})
                self.assertEqual(hit["status"], "ok")
                for args in ({"pages": 2}, {"refresh": True}):
                    with self.assertRaisesRegex(ToolError, "20 秒"):
                        await self.server.call_tool(self.name, args)
                clock.return_value = 191
                with self.assertRaisesRegex(ToolError, "20 秒"):
                    await self.server.call_tool(self.name, {"pages": 1})
            self.assertEqual(fetch.await_count, 4)
            self.assertFalse(runtime.index_cache_only.get())
            self.server._backoff.until[self.name] = 0
            await self.server.call_tool(self.name, {"pages": 1})
            self.assertEqual(fetch.await_count, 5)

    async def test_department_cooldown_respects_source_and_alias(self):
        from fdu_mcp import school_notices as sn
        name = "fudan_school_notices"
        index = sn.Index(fetched_at=self.page.fetched_at, items=[
            sn.NoticeItem(title="公开通知", url="https://gs.fudan.edu.cn/a.htm")])
        with patch.object(sn, "_load_index", return_value=index) as fetch:
            await self.server.call_tool(name, {"source": "gs"})
            for _ in range(3):
                self.server._backoff.observe(name, "request_failed")
            _, hit = await self.server.call_tool(name, {"source": "研院"})
            self.assertEqual(hit["status"], "ok")
            with self.assertRaisesRegex(ToolError, "20 秒"):
                await self.server.call_tool(name, {"source": "fit"})
            self.assertTrue(self.server._backoff.blocked(name))
            self.assertEqual(fetch.await_count, 1)

    async def test_department_aliases_share_index_but_sources_do_not(self):
        from fdu_mcp import school_notices as sn
        name = "fudan_school_notices"
        index = sn.Index(fetched_at=self.page.fetched_at, items=[
            sn.NoticeItem(title=title, url="https://gs.fudan.edu.cn/" + str(i))
            for i, title in enumerate(("第一份通知", "第二份通知"))])
        with patch.object(sn, "_load_index", return_value=index) as fetch:
            _, first = await self.server.call_tool(name, {"source": "gs", "limit": 1})
            await self.server.prepare(serving=True)
            _, second = await self.server.call_tool(name, {"source": "研院", "keyword": "第二"})
            self.assertEqual(len(first["items"]), 1)
            self.assertEqual(second["items"][0]["title"], "第二份通知")
            self.assertEqual(fetch.await_count, 1)
            await self.server.call_tool(name, {"source": "研究生院", "refresh": True})
            await self.server.call_tool(name, {"source": "fit"})
            self.assertEqual([c.args[0].id for c in fetch.await_args_list], ["gs", "gs", "fit"])
            self.assertEqual(public_cache.count(self.root), 2)

    async def test_failed_department_refresh_preserves_public_index(self):
        from fdu_mcp import school_notices as sn
        name = "fudan_school_notices"
        index = sn.Index(fetched_at=self.page.fetched_at, items=[sn.NoticeItem(
            title="通知公告", url="https://gs.fudan.edu.cn/test")])
        with patch.object(sn, "_load_index", side_effect=[index, httpx.ReadTimeout("timeout")]) as fetch:
            await self.server.call_tool(name, {"source": "gs"})
            _, fail = await self.server.call_tool(name, {"source": "gs", "refresh": True})
            self.assertEqual(fail["status"], "request_failed")
            _, after = await self.server.call_tool(name, {"source": "研院", "keyword": "test-private"})
            self.assertEqual(after["status"], "empty")
            self.assertEqual(fetch.await_count, 2)
            self.assertNotIn(b"test-private", (self.root / public_cache.DATABASE).read_bytes())

    def test_rolling_failures(self):
        b = runtime.Backoff()
        with patch.object(runtime, "monotonic") as now:
            for n in [0, 3600, 7000, 7059, 7060]:
                now.return_value = n
                b.observe("a", "request_failed")
                self.assertFalse(b.blocked("a"))
            now.return_value = 7061
            b.observe("a", "request_failed")
            self.assertTrue(b.blocked("a"))
            self.assertFalse(b.blocked("b"))
            now.return_value += 20
            self.assertFalse(b.blocked("a"))
            for status in ("request_failed", "request_failed", "ok", "request_failed", "login_required", "request_failed"):
                b.observe("a", status)
                self.assertFalse(b.blocked("a"))

    async def test_no_private_or_expired_cache(self):
        key = (self.name, "{}")
        with patch.object(public_cache, "time", return_value=100):
            public_cache.exchange(self.root, ("fudan_ecard", "{}"), "private", 10)
            self.assertFalse((self.root / public_cache.DATABASE).exists())
            public_cache.exchange(self.root, key, self.notice.model_dump_json(), 10)
        with patch.object(public_cache, "time", return_value=111):
            self.assertIsNone(public_cache.exchange(self.root, key, ttl=10))

    async def test_coalesced_calls_and_http_measurement(self):
        async def run(*args):
            with performance.measure():
                await asyncio.sleep(.02)
            return self.notice
        with patch.object(notices, "query", side_effect=run) as fetch:
            await asyncio.gather(*(self.server.call_tool(self.name, {}) for _ in range(5)))
            fetch.assert_awaited_once()
        row = performance.history(self.root, 1)[self.name]
        self.assertEqual((row["joined"], row["live_calls"], row["tracked_requests"]), (4, 1, 1))

    async def test_live_explicit_defaults_join_only_during_inflight_request(self):
        from fdu_mcp import forum

        async def slow(*args):
            await asyncio.sleep(.02)
            return forum.ForumResult(status="empty", items=[], message="empty")

        name = "fudan_forum_search"
        with patch.object(forum, "query", side_effect=slow) as fetch:
            responses = await asyncio.gather(
                self.server.call_tool(name, {"keyword": "abc"}),
                self.server.call_tool(name, {"keyword": "abc", "limit": 5, "scope": "content"}),
                self.server.call_tool(name, {"keyword": "abc", "limit": 6}),
                self.server.call_tool(name, {"keyword": "abc", "scope": "tags"}),
            )
            self.assertEqual(responses[0], responses[1])
            self.assertEqual(fetch.await_count, 3)
            await self.server.call_tool(name, {"keyword": "abc"})
            self.assertEqual(fetch.await_count, 4)
        self.assertEqual(performance.history(self.root, 1)[name]["joined"], 1)

    async def test_wrong_type_default_cannot_borrow_valid_query(self):
        invoked = []

        async def fake(name, arguments, tool):
            invoked.append(arguments)
            await asyncio.sleep(.01)
            return "done"

        with patch.object(self.server, "_invoke", side_effect=fake):
            await asyncio.gather(
                self.server.call_tool("fudan_course_exams", {}),
                self.server.call_tool("fudan_course_exams", {"include_finished": False}),
                self.server.call_tool("fudan_course_exams", {"include_finished": 0}),
            )
        self.assertEqual(len(invoked), 2)
        self.assertIs(type(invoked[1]["include_finished"]), int)

    def test_percentiles_exclude_cache_and_queue(self):
        stamp = datetime.now(parsers.TZ).isoformat()
        with patch.object(performance, "MAX_EVENTS", 4):
            for ms, mode in [(1000, "live"), (40, "http"), (70, "browser"), (1, "cache"), (15000, "queue")]:
                performance.record(self.root, (self.name, stamp, "ok", ms, 10, 50, mode, 0, 0, 0, 0))
        row = performance.history(self.root, 1)[self.name]
        self.assertEqual((row["calls"], row["p50_ms"], row["p95_ms"]), (4, 30, 60))

    def test_idle_comparison_ignores_cache_and_coalesced_waits(self):
        now = datetime.now(parsers.TZ)
        for ago, mode, status, ms in [
            (200, "http", "ok", 800), (110, "shared_cache", "ok", 1), (105, "live", "invalid_input", 1),
            (101, "queue", "queue_timeout", 15000), (100, "http", "ok", 1500),
            (95, "joined", "ok", 600), (90, "http", "empty", 200), (79, "browser", "ok", 350),
            (2, "shared_cache", "ok", 1),
        ]:
            at = (now - timedelta(seconds=ago)).isoformat(timespec="milliseconds")
            performance.record(self.root, ("sample", at, status, ms, 10, 42, mode, 0, 1, 20, 0))
        row = performance.history(self.root, 1)["sample"]
        self.assertEqual((row["after_idle"]["calls"], row["after_idle"]["p50_ms"]), (1, 1490))
        self.assertEqual((row["repeat"]["calls"], row["repeat"]["p50_ms"], row["repeat"]["p95_ms"]),
                         (2, 190, 340))
        self.assertNotIn("repeat", performance.history(self.root)["sample"])

    def test_single_or_corrupt_samples_are_not_classified(self):
        for stamp in ("2026-01-01T00:00:00+08:00", "bad", "2026-01-01T00:02:00+08:00"):
            event = ("tool", stamp, "ok", 1, 0, 0, "http", 0, 1, 0, 0)
            self.assertFalse(performance._timing_groups([event]))
        self.assertFalse(performance._timing_groups([event, (None, "bad", "ok"), event]))

    def test_parallel_timing_unions_windows_even_on_failure(self):
        stats = performance.Activity()
        self.addCleanup(performance.activity.reset, performance.activity.set(stats))
        with patch.object(performance, "monotonic", side_effect=[0, .1, .2, .3, .45, .5, .7, .8]):
            with performance.measure(login=True):
                with performance.measure():
                    with performance.measure():
                        pass
                with self.assertRaises(TimeoutError):
                    with performance.measure():
                        raise TimeoutError
        self.assertEqual((stats.requests, stats.in_flight, stats.login_ms), (3, 0, 800))
        self.assertEqual((stats.network_ms, stats.network_wall_ms), (650, 550))

    async def test_interleaved_timing_ends_in_start_order(self):
        stats = performance.Activity()
        self.addCleanup(performance.activity.reset, performance.activity.set(stats))
        entered = asyncio.Event()
        release = asyncio.Event()
        async def second():
            with performance.measure():
                entered.set()
                await release.wait()
        with patch.object(performance, "monotonic", side_effect=[0, .1, .2, .3]):
            with performance.measure():
                task = asyncio.create_task(second())
                await entered.wait()
            release.set()
            await task
        self.assertEqual((stats.network_ms, stats.network_wall_ms), (400, 300))

    def test_optional_wall_history_is_bounded_and_rollback_compatible(self):
        import sqlite3
        from contextlib import closing
        event = ("sample", datetime.now(parsers.TZ).isoformat(), "ok", 200, 1, 32, "http", 0, 2, 301, 0)
        performance.record(self.root, event)
        self.assertNotIn("network_wall_ms", performance.history(self.root, 1)["sample"]["last_live"])
        with patch.object(performance, "MAX_EVENTS", 3):
            for _ in range(6):
                performance.record(self.root, event, network_wall_ms=175)
            self.assertEqual(performance.history(self.root, 1)["sample"]["last_live"]["network_wall_ms"], 175)
            self.assertNotIn("last_live", performance.history(self.root)["sample"])
            with closing(sqlite3.connect(self.root / performance.JOURNAL)) as db, db:
                self.assertEqual(db.execute("SELECT count(*) FROM network_wall").fetchone()[0], 3)
                db.execute("INSERT INTO calls VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)", event)
                db.execute("DELETE FROM calls WHERE id=(SELECT min(id) FROM calls)")
                self.assertEqual(db.execute("SELECT count(*) FROM network_wall").fetchone()[0], 2)
            self.assertNotIn("network_wall_ms", performance.history(self.root, 1)["sample"]["last_live"])

    def test_service_memory_components_do_not_double_count_subfields(self):
        with patch.object(Path, "read_text", side_effect=[
                "0::/system.slice/test.service", "16384", "anon 10240\nfile 4096\nshmem 512\nkernel 2048\n"]):
            self.assertEqual(performance.service_memory(), {
                "service_memory_kib": 16, "service_anon_kib": 10, "service_file_kib": 4, "service_kernel_kib": 2})
        with patch.object(Path, "read_text", return_value="0::/"):
            self.assertEqual(performance.service_memory(), {"service_memory_kib": None})

    def test_business_results_do_not_hide_failures_or_claim_success(self):
        stamp = datetime.now(parsers.TZ).isoformat()
        def add(status):
            performance.record(self.root, ("library", stamp, status, 20, 0, 1, "http", 0, 1, 5, 0))
        for status in ("unavailable", "rejected", "unsupported"):
            add(status)
        for days in (None, 1):
            row = performance.history(self.root, days)["library"]
            self.assertEqual(row["errors"], 0)
            self.assertEqual(row["status"], "unsupported")
            self.assertIsNone(row["last_ok"])
        self.assertIsNone(performance.history(self.root, 1)["library"]["last_error"])
        for status in ("request_failed", "login_required", "structure_changed", "booking_unknown",
                       "unavailable"):
            add(status)
        brief = performance.history(self.root)["library"]
        detail = performance.history(self.root, 1)["library"]
        self.assertEqual(brief["errors"], 4)
        self.assertEqual(detail["errors"], 4)
        self.assertEqual(detail["last_error"]["status"], "booking_unknown")
        self.assertNotIn("business_results", brief)
        self.assertEqual(detail["business_results"], {"unavailable": 2, "rejected": 1, "unsupported": 1})

    def test_summary_matches_detailed_history(self):
        at = datetime.now(parsers.TZ).isoformat()
        for i, (status, mode) in enumerate([("ok", "http"), ("empty", "http"), ("ok", "joined"),
                                            ("partial", "http"), ("ok", "shared_cache"),
                                            ("invalid_input", "live"), ("request_failed", "http")]):
            performance.record(self.root, ("sample", at, status, i, 0, 123, mode, 0, 0, 0, 0))
        brief = performance.history(self.root)["sample"]
        detail = performance.history(self.root, 30)["sample"]
        self.assertEqual(brief, {k: detail[k] for k in brief})
        self.assertEqual(brief["errors"], 1)

    async def test_content_matches_structured_unicode(self):
        from json import loads
        sample = self.notice.model_copy(update={"message": "中文和符号 🐈"})
        with patch.object(notices, "query", return_value=sample):
            for _ in range(2):
                blocks, data = await self.server.call_tool(self.name, {})
                self.assertEqual(loads(blocks[0].text), data)
                self.assertEqual(performance.history(self.root)[self.name]["bytes"],
                                 len(blocks[0].text.encode()))

    async def test_published_result_prunes_unreachable_defs(self):
        tools = {tool.name: tool for tool in await self.server.list_tools()}
        latest_schema = tools["fudan_forum_latest"].outputSchema
        self.assertIn("items", latest_schema["properties"])
        self.assertNotIn("reviews", latest_schema["properties"])
        self.assertNotIn("CourseReview", latest_schema.get("$defs", {}))
        courses_schema = tools["fudan_elearning_courses"].outputSchema
        self.assertNotIn("detail", courses_schema["$defs"]["Item"]["properties"])
        self.assertNotIn("AssignmentDetail", courses_schema["$defs"])
        detail_schema = tools["fudan_elearning_assignment_detail"].outputSchema
        self.assertIn("AssignmentDetail", detail_schema["$defs"])
        # Shared helper preserves non-pruned tools verbatim.
        self.assertEqual(schema.published_result("fudan_unknown", {"properties": {"a": {}}}), {"properties": {"a": {}}})
        self.assertEqual(dispatch.compact({"a": None, "b": 1}, {"properties": {"a": {"type": "null"}, "b": {"type": "integer"}}, "required": ["b"]}, {}), {"b": 1})

    async def test_forum_post_write_isolation_and_schema(self):
        from fdu_mcp import forum
        tools = {tool.name: tool for tool in await self.server.list_tools()}
        post_tool = tools["fudan_forum_post"]
        self.assertFalse(post_tool.annotations.readOnlyHint)
        self.assertIn("items", post_tool.outputSchema["properties"])
        self.assertNotIn("reviews", post_tool.outputSchema["properties"])
        self.assertNotIn("CourseReview", post_tool.outputSchema.get("$defs", {}))
        self.assertNotIn("fudan_forum_post", dispatch.INDEPENDENT)
        self.assertNotIn("fudan_forum_post", public_cache.TTL)

        for _ in range(3):
            self.server._backoff.observe("fudan_forum_post", "request_failed")
        self.assertTrue(self.server._backoff.blocked("fudan_forum_post"))

        started_read = asyncio.Event()
        release_read = asyncio.Event()
        started_write = asyncio.Event()
        release_write = asyncio.Event()
        calls = []

        async def fake_forum(request, args):
            calls.append(request.operation)
            if request.operation == "latest":
                if len([c for c in calls if c == "latest"]) == 1:
                    started_read.set()
                    await release_read.wait()
                return forum.ForumResult(status="empty", items=[], message="empty")
            if request.operation == "post":
                if len([c for c in calls if c == "post"]) == 1:
                    started_write.set()
                    await release_write.wait()
                return forum.ForumResult(
                    status="ok",
                    items=[forum.Post(hole_id=42, division_id=1, tags=["默认"], excerpt="test")],
                    message="posted",
                )
            raise AssertionError(request.operation)

        with patch.object(forum, "query", side_effect=fake_forum):
            r1 = asyncio.create_task(self.server.call_tool("fudan_forum_latest", {"limit": 1}))
            await asyncio.wait_for(started_read.wait(), 2)
            w1 = asyncio.create_task(self.server.call_tool("fudan_forum_post", {"content": "hello", "confirm": True}))
            w2 = asyncio.create_task(self.server.call_tool("fudan_forum_post", {"content": "hello", "confirm": True}))
            await asyncio.sleep(0)
            r2 = asyncio.create_task(self.server.call_tool("fudan_forum_latest", {"limit": 1}))
            await asyncio.sleep(0)
            release_read.set()
            await asyncio.wait_for(started_write.wait(), 2)
            release_write.set()
            results = await asyncio.gather(r1, w1, w2, r2)
        self.assertEqual(calls.count("post"), 2)
        self.assertEqual(calls.count("latest"), 2)
        self.assertEqual(results[1][1]["status"], "ok")
        self.assertEqual(results[2][1]["status"], "ok")
        self.assertEqual(public_cache.count(self.root), 0)

    async def test_serve_stdio_enables_serving_and_course_index(self):
        from contextlib import asynccontextmanager
        from fdu_mcp import course_index, http_session
        seen = {}

        @asynccontextmanager
        async def fake_pool(idle_seconds=30.0):
            seen["idle_seconds"] = idle_seconds
            yield

        @asynccontextmanager
        async def fake_pools():
            yield

        async def fake_run():
            seen["serving"] = self.server._serving
            seen["course_index"] = course_index.enabled.get()

        self.assertFalse(course_index.enabled.get())
        with patch.object(entry.b, "idle_browser_pool", side_effect=fake_pool), \
                patch.object(http_session, "connection_pools", side_effect=fake_pools), \
                patch.object(self.server, "run_stdio_async", side_effect=fake_run):
            await entry._serve_stdio()
        self.assertEqual(seen, {"idle_seconds": 15, "serving": True, "course_index": True})
        self.assertFalse(course_index.enabled.get())

    def test_elearning_result_keeps_private_attr_and_shared_schema(self):
        from fdu_mcp import elearning
        res = elearning.Result(status="ok", message="ok")
        res._assignment_refs = (("1", "HW1"),)
        self.assertEqual(res._assignment_refs, (("1", "HW1"),))
        self.assertNotIn("_assignment_refs", res.model_dump())
        s = elearning.Result.model_json_schema()
        self.assertIn("items", s["properties"])
        self.assertNotIn("_assignment_refs", s["properties"])

    async def test_notices_soup_strainer_and_cache_coexist(self):
        html = (
            '<html><body><div class="noise"><a href="/ignore">noise</a></div>'
            '<table class="wp_article_list_table"><tr>'
            '<td><a href="/ab/cd/c123a456/page.htm">选课通知</a></td>'
            '<td class="ti">2026-12-01</td></tr></table>'
            '<a class="next" href="/gzdt/list2.htm">下一页</a></body></html>'
        )
        rows, next_url = notices.parse_page(html)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].title, "选课通知")
        self.assertEqual(next_url, notices.INDEX + "list2.htm")
        page = notices.Page(fetched_at=self.notice.fetched_at, items=rows, next_url=next_url)
        with patch.object(notices, "_fetch_page", return_value=page) as fetch:
            _, first = await self.server.call_tool(self.name, {"pages": 1})
            _, second = await self.server.call_tool(self.name, {"pages": 1})
            self.assertEqual(fetch.await_count, 1)
            self.assertEqual(first["items"], second["items"])
            self.assertEqual(first["fetched_at"], second["fetched_at"])
