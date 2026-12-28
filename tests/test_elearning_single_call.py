from datetime import datetime, timedelta
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fdu_mcp import __main__ as app, elearning as el, live, overview, parsers


class SingleCallLookupTests(IsolatedAsyncioTestCase):
    async def test_name_lookup_and_direct_id_agree(self):
        course = {"id": 11, "name": "数据结构"}
        item = {"id": 83, "course_id": 11, "name": "练习１", "description": "<p>test</p>"}

        async def run(query):
            return await el.read(None, query)

        with patch.object(el, "query", side_effect=run), patch.object(
            el, "fetch_json", side_effect=[([course], ""), ([item], ""), (item, ""), (item, "")]
        ) as fetch:
            by_name = await app.fudan_elearning_assignment_detail(course_name="数据", assignment_title="练习1")
            self.assertEqual(fetch.await_count, 3)
            by_id = await app.fudan_elearning_assignment_detail("11", "83")
            self.assertEqual(fetch.await_count, 4)
        self.assertEqual(by_name.items, by_id.items)
        self.assertEqual(by_name.items[0].detail.instructions, "test")

    async def test_invalid_arguments_never_reach_school(self):
        with patch.object(el, "query") as upstream:
            for args in ({}, {"course_name": "a", "course_id": "1", "assignment_id": "1"},
                         {"course_id": "1", "assignment_id": "2", "assignment_title": "q"},
                         {"course_id": "1", "assignment_title": "  "}, {"course_name": "a"}):
                result = await app.fudan_elearning_assignment_detail(**args)
                self.assertEqual(result.status, "invalid_input")
            upstream.assert_not_called()

    async def test_ambiguous_courses_no_assignment_reads(self):
        courses = [el.Item(id=str(i), course_id=str(i), title="lab", url="") for i in (1, 2)]
        with patch.object(el, "query", return_value=el.Result(status="ok", message="", items=courses)) as read:
            result = await app.fudan_elearning_assignment_detail(course_name="lab", assignment_title="quiz")
            read.assert_awaited_once()
            self.assertEqual(result.status, "invalid_input")
            self.assertEqual(result.items, courses)

    async def test_no_prefetch_past_ninth_title_match(self):
        op = live.ElearningQuery(source="elearning", operation="assignment_detail", course_id="1", keyword="quiz")
        first = [{"id": i, "name": "Quiz"} for i in range(1, 9)]
        second = [{"id": 9, "name": "Ｑuiz"}]
        with patch.object(el, "fetch_json", side_effect=[
                (first, '<?page=2>; rel="next"'), (second, '<?page=3>; rel="next"')]) as fetch:
            result = await el.read(None, op)
            self.assertEqual((result.status, result.truncated, fetch.await_count), ("invalid_input", True, 2))
            self.assertEqual([item.id for item in result.items], list(map(str, range(1, 9))))

    async def test_single_title_checks_all_pages_before_detail(self):
        op = live.ElearningQuery(source="elearning", operation="assignment_detail", course_id="1", keyword="quiz")
        row = {"id": 1, "name": "Quiz"}
        first = ([row], '<?page=2>; rel="next"')
        with patch.object(el, "fetch_json", side_effect=[first, ([{"id": 2, "name": "other"}], ""), (row, "")]) as fetch:
            result = await el.read(None, op)
            self.assertEqual((result.status, fetch.await_count), ("ok", 3))
            self.assertIn("/assignments/1?", fetch.await_args.args[1])
        with patch.object(el, "fetch_json", side_effect=[first, ([{"id": 2, "name": "quiz"}], "")]) as fetch:
            result = await el.read(None, op)
            self.assertEqual((result.status, len(result.items), fetch.await_count), ("invalid_input", 2, 2))

    async def test_title_ambiguity_does_not_hide_invalid_page_shape(self):
        op = live.ElearningQuery(source="elearning", operation="assignment_detail", course_id="1", keyword="quiz")
        rows = [{"id": i, "name": "Quiz"} for i in range(1, 10)] + [None]
        with patch.object(el, "fetch_json", return_value=(rows, "")):
            with self.assertRaises(parsers.SourceError) as err:
                await el.read(None, op)
            self.assertEqual(err.exception.status, "structure_changed")

    async def test_no_silent_first_match_or_cross_course(self):
        op = live.ElearningQuery(source="elearning", operation="assignment_detail", course_id="1", keyword="quiz")
        rows = [{"id": i, "name": "Quiz"} for i in range(1, 11)]
        with patch.object(el, "fetch_json", side_effect=[(rows, ""), ([], ""), ([dict(rows[0], course_id=2)], "")]) as fetch:
            matches = await el.read(None, op)
            self.assertEqual((matches.status, len(matches.items), matches.truncated), ("invalid_input", 8, True))
            self.assertEqual((await el.read(None, op)).status, "empty")
            with self.assertRaises(parsers.SourceError):
                await el.read(None, op)
            self.assertEqual(fetch.await_count, 3)


class DeadlineItemsTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.when = datetime(2030, 5, 1, 23, tzinfo=parsers.TZ)
        self.row = dict(id=10, course_id=3, name="fixture", due_at=self.when.isoformat(),
                        submission_types=["online_upload"], submission={"workflow_state": "submitted"})
        self.operation = live.ElearningQuery(source="elearning", operation="assignments", course_id="3")

    async def test_calendar_and_real_submission(self):
        day = self.when.date()
        event = dict(assignment=dict(self.row, submission=None), context_code="course_3",
                     start_at=self.row["due_at"])
        with patch.object(el, "rows", side_effect=[[event], [self.row]]) as rows:
            candidates = await el.calendar_assignment_courses(None, ["3"], day, day)
            items = await el.deadline_items(None, self.operation, candidates["3"])
            self.assertEqual(items[0].submission_status, "submitted")
            self.assertEqual(rows.await_args.args[2], [("include[]", "submission"), ("assignment_ids[]", "10")])

    async def test_disagreement_or_missing_id_uses_full_list(self):
        for result in ([], [dict(self.row, course_id=4)], [dict(self.row, due_at=None)],
                       [self.row, self.row], parsers.SourceError("unsupported", "no filter")):
            first = result if isinstance(result, Exception) else (result, "")
            with patch.object(el, "fetch_json", side_effect=[first, ([self.row], "")]) as fetch:
                items = await el.deadline_items(None, self.operation, {"10": self.when})
                self.assertEqual([item.id for item in items], ["10"])
                self.assertEqual(fetch.await_count, 2)
                self.assertIn("include%5B%5D=submission", fetch.await_args.args[1])
                self.assertNotIn("assignment_ids", fetch.await_args.args[1])

    async def test_failed_or_logged_out_is_not_replayed(self):
        for status in ("login_required", "request_failed"):
            with patch.object(el, "rows", side_effect=parsers.SourceError(status, "stop")) as rows:
                with self.assertRaises(parsers.SourceError):
                    await el.deadline_items(None, self.operation, {"10": self.when})
                rows.assert_awaited_once()

    async def test_unsupported_filter_retries_only_without_filter(self):
        request = AsyncMock()
        bad = AsyncMock(status=422, headers={})
        good = AsyncMock(status=200, headers={"content-type": "application/json"})
        good.json.return_value = [self.row]
        request.get.side_effect = [bad, good]
        result = await el.deadline_items(request, self.operation, {"10": self.when})
        self.assertEqual(result[0].id, "10")
        self.assertIn("assignment_ids%5B%5D=10", request.get.await_args_list[0].args[0])
        self.assertNotIn("assignment_ids", request.get.await_args_list[1].args[0])

    async def test_conflicting_calendar_dates_are_not_used(self):
        events = []
        for hour in (20, 21):
            due = self.when.replace(hour=hour).isoformat()
            events.append(dict(assignment=dict(self.row, due_at=due), context_code="course_3", start_at=due))
        with patch.object(el, "rows", return_value=events):
            with self.assertRaises(parsers.SourceError):
                await el.calendar_assignment_courses(None, ["3"], self.when.date(), self.when.date())

    async def test_ignored_filter_preserves_extra_assignments(self):
        data = [self.row, dict(self.row, id=11)]
        with patch.object(el, "rows", return_value=data) as rows:
            items = await el.deadline_items(None, self.operation, {"10": self.when})
            self.assertEqual([item.id for item in items], ["10", "11"])
            rows.assert_awaited_once()

    async def test_summary_uses_visible_pending_only(self):
        now = self.when
        items = [overview.Entry(category="作业截止", title="fixture", source=overview.ASSIGNMENTS,
                                date=now.date(), due_at=now + timedelta(hours=h), submission_status=state)
                 for h, state in [(-2, "submitted"), (-1, "pending"), (1, "unknown"),
                                  (2, "pending"), (25, "pending"), (0, "not_required")]]
        data = overview.Result(status="partial", start_date=now.date(), end_date=now.date(),
                               items=items, sources=[])
        with patch.object(overview, "query", return_value=data), patch.object(app, "datetime") as clock:
            clock.now.return_value = now
            result = await app.fudan_academic_overview(view="assignments")
        self.assertIn("仅按已读到", result.message)
        self.assertIn("05-02 01:00", result.message)
        self.assertIn("已过截止且未交 1 项", result.message)
        self.assertIn("24 小时内截止且未交 1 项", result.message)
        self.assertIn("1 项提交状态待核对", result.message)
        self.assertEqual(result.counts["pending"], 3)
        self.assertEqual(sum(result.counts.values()), len(items))
