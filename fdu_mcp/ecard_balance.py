"""Read-only campus card balance & profile from my.fudan.edu.cn."""
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel

from . import browser, campus_session, canteen, canteen_uis, credentials, electricity, live, parsers as p

CARD_INFO_URL = "https://my.fudan.edu.cn/data_tables/ykt_xx.json"
MONEY_RE = re.compile(r"[-+]?\d+(?:\.\d{1,2})?")


class Result(BaseModel):
    status: p.Status
    message: str
    source: str = CARD_INFO_URL
    fetched_at: datetime | None = None
    card_no: str | None = None
    holder_name: str | None = None
    card_status: str | None = None
    campuses: str | None = None
    expire_date: str | None = None
    balance_cny: Decimal | None = None


def _clean(value) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(str(value).split())
    return cleaned or None


def parse_card_info(body: str) -> Result:
    try:
        payload = json.loads(body)
    except ValueError:
        raise p.changed("一卡通余额响应格式无法解析。") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise p.changed("一卡通余额响应缺少 data 列表。")
    rows = payload["data"]
    if not rows:
        return Result(status="empty", message="未查询到一卡通余额信息。", fetched_at=datetime.now(p.TZ))
    row = rows[0]
    if not isinstance(row, list) or len(row) < 6:
        raise p.changed("一卡通余额记录字段数与预期不符。")
    raw_bal = re.sub(r"[\s,，¥￥元]", "", str(row[5] or ""))
    balance = None
    match = MONEY_RE.search(raw_bal)
    if match:
        try:
            balance = Decimal(match.group(0))
        except InvalidOperation:
            balance = None
    return Result(
        status="ok",
        message="已读取校园一卡通实时余额。",
        fetched_at=datetime.now(p.TZ),
        card_no=_clean(row[0]),
        holder_name=_clean(row[1]),
        card_status=_clean(row[2]),
        campuses=_clean(row[3]),
        expire_date=_clean(row[4]),
        balance_cny=balance,
    )


async def read(context, root, _request: live.EcardBalanceQuery, *, api_only=False) -> Result:
    async def post_once():
        resp = await context.request.post(
            CARD_INFO_URL,
            timeout=12000,
            max_redirects=0,
            headers={"Referer": "https://my.fudan.edu.cn/", "X-Requested-With": "XMLHttpRequest"},
        )
        try:
            if 300 <= resp.status < 400 or resp.status == 401:
                raise canteen_uis.login_required()
            if not 200 <= resp.status < 300:
                raise p.SourceError("request_failed", f"一卡通余额查询返回 HTTP {resp.status}。")
            text = await resp.text()
            if text.lstrip().startswith("<") and browser.auth_html(text):
                raise canteen_uis.login_required()
            return parse_card_info(text)
        finally:
            await resp.dispose()

    try:
        return await post_once()
    except p.SourceError as error:
        if error.status != "login_required":
            return Result(status=error.status, message=str(error))
    try:
        await electricity.ensure_my_fudan_session(context, root, api_only=api_only)
        result = await post_once()
        credentials.reset_attempt(root, attempt_file=canteen.ATTEMPT)
        return result
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return Result(status="request_failed", message="一卡通余额查询连接失败或超时。")


async def query(request: live.EcardBalanceQuery) -> Result:
    try:
        shared = await live.relay(browser.state_dir(), request, Result)
        if shared is not None:
            return shared
        with browser.profile_lock() as root:
            if not (root / "chromium").exists():
                raise browser.login_required()
            return await campus_session.read(root, request, read, start_direct=True)
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return Result(status="request_failed", message="一卡通余额查询连接失败或超时。")
