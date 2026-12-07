"""Read the current user's transactions from Fudan's campus card portal."""

import json
import re
from contextlib import suppress
from datetime import date, datetime, timedelta
from decimal import Decimal
from time import monotonic, time
from typing import Literal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel

from . import browser, campus_session, canteen_uis, credentials, forum_vpn, live, parsers as p

ORIGIN = "https://ecard.fudan.edu.cn"
HOST = "ecard.fudan.edu.cn"
INDEX = ORIGIN + "/epay/consume/index"
QUERY = ORIGIN + "/epay/consume/query"
ATTEMPT = "ecard-login.pending"
SESSION_FILE = "ecard-session.json"
CDATA = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
PAGES = re.compile(r"\d+\s*/\s*(\d+)\s*页")
TIMESTAMP = re.compile(r"(\d{4})[.\-/年](\d{1,2})[.\-/月](\d{1,2})日?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?")
CLOCK = re.compile(r"\d{1,2}:\d{2}(?::\d{2})?")
MONEY = re.compile(r"[-+]?\d+(?:\.\d{1,2})?")
CREDIT = re.compile(r"充值|退款|补助|转入|圈存|返还|冲正|撤销")
DEBIT = re.compile(r"消费|扣款|转出")
EMPTY = {"暂无记录", "没有记录", "无记录", "暂无交易记录", "没有查询到数据", "暂无数据", "没有找到匹配的记录"}


class Transaction(BaseModel):
    occurred_at: datetime
    transaction_type: str | None
    merchant: str | None
    amount_cny: Decimal | None
    direction: Literal["income", "expense"] | None


class Result(BaseModel):
    status: p.Status | Literal["partial"]
    message: str
    source: str = INDEX
    fetched_at: datetime | None = None
    start_day: date | None = None
    end_day: date | None = None
    page: int | None = None
    pages_read: int | None = None
    total_pages: int | None = None
    has_more: bool | None = None
    next_page: int | None = None
    page_error: p.Status | None = None
    items: list[Transaction] | None = None


def login_required():
    return p.SourceError("login_required", "需要登录复旦校园一卡通。请在 MCP 专用浏览器打开校园卡消费查询并完成 UIS 登录。")


def range_for(request, today, *, default_days=30):
    try:
        end = date.fromisoformat(request.end_day) if request.end_day else today
        start = date.fromisoformat(request.start_day) if request.start_day else end - timedelta(days=default_days - 1)
    except (OverflowError, ValueError):
        raise p.SourceError("invalid_input", "请提供有效日期，格式 YYYY-MM-DD。") from None
    if start > end or end > today:
        raise p.SourceError("invalid_input", "开始日期应不晚于结束日期，结束日期应不晚于今天。")
    return start, end


def parse_page(body):
    fragment = CDATA.search(body)
    soup = BeautifulSoup(fragment[1] if fragment else body, "html.parser")
    table = soup.select_one("table tbody")
    pagination = PAGES.search(soup.get_text(" ", strip=True))
    if table is None or (fragment is None and pagination is None):
        raise p.changed("无法识别校园卡流水表格。")
    total_pages = int(pagination[1]) if pagination else None
    records = []
    for row in table.find_all("tr", recursive=False):
        cells = [cell.get_text(" ", strip=True) for cell in row.find_all("td", recursive=False)]
        if not cells or (len(cells) == 1 and cells[0].strip("。！ ") in EMPTY):
            continue
        if len(cells) >= 5 and CLOCK.fullmatch(cells[1]):
            cells = [f"{cells[0]} {cells[1]}", *cells[2:]]
        stamp = TIMESTAMP.fullmatch(cells[0])
        if len(cells) < 4 or stamp is None:
            raise p.changed("无法识别校园卡流水的时间或字段。")
        try:
            when = datetime(*(int(part or 0) for part in stamp.groups()), tzinfo=p.TZ)
        except ValueError:
            raise p.changed("校园卡流水包含无法识别的日期时间。") from None
        kind, merchant = cells[1:3]
        raw_amount = re.sub(r"[\s,，¥￥元]", "", cells[3]).replace("−", "-")
        amount = Decimal(raw_amount) if MONEY.fullmatch(raw_amount) else None
        direction = None
        if amount and (raw_amount.startswith("+") or (not raw_amount.startswith("-") and CREDIT.search(kind))):
            direction = "income"
        elif amount and (raw_amount.startswith("-") or DEBIT.search(kind)):
            direction = "expense"
        records.append(Transaction(occurred_at=when, transaction_type=kind or None, merchant=merchant or None,
                                   amount_cny=abs(amount) if amount is not None else None, direction=direction))
    return records, total_pages


def csrf_token(body):
    node = BeautifulSoup(body, "html.parser").select_one('meta[name="_csrf"]')
    return node.get("content", "").strip() if node else ""


