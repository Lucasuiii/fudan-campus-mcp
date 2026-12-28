import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fdu_mcp import __main__ as app, browser, course_index, elearning, live, overview


class CourseIndexTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / elearning.SESSION_FILE
        self.cookies = [dict(name="session", value="fixture", domain=elearning.HOST, expires=-1)]
        self.path.write_text(json.dumps({"cookies": self.cookies}), encoding="utf-8")
        self.enterContext(patch.object(browser, "state_dir", return_value=self.root))
        self.enterContext(patch.object(course_index, "_entry", None))
        self.enterContext(patch.object(course_index, "_titles", None))
        self.enterContext(patch.object(live, "relay", return_value=None))
        self.addCleanup(course_index.enabled.reset, course_index.enabled.set(True))
        self.key = course_index.key(self.root, self.path.read_bytes())
        self.courses = [elearning.Item(id=str(i), course_id=str(i), title=name, course_code=f"LAB{i}",
                                       url="https://example.org", excerpt="private")
                        for i, name in enumerate(["数学分析", "数学实验"], start=1)]

    async def test_follow_up_title_still_fetches_live_permissions(self):
        client = AsyncMock()
        client.storage_state.return_value = {"cookies": [dict(self.cookies[0], value="rotated")]}
        rows = [dict(id=i, course_id=7, name=f"实验 {i}", description="private") for i in (1, 2)]
        with patch.object(elearning.http_session, "new_context", return_value=client), \
                patch.object(elearning, "fetch_json", side_effect=[
                    (rows, ""), (dict(rows[1], can_submit=False, description="live"), "")]) as fetch:
            listed = await app.fudan_elearning_course_updates(course_id="7", kind="assignments", limit=1)
            self.assertTrue(listed.truncated)
            self.assertNotIn("private", repr(course_index._titles))
            detail = await app.fudan_elearning_assignment_detail(course_id="7", assignment_title="实验 ２")
            self.assertEqual(detail.items[0].detail.instructions, "live")
            self.assertIs(detail.items[0].detail.can_submit, False)
            self.assertIn("/assignments/2?", fetch.await_args.args[1])
            self.assertEqual(fetch.await_count, 2)

    async def test_updates_use_full_source_not_visible_window_for_title_matches(self):
        client = AsyncMock()
        client.storage_state.return_value = {"cookies": self.cookies}
        rows = [dict(id=1, course_id=7, name="Lab 1", updated_at="2031-01-02T00:00:00Z"),
                dict(id=2, course_id=7, name="Lab 2", description="private", updated_at="2029-01-01T00:00:00Z")]

        async def fetch(_, url):
            if "/announcements?" in url:
                return [], ""
            if "/assignments/2?" in url:
                return dict(rows[1], description="live"), ""
            return rows, ""

        with patch.object(elearning.http_session, "new_context", return_value=client), \
                patch.object(elearning, "fetch_json", side_effect=fetch) as read:
            result = await app.fudan_elearning_course_updates(course_id="7", since="2030-01-01", limit=1)
            self.assertEqual([item.id for item in result.items], ["1"])
            self.assertNotIn("Lab 2", result.model_dump_json())
            self.assertNotIn("assignment_refs", result.model_dump_json())
            self.assertNotIn("private", repr(course_index._titles))
            self.assertIsNone(course_index.assignment(self.key, "7", "Lab"))
            detail = await app.fudan_elearning_assignment_detail(course_id="7", assignment_title="Lab 2")
            self.assertEqual(detail.items[0].detail.instructions, "live")
            self.assertEqual(read.await_count, 3)

    async def test_missing_assignment_source_does_not_publish_or_retain_refs(self):
        client = AsyncMock()
        client.storage_state.return_value = {"cookies": self.cookies}
        prior = self.courses[0].model_copy(update={"course_id": "7", "kind": "assignment"})
        course_index.remember_assignments(self.key, "7", [prior])

        async def fetch(_, url):
            if "/announcements?" in url:
                return [], ""
            raise elearning.SourceError("unsupported", "no access")

        with patch.object(elearning.http_session, "new_context", return_value=client), \
                patch.object(elearning, "fetch_json", side_effect=fetch):
            result = await app.fudan_elearning_course_updates(course_id="7")
            self.assertEqual(result.status, "partial")
            self.assertIsNone(course_index._titles)

    def test_assignment_scope_bounds_and_ambiguity(self):
        items = [i.model_copy(update={"course_id": "7", "kind": "assignment"}) for i in self.courses]
        course_index.remember_assignments(self.key, "7", items)
        self.assertIsNone(course_index.assignment(self.key, "7", "数学"))
        self.assertIsNone(course_index.assignment("another", "7", "分析"))
        self.assertIsNone(course_index.assignment(self.key, "8", "分析"))
        self.assertEqual(course_index.assignment(self.key, "7", "分析")[0], "1")
        with patch.object(course_index, "monotonic", return_value=course_index._titles[1]):
            self.assertIsNone(course_index.assignment(self.key, "7", "分析"))
        for bad in (items * 65, [], self.courses, [items[0].model_copy(update={"title": "a" * 16384})]):
            course_index.remember_assignments(self.key, "7", bad)
            self.assertIsNone(course_index._titles)

    async def test_stale_title_falls_back_but_login_error_stops(self):
        item = self.courses[0].model_copy(update={"kind": "assignment"})
        op = live.ElearningQuery(source="elearning", operation="assignment_detail", course_id="1", keyword="分析")
        renamed = dict(course_id=1, name="新名称", id=1)
        for first in ((renamed, ""), elearning.SourceError("unsupported", "gone")):
            course_index.remember_assignments(self.key, "1", [item])
            with patch.object(elearning, "fetch_json", side_effect=[first, ([renamed], "")]) as fetch:
                result = await elearning._read_saved(None, self.key, op)
                self.assertEqual((fetch.await_count, result.status), (2, "empty"))
                self.assertIsNone(course_index._titles)
        course_index.remember_assignments(self.key, "1", [item])
        with patch.object(elearning, "fetch_json", side_effect=elearning.login_required()) as fetch:
            with self.assertRaises(elearning.SourceError):
                await elearning._read_saved(None, self.key, op)
            self.assertEqual(fetch.await_count, 1)

    def test_only_minimal_fields_and_bounded_size(self):
        course_index.remember(self.key, self.courses)
        self.assertEqual(course_index.lookup(self.key)[0], ("1", "数学分析", "LAB1"))
        self.assertNotIn("private", repr(course_index._entry))
        for too_large in [self.courses * 65, [self.courses[0].model_copy(update={"title": "a" * 32769})]]:
            course_index.remember(self.key, too_large)
            self.assertFalse(course_index.lookup(self.key))

    async def test_ddl_to_two_live_reads_and_rotation(self):
        ctx = SimpleNamespace(course_key=self.key, request=None)
        client = AsyncMock()
        rotated = [dict(self.cookies[0], value="fresh")]
        client.storage_state.return_value = {"cookies": rotated}
        catalog = elearning.Result(status="ok", message="", items=self.courses)
        live_result = elearning.Result(status="ok", message="", items=[])
        with patch.object(elearning.http_session, "new_context", return_value=client), \
                patch.object(elearning, "read", side_effect=[catalog, live_result, live_result]) as read:
            await overview._ddl_courses(ctx, None, None)
            before = course_index._entry[1]
            await app.fudan_elearning_course_updates(course_name="lab１")
            await app.fudan_elearning_assignment_detail(course_name="实验", assignment_id="9")
            self.assertEqual(course_index._entry[1], before)
            self.assertFalse(course_index.lookup(self.key))
            self.assertEqual([(c.args[1].course_id, c.args[1].operation) for c in read.await_args_list[1:]],
                             [("1", "updates"), ("2", "assignment_detail")])
            self.assertEqual(read.await_count, 3)

    async def test_filtered_list_keeps_full_index_but_explicit_queries_stay_live(self):
        client = AsyncMock()
        client.storage_state.return_value = {"cookies": self.cookies}
        with patch.object(elearning.http_session, "new_context", return_value=client), \
                patch.object(elearning, "read", side_effect=[
                    elearning.Result(status="ok", message="", items=self.courses),
                    elearning.Result(status="empty", message="", items=[])]) as read:
            listed = await app.fudan_elearning_courses(keyword="实验")
            self.assertEqual(len(listed.items), 1)
            self.assertEqual(elearning.existing_course("分析"), "1")
            self.assertEqual(len(await overview._ddl_courses(SimpleNamespace(course_key=self.key), None, None)), 2)
            await app.fudan_elearning_courses()
            self.assertEqual(read.await_count, 2)
            self.assertIsNone(elearning.existing_course("分析"))

    async def test_ambiguous_unsupported_or_expired_is_never_guessed(self):
        course_index.remember(self.key, self.courses)
        self.assertIsNone(elearning.existing_course("数学"))
        self.assertIsNone(elearning.existing_course("unknown"))
        meta = self.root / live.SOCKET_NAME
        meta.touch()
        self.assertIsNone(elearning.existing_course("LAB1"))
        meta.unlink()
        self.path.write_bytes(b"{}")
        self.assertIsNone(elearning.existing_course("LAB1"))
        with patch.object(course_index, "monotonic", return_value=course_index._entry[1]):
            self.assertFalse(course_index.lookup(self.key))

    async def test_concurrent_replacement_does_not_seed_index(self):
        async def read(*args):
            self.path.write_bytes(b"{}")
            return elearning.Result(status="ok", message="", items=self.courses)
        with patch.object(elearning.http_session, "new_context", return_value=AsyncMock()), \
                patch.object(elearning, "read", side_effect=read):
            result = await app.fudan_elearning_courses()
        self.assertEqual(result.status, "login_required")
        self.assertIsNone(course_index._entry)

    async def test_course_index_expires_and_isolates_sessions(self):
        ctx = SimpleNamespace(request=None, course_key="a")
        courses = SimpleNamespace(status="ok", items=[SimpleNamespace(course_id="1", title="math", course_code="01")])
        with patch.object(course_index, "_entry", None), \
                patch.object(overview.elearning, "read", AsyncMock(return_value=courses)) as read:
            for key, keyword, count in (("a", None, 1), ("a", "math", 1), ("a", "new", 2),
                                        ("b", None, 3), (None, None, 4)):
                ctx.course_key = key
                await overview._ddl_courses(ctx, None, keyword)
                self.assertEqual(read.await_count, count)
            ctx.course_key = "b"
            course_index._entry = ("b", 0, courses)
            await overview._ddl_courses(ctx, None, None)
            self.assertEqual(read.await_count, 5)
