import asyncio
from typing import Literal
import unittest

from pydantic import BaseModel

from fdu_mcp import dispatch, live


READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}


class DummyOverviewResult(BaseModel):
    status: str
    view: str
    window: str
    course_keyword: str | None = None


class DispatchOverviewCoalescingTest(unittest.IsolatedAsyncioTestCase):
    def _build_mcp(self):
        mcp = dispatch.CampusMCP("test_dispatch_overview")
        calls = []
        first_started = asyncio.Event()
        gate = asyncio.Event()

        @mcp.tool(annotations=READ_ONLY)
        async def fudan_academic_overview(
            window: live.OverviewWindow | None = None,
            view: Literal["agenda", "todo", "assignments"] = "agenda",
            course_keyword: str | None = None,
        ) -> DummyOverviewResult:
            effective = window or ("today" if view == "agenda" else "week")
            calls.append((view, window, effective, course_keyword))
            if len(calls) == 1:
                first_started.set()
            await gate.wait()
            return DummyOverviewResult(
                status="ok",
                view=view,
                window=effective,
                course_keyword=course_keyword,
            )

        return mcp, calls, first_started, gate

    async def _run_pair(self, first_args, second_args):
        mcp, calls, first_started, gate = self._build_mcp()
        t1 = asyncio.create_task(mcp.call_tool("fudan_academic_overview", first_args))
        await asyncio.wait_for(first_started.wait(), timeout=2)
        t2 = asyncio.create_task(mcp.call_tool("fudan_academic_overview", second_args))
        for _ in range(5):
            await asyncio.sleep(0)
        pending_count = len(mcp._pending)
        gate.set()
        (_, r1), (_, r2) = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=2)
        return pending_count, calls, r1, r2

    async def test_assignments_omitted_window_does_not_merge_with_explicit_today(self):
        pending_count, calls, r1, r2 = await self._run_pair(
            {"view": "assignments"},
            {"view": "assignments", "window": "today"},
        )
        self.assertEqual(pending_count, 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(r1["window"], "week")
        self.assertEqual(r2["window"], "today")

    async def test_assignments_explicit_today_does_not_merge_with_omitted_window(self):
        pending_count, calls, r1, r2 = await self._run_pair(
            {"view": "assignments", "window": "today"},
            {"view": "assignments"},
        )
        self.assertEqual(pending_count, 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(r1["window"], "today")
        self.assertEqual(r2["window"], "week")

    async def test_assignments_omitted_window_merges_with_explicit_week(self):
        pending_count, calls, r1, r2 = await self._run_pair(
            {"view": "assignments"},
            {"view": "assignments", "window": "week"},
        )
        self.assertEqual(pending_count, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r1["window"], "week")
        self.assertEqual(r2["window"], "week")

    async def test_assignments_none_window_merges_with_explicit_week_not_today(self):
        pending_week, calls_week, rw1, rw2 = await self._run_pair(
            {"view": "assignments", "window": None},
            {"view": "assignments", "window": "week"},
        )
        self.assertEqual(pending_week, 1)
        self.assertEqual(len(calls_week), 1)
        self.assertEqual((rw1["window"], rw2["window"]), ("week", "week"))

        pending_today, calls_today, rt1, rt2 = await self._run_pair(
            {"view": "assignments", "window": None},
            {"view": "assignments", "window": "today"},
        )
        self.assertEqual(pending_today, 2)
        self.assertEqual(len(calls_today), 2)
        self.assertEqual((rt1["window"], rt2["window"]), ("week", "today"))

    async def test_assignments_with_course_keyword_separates_omitted_and_today(self):
        pending_count, calls, r1, r2 = await self._run_pair(
            {"view": "assignments", "course_keyword": "MATH"},
            {"view": "assignments", "window": "today", "course_keyword": "MATH"},
        )
        self.assertEqual(pending_count, 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual((r1["window"], r2["window"]), ("week", "today"))

    async def test_agenda_and_todo_default_windows_preserved(self):
        for first_args, second_args, expected_pending, expected_windows in (
            ({}, {"window": "today"}, 1, ("today", "today")),
            ({"view": "agenda"}, {"view": "agenda", "window": "today"}, 1, ("today", "today")),
            ({"view": "agenda"}, {"view": "agenda", "window": "week"}, 2, ("today", "week")),
            ({"view": "todo"}, {"view": "todo", "window": "week"}, 1, ("week", "week")),
            ({"view": "todo"}, {"view": "todo", "window": "today"}, 2, ("week", "today")),
        ):
            with self.subTest(first=first_args, second=second_args):
                pending_count, calls, r1, r2 = await self._run_pair(first_args, second_args)
                self.assertEqual(pending_count, expected_pending)
                self.assertEqual(len(calls), expected_pending)
                self.assertEqual((r1["window"], r2["window"]), expected_windows)
