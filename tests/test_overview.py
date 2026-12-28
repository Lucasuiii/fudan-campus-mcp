import json
from datetime import date, datetime
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Literal
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import BaseModel, ConfigDict

from fdu_mcp import __main__ as main_module, elearning, overview, parsers as p
from fdu_mcp.live import OverviewQuery, OverviewWindow


class OverviewTest(unittest.TestCase):
    def test_week_includes_monday_through_sunday(self):
        self.assertEqual(overview.interval("week", date(2042, 9, 10)),
                         (date(2042, 9, 8), date(2042, 9, 14)))

    def test_rolling_window_reads_both_teaching_weeks(self):
        monday = date(2042, 9, 8)
        today = date(2042, 9, 13)
        start, end = overview.interval("next_7_days", today)
        self.assertEqual((start, end), (today, date(2042, 9, 19)))
        activity = {"weekday": 1, "startUnit": 1, "endUnit": 2, "weekIndexes": [1, 2],
                    "courseName": "虚构课程", "lessonCode": "MATH100.01"}
        result = overview.classes_between({"activities": [activity]}, monday, start, end)
        self.assertEqual([(item.date, item.course_code) for item in result], [(date(2042, 9, 15), "MATH100.01")])

    def test_overdue_excludes_later_today_completed_and_exams(self):
        day = date(2042, 9, 10)
        now = datetime(2042, 9, 10, 12, tzinfo=p.TZ)
        rows = [
            overview.Entry(category="作业截止", source=overview.ASSIGNMENTS, title=title, date=day,
                           course=course, course_code=code, due_at=now.replace(hour=hour), submission_status=status)
            for title, course, code, hour, status in (
                ("待交", "虚构数学", "MATH100", 10, "pending"),
                ("待核对", "虚构英语", "EN100", 10, "unknown"),
                ("下午", "虚构数学", "MATH100", 14, "pending"),
                ("已交", "虚构数学", "MATH100", 10, "submitted"),
            )
        ]
        rows.append(overview.Entry(category="普通课程考试", source=p.EXAMS, title="虚构数学", date=day))
        report = overview.report(overview.ASSIGNMENTS, entries=rows)
        result = overview.todo_view(overview.assemble(day, day, rows, [report]), overdue_before=now)
        self.assertEqual({row.title for row in result.items}, {"待交", "待核对"})
        self.assertEqual([row.title for row in overview.filter_course(result, "ｍａｔｈ").items], ["待交"])
        self.assertEqual(overview.filter_course(result, "不存在的课程").status, "empty")

    def test_unavailable_source_keeps_known_entries_and_order(self):
        today = date(2042, 9, 10)
        late = overview.Entry(category="作业截止", title="虚构作业", source=overview.ASSIGNMENTS,
                              date=today, due_at=datetime(2042, 9, 10, 22, tzinfo=p.TZ))
        early = overview.Entry(category="课程", title="虚构课程", source=p.COURSES,
                               date=today, starts_at=datetime(2042, 9, 10, 8, tzinfo=p.TZ))
        result = overview.assemble(today, today, [late, early], [
            overview.report(p.COURSES, entries=[early]),
            overview.report(overview.ASSIGNMENTS, entries=[late]),
            overview.report(p.EXAMS, error=TimeoutError()),
        ])
        self.assertEqual(result.status, "partial")
        self.assertEqual([entry.title for entry in result.items], ["虚构课程", "虚构作业"])

    def test_fully_unavailable_does_not_report_empty(self):
        today = date(2042, 9, 10)
        reports = [overview.report(p.COURSES, error=p.SourceError("login_required", "需要登录"))]
        self.assertEqual(overview.assemble(today, today, [], reports).status, "login_required")

    def test_todo_preserves_exam_and_distinguishes_unknown_from_pending(self):
        day = date(2042, 9, 10)
        items = [
            overview.Entry(category="作业截止", source=overview.ASSIGNMENTS, title=str(status), date=day,
                           submission_status=status)
            for status in ("pending", "submitted", "not_required", None)
        ]
        items.extend([overview.Entry(category="普通课程考试", source=p.EXAMS, title="考试", date=day),
                      overview.Entry(category="课程", source=p.COURSES, title="课程", date=day)])
        agenda = overview.assemble(day, day, items, [overview.report(p.EXAMS, entries=items)])
        result = overview.todo_view(agenda)
        self.assertEqual(result.view, "todo")
        self.assertEqual({(item.title, item.submission_status) for item in result.items},
                         {("pending", "pending"), ("None", "unknown"), ("考试", None)})
        self.assertEqual(len(agenda.items), 6)

    def test_overview_query_omits_default_new_fields_in_json(self):
        class LegacyOverviewQuery(BaseModel):
            model_config = ConfigDict(extra="forbid", strict=True)
            source: Literal["overview"]
            window: OverviewWindow

        for query in (
            OverviewQuery(source="overview", window="today"),
            OverviewQuery(source="overview", window="week", assignments_only=False, course_keyword=None),
        ):
            payload = query.model_dump_json()
            self.assertEqual(json.loads(payload), {"source": "overview", "window": query.window})
            LegacyOverviewQuery.model_validate_json(payload)

        both = OverviewQuery(source="overview", window="week", assignments_only=True, course_keyword="MATH")
        self.assertEqual(
            json.loads(both.model_dump_json()),
            {"source": "overview", "window": "week", "assignments_only": True, "course_keyword": "MATH"},
        )
        only_flag = OverviewQuery(source="overview", window="today", assignments_only=True)
        self.assertEqual(
            json.loads(only_flag.model_dump_json()),
            {"source": "overview", "window": "today", "assignments_only": True},
        )
        empty_keyword = OverviewQuery(source="overview", window="today", course_keyword="")
        self.assertEqual(
            json.loads(empty_keyword.model_dump_json()),
            {"source": "overview", "window": "today", "course_keyword": ""},
        )