def portal_page(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == "ecard.fudan.edu.cn" and parts.path == "/epay/consume/index"


def _ecard_cookies(cookies):
    now = time()
    return [
        cookie for cookie in cookies
        if isinstance(cookie, dict)
        and str(cookie.get("domain", "")).lstrip(".").lower() == HOST
        and isinstance(cookie.get("expires", -1), (int, float))
        and (cookie.get("expires", -1) == -1 or cookie["expires"] > now)
    ]


def _seed_campus_session(root):
    if campus_session._session is not None:
        return
    path = root / SESSION_FILE
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        cookies = _ecard_cookies(saved.get("cookies", []))
        profile = (root / "chromium").stat()
    except (OSError, ValueError, TypeError, AttributeError):
        return
    if cookies:
        key = (root, profile.st_dev, profile.st_ino)
        campus_session._session = campus_session.Session(key, monotonic() + campus_session.SESSION_TTL, cookies)


def _persist_ecard_session(root):
    session = campus_session._session
    if session is None:
        return
    cookies = _ecard_cookies(session.cookies)
    if cookies:
        with suppress(OSError):
            forum_vpn.save_private_json(root / SESSION_FILE, {"cookies": cookies, "origins": []})


async def get_csrf(context, root, *, api_only: bool = False):
    try:
        token = csrf_token(await browser.get_body(context, INDEX, INDEX))
    except p.SourceError as error:
        if error.status != "login_required":
            raise
    else:
        if token:
            return token
    if api_only:
        if not await canteen_uis.authenticate_service_http(
            context.request, root, ATTEMPT,
            entry_url=INDEX, target_host=HOST, allow_password_only=True,
        ):
            raise campus_session.BrowserNeeded()
        token = csrf_token(await browser.get_body(context, INDEX, INDEX))
        if not token:
            raise campus_session.BrowserNeeded()
        credentials.reset_attempt(root, attempt_file=ATTEMPT)
        return token
    page = await context.new_page()
    try:
        await browser.navigate(page, INDEX, inspect_auth=False)
        if browser.auth_url(page.url):
            try:
                await page.wait_for_url(portal_page, wait_until="commit", timeout=4500)
            except browser.BrowserError:
                if not await credentials.submit_password(page, root, keyboard=True, attempt_file=ATTEMPT):
                    raise login_required() from None
                try:
                    await page.wait_for_url(portal_page, wait_until="commit", timeout=18000)
                except browser.BrowserError:
                    if browser.auth_url(page.url):
                        raise login_required() from None
                    raise
        if not portal_page(page.url):
            raise p.changed("校园卡入口未返回消费查询页。")
        await page.wait_for_load_state("domcontentloaded", timeout=8000)
        token = csrf_token(await page.content())
        if not token:
            if browser.auth_url(page.url):
                raise login_required()
            raise p.changed("校园卡查询页没有返回所需的请求令牌。")
        credentials.reset_attempt(root, attempt_file=ATTEMPT)
        return token
    finally:
        with suppress(browser.BrowserError):
            await page.close()


async def fetch_page(context, token, start, end, page):
    response = await context.request.post(QUERY, max_redirects=0, timeout=12000,
        headers={"Accept": "text/xml", "Origin": ORIGIN, "Referer": INDEX, "Cache-Control": "no-cache"},
        form={"aaxmlrequest": "true", "pageNo": str(page), "tabNo": "1", "pager.offset": "10", "tradename": "",
              "starttime": start.isoformat(), "endtime": end.isoformat(), "timetype": "1", "_tradedirect": "on",
              "_csrf": token})
    try:
        if 300 <= response.status < 400 and browser.auth_url(urljoin(QUERY, response.headers.get("location", ""))):
            raise login_required()
        browser.check_status(response.url, response.status)
        body = await response.text()
    finally:
        await response.dispose()
    if not CDATA.search(body) and browser.auth_html(body):
        raise login_required()
    items, total = parse_page(body)
    if total is not None and page > total:
        return [], total
    if any(not start <= item.occurred_at.date() <= end for item in items):
        raise p.changed("校园卡接口返回了日期范围以外的流水。")
    return items, total


async def read(context, root, request, *, api_only=False):
    try:
        start, end = range_for(request, datetime.now(p.TZ).date())
        token = await get_csrf(context, root, api_only=api_only) if api_only else await get_csrf(context, root)
        items = []
        pages_read = 0
        total_pages = None
        next_page = None
        error = None
        for number in range(request.page, request.page + request.pages):
            try:
                rows, total = await fetch_page(context, token, start, end, number)
            except p.SourceError as failure:
                error = failure
                break
            except (browser.BrowserError, TimeoutError, OSError):
                error = p.SourceError("request_failed", "校园卡消费查询连接失败或超时。")
                break
            pages_read += 1
            total_pages = total if total is not None else total_pages
            items.extend(rows)
            next_page = number + 1 if rows and (total_pages is None or number < total_pages) else None
            if next_page is None:
                break
        if error and not pages_read:
            raise error
        if not error or error.status != "login_required":
            credentials.reset_attempt(root, attempt_file=ATTEMPT)
        result = Result(status="ok" if items else "empty", message="已读取校园卡流水。" if items else "所查页没有交易记录。",
                        fetched_at=datetime.now(p.TZ), start_day=start, end_day=end, page=request.page,
                        pages_read=pages_read, total_pages=total_pages, has_more=next_page is not None,
                        next_page=next_page, items=sorted(items, key=lambda item: item.occurred_at, reverse=True))
        if error:
            result.status = "partial"
            result.message = f"仅返回已读页。第 {next_page} 页失败：{error}"
            result.page_error = error.status
        return result
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (browser.BrowserError, TimeoutError, OSError):
        return Result(status="request_failed", message="校园卡消费查询连接失败或超时。")


async def query(request):
    return await query_using(request, read, Result)


async def query_using(request, reader, result_model, *, default_days=30):
    try:
        range_for(request, datetime.now(p.TZ).date(), default_days=default_days)
        shared = await live.relay(browser.state_dir(), request, result_model)
        if shared is not None:
            return shared
        with browser.profile_lock() as root:
            if not (root / "chromium").exists():
                raise browser.login_required()
            _seed_campus_session(root)
            result = await campus_session.read(root, request, reader, start_direct=True)
            if result.status in {"ok", "empty", "partial"}:
                _persist_ecard_session(root)
            return result
    except p.SourceError as error:
        return result_model(status=error.status, message=str(error))
    except (browser.BrowserError, TimeoutError, OSError):
        return result_model(status="request_failed", message="校园卡消费查询连接失败或超时。")
