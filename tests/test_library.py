import sys
import tempfile
import unittest
from pathlib import Path

import httpx

from fdu_mcp import library, live
from fdu_mcp.parsers import SourceError

DAY = "2042-09-08"


class LibraryTest(unittest.IsolatedAsyncioTestCase):
    async def test_seats_via_official_endpoints(self):
        responses = {
            library.LIST_PATH: {"code": 0, "data": {"count": 1, "list": [
                {"id": 101, "name": "示例阅览室", "premisesName": "示例馆",
                 "storeyName": "一楼", "type_name": "普通座位"},
            ]}},
            library.DATE_PATH: {"code": 1, "data": [{"day": DAY, "times": [
                {"id": 2, "start": "09:00:00", "end": "12:00:00", "status": 1},
            ]}]},
            library.SEAT_PATH: {"code": 1, "data": [
                {"name": "001", "status": 1, "in_label": 1},
                {"name": "002", "status": 0, "in_label": 1},
                {"name": "003", "status": 1, "in_label": 0},
            ]},
        }
        paths = []

        def handle(request):
            self.assertEqual(request.url.host, "libsrs.fudan.edu.cn")
            self.assertEqual(request.headers["authorization"], "bearerfixture")
            paths.append(request.url.path)
            return httpx.Response(200, json=responses[request.url.path])

        operation = live.LibraryQuery(
            source="library", day=DAY, area_id="101", start_time="09:00", end_time="12:00",
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                result = await library.lookup(client, "fixture", operation, root=root)
                responses[library.SEAT_PATH]["data"][0]["status"] = 0
                refreshed = await library.lookup(client, "fixture", operation, root=root)
        self.assertEqual(paths, [library.LIST_PATH, library.DATE_PATH, library.SEAT_PATH,
                                 library.DATE_PATH, library.SEAT_PATH])
        self.assertEqual((result.status, result.available_count, result.available_seats), ("ok", 1, ["001"]))
        self.assertEqual((refreshed.status, refreshed.available_count), ("empty", 0))

    async def test_expired_session_is_not_empty(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"code": 10001, "msg": "您尚未登录"})
        )) as client:
            with self.assertRaises(SourceError) as caught:
                await library.list_areas(client, "expired-fixture", DAY)
        self.assertEqual(caught.exception.status, "login_required")

    def test_private_token_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            library.save_token(root, "fixture")
            self.assertEqual(library.load_token(root), "fixture")
            token_path = root / library.SESSION_FILE
            if sys.platform != "win32":
                self.assertEqual(token_path.stat().st_mode & 0o777, 0o600)
                token_path.chmod(0o644)
                self.assertIsNone(library.load_token(root))
            else:
                self.assertTrue(token_path.is_file())
