import unittest
from unittest.mock import patch

import httpx

from fdu_mcp import browser, http_session


class HttpSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_transport_reuse_shares_no_cookies_and_closes_at_shutdown(self):
        cookies = []
        closed = []

        def handle(request):
            cookies.append(request.headers.get("cookie"))
            return httpx.Response(200, headers={"Set-Cookie": "sid=private; Path=/"})

        class Transport(httpx.MockTransport):
            async def aclose(self):
                closed.append(self)
                await super().aclose()

        transport = Transport(handle)
        with patch.object(httpx, "AsyncHTTPTransport", return_value=transport) as factory:
            async with http_session.connection_pools():
                for _ in range(2):
                    async with http_session.direct_client(scope=("test", "profile")) as client:
                        await client.get("https://example.com")
                self.assertEqual(closed, [])
        factory.assert_called_once()
        self.assertEqual(cookies, [None, None])
        self.assertEqual(closed, [transport])

    async def test_cookie_roundtrip_and_form_vs_json_requests(self):
        seen = []

        def handle(request):
            seen.append((
                request.method,
                str(request.url),
                request.headers.get("cookie"),
                request.headers.get("content-type", ""),
                request.content.decode(),
            ))
            if request.url.path == "/form":
                return httpx.Response(200, text="ok", headers={
                    "Set-Cookie": "sid=updated; Path=/; HttpOnly; Secure",
                })
            return httpx.Response(200, json={"ok": True})

        client = await http_session.new_context(storage_state={
            "cookies": [{"name": "a", "value": "1", "domain": "example.com", "path": "/"}],
            "origins": [],
        })
        await client.dispose()
        client = http_session.Client(client._client.cookies.jar)
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handle),
            cookies=client._client.cookies.jar,
        )
        try:
            r1 = await client.post("https://example.com/form", form={"k": "v"}, timeout=5000, max_redirects=0)
            self.assertEqual(r1.status, 200)
            self.assertEqual(await r1.text(), "ok")
            await r1.dispose()

            r2 = await client.fetch("https://example.com/json", method="POST", data={"x": 1}, max_redirects=0)
            self.assertEqual((await r2.json())["ok"], True)
            await r2.dispose()

            state = await client.storage_state()
            names = {c["name"]: c["value"] for c in state["cookies"]}
            self.assertEqual(names, {"a": "1", "sid": "updated"})
            self.assertEqual(seen[0][2], "a=1")
            self.assertIn("application/x-www-form-urlencoded", seen[0][3])
            self.assertIn("application/json", seen[1][3])
        finally:
            await client.dispose()

    async def test_malformed_cookie_snapshot_raises_browser_error(self):
        with self.assertRaises(browser.BrowserError):
            await http_session.new_context(storage_state={"cookies": [{"domain": "example.com"}], "origins": []})

    async def test_http_timeout_maps_to_browser_error(self):
        def handle(request):
            raise httpx.ReadTimeout("slow")

        client = await http_session.new_context()
        await client.dispose()
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            with self.assertRaises(browser.BrowserError):
                await client.get("https://example.com/slow", timeout=2000)
        finally:
            await client.dispose()
