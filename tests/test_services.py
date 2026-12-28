import unittest
from unittest.mock import AsyncMock, patch

from fdu_mcp import browser, services
from fdu_mcp.parsers import SourceError


class TimetableRequestTest(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_timetable_uses_requests(self):
        get = AsyncMock(side_effect=["semesters", "print data"])
        with (patch.object(browser, "get_body", get),
              patch.object(browser, "timetable_html", AsyncMock()) as navigate,
              patch.object(services.p, "semester_entries", return_value=("1", {})),
              patch.object(services.p, "resolve_semester", return_value=("1", "monday")),
              patch.object(services.p, "student_table", return_value={"fixture": True})):
            result = await services.timetable_data(object(), object(), browser.JWGL)
        self.assertEqual(result, ({"fixture": True}, "1", "monday"))
        self.assertEqual(get.await_count, 2)
        navigate.assert_not_awaited()

    async def test_uis_is_the_fallback_for_auth(self):
        page = type("Page", (), {"url": browser.JWGL + browser.TIMETABLE_PATH})()
        get = AsyncMock(side_effect=[SourceError("login_required", "需要重新登录"), "print data"])
        with (patch.object(browser, "get_body", get),
              patch.object(browser, "timetable_html", AsyncMock(return_value="semesters")) as navigate,
              patch.object(services.p, "semester_entries", return_value=("1", {})),
              patch.object(services.p, "resolve_semester", return_value=("1", "monday")),
              patch.object(services.p, "student_table", return_value={"fixture": True})):
            result = await services.timetable_data(object(), page, browser.JWGL)
        self.assertEqual(result, ({"fixture": True}, "1", "monday"))
        navigate.assert_awaited_once()


class JwglSessionTest(unittest.IsolatedAsyncioTestCase):
    async def test_api_first_and_single_browser_fallback(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        def scope(value):
            wrapper = MagicMock()
            wrapper.return_value.__aenter__.return_value = value
            return wrapper

        valid = {"domain": "fdjwgl.fudan.edu.cn", "expires": -1, "value": "fixture"}
        unrelated = {"domain": "id.fudan.edu.cn", "expires": -1, "value": "other"}
        school_page = SimpleNamespace(cookies=AsyncMock(return_value=[valid, unrelated]), add_cookies=AsyncMock())
        launch = scope(school_page)
        api = SimpleNamespace(
            dispose=AsyncMock(), storage_state=AsyncMock(return_value={"cookies": [valid, unrelated]}),
        )
        new_request = AsyncMock(return_value=api)
        ok = SimpleNamespace(status="ok")
        auth = SimpleNamespace(status="login_required")
        failure = SimpleNamespace(status="request_failed")
        reader = AsyncMock(side_effect=[ok, ok, failure, auth, ok, services.BrowserNeeded(), ok])

        with (patch.object(services, "_jwgl_session", None),
              patch.object(services, "_jwgl_session_key", return_value=("fixture",)),
              patch.object(browser, "browser", launch),
              patch.object(services.jwgl_cas, "establish", AsyncMock(return_value=None)),
              patch.object(services.http_session, "new_context", new_request)):
            self.assertIs(await services.read_with_jwgl_session(None, None, reader), ok)
            self.assertIs(await services.read_with_jwgl_session(None, None, reader), ok)
            self.assertIs(await services.read_with_jwgl_session(None, None, reader), failure)
            self.assertEqual(launch.call_count, 1)
            for _ in range(2):
                self.assertIs(await services.read_with_jwgl_session(None, None, reader), ok)
            self.assertEqual(launch.call_count, 3)
            self.assertEqual(new_request.await_count, 4)
            self.assertEqual(api.dispose.await_count, 4)
            school_page.add_cookies.assert_awaited_once_with([valid])
            for call in new_request.await_args_list:
                self.assertEqual(call.kwargs["storage_state"], {"cookies": [valid], "origins": []})

    async def test_api_timetable_does_not_attempt_to_navigate_on_auth_challenge(self):
        with (patch.object(browser, "get_body", AsyncMock(side_effect=browser.login_required())),
              patch.object(browser, "timetable_html", AsyncMock()) as navigate):
            with self.assertRaises(SourceError) as caught:
                await services.timetable_page(object(), None, browser.JWGL)
        self.assertEqual(caught.exception.status, "login_required")
        navigate.assert_not_awaited()
