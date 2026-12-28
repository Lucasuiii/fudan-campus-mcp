from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fdu_mcp import academic, browser, canteen, http_session, live, parsers, services, student_record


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

    async def test_canteen_http_snapshot_is_origin_scoped(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            client = AsyncMock()
            good = {"domain": "my.fudan.edu.cn", "name": "session", "value": "mock"}
            client.storage_state.return_value = {"cookies": [good, dict(good, domain="id.fudan.edu.cn")]}
            context = SimpleNamespace(request=client)
            with patch.object(browser, "get_body", new_callable=AsyncMock), patch.object(canteen, "present"):
                await canteen.read(context, root, SimpleNamespace(campus=None), api_only=True)
            self.assertEqual(json.loads((root / canteen.SESSION).read_text())["cookies"], [good])

    async def test_idle_expiry_is_scoped_and_idle_socket_cap_is_unchanged(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            async with http_session.connection_pools():
                with patch.object(httpx, "AsyncHTTPTransport", wraps=httpx.AsyncHTTPTransport) as create:
                    for system, expiry in (("jwgl", 65), ("elearning", 165), ("campus", 20), ("webvpn", 55)):
                        async with http_session.direct_client(scope=(system, root)):
                            limits = create.call_args.kwargs["limits"]
                            self.assertEqual((limits.keepalive_expiry, limits.max_keepalive_connections), (expiry, 2))
