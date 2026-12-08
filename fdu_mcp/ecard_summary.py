"""Aggregate campus card transactions in the MCP process."""

import asyncio
from datetime import date, datetime
from decimal import Decimal
import re
from typing import Literal

from pydantic import BaseModel

from . import browser, credentials, ecard, parsers as p

DEFAULT_DAYS = 90
PAGE_LIMIT = 80
BATCH_SIZE = 5
TIME_LIMIT_SECONDS = 45
RECHARGE = re.compile(r"充值|圈存")
REFUND = re.compile(r"退款|返还|冲正|撤销")


class Totals(BaseModel):
    transaction_count: int = 0
    expense_count: int = 0
    expense_cny: Decimal = Decimal("0.00")
    recharge_cny: Decimal = Decimal("0.00")
    refund_cny: Decimal = Decimal("0.00")
    other_income_cny: Decimal = Decimal("0.00")
    unclassified_count: int = 0

    def add(self, item: ecard.Transaction):
        self.transaction_count += 1
        if item.amount_cny is None or item.direction is None:
            self.unclassified_count += 1
        elif item.direction == "expense":
            self.expense_count += 1
            self.expense_cny += item.amount_cny
        elif REFUND.search(item.transaction_type or ""):
            self.refund_cny += item.amount_cny
        elif RECHARGE.search(item.transaction_type or ""):
            self.recharge_cny += item.amount_cny
        else:
            self.other_income_cny += item.amount_cny


class Period(Totals):
    period: str


class Merchant(BaseModel):
    merchant: str
    expense_count: int = 0
    expense_cny: Decimal = Decimal("0.00")


class Result(BaseModel):
    status: p.Status | Literal["partial"]
    message: str
    source: str = ecard.INDEX
    fetched_at: datetime | None = None
    start_day: date | None = None
    end_day: date | None = None
    group_by: Literal["month", "day"] | None = None
    pages_read: int | None = None
    total_pages: int | None = None
    next_page: int | None = None
    totals: Totals | None = None
    periods: list[Period] | None = None
    merchants: list[Merchant] | None = None


class EcardResult(BaseModel):
    status: p.Status | Literal["partial"]
    message: str
    action: Literal["balance", "transactions", "summary"]
    source: str
    fetched_at: datetime | None = None
    card_no: str | None = None
    holder_name: str | None = None
    card_status: str | None = None
    campuses: str | None = None
    expire_date: str | None = None
    balance_cny: Decimal | None = None
    start_day: date | None = None
    end_day: date | None = None
    page: int | None = None
    pages_read: int | None = None
    total_pages: int | None = None
    has_more: bool | None = None
    next_page: int | None = None
    page_error: p.Status | None = None
    items: list[ecard.Transaction] | None = None
    group_by: Literal["month", "day"] | None = None
    totals: Totals | None = None
    periods: list[Period] | None = None
    merchants: list[Merchant] | None = None


def summarize(rows, group_by, top_n):
    totals = Totals()
    periods: dict[str, Period] = {}
    merchants: dict[str, Merchant] = {}
    for item in rows:
        stamp = item.occurred_at.astimezone(p.TZ).date().isoformat()
        key = stamp[:7] if group_by == "month" else stamp
        if key not in periods:
            periods[key] = Period(period=key)
        totals.add(item)
        periods[key].add(item)
        if item.direction == "expense" and item.amount_cny is not None and item.merchant:
            if item.merchant not in merchants:
                merchants[item.merchant] = Merchant(merchant=item.merchant)
            merchant = merchants[item.merchant]
            merchant.expense_count += 1
            merchant.expense_cny += item.amount_cny
    return totals, sorted(periods.values(), key=lambda item: item.period), sorted(
        merchants.values(), key=lambda item: (-item.expense_cny, item.merchant))[:top_n]


