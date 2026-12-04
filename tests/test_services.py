import unittest
from unittest.mock import AsyncMock, patch

from fdu_mcp import browser, services
from fdu_mcp.parsers import SourceError


class TimetableRequestTest(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_timetable_uses_requests(self):
        get = AsyncMock(side_effect=["semesters", "print data"])
        with (patch.object(browser, "get_body", get),
              patch.object(browser, "timetable_html", AsyncMock()) as navigate,
              patch.object(services.p, "semester", return_value=("1", "monday")),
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
              patch.object(services.p, "semester", return_value=("1", "monday")),
              patch.object(services.p, "student_table", return_value={"fixture": True})):
            result = await services.timetable_data(object(), page, browser.JWGL)
        self.assertEqual(result, ({"fixture": True}, "1", "monday"))
        navigate.assert_awaited_once()
