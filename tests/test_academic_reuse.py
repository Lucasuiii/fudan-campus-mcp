from datetime import datetime, timedelta
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fdu_mcp import academic, browser, canteen, http_session, live, parsers, public_cache, runtime, services, student_record


class AcademicReuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_use_validated_page_only_once_on_exact_host(self):
        verified = ("7", {"7": {"startDate": "2026-09-06"}})
        ctx = SimpleNamespace(verified_terms=verified)
        base = services.b.JWGL
        with patch.object(services.b, "get_body", AsyncMock(return_value="fresh")) as fetch, \
                patch.object(parsers, "semester_entries", return_value="parsed") as parse:
            self.assertEqual(await services.timetable_terms(ctx, None, "https://example.org"), "parsed")
            self.assertIs(await services.timetable_terms(ctx, None, base), verified)
            self.assertEqual(await services.timetable_terms(ctx, None, base), "parsed")
            self.assertEqual(parse.call_count, 2)
            self.assertEqual(fetch.await_count, 2)

    async def test_single_parse_for_student_context(self):
        terms = ("9", {"9": dict(nameZh="学期", startDate="2026-09-06")})
        with patch.object(services.b, "read_routes", return_value={"jwgl": services.b.JWGL}), \
                patch.object(services, "timetable_page", return_value="page"), \
                patch.object(parsers, "semester_entries", return_value=terms) as parse, \
                patch.object(services.b, "get_body", return_value='{"studentTableVms":[{"id":7}]}'), \
                patch.object(student_record, "_student_code", return_value="demo"):
            result = await student_record._load_student_context(None, None, None)
        self.assertEqual(result[1:], (7, "demo", {"9": "学期"}, ["9"]))
        parse.assert_called_once_with("page")

    async def test_grade_identity_always_live_and_only_term_names_reused(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "chromium").mkdir()
            browser.save_routes(root, {"jwgl": browser.JWGL})
            now = datetime.now(parsers.TZ)
            monday = now.date() - timedelta(days=now.weekday() + 7)
            terms = ("7", {"7": dict(name="term", nameZh="本学期", unknown="private test value",
                                     startDate=(monday - timedelta(days=1)).isoformat())})
            self.addCleanup(runtime.managed.reset, runtime.managed.set(True))
            ctx = SimpleNamespace(verified_terms=terms)
            responses = ['{"studentTableVms":[{"id":11,"code":"first-test"}]}',
                         '{"studentTableVms":[{"id":22,"code":"second-test"}]}']
            with (patch.object(services, "timetable_page", side_effect=AssertionError("extra term page")),
                  patch.object(browser, "get_body", side_effect=responses) as fetch):
                a = await student_record._load_student_context(ctx, None, root)
                b = await student_record._load_student_context(ctx, None, root)
            self.assertEqual(a[1:], (11, "first-test", {"7": "本学期"}, ["7"]))
            self.assertEqual(b[1:], (22, "second-test", {"7": "本学期"}, ["7"]))
            self.assertEqual(fetch.await_count, 2)
            raw = (root / public_cache.DATABASE).read_bytes()
            for private in (b"private test value", b"first-test", b"second-test", b"studentTableVms"):
                self.assertNotIn(private, raw)

    async def test_record_cache_incomplete_labels_and_refresh_use_live_selection(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "chromium").mkdir()
            browser.save_routes(root, {"jwgl": browser.JWGL})
            now = datetime.now(parsers.TZ)
            monday = now.date() - timedelta(days=now.weekday() + 7)
            terms = ("7", {"7": dict(name="term", startDate=(monday - timedelta(days=1)).isoformat())})
            self.addCleanup(runtime.managed.reset, runtime.managed.set(True))
            ctx = SimpleNamespace()
            with (patch.object(services, "timetable_terms", return_value=terms) as get,
                  patch.object(services, "_validated_terms", return_value=(("7", None, 1), [
                      SimpleNamespace(id="7", name=None)])) as cached):
                await services.student_terms(ctx, None, browser.JWGL, root)
                for page, base in [(object(), browser.JWGL), (None, "https://example.edu")]:
                    await services.student_terms(ctx, page, base, root)
                await services.student_terms(SimpleNamespace(verified_terms=terms), None, browser.JWGL, root)
                self.addCleanup(runtime.refreshing.reset, runtime.refreshing.set(True))
                await services.student_terms(ctx, None, browser.JWGL, root)
                self.assertEqual(get.await_count, 5)
                cached.assert_called_once()

    async def test_seed_terms_with_missing_historical_start_date_validates(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "chromium").mkdir()
            browser.save_routes(root, {"jwgl": browser.JWGL})
            now = datetime.now(parsers.TZ)
            monday = now.date() - timedelta(days=now.weekday() + 7)
            terms = ("7", {
                "7": dict(nameZh="本学期", startDate=(monday - timedelta(days=1)).isoformat()),
                "3": dict(nameZh="历史学期"),
            })
            scope = public_cache.academic_scope(root)
            services._seed_terms(root, scope, terms, now)
            hit = services._validated_terms(root)
            self.assertIsNotNone(hit)
            self.assertEqual(hit[0][0], "7")
            self.assertEqual({t.id: t.teaching_start for t in hit[1]}["3"], None)

    async def test_semesters_single_parse_and_holiday(self):
        today = datetime.now(parsers.TZ).date()
        monday = today - timedelta(days=today.weekday() + 7)
        for offset, expected in [(7, 2), (-1, None)]:
            terms = {"1": {"startDate": (monday - timedelta(days=1)).isoformat(),
                           "endDate": (today + timedelta(days=offset)).isoformat()}}
            with patch.object(browser, "read_routes", return_value={"jwgl": browser.JWGL}), \
                    patch.object(services, "timetable_page", AsyncMock(return_value="page")), \
                    patch.object(parsers, "semester_entries", return_value=("1", terms)) as load:
                query = live.AcademicQuery(source="academic", operation="semesters")
                result = await academic.read(None, None, query, api_only=True)
            load.assert_called_once_with("page")
            self.assertEqual((result.status, result.week, result.day), ("ok", expected, today))
            self.assertTrue(result.semesters[0].current)

    def test_unrelated_options_cannot_seed_semesters(self):
        decoy = '<select><option value="99"></option></select>'
        selector = '<select id="allSemesters"><optgroup><option value="7"></option></optgroup></select>'
        data = """<script>var semesters = JSON.parse('[{"id":7}]');</script>"""
        self.assertEqual(parsers.semester_entries(decoy + selector + data)[0], "7")
        with self.assertRaises(parsers.SourceError):
            parsers.semester_entries(decoy + data)

    @unittest.skipIf(sys.platform == "win32", "Requires POSIX file modes")
    def test_direct_session_requires_private_current_profile_and_unexpired_lease(self):
        with TemporaryDirectory() as temp, patch.object(services, "sys", SimpleNamespace(platform="linux")):
            root = Path(temp)
            (root / "chromium").mkdir()
            browser.save_routes(root, {"jwgl": browser.JWGL})
            key = (root, *browser.profile_identity(root))
            cookie = dict(domain=services._JWGL_HOST, name="session", value="fixture", expires=-1)
            snapshot = services._JwglSession(key, services.monotonic() + 300, [cookie])
            services._remember_direct(root, snapshot)
            path = root / "jwgl-direct.json"
            self.assertEqual(services._restore_direct(root, key).cookies, [cookie])
            path.chmod(0o644)
            self.assertIsNone(services._restore_direct(root, key))
            path.chmod(0o600)
            browser.save_routes(root, {"jwgl": browser.JWGL})
            self.assertIsNone(services._restore_direct(root, (root, *browser.profile_identity(root))))
            with patch.object(services, "time", return_value=services.time() + 301):
                self.assertIsNone(services._restore_direct(root, key))
                self.assertFalse(path.exists())

    async def test_canteen_http_snapshot_is_origin_scoped(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            client = AsyncMock()
            good = {"domain": "my.fudan.edu.cn", "name": "session", "value": "mock"}
            expired = {"domain": "my.fudan.edu.cn", "name": "old", "value": "stale", "expires": 1}
            client.storage_state.return_value = {"cookies": [good, expired, dict(good, domain="id.fudan.edu.cn")]}
            context = SimpleNamespace(request=client)
            with patch.object(browser, "get_body", new_callable=AsyncMock), patch.object(canteen, "present"):
                await canteen.read(context, root, SimpleNamespace(campus=None), api_only=True)
            self.assertEqual(json.loads((root / canteen.SESSION).read_text())["cookies"], [good])

    async def test_canteen_snapshot_invalidates_on_profile_change_expiry_and_login_required(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            profile = root / "chromium"
            profile.mkdir()
            stat = profile.stat()
            snapshot = root / canteen.SESSION
            now = time.time()
            valid_cookie = {"domain": "my.fudan.edu.cn", "name": "sid", "value": "mock", "expires": now + 3600}
            foreign_cookie = {"domain": "id.fudan.edu.cn", "name": "uis", "value": "other", "expires": now + 3600}
            expired_cookie = {"domain": "my.fudan.edu.cn", "name": "old", "value": "expired", "expires": now - 10}
            fallback = canteen.Result(status="empty", message="fallback")

            def write_snapshot(payload):
                snapshot.write_text(json.dumps(payload), encoding="utf-8")
                snapshot.chmod(0o600)

            def fake_lock():
                from contextlib import nullcontext
                return nullcontext(root)

            with (
                patch.object(canteen.live, "relay", AsyncMock(return_value=None)),
                patch.object(browser, "profile_lock", fake_lock),
                patch.object(canteen.campus_session, "read", AsyncMock(return_value=fallback)) as campus_read,
            ):
                # Profile mismatch (or missing profile binding) invalidates snapshot without hitting network.
                write_snapshot({"cookies": [valid_cookie], "time": now, "profile": [stat.st_dev, stat.st_ino + 1]})
                with patch.object(http_session, "new_context", AsyncMock()) as new_ctx:
                    self.assertIs(await canteen.query(SimpleNamespace(campus=None)), fallback)
                self.assertFalse(snapshot.exists())
                new_ctx.assert_not_awaited()

                # Expired cookies only invalidate snapshot without hitting network.
                write_snapshot({"cookies": [expired_cookie], "time": now, "profile": [stat.st_dev, stat.st_ino]})
                with patch.object(http_session, "new_context", AsyncMock()) as new_ctx:
                    self.assertIs(await canteen.query(SimpleNamespace(campus=None)), fallback)
                self.assertFalse(snapshot.exists())
                new_ctx.assert_not_awaited()

                # Foreign/expired cookies are filtered before building the HTTP context,
                # and login_required invalidates the persisted snapshot.
                write_snapshot({
                    "cookies": [valid_cookie, foreign_cookie, expired_cookie],
                    "time": now,
                    "profile": [stat.st_dev, stat.st_ino],
                })
                api = SimpleNamespace(dispose=AsyncMock())
                with (
                    patch.object(http_session, "new_context", AsyncMock(return_value=api)) as new_ctx,
                    patch.object(browser, "get_body", AsyncMock(side_effect=browser.login_required())),
                ):
                    self.assertIs(await canteen.query(SimpleNamespace(campus=None)), fallback)
                self.assertEqual(new_ctx.await_args.kwargs["storage_state"], {"cookies": [valid_cookie], "origins": []})
                api.dispose.assert_awaited_once()
                self.assertFalse(snapshot.exists())
                self.assertEqual(campus_read.await_count, 3)

                # Matching snapshot with valid cookie returns directly without campus_session fallback.
                write_snapshot({"cookies": [valid_cookie], "time": now, "profile": [stat.st_dev, stat.st_ino]})
                expected = canteen.Result(status="ok", message="live")
                with (
                    patch.object(http_session, "new_context", AsyncMock(return_value=api)),
                    patch.object(browser, "get_body", AsyncMock(return_value="<html></html>")),
                    patch.object(canteen, "present", return_value=expected),
                ):
                    self.assertIs(await canteen.query(SimpleNamespace(campus=None)), expected)
                self.assertTrue(snapshot.exists())
                self.assertEqual(campus_read.await_count, 3)

    async def test_idle_expiry_is_scoped_and_idle_socket_cap_is_unchanged(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            async with http_session.connection_pools():
                with patch.object(httpx, "AsyncHTTPTransport", wraps=httpx.AsyncHTTPTransport) as create:
                    for system, expiry in (("jwgl", 65), ("elearning", 165), ("campus", 20), ("webvpn", 55)):
                        async with http_session.direct_client(scope=(system, root)):
                            limits = create.call_args.kwargs["limits"]
                            self.assertEqual((limits.keepalive_expiry, limits.max_keepalive_connections), (expiry, 2))
