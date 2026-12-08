import asyncio
from datetime import date, datetime
from decimal import Decimal
import unittest
from unittest.mock import AsyncMock, patch

from fdu_mcp import ecard, ecard_summary as summary, parsers


def transaction(day, kind, amount, direction, merchant=None):
    return ecard.Transaction(occurred_at=datetime.fromisoformat(f"2030-01-{day:02d}T12:00:00+08:00"),
                             transaction_type=kind, amount_cny=amount, direction=direction, merchant=merchant)


class EcardSummaryTest(unittest.IsolatedAsyncioTestCase):
    def test_totals_keep_identical_transactions_and_classify_credits(self):
        same = transaction(8, "消费", "1.21", "expense", "虚构餐厅")
        rows = [same, same, transaction(9, "充值", "10.00", "income"),
                transaction(9, "消费退款", "0.11", "income"), transaction(7, "补助", "5.00", "income"),
                transaction(8, "未知", None, None)]
        totals, periods, merchants = summary.summarize(rows, "day", 2)
        self.assertEqual((totals.transaction_count, totals.expense_count, totals.unclassified_count), (6, 2, 1))
        self.assertEqual((totals.expense_cny, totals.recharge_cny, totals.refund_cny, totals.other_income_cny),
                         tuple(map(Decimal, ("2.42", "10.00", "0.11", "5.00"))))
        self.assertEqual([item.period for item in periods], ["2030-01-07", "2030-01-08", "2030-01-09"])
        self.assertEqual((merchants[0].expense_cny, merchants[0].expense_count), (Decimal("2.42"), 2))

    async def test_collects_all_pages_and_reports_only_contiguous_prefix_on_failure(self):
        start, end = date(2030, 1, 1), date(2030, 1, 29)
        pages = {n: [transaction(9 - n, "消费", "2.00", "expense")] for n in range(1, 5)}

        async def fetch(_context, _token, _start, _end, page):
            if page == rejected:
                raise parsers.SourceError("request_failed", "虚构请求失败")
            return pages[page], 4

        for rejected in (None, 3):
            with self.subTest(rejected=rejected), patch.object(ecard, "fetch_page", AsyncMock(side_effect=fetch)):
                deadline = asyncio.get_running_loop().time() + 2
                rows, fetched, total, next_page, warning = await summary.collect_pages(None, "fictional", start, end, deadline)
                self.assertEqual(total, 4)
                self.assertEqual((len(rows), fetched, next_page, bool(warning)),
                                 (4, 4, None, False) if rejected is None else (2, 2, 3, True))

    async def test_query_unified_dispatches_all_actions(self):
        from fdu_mcp import ecard_balance

        with patch.object(ecard_balance, "query", AsyncMock(return_value=ecard_balance.Result(
                status="ok", message="余额", balance_cny=Decimal("12.34")))) as bal_mock, \
             patch.object(ecard, "query", AsyncMock(return_value=ecard.Result(
                status="empty", message="无流水"))) as tx_mock, \
             patch.object(summary, "query", AsyncMock(return_value=summary.Result(
                status="empty", message="无汇总"))) as sum_mock:
            bal = await summary.query_unified("balance")
            tx = await summary.query_unified("transactions", page=2)
            sm = await summary.query_unified("summary", group_by="day")
        self.assertEqual((bal.action, bal.balance_cny), ("balance", Decimal("12.34")))
        self.assertEqual((tx.action, tx.status), ("transactions", "empty"))
        self.assertEqual((sm.action, sm.status), ("summary", "empty"))
        bal_mock.assert_awaited_once()
        tx_mock.assert_awaited_once()
        sum_mock.assert_awaited_once()
