import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fdu_mcp import credentials, webvpn_cas as cas


class CallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_protected_forum_verifies_session_without_named_ticket_cookie(self):
        ticket = cas.WEBVPN + "/login?ticket=fixture"
        seen = []

        def handle(request):
            seen.append(request.url.path)
            if request.url.path == "/login":
                return httpx.Response(302, headers={
                    "Location": "/",
                    "Set-Cookie": "gateway=fixture-cookie; Path=/; Secure; HttpOnly",
                })
            self.assertEqual(request.headers["Cookie"], "gateway=fixture-cookie")
            if request.url.path == "/":
                return httpx.Response(200)
            self.assertEqual(str(request.url), cas.FORUM_GATEWAY + "/divisions")
            return httpx.Response(401, json={"detail": "fixture"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            cookies = await cas.redeem_ticket(client, ticket)
        self.assertEqual([cookie.name for cookie in cookies], ["gateway"])
        self.assertEqual(seen, ["/login", "/", httpx.URL(cas.FORUM_GATEWAY + "/divisions").path])

    async def test_timeout_restarts_with_a_fresh_client_and_ticket(self):
        tickets = [cas.WEBVPN + "/login?ticket=first", cas.WEBVPN + "/login?ticket=second"]
        with patch.object(cas, "issue_ticket", new_callable=AsyncMock, side_effect=tickets) as issue, \
                patch.object(cas, "select_healthy_route", new_callable=AsyncMock, return_value=True) as probe, \
                patch.object(cas, "redeem_ticket", new_callable=AsyncMock,
                             side_effect=[cas.CallbackTimeout("no_headers"), []]) as redeem, \
                patch.object(cas.asyncio, "sleep", new_callable=AsyncMock):
            await cas.establish(credentials.Credential("fixture", "fixture"))
        self.assertEqual([call.args[1] for call in redeem.await_args_list], tickets)
        self.assertEqual(probe.await_count, 2)
        self.assertIsNot(issue.await_args_list[0].args[0], issue.await_args_list[1].args[0])

    async def test_callback_failure_stages(self):
        for expected in ("no_headers", "no_cookie", "verification_failed"):
            with self.subTest(stage=expected):
                def handle(request):
                    if expected == "no_headers":
                        raise httpx.ReadTimeout("fixture")
                    if expected == "verification_failed" and request.url.path == "/login":
                        return httpx.Response(200, headers={"Set-Cookie": "gateway=fixture; Path=/"})
                    return httpx.Response(200, text="<html>fixture</html>")

                async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                    with self.assertRaises(cas.CallbackTimeout) as error:
                        await cas.redeem_ticket(client, cas.WEBVPN + "/login?ticket=fixture")
                self.assertEqual(error.exception.stage, expected)

    async def test_extra_verification_does_not_retry(self):
        with patch.object(cas, "issue_ticket", new_callable=AsyncMock,
                          side_effect=cas.SourceError("login_required", cas.MANUAL)) as issue:
            with self.assertRaises(cas.SourceError) as error:
                await cas.establish(credentials.Credential("fixture", "fixture"))
        self.assertEqual(error.exception.status, "login_required")
        issue.assert_awaited_once()

    async def test_select_healthy_route_skips_timeouts_and_pins_route_cookie(self):
        calls = 0

        def handle(request):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise httpx.ReadTimeout("dead node")
            return httpx.Response(302, headers={
                "Location": "https://id.fudan.edu.cn/authserver/login",
                "Set-Cookie": "route=healthy123; Path=/; HttpOnly",
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            client.cookies.set("route", "stale000", domain=cas.VPN_HOST, path="/")
            ok = await cas.select_healthy_route(client, attempts=4, probe_timeout=1.0)
            self.assertTrue(ok)
            self.assertEqual(calls, 2)
            self.assertEqual(client.cookies.get("route", domain=cas.VPN_HOST), "healthy123")
