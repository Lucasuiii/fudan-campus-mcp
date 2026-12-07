import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fdu_mcp import bus, campus_session, electricity, live


def response(payload=None, status=200):
    return SimpleNamespace(status=status, url=bus.BUS_URL,
                           text=AsyncMock(return_value=json.dumps(payload)),
                           dispose=AsyncMock())


class CampusReadTest(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_bus_only_requests_bus_endpoint(self):
        transport = SimpleNamespace(post=AsyncMock(return_value=response({"e": 0, "d": {"data": []}})))
        with patch.object(electricity, "_restore_zlapp_session", AsyncMock()) as restore:
            result = await bus.read(SimpleNamespace(request=transport), None, live.BusQuery(source="bus"))
        self.assertEqual(result.status, "empty")
        transport.post.assert_awaited_once()
        restore.assert_not_awaited()

    async def test_bus_auth_challenge_restarts_only_with_browser_context(self):
        transport = SimpleNamespace(post=AsyncMock(side_effect=[
            response(status=401), response({"e": 0, "d": {"data": []}}),
        ]))
        with patch.object(electricity, "_restore_zlapp_session", AsyncMock()) as restore:
            result = await bus.read(SimpleNamespace(request=transport), None, live.BusQuery(source="bus"))
        self.assertEqual(result.status, "empty")
        self.assertEqual(transport.post.await_count, 2)
        restore.assert_awaited_once()

        transport.post.side_effect = None
        transport.post.return_value = response(status=401)
        with (patch.object(electricity, "authenticate_zlapp_http", AsyncMock(return_value=None)),
              self.assertRaises(campus_session.BrowserNeeded)):
            await bus.read(SimpleNamespace(request=transport), None, live.BusQuery(source="bus"), api_only=True)

    async def test_electricity_uses_the_verified_response_without_a_second_get(self):
        transport = SimpleNamespace(get=AsyncMock(return_value=response({"e": 0, "d": {"fj_surplus": "18"}})))
        result = await electricity.read(SimpleNamespace(request=transport), None, live.ElectricityQuery(
            source="electricity", records_limit=0, recharge_limit=0,
        ))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.electricity.surplus_kwh, 18)
        transport.get.assert_awaited_once()


    async def test_usage_and_zlapp_reads_overlap_without_reauth(self):
        usage_started = asyncio.Event()

        async def usage(*_args):
            usage_started.set()
            return [electricity.UsageRecord(date="2042-09-08", kwh=2)]

        async def balance(*_args, **_kwargs):
            await asyncio.wait_for(usage_started.wait(), timeout=1)
            return json.dumps({"e": 0, "d": {"fj_surplus": "18"}})

        request = live.ElectricityQuery(source="electricity", records_limit=1, recharge_limit=0)
        with (patch.object(electricity, "_request_my_usage", usage),
              patch.object(electricity, "zlapp_info", balance),
              patch.object(electricity, "ensure_my_fudan_session", AsyncMock()) as renew):
            result = await electricity.read(None, None, request, api_only=True)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.usage_records[0].kwh, 2)
        self.assertEqual(result.electricity.surplus_kwh, 18)
        renew.assert_not_awaited()


class CampusCacheTest(unittest.IsolatedAsyncioTestCase):
    async def test_one_service_reauth_keeps_the_other_service_in_memory(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from time import monotonic
        from unittest.mock import MagicMock

        from fdu_mcp import browser

        cookie = {"domain": "zlapp.fudan.edu.cn", "expires": -1}
        api = SimpleNamespace(dispose=AsyncMock(), storage_state=AsyncMock(return_value={"cookies": [cookie]}))
        pw = MagicMock()
        pw.return_value.__aenter__.return_value = SimpleNamespace(request=SimpleNamespace(new_context=AsyncMock(return_value=api)))
        launch = MagicMock()
        launch.return_value.__aenter__.return_value = SimpleNamespace(add_cookies=AsyncMock())
        reader = AsyncMock(side_effect=[campus_session.BrowserNeeded(), SimpleNamespace(status="login_required"),
                                        SimpleNamespace(status="ok")])
        with TemporaryDirectory() as folder:
            root = Path(folder)
            profile = root / "chromium"
            profile.mkdir()
            stat = profile.stat()
            session = campus_session.Session((root, stat.st_dev, stat.st_ino), monotonic()+60, [cookie])
            with (patch.object(campus_session, "_session", session),
                  patch.object(campus_session, "async_playwright", pw),
                  patch.object(browser, "browser", launch)):
                failed = await campus_session.read(root, None, reader)
                self.assertEqual(failed.status, "login_required")
                restored = await campus_session.read(root, None, reader)
                self.assertEqual(restored.status, "ok")
                launch.assert_called_once()


class ZlappCallbackTest(unittest.TestCase):
    def test_zlapp_accepts_only_the_scoped_official_ticket(self):
        from fdu_mcp.parsers import SourceError

        callback = electricity.ZLAPP_SSO + "&ticket=fixture"
        self.assertEqual(electricity._zlapp_callback(callback.replace("&", "&amp;")), callback)
        for url in (
            "https://example.invalid/a_fudanzlapp/api/sso/index?sso=1&ticket=fixture",
            electricity.ZLAPP_SSO + "&ticket=fixture&ticket=another",
            electricity.ZLAPP_BASE + "/unrelated?sso=1&ticket=fixture",
        ):
            with self.subTest(url=url), self.assertRaises(SourceError):
                electricity._zlapp_callback(url)


class DirectCurriculumTest(unittest.IsolatedAsyncioTestCase):
    async def test_uses_direct_curriculum_endpoint_without_rendering(self):
        from fdu_mcp import browser, student_record

        context = SimpleNamespace(new_page=AsyncMock())
        module = student_record.CurriculumModule(name="虚构模块")
        with (patch.object(student_record, "_load_student_context",
                           AsyncMock(return_value=(browser.JWGL, 123456, None, {}, []))),
              patch.object(browser, "get_body", AsyncMock(return_value="fixture")) as get,
              patch.object(student_record, "parse_curriculum_payload", return_value=([module], "虚构表格"))):
            result = await student_record.read_curriculum(
                context, None, live.CurriculumQuery(source="curriculum"), api_only=True,
            )
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.modules, [module])
        self.assertTrue(get.await_args.args[1].endswith("/new-info/123456"))
        context.new_page.assert_not_awaited()
