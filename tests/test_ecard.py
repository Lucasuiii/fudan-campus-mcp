from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from fdu_mcp import ecard, live, parsers


def page(rows, total=2):
    return f"<ajax><![CDATA[<table><tbody>{rows}</tbody></table><b>1</b>/{total}页]]></ajax>"


class EcardTest(unittest.TestCase):
    def test_parses_only_requested_transaction_fields(self):
        rows = """<tr><td><span>2030.02.09</span><span>12:35:50</span></td>
          <td>消费</td><td>虚构食堂</td><td>￥12.30</td><td>虚构附加字段</td></tr>
          <tr><td>2030-02-09</td><td>13:30</td><td>消费退款</td><td></td><td>¥1.23</td></tr>
          <tr><td>2030-02-09 15:30</td><td>其他事由</td><td></td><td>5.00</td></tr>"""
        result, total = ecard.parse_page(page(rows))
        self.assertEqual(total, 2)
        self.assertEqual(result[0].occurred_at.isoformat(), "2030-02-09T12:35:50+08:00")
        self.assertEqual(result[0].amount_cny, Decimal("12.30"))
        self.assertEqual([item.direction for item in result], ["expense", "income", None])
        self.assertIsNone(result[1].merchant)
        self.assertNotIn("虚构附加字段", result[0].model_dump_json())

    def test_distinguishes_empty_and_unexpected_html(self):
        self.assertEqual(ecard.parse_page(page("", total=0)), ([], 0))
        with self.assertRaises(parsers.SourceError) as raised:
            ecard.parse_page(page("<tr><td colspan='7'>未知系统错误</td></tr>"))
        self.assertEqual(raised.exception.status, "structure_changed")

    def test_date_range_is_inclusive_and_uses_supplied_today(self):
        today = date(2030, 2, 9)
        self.assertEqual(ecard.range_for(live.EcardQuery(source="ecard"), today), (date(2030, 1, 11), today))
        for values in ({"start_day": "2030-02-30"}, {"end_day": "2030-02-10"},
                       {"start_day": "2030-02-08", "end_day": "2030-02-07"}):
            with self.subTest(values=values), self.assertRaises(parsers.SourceError) as raised:
                ecard.range_for(live.EcardQuery(source="ecard", **values), today)
            self.assertEqual(raised.exception.status, "invalid_input")


class EcardReadTest(unittest.IsolatedAsyncioTestCase):
    async def test_batched_pages_and_partial_error_keep_the_resume_page(self):
        transaction = ecard.parse_page(page("<tr><td>2020.01.09 12:35</td><td>消费</td><td>虚构食堂</td><td>10</td></tr>"))[0][0]
        request = live.EcardQuery(source="ecard", start_day="2020-01-01", end_day="2020-01-10", page=2, pages=2)
        for later_page in (([transaction], 5), parsers.SourceError("request_failed", "虚构连接失败")):
            with self.subTest(later_page=later_page), TemporaryDirectory() as directory:
                with patch.object(ecard, "get_csrf", AsyncMock(return_value="fake-token")), patch.object(
                    ecard, "fetch_page", AsyncMock(side_effect=[([transaction], 5), later_page])
                ) as fetch:
                    result = await ecard.read(object(), Path(directory), request)
                self.assertEqual([call.args[-1] for call in fetch.await_args_list], [2, 3])
                if isinstance(later_page, Exception):
                    self.assertEqual((result.status, result.pages_read, result.next_page), ("partial", 1, 3))
                    self.assertEqual(result.page_error, "request_failed")
                else:
                    self.assertEqual((result.status, result.pages_read, result.next_page), ("ok", 2, 4))
                self.assertEqual(len(result.items), result.pages_read)

    async def test_api_only_get_csrf_authenticates_via_http_without_browser(self):
        context = type("Ctx", (), {"request": object(), "new_page": AsyncMock()})()
        with patch.object(ecard.browser, "get_body", AsyncMock(side_effect=[
            ecard.login_required(), '<meta name="_csrf" content="csrf-123">'
        ])), patch.object(ecard.canteen_uis, "authenticate_service_http", AsyncMock(return_value=True)) as auth:
            with TemporaryDirectory() as directory:
                token = await ecard.get_csrf(context, Path(directory), api_only=True)
        self.assertEqual(token, "csrf-123")
        auth.assert_awaited_once()
        context.new_page.assert_not_called()

    async def test_query_using_seeds_persisted_ecard_session_and_skips_chromium(self):
        from fdu_mcp import campus_session, http_session
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "chromium").mkdir()
            (root / ecard.SESSION_FILE).write_text(
                '{"cookies":[{"name":"JSESSIONID","value":"abc","domain":"ecard.fudan.edu.cn","path":"/","expires":-1}]}',
                encoding="utf-8",
            )
            fake_client = type("Cli", (), {
                "storage_state": AsyncMock(return_value={"cookies": [
                    {"name": "JSESSIONID", "value": "abc", "domain": "ecard.fudan.edu.cn", "path": "/", "expires": -1}
                ]}),
                "dispose": AsyncMock(),
            })()
            expected = ecard.Result(status="empty", message="ok")
            with patch.object(campus_session, "_session", None), \
                    patch.object(ecard.browser, "state_dir", return_value=root), \
                    patch.object(ecard.live, "relay", AsyncMock(return_value=None)), \
                    patch.object(http_session, "new_context", AsyncMock(return_value=fake_client)), \
                    patch.object(ecard.browser, "browser") as chromium:
                reader = AsyncMock(return_value=expected)
                result = await ecard.query_using(live.EcardQuery(source="ecard"), reader, ecard.Result)
            self.assertEqual(result.status, "empty")
            chromium.assert_not_called()
            campus_session._session = None