class DeadlineTest(unittest.IsolatedAsyncioTestCase):
    async def test_calendar_selects_courses_and_preserves_authoritative_submissions(self):
        today = date(2042, 9, 10)
        courses = SimpleNamespace(items=[
            SimpleNamespace(course_id=str(number), title=f"示例{number}", course_code=None)
            for number in range(1, 4)
        ])
        rows = SimpleNamespace(items=[SimpleNamespace(
            title="已交作业", due_at=datetime(2042, 9, 10, 22, tzinfo=p.TZ),
            url=None, submission_status="submitted",
        )])
        context = SimpleNamespace(request=object())
        for calendar_result, expected in (({"2": {}}, ["2"]), (p.changed("Unexpected calendar"), ["1", "2", "3"])):
            calendar = (AsyncMock(side_effect=calendar_result) if isinstance(calendar_result, Exception)
                        else AsyncMock(return_value=calendar_result))
            with (TemporaryDirectory() as directory,
                  patch.object(elearning, "read", AsyncMock(side_effect=[courses, *[rows] * len(expected)])) as read,
                  patch.object(elearning, "calendar_assignment_courses", calendar)):
                entries, failures, matched = await overview.deadlines(
                    context, Path(directory), today, today, saved_session=True,
                )
            self.assertEqual([call.args[1].course_id for call in read.await_args_list[1:]], expected)
            self.assertEqual(matched, 3)
            self.assertEqual([item.submission_status for item in entries], ["submitted"] * len(expected))
            self.assertEqual(failures, [])

    async def test_saved_session_miss_waits_for_academic_browser_to_finish(self):
        finished = asyncio.Event()

        async def academic(*_args, **_kwargs):
            await asyncio.sleep(0)
            finished.set()
            return [], [overview.report(p.EXAMS, entries=[])], None

        async def fallback(*_args):
            self.assertTrue(finished.is_set())
            return [], [overview.report(overview.ASSIGNMENTS, entries=[])]

        with patch.object(overview, "academics", academic), \
                patch.object(overview, "saved_assignment_source", AsyncMock(return_value=None)), \
                patch.object(overview, "assignment_source", fallback):
            result = await overview.read(None, None, OverviewQuery(source="overview", window="today"))
        self.assertEqual(result.status, "empty")

    async def test_saved_canvas_query_starts_before_academics_finishes(self):
        started = asyncio.Event()
        async def academic(*_args, **_kwargs):
            await asyncio.wait_for(started.wait(), timeout=1)
            return [], [overview.report(p.EXAMS, error=TimeoutError())], None
        async def saved(_root, start, _end):
            started.set()
            item = overview.Entry(category="作业截止", date=start, title="示例作业", source=overview.ASSIGNMENTS)
            return [item], [overview.report(overview.ASSIGNMENTS, entries=[item])]
        with patch.object(overview, "academics", academic), patch.object(overview, "saved_assignment_source", saved), \
                patch.object(overview, "assignment_source", new_callable=AsyncMock) as fallback:
            result = await overview.read(None, None, OverviewQuery(source="overview", window="today"))
        fallback.assert_not_awaited()
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.items[0].title, "示例作业")

    async def test_interface_agenda_uses_both_authenticated_sources(self):
        academic = AsyncMock(return_value=([], [overview.report(p.COURSES, entries=[])], None))
        saved = AsyncMock(return_value=([], [overview.report(overview.ASSIGNMENTS, entries=[])]))
        with (patch.object(overview, "academics", academic),
              patch.object(overview, "saved_assignment_source", saved),
              patch.object(overview, "assignment_source", AsyncMock()) as fallback):
            request = OverviewQuery(source="overview", window="today")
            result = await overview.read(None, None, request, api_only=True)
        self.assertEqual(result.status, "empty")
        self.assertTrue(academic.await_args.kwargs["api_only"])
        fallback.assert_not_awaited()

    async def test_canvas_recovery_does_not_replay_the_teaching_system(self):
        request = OverviewQuery(source="overview", window="today")
        day = datetime.now(p.TZ).date()
        exam = overview.Entry(category="普通课程考试", source=p.EXAMS, title="test", date=day)
        for unavailable in [False, True]:
            with (patch.object(overview, "academics", return_value=(
                    [exam], [overview.report(p.EXAMS, entries=[exam])], ("fixture",))) as academics,
                  patch.object(overview, "saved_assignment_source", return_value=None),
                  patch.object(overview, "public_source", return_value=([], [])) as public,
                  patch.object(overview.browser, "browser", side_effect=TimeoutError if unavailable else None),
                  patch.object(overview, "assignment_source", return_value=(
                      [], [overview.report(overview.ASSIGNMENTS, entries=[])])) as fallback):
                result = await overview.read(None, Path("."), request, api_only=True)
            self.assertEqual(result.status, "partial" if unavailable else "ok")
            self.assertEqual(result.items, [exam])
            self.assertEqual(result.sources[1].source, overview.ASSIGNMENTS)
            academics.assert_awaited_once()
            public.assert_awaited_once()
            self.assertEqual(fallback.await_count, 0 if unavailable else 1)

    async def test_teaching_login_failure_keeps_saved_canvas(self):
        request = OverviewQuery(source="overview", window="today")
        day = datetime.now(p.TZ).date()
        task = overview.Entry(category="作业截止", source=overview.ASSIGNMENTS, title="demo", date=day)
        with (patch.object(overview.live, "relay", return_value=None),
              patch.object(overview.browser, "profile_lock"),
              patch.object(overview.services, "read_with_jwgl_session", side_effect=p.SourceError("login_required", "login")),
              patch.object(overview, "saved_assignment_source", return_value=(
                  [task], [overview.report(overview.ASSIGNMENTS, entries=[task])])),
              patch.object(overview.browser, "browser", side_effect=AssertionError)):
            result = await overview.query(request)
        self.assertEqual(result.items, [task])
        self.assertEqual(result.status, "partial")
        self.assertEqual([r.status for r in result.sources], ["login_required", "login_required", "ok"])

    async def test_cancelled_agenda_stops_the_saved_read(self):
        event = asyncio.Event()
        done = asyncio.Event()

        async def hold(*args):
            event.set()
            try:
                await asyncio.Event().wait()
            finally:
                done.set()

        async def abort(*args):
            await event.wait()
            raise asyncio.CancelledError

        with (patch.object(overview.live, "relay", return_value=None),
              patch.object(overview.browser, "profile_lock"),
              patch.object(overview.services, "read_with_jwgl_session", side_effect=abort),
              patch.object(overview, "saved_assignment_source", side_effect=hold),
              self.assertRaises(asyncio.CancelledError)):
            await overview.query(OverviewQuery(source="overview", window="today"))
        self.assertTrue(done.is_set())

    async def test_a_slow_course_keeps_assignments_from_other_courses(self):
        today = date(2042, 9, 10)
        courses = SimpleNamespace(items=[SimpleNamespace(course_id=str(number), title=title, course_code=None)
                                         for number, title in [(1, "示例一"), (2, "示例二")]])
        due_at = datetime(2042, 9, 10, 22, tzinfo=p.TZ)

        async def read(_request, operation):
            if operation.course_id == "2":
                await asyncio.Event().wait()
            return SimpleNamespace(items=[SimpleNamespace(title="已读取作业", due_at=due_at, url=None,
                                                           submission_status="pending")])

        with TemporaryDirectory() as temp, patch.object(overview, "ASSIGNMENT_BUDGET", 0.1), \
                patch.object(overview.elearning, "in_browser", AsyncMock(return_value=courses)), \
                patch.object(overview.elearning, "read", read):
            entries, reports = await overview.assignment_source(AsyncMock(), Path(temp), today, today)
        self.assertEqual([item.title for item in entries], ["已读取作业"])
        self.assertEqual(reports[1].source, f"{overview.ASSIGNMENTS} · 示例二")
        self.assertEqual(reports[1].status, "request_failed")

    async def test_overdue_assignments_view_keeps_completed_and_filters_future_today(self):
        day = date(2042, 9, 10)
        now = datetime(2042, 9, 10, 12, tzinfo=p.TZ)
        rows = [
            overview.Entry(category="作业截止", source=overview.ASSIGNMENTS, title=title, date=day,
                           due_at=now.replace(hour=hour) if hour is not None else None,
                           submission_status=status)
            for title, hour, status in (
                ("待交", 10, "pending"),
                ("待核对", 10, "unknown"),
                ("已交", 10, "submitted"),
                ("无需提交", 10, "not_required"),
                ("下午未到期", 14, "pending"),
                ("无截止时间", None, "pending"),
            )
        ]
        rows.append(overview.Entry(category="普通课程考试", source=p.EXAMS, title="考试", date=day))
        rows.append(overview.Entry(category="课程", source=p.COURSES, title="课程", date=day))
        source_result = overview.assemble(day, day, rows, [overview.report(overview.ASSIGNMENTS, entries=rows)])
        with (patch.object(overview, "query", AsyncMock(return_value=source_result)),
              patch.object(main_module, "datetime", SimpleNamespace(now=lambda tz=None: now))):
            assignments = await main_module.fudan_academic_overview(window="overdue", view="assignments")
            todo = await main_module.fudan_academic_overview(window="overdue", view="todo")
            agenda = await main_module.fudan_academic_overview(window="overdue", view="agenda")
        self.assertEqual(assignments.view, "assignments")
        self.assertEqual({row.title for row in assignments.items}, {"待交", "待核对", "已交", "无需提交"})
        self.assertEqual(assignments.counts, {"pending": 1, "unknown": 1, "submitted": 1, "not_required": 1})
        self.assertEqual(todo.view, "todo")
        self.assertEqual({row.title for row in todo.items}, {"待交", "待核对"})
        self.assertEqual(agenda.view, "todo")
        self.assertEqual({row.title for row in agenda.items}, {"待交", "待核对"})

    async def test_teaching_failure_with_missing_saved_canvas_reports_unverified_not_login_required(self):
        request = OverviewQuery(source="overview", window="today")
        with (patch.object(overview.live, "relay", return_value=None),
              patch.object(overview.browser, "profile_lock"),
              patch.object(overview.services, "read_with_jwgl_session",
                           side_effect=OSError("offline")),
              patch.object(overview, "saved_assignment_source", return_value=None)):
            result = await overview.query(request)
        self.assertEqual(result.status, "request_failed")
        self.assertEqual([r.status for r in result.sources], ["request_failed"] * 3)
        self.assertIn("未核实", result.sources[2].message)
