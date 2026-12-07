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
        with self.assertRaises(campus_session.BrowserNeeded):
            await bus.read(SimpleNamespace(request=transport), None, live.BusQuery(source="bus"), api_only=True)

    async def test_electricity_uses_the_verified_response_without_a_second_get(self):
        transport = SimpleNamespace(get=AsyncMock(return_value=response({"e": 0, "d": {"fj_surplus": "18"}})))
        result = await electricity.read(SimpleNamespace(request=transport), None, live.ElectricityQuery(
            source="electricity", records_limit=0, recharge_limit=0,
        ))
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.electricity.surplus_kwh, 18)
        transport.get.assert_awaited_once()
