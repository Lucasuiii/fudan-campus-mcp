from contextlib import asynccontextmanager
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

from fdu_mcp import campus_gateway, webvpn
from fdu_mcp.parsers import SourceError


class WebVPNTests(unittest.IsolatedAsyncioTestCase):
    async def test_gateway_only_accepts_the_classroom_timetable(self):
        context = AsyncMock()
        await campus_gateway.fetch(context, campus_gateway.TIMETABLE + "?b=HQ")
        for url in ("https://other.invalid/", campus_gateway.TIMETABLE + "unknown/",
                    campus_gateway.TIMETABLE + "?url=https://other.invalid/"):
            with self.assertRaises(SourceError):
                await campus_gateway.fetch(context, url)
        context.request.fetch.assert_awaited_once_with(
            campus_gateway.TIMETABLE + "?b=HQ", method="GET", max_redirects=0, timeout=12000,
        )

    async def test_saved_gateway_session_avoids_chromium(self):
        cookies = [{"domain": "webvpn.fudan.edu.cn", "expires": -1}]
        request = AsyncMock()
        request.storage_state.return_value = {"cookies": cookies}
        playwright = MagicMock()
        playwright.request.new_context = AsyncMock(return_value=request)
        connection = MagicMock()
        connection.__aenter__.return_value = playwright
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(webvpn.browser, "state_dir", return_value=root), \
                    patch.object(webvpn, "saved_vpn_cookies", return_value=cookies), \
                    patch.object(webvpn, "async_playwright", return_value=connection), \
                    patch.object(webvpn.browser, "browser") as chromium:
                async def read(context, loaded_root):
                    self.assertIs(context.request, request)
                    self.assertEqual(root, loaded_root)
                    await webvpn.remember_vpn(context, root)
                    return "ok"

                self.assertEqual(await webvpn.read_with_session(read), "ok")
                chromium.assert_not_called()
                request.dispose.assert_awaited_once()
                self.assertEqual(webvpn.saved_vpn_cookies(root), cookies)
            self.assertEqual(webvpn.saved_vpn_cookies(root), cookies)

    async def test_trusted_login_redirect_falls_back_to_browser_after_disposing_direct_context(self):
        cookies = [{"domain": "webvpn.fudan.edu.cn", "expires": -1}]
        request = AsyncMock()
        playwright = MagicMock()
        playwright.request.new_context = AsyncMock(return_value=request)
        connection = MagicMock()
        connection.__aenter__.return_value = playwright
        chrome = AsyncMock()

        @asynccontextmanager
        async def launch(_root):
            request.dispose.assert_awaited_once()
            yield chrome

        async def read(context, root):
            async def load():
                if context is not chrome:
                    raise SourceError("login_required", webvpn.MISSING_VPN)
                return "ok"
            return await webvpn.using_vpn(context, root, load)

        with TemporaryDirectory() as directory:
            with patch.object(webvpn.browser, "state_dir", return_value=Path(directory)), \
                    patch.object(webvpn, "saved_vpn_cookies", return_value=cookies), \
                    patch.object(webvpn, "async_playwright", return_value=connection), \
                    patch.object(webvpn, "sign_in_vpn", new_callable=AsyncMock) as sign_in, \
                    patch.object(webvpn.browser, "browser", launch):
                self.assertEqual(await webvpn.read_with_session(read), "ok")
                sign_in.assert_not_called()
                chrome.add_cookies.assert_awaited_once_with(cookies)

    async def test_invalid_snapshot_falls_back_without_injecting_it_into_chromium(self):
        connection = MagicMock()
        connection.__aenter__.return_value.request.new_context = AsyncMock(
            side_effect=webvpn.browser.BrowserError("invalid snapshot"))
        chrome = AsyncMock()
        browser = MagicMock()
        browser.__aenter__.return_value = chrome
        read = AsyncMock(return_value="ok")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(webvpn.browser, "state_dir", return_value=root), \
                    patch.object(webvpn, "saved_vpn_cookies", return_value=[{"domain": "webvpn.fudan.edu.cn"}]), \
                    patch.object(webvpn, "async_playwright", return_value=connection), \
                    patch.object(webvpn.browser, "browser", return_value=browser):
                self.assertEqual(await webvpn.read_with_session(read), "ok")
                read.assert_awaited_once_with(chrome, root)
                chrome.add_cookies.assert_not_called()
