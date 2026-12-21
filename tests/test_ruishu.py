import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from fdu_mcp import ruishu, venue
from fdu_mcp.parsers import SourceError


CHALLENGE_HTML = (
    '<html><head><meta content="abc" name="x">'
    '<script type="text/javascript">var $_ts = {a: 1};</script>'
    '<script src="/chal/check.js"></script>'
    '</head></html>'
)


def _resp(status: int, text: str = "", *, url: str = "https://booking.fudan.edu.cn/test", content_type: str = "text/html; charset=utf-8") -> httpx.Response:
    return httpx.Response(
        status,
        text=text,
        headers={"content-type": content_type},
        request=httpx.Request("GET", url),
    )


class RuiShuHelpersTest(unittest.TestCase):
    def test_is_challenge(self):
        self.assertTrue(ruishu.is_challenge(_resp(412, CHALLENGE_HTML)))
        self.assertFalse(ruishu.is_challenge(_resp(412, "blocked")))
        self.assertFalse(ruishu.is_challenge(_resp(200, "$_ts")))

    def test_is_empty_gateway_rejection(self):
        self.assertTrue(ruishu.is_empty_gateway_rejection(_resp(400, "  \r\n  ")))
        self.assertFalse(ruishu.is_empty_gateway_rejection(_resp(400, "", content_type="application/json")))
        self.assertFalse(ruishu.is_empty_gateway_rejection(_resp(400, "bad request")))
        self.assertFalse(ruishu.is_empty_gateway_rejection(_resp(200, "")))

    def test_parse_challenge_html(self):
        elements, scripts = ruishu.parse_challenge_html(CHALLENGE_HTML)
        self.assertEqual([e["tag"] for e in elements], ["META", "SCRIPT", "SCRIPT"])
        self.assertEqual(scripts, [(None, "var $_ts = {a: 1};"), ("/chal/check.js", "")])

    def test_apply_cookie_updates_sets_filters_and_deletes(self):
        client = httpx.AsyncClient()
        try:
            applied = ruishu.apply_cookie_updates(
                client,
                [
                    "enable_waf=true; Path=/",
                    "waf_tok=abc123; Path=/; Domain=booking.fudan.edu.cn",
                    "evil=1; Path=/; Domain=evil.example",
                ],
                host="booking.fudan.edu.cn",
            )
            self.assertEqual(applied, 2)
            self.assertEqual(client.cookies.get("enable_waf", domain="booking.fudan.edu.cn"), "true")
            self.assertEqual(client.cookies.get("waf_tok", domain="booking.fudan.edu.cn"), "abc123")
            self.assertIsNone(client.cookies.get("evil"))

            ruishu.apply_cookie_updates(
                client,
                ["waf_tok=; Expires=Thu, 01 Jan 1970 00:00:00 GMT; Path=/"],
                host="booking.fudan.edu.cn",
            )
            self.assertIsNone(client.cookies.get("waf_tok", domain="booking.fudan.edu.cn"))
        finally:
            client._transport.close() if hasattr(client._transport, "close") else None


class RuiShuSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_get_solves_412_challenge_and_retries(self):
        seen = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.method, str(request.url)))
            if len(seen) == 1:
                return _resp(412, CHALLENGE_HTML, url=str(request.url))
            return _resp(200, '{"e":"OK","d":{"data":[]}}', url=str(request.url), content_type="application/json")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            async with ruishu.RuiShuSession(venue.ORIGIN, referer=venue.HOME, client=client) as session:
                with patch.object(ruishu, "solve_challenge", new=AsyncMock(return_value=["tok=1"])) as solve:
                    status, text = await session.get(venue.LIST_PATH)
        self.assertEqual(status, 200)
        self.assertIn('"OK"', text)
        self.assertEqual(solve.await_count, 1)
        self.assertEqual(len(seen), 2)

    async def test_get_recovers_from_empty_400_via_bootstrap(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path, request.headers.get("cookie")))
            if len(calls) == 1:
                return _resp(400, "\r\n\r\n", url=str(request.url))
            if request.url.path == ruishu.BOOTSTRAP_PATH:
                return _resp(200, '{"e":"OK"}', url=str(request.url), content_type="application/json")
            return _resp(200, '{"e":"OK","d":{}}', url=str(request.url), content_type="application/json")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            async with ruishu.RuiShuSession(venue.ORIGIN, referer=venue.HOME, client=client) as session:
                status, _ = await session.get(venue.LIST_PATH)
        self.assertEqual(status, 200)
        # Second call must be a cookie-free bootstrap GET.
        self.assertEqual(calls[1], ("GET", ruishu.BOOTSTRAP_PATH, ""))

    async def test_post_bootstraps_sets_origin_referer_and_does_not_replay_empty_400(self):
        calls = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append((request.method, request.url.path, dict(request.headers)))
            if request.url.path == ruishu.BOOTSTRAP_PATH:
                return _resp(200, '{"e":"OK"}', url=str(request.url), content_type="application/json")
            return _resp(400, "\r\n\r\n", url=str(request.url))

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            async with ruishu.RuiShuSession(venue.ORIGIN, referer=venue.HOME, client=client) as session:
                status, _ = await session.post(venue.LAUNCH_PATH, {"data": "[]"})
        self.assertEqual(status, 400)
        self.assertEqual([c[1] for c in calls], [ruishu.BOOTSTRAP_PATH, venue.LAUNCH_PATH])
        post_headers = calls[1][2]
        self.assertEqual(post_headers.get("origin"), venue.ORIGIN)
        self.assertEqual(post_headers.get("referer"), venue.HOME)

    async def test_rejects_cross_origin_url(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: _resp(200))) as client:
            async with ruishu.RuiShuSession(venue.ORIGIN, client=client) as session:
                with self.assertRaises(SourceError):
                    await session.get("https://evil.example/steal")

    async def test_http_page_adapts_venue_list_and_post(self):
        venues_json = json.dumps({"e": "OK", "d": {"data": [{"base": {"id": 938, "name": "北区羽毛球"}}]}})

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                return _resp(200, venues_json, url=str(request.url), content_type="application/json")
            return _resp(200, '{"e":"UN_AUTH","m":"未认证！"}', url=str(request.url), content_type="application/json")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            async with venue.open_http_session(client=client) as session:
                page = venue.HttpPage(session)
                venues = await venue.list_venues(page)
                self.assertEqual([(v.id, v.name) for v in venues], [("938", "北区羽毛球")])
                post_text = await venue.page_post(page, venue.LAUNCH_PATH, {"data": "[]"})
                self.assertIn("UN_AUTH", post_text)

    @unittest.skipUnless(ruishu.is_available(), "Node.js is required for sandbox test")
    async def test_solve_challenge_executes_sandbox_script(self):
        fake_challenge = (
            '<html><head><meta name="r" content="1">'
            '<script>document.cookie = "test_waf=ok123; Path=/";</script>'
            "</head></html>"
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: _resp(200))) as client:
            updates = await ruishu.solve_challenge(
                client,
                _resp(412, fake_challenge, url=f"{venue.ORIGIN}{ruishu.BOOTSTRAP_PATH}"),
            )
        self.assertEqual(updates, ["test_waf=ok123; Path=/"])
        self.assertEqual(client.cookies.get("test_waf", domain="booking.fudan.edu.cn"), "ok123")


class FallbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_skips_http_when_node_unavailable(self):
        http_call = AsyncMock(return_value="http")
        browser_call = AsyncMock(return_value="browser")
        with patch.object(ruishu, "is_available", return_value=False):
            result = await venue.run_with_fallback(
                is_write=False, http_call=http_call, browser_call=browser_call
            )
        self.assertEqual(result, "browser")
        http_call.assert_not_awaited()
        browser_call.assert_awaited_once()

    async def test_read_falls_back_on_challenge_400_and_login_required(self):
        for exc in (
            ruishu.ChallengeError("request_failed", "boom"),
            ruishu.BootstrapError("request_failed", "boot"),
            venue.RequestRejected("request_failed", "400", status_code=400),
            venue.RequestRejected("request_failed", "412", status_code=412),
            SourceError("structure_changed", "bad"),
            venue.login_required(),
            httpx.ConnectError("down"),
        ):
            with self.subTest(exc=type(exc).__name__):
                with patch.object(ruishu, "is_available", return_value=True):
                    result = await venue.run_with_fallback(
                        is_write=False,
                        http_call=AsyncMock(side_effect=exc),
                        browser_call=AsyncMock(return_value="fallback"),
                    )
                self.assertEqual(result, "fallback")

    async def test_read_never_falls_back_on_rate_limit(self):
        browser_call = AsyncMock(return_value="fallback")
        with patch.object(ruishu, "is_available", return_value=True):
            with self.assertRaises(venue.RateLimited):
                await venue.run_with_fallback(
                    is_write=False,
                    http_call=AsyncMock(side_effect=venue.RateLimited()),
                    browser_call=browser_call,
                )
        browser_call.assert_not_awaited()

    async def test_write_falls_back_only_on_pre_send_or_412(self):
        for exc in (
            ruishu.ChallengeError("request_failed", "boom"),
            ruishu.BootstrapError("request_failed", "boot"),
            venue.RequestRejected("request_failed", "412", status_code=412),
        ):
            with self.subTest(exc=repr(exc)):
                with patch.object(ruishu, "is_available", return_value=True):
                    result = await venue.run_with_fallback(
                        is_write=True,
                        http_call=AsyncMock(side_effect=exc),
                        browser_call=AsyncMock(return_value="browser"),
                    )
                self.assertEqual(result, "browser")

    async def test_write_never_falls_back_on_ambiguous_or_400_or_429(self):
        for exc in (
            venue.RateLimited(),
            venue.BookingUnknown(),
            venue.RequestRejected("request_failed", "400", status_code=400),
            venue.RequestRejected("request_failed", "403", status_code=403),
            httpx.ReadTimeout("timeout"),
            TimeoutError(),
        ):
            with self.subTest(exc=repr(exc)):
                browser_call = AsyncMock(return_value="browser")
                with patch.object(ruishu, "is_available", return_value=True):
                    with self.assertRaises(type(exc)):
                        await venue.run_with_fallback(
                            is_write=True,
                            http_call=AsyncMock(side_effect=exc),
                            browser_call=browser_call,
                        )
                browser_call.assert_not_awaited()

    async def test_booking_response_preserves_pre_send_error(self):
        class FailingPage:
            async def evaluate(self, script, argument):
                raise ruishu.BootstrapError("request_failed", "boot fail")

        with self.assertRaises(ruishu.BootstrapError):
            await venue.booking_response(FailingPage(), {"data": "[]"})


if __name__ == "__main__":
    unittest.main()