async def collect_pages(context, token, start, end, deadline):
    async with asyncio.timeout_at(deadline):
        first, total = await ecard.fetch_page(context, token, start, end, 1)
    rows = list(first)
    if total is None:
        return rows, 1, None, 2, "无法确认学校返回的总页数。"
    if total == 0:
        if rows:
            raise p.changed("校园卡流水和学校返回的总页数不一致。")
        return [], 0, 0, None, None
    if not rows:
        raise p.changed("校园卡首次查询没有返回预期的记录。")

    oldest = min(item.occurred_at for item in rows)
    last = min(total, PAGE_LIMIT)
    for page in range(2, last + 1, BATCH_SIZE):
        numbers = range(page, min(page + BATCH_SIZE, last + 1))
        try:
            async with asyncio.timeout_at(deadline):
                batch = await asyncio.gather(*(ecard.fetch_page(context, token, start, end, n) for n in numbers),
                                             return_exceptions=True)
        except TimeoutError:
            return rows, page - 1, total, page, "查询用时达到单次处理上限。"
        for number, part in zip(numbers, batch):
            if isinstance(part, p.SourceError):
                return rows, number - 1, total, number, str(part)
            if isinstance(part, (browser.BrowserError, TimeoutError, OSError)):
                return rows, number - 1, total, number, "校园卡流水分页请求失败。"
            if isinstance(part, BaseException):
                raise part
            page_rows, page_total = part
            if (page_total != total or not page_rows
                    or max(item.occurred_at for item in page_rows) > oldest):
                return rows, number - 1, total, number, "查询过程中学校的流水分页发生变化。"
            rows.extend(page_rows)
            oldest = min(item.occurred_at for item in page_rows)
    if last < total:
        return rows, last, total, last + 1, "流水超过本次处理页数，请缩短日期范围。"
    return rows, total, total, None, None


async def read(context, root, request, *, api_only=False):
    try:
        start, end = ecard.range_for(request, datetime.now(p.TZ).date(), default_days=DEFAULT_DAYS)
        deadline = asyncio.get_running_loop().time() + TIME_LIMIT_SECONDS
        async with asyncio.timeout_at(deadline):
            token = await (ecard.get_csrf(context, root, api_only=True) if api_only else ecard.get_csrf(context, root))
        rows, pages_read, total_pages, next_page, error = await collect_pages(context, token, start, end, deadline)
        totals, periods, merchants = summarize(rows, request.group_by, request.top_merchants)
        if error is None:
            credentials.reset_attempt(root, attempt_file=ecard.ATTEMPT)
        if error:
            status, message = "partial", f"只统计已读取的 {pages_read} 页。{error}"
        elif rows:
            status, message = "ok", "已汇总所选日期范围的校园卡流水。"
        else:
            status, message = "empty", "所选日期范围内没有校园卡交易。"
        return Result(status=status, message=message, fetched_at=datetime.now(p.TZ), start_day=start, end_day=end,
                      group_by=request.group_by, pages_read=pages_read, total_pages=total_pages, next_page=next_page,
                      totals=totals, periods=periods, merchants=merchants)
    except p.SourceError as failure:
        return Result(status=failure.status, message=str(failure))
    except (browser.BrowserError, TimeoutError, OSError):
        return Result(status="request_failed", message="校园卡流水连接失败或超时。")


async def query(request):
    return await ecard.query_using(request, read, Result, default_days=DEFAULT_DAYS)


async def query_unified(
    action: Literal["balance", "transactions", "summary"],
    *,
    start_day: str | None = None,
    end_day: str | None = None,
    page: int = 1,
    pages: int = 3,
    group_by: Literal["month", "day"] = "month",
    top_merchants: int = 8,
) -> EcardResult:
    from . import ecard_balance, live

    if action == "balance":
        res = await ecard_balance.query(live.EcardBalanceQuery(source="ecard_balance"))
    elif action == "transactions":
        res = await ecard.query(live.EcardQuery(
            source="ecard", start_day=start_day, end_day=end_day, page=page, pages=pages,
        ))
    else:
        res = await query(live.EcardSummaryQuery(
            source="ecard_summary", start_day=start_day, end_day=end_day,
            group_by=group_by, top_merchants=top_merchants,
        ))
    return EcardResult(action=action, **res.model_dump())
