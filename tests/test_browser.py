import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fdu_mcp import browser


def cookie(name, *, domain="id.fudan.edu.cn", expires=2000, value="fictional"):
    return {"domain": domain, "path": "/", "name": name, "expires": expires, "value": value}


class BrowserTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.snapshot = self.root / browser.WIN_COOKIE_SNAPSHOT
        self.dpapi = SimpleNamespace(
            CryptProtectData=Mock(side_effect=lambda data, *_: b"fake-dpapi:" + data),
            CryptUnprotectData=Mock(side_effect=lambda data, *_: (None, data.removeprefix(b"fake-dpapi:"))),
        )

    def test_snapshot_tracks_only_current_persistent_cookies(self):
        stay = cookie("current")
        with patch.object(browser.sys, "platform", "win32"), patch.object(browser, "win32crypt", self.dpapi), patch(
            "fdu_mcp.browser.time.time", return_value=1000
        ):
            browser._save_win_cookies(self.root, [cookie("removed"), stay])
            browser._save_win_cookies(self.root, [stay, cookie("temporary", expires=-1),
                                                cookie("expired", expires=999), cookie("unrelated", domain="example.invalid")])
            self.assertEqual(browser._take_win_cookies(self.root), [stay])
            self.assertEqual(browser._take_win_cookies(self.root), [])
            browser._save_win_cookies(self.root, [stay])
            browser._save_win_cookies(self.root, [])
            self.assertFalse(self.snapshot.exists())

    def test_legacy_snapshot_also_discards_session_only_cookies(self):
        persistent = cookie("keep")
        data = json.dumps([cookie("temporary", expires=-1), persistent]).encode("utf-8")
        self.snapshot.write_bytes(b"fake-dpapi:" + data)
        with patch.object(browser.sys, "platform", "win32"), patch.object(browser, "win32crypt", self.dpapi), patch(
            "fdu_mcp.browser.time.time", return_value=1000
        ):
            self.assertEqual(browser._take_win_cookies(self.root), [persistent])
        self.assertFalse(self.snapshot.exists())

    async def test_browser_preserves_proxy_and_prefers_current_chrome_cookies(self):
        current = cookie("current", value="new")
        stale = cookie("current", value="old")
        missing = cookie("missing")
        context = SimpleNamespace(add_cookies=AsyncMock(), cookies=AsyncMock(return_value=[current]),
                                  close=AsyncMock(), route=AsyncMock())
        launch = AsyncMock(return_value=context)
        playwright = AsyncMock()
        playwright.__aenter__.return_value = SimpleNamespace(
            chromium=SimpleNamespace(launch_persistent_context=launch)
        )
        with patch.object(browser, "async_playwright", return_value=playwright), patch.object(
            browser, "prepare_browser", return_value=self.root
        ), patch.object(browser, "_take_win_cookies", return_value=[stale, missing]):
            async with browser.browser(self.root, manual=True):
                pass
        self.assertNotIn("--no-proxy-server", launch.await_args.kwargs["args"])
        context.add_cookies.assert_awaited_once_with([missing])
