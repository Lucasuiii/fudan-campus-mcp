"""Read-only dorm electricity balance, recharge history, and usage records."""
import asyncio
import html
import json
import re
from contextlib import suppress
from datetime import datetime
from typing import Literal
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from pydantic import BaseModel

from . import browser, campus_session, canteen, canteen_uis, credentials, live, parsers as p

ZLAPP_BASE = "https://zlapp.fudan.edu.cn"
ZLAPP_SSO = f"{ZLAPP_BASE}/a_fudanzlapp/api/sso/index?sso=1"
ZLAPP_INFO = f"{ZLAPP_BASE}/fudanelec/wap/default/info"
ZLAPP_HIS = f"{ZLAPP_BASE}/fudanelec/wap/default/his"
MY_ELECTRICITY = "https://my.fudan.edu.cn/data_tables/ykt_xszsqyydqk.json"
ZLAPP_ATTEMPT = "zlapp-login.pending"
ZLAPP_CAS = canteen_uis.UIS + "/idp/authCenter/authenticate?" + urlencode({"service": ZLAPP_SSO})
ZLAPP_CALLBACK = re.compile(re.escape(ZLAPP_SSO.split("?")[0]) + r"""\?[^\s"'<>]+""")


class ElectricityStatus(BaseModel):
    campus: str | None = None
    building: str | None = None
    room: str | None = None
    surplus_kwh: float | None = None
    used_kwh: float | None = None
    total_kwh: float | None = None
    updated_at: str | None = None


class RechargeRecord(BaseModel):
    time: str
    amount_cny: float | None = None
    room: str | None = None
    campus: str | None = None


class UsageRecord(BaseModel):
    date: str
    dorm: str | None = None
    kwh: float | None = None


class Result(BaseModel):
    status: p.Status | Literal["partial"]
    message: str
    source: str = "复旦宿舍用电（zlapp + my.fudan）"
    fetched_at: datetime | None = None
    electricity: ElectricityStatus | None = None
    recharges: list[RechargeRecord] | None = None
    usage_records: list[UsageRecord] | None = None
    warnings: list[str] | None = None


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned and re.fullmatch(r"-?\d+(?:\.\d+)?", cleaned):
            return float(cleaned)
    return None


def _text(value) -> str | None:
    if isinstance(value, str):
        cleaned = " ".join(value.split())
        return cleaned or None
    return None


def parse_zlapp_info(body: str) -> ElectricityStatus:
    try:
        payload = json.loads(body)
    except ValueError:
        raise p.changed("zlapp 宿舍电量响应格式无法解析。") from None
    if not isinstance(payload, dict):
        raise p.changed("zlapp 宿舍电量响应格式异常。")
    if payload.get("e") != 0 or not isinstance(payload.get("d"), dict):
        msg = _text(payload.get("m")) or "未返回宿舍电量信息（可能尚未绑定宿舍）。"
        raise p.SourceError("empty", msg)
    d = payload["d"]
    surplus = _num(d.get("fj_surplus"))
    if surplus is None:
        raise p.changed("zlapp 电量响应缺少剩余电量字段。")
    return ElectricityStatus(
        campus=_text(d.get("xq")),
        building=_text(d.get("ssmc")),
        room=_text(d.get("fjmc")),
        surplus_kwh=surplus,
        used_kwh=_num(d.get("fj_used")),
        total_kwh=_num(d.get("fj_all")),
        updated_at=_text(d.get("fj_update_time")),
    )


def parse_zlapp_recharges(body: str, limit: int) -> list[RechargeRecord]:
    try:
        payload = json.loads(body)
    except ValueError:
        raise p.changed("zlapp 电费充值记录格式无法解析。") from None
    if not isinstance(payload, dict) or payload.get("e") != 0:
        return []
    raw = payload.get("d")
    items: list[dict] = []
    if isinstance(raw, list):
        items = [x for x in raw if isinstance(x, dict)]
    elif isinstance(raw, dict):
        for key in sorted(raw.keys(), key=lambda k: int(k) if str(k).isdigit() else 999999):
            val = raw[key]
            if isinstance(val, dict):
                items.append(val)
    records: list[RechargeRecord] = []
    for item in items[:limit]:
        when = _text(item.get("JYSJ")) or _text(item.get("time")) or ""
        records.append(RechargeRecord(
            time=when,
            amount_cny=_num(item.get("money")),
            room=_text(item.get("room")),
            campus=_text(item.get("xq")),
        ))
    return records


def parse_my_usage(body: str, limit: int) -> list[UsageRecord]:
    try:
        payload = json.loads(body)
    except ValueError:
        raise p.changed("my.fudan 宿舍用电记录格式无法解析。") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise p.changed("my.fudan 宿舍用电记录缺少 data 列表。")
    records: list[UsageRecord] = []
    for row in payload["data"][:limit]:
        if not isinstance(row, list) or len(row) < 3:
            continue
        if len(row) >= 6:
            dorm_parts = [_text(str(x)) for x in row[:4] if x is not None]
            dorm = " ".join(part for part in dorm_parts if part) or None
            raw_day = _text(str(row[4])) or ""
            day = raw_day[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", raw_day) else raw_day
            kwh = _num(row[5])
        else:
            day = _text(str(row[0])) or ""
            dorm = _text(str(row[1]))
            kwh = _num(row[2])
        records.append(UsageRecord(date=day, dorm=dorm, kwh=kwh))
    return records


def _is_zlapp_json(status: int, text: str) -> bool:
    if status != 200:
        return False
    stripped = text.lstrip()
    if not stripped.startswith("{"):
        return False
    with suppress(ValueError):
        data = json.loads(stripped)
        return isinstance(data, dict) and "e" in data
    return False


async def zlapp_response(response):
    try:
        text = await response.text()
        if _is_zlapp_json(response.status, text):
            return text
        if 300 <= response.status < 400 or response.status == 401 or browser.auth_html(text):
            raise campus_session.BrowserNeeded()
        browser.check_status(response.url, response.status)
        raise p.changed("校区服务接口没有返回预期的数据。")
    finally:
        await response.dispose()


def _zlapp_callback(document):
    for url in ZLAPP_CALLBACK.findall(html.unescape(document)):
        parts = browser.https_parts(url)
        values = parse_qs(parts.query)
        if (parts.hostname == "zlapp.fudan.edu.cn" and parts.path == "/a_fudanzlapp/api/sso/index"
                and values.get("sso") == ["1"] and len(values.get("ticket", [])) == 1):
            return url
    raise p.changed("复旦 UIS 未返回校区服务的官方回跳。")


async def authenticate_zlapp_http(client, root, *, attempt_file=ZLAPP_ATTEMPT):
    marker = root / attempt_file
    if marker.exists():
        return None
    payload = await asyncio.to_thread(credentials.read_credential, root)
    if payload is None:
        return None
    response = await client.get(ZLAPP_CAS, timeout=8000, max_redirects=0)
    try:
        target = response.headers.get("location")
        if not 300 <= response.status < 400 or not target:
            return None
        parts = browser.https_parts(urljoin(ZLAPP_CAS, target))
        fragment, _, query = parts.fragment.partition("?")
        fields = parse_qs("&".join((parts.query, query)))
        keys = fields.get("lck", [])
        if (parts.netloc != "id.fudan.edu.cn" or parts.path != "/ac/" or fragment != "/index"
                or fields.get("entityId") != [ZLAPP_BASE] or len(keys) != 1 or not 0 < len(keys[0]) <= 4096):
            return None
        account = credentials.Credential(**json.loads(payload))
    finally:
        await response.dispose()
    try:
        url = await canteen_uis._authenticate(
            client, {"entityId": ZLAPP_BASE, "lck": keys[0]}, root, attempt_file,
            (account, None), resolve_callback=_zlapp_callback,
        )
    except p.SourceError:
        if marker.exists():
            raise
        return None

    for _ in range(5):
        response = await client.get(url, timeout=8000, max_redirects=0)
        try:
            target = response.headers.get("location")
            if response.status == 200 or (300 <= response.status < 400 and not target):
                # ZLAPP can set the session cookie on the first hop and end the next
                # hop with a 302 without Location. Verify access at the fixed data URL.
                break
            if not 300 <= response.status < 400:
                raise browser.login_required()
            url = urljoin(url, target)
            if browser.https_parts(url).hostname != "zlapp.fudan.edu.cn":
                raise browser.login_required()
        finally:
            await response.dispose()
    else:
        raise browser.login_required()

    response = await client.get(ZLAPP_INFO, timeout=8000, max_redirects=0)
    try:
        info = await zlapp_response(response)
    except campus_session.BrowserNeeded:
        raise browser.login_required() from None
    credentials.reset_attempt(root, attempt_file=attempt_file)
    return info


async def _restore_zlapp_session(context, root):
    page = await context.new_page()
    try:
        await page.goto(ZLAPP_CAS, wait_until="domcontentloaded", timeout=20000)
        submitted = False
        loop = asyncio.get_running_loop()
        until = loop.time() + 26
        while loop.time() < until:
            url = page.url
            parts = urlsplit(url)
            if parts.hostname == "zlapp.fudan.edu.cn" and "/uc/wap/login" not in parts.path:
                probe = await context.request.get(ZLAPP_INFO, timeout=10000, max_redirects=0)
                try:
                    text = await probe.text()
                    if _is_zlapp_json(probe.status, text):
                        credentials.reset_attempt(root, attempt_file=ZLAPP_ATTEMPT)
                        return text
                finally:
                    await probe.dispose()
            if credentials.uis_sign_in(url) and not submitted:
                if await page.locator(credentials.VERIFY_SELECTOR).count():
                    raise browser.login_required()
                if await page.locator(credentials.ACCOUNT_SELECTOR).count():
                    if (root / ZLAPP_ATTEMPT).exists():
                        raise browser.login_required()
                    submitted = await credentials.submit_password(page, root, keyboard=True, attempt_file=ZLAPP_ATTEMPT)
                    if not submitted:
                        raise browser.login_required()
            await asyncio.sleep(0.35)
        raise browser.login_required()
    finally:
        with suppress(browser.BrowserError):
            await page.close()


async def zlapp_info(context, root, *, api_only=False):
    try:
        response = await context.request.get(ZLAPP_INFO, timeout=12000, max_redirects=0)
        return await zlapp_response(response)
    except campus_session.BrowserNeeded:
        if api_only:
            data = await authenticate_zlapp_http(context.request, root)
            if data is None:
                raise
            return data
    return await _restore_zlapp_session(context, root)


async def ensure_my_fudan_session(context, root, *, api_only=False):
    if api_only:
        if await canteen_uis.authenticate_http(context.request, root, canteen.ATTEMPT):
            return
        raise campus_session.BrowserNeeded()
    # A 200 from the portal homepage alone does not establish access to the data APIs.
    probe = await canteen.read(context, root, live.CanteenQuery(source="canteen", campus=None))
    if probe.status not in {"ok", "empty"}:
        raise p.SourceError(probe.status, probe.message)


async def _request_my_usage(context, limit: int) -> list[UsageRecord]:
    form = {
        "draw": "1",
        "columns[0][data]": "0", "columns[0][name]": "",
        "columns[0][searchable]": "true", "columns[0][orderable]": "false",
        "columns[0][search][value]": "", "columns[0][search][regex]": "false",
        "columns[1][data]": "1", "columns[1][name]": "",
        "columns[1][searchable]": "true", "columns[1][orderable]": "false",
        "columns[1][search][value]": "", "columns[1][search][regex]": "false",
        "columns[2][data]": "2", "columns[2][name]": "",
        "columns[2][searchable]": "true", "columns[2][orderable]": "false",
        "columns[2][search][value]": "", "columns[2][search][regex]": "false",
        "start": "0",
        "length": str(limit),
        "search[value]": "",
        "search[regex]": "false",
    }

    resp = await context.request.post(
        MY_ELECTRICITY,
        form=form,
        timeout=12000,
        max_redirects=0,
        headers={"Referer": "https://my.fudan.edu.cn/", "X-Requested-With": "XMLHttpRequest"},
    )
    try:
        if 300 <= resp.status < 400 or resp.status == 401:
            raise canteen_uis.login_required()
        if not 200 <= resp.status < 300:
            raise p.SourceError("request_failed", f"my.fudan 用电记录返回 HTTP {resp.status}。")
        text = await resp.text()
        if text.lstrip().startswith("<") and browser.auth_html(text):
            raise canteen_uis.login_required()
        return parse_my_usage(text, limit)
    finally:
        await resp.dispose()


async def _fetch_my_usage(context, root, limit: int, *, api_only=False, first_read=None) -> list[UsageRecord]:
    try:
        if first_read is not None:
            return await first_read
        return await _request_my_usage(context, limit)
    except p.SourceError as error:
        if error.status != "login_required":
            raise
    await ensure_my_fudan_session(context, root, api_only=api_only)
    result = await _request_my_usage(context, limit)
    credentials.reset_attempt(root, attempt_file=canteen.ATTEMPT)
    return result


async def read(context, root, request: live.ElectricityQuery, *, api_only=False) -> Result:
    # Overlap only the independent reads. If either session needs renewal,
    # the normal sequence below still performs the two UIS flows serially.
    first_read = (
        asyncio.create_task(_request_my_usage(context, request.records_limit))
        if api_only and request.records_limit > 0 else None
    )
    try:
        return await _read_sources(context, root, request, api_only=api_only, first_read=first_read)
    finally:
        if first_read is not None:
            if not first_read.done():
                first_read.cancel()
            await asyncio.gather(first_read, return_exceptions=True)


async def _read_sources(context, root, request, *, api_only, first_read):
    electricity: ElectricityStatus | None = None
    recharges: list[RechargeRecord] | None = None
    usage: list[UsageRecord] | None = None
    warnings: list[str] = []
    login_errors = 0

    # 1. zlapp: surplus kWh + recharge history
    try:
        electricity = parse_zlapp_info(await zlapp_info(context, root, api_only=api_only))

        if request.recharge_limit > 0:
            his_resp = await context.request.get(ZLAPP_HIS, timeout=12000, max_redirects=0)
            try:
                his_text = await his_resp.text()
                if _is_zlapp_json(his_resp.status, his_text):
                    recharges = parse_zlapp_recharges(his_text, request.recharge_limit)
            finally:
                await his_resp.dispose()
    except p.SourceError as error:
        if error.status == "login_required":
            login_errors += 1
        warnings.append(f"实时剩余电量（zlapp）：{error}")
    except (browser.BrowserError, OSError, ValueError):
        warnings.append("实时剩余电量（zlapp）：连接失败或超时。")

    # 2. my.fudan: daily usage records
    if request.records_limit > 0:
        try:
            usage = await _fetch_my_usage(
                context, root, request.records_limit, api_only=api_only, first_read=first_read,
            )
        except p.SourceError as error:
            if error.status == "login_required":
                login_errors += 1
            warnings.append(f"近期用电记录（my.fudan）：{error}")
        except (browser.BrowserError, OSError, ValueError):
            warnings.append("近期用电记录（my.fudan）：连接失败或超时。")

    has_any = electricity is not None or bool(usage) or bool(recharges)
    if has_any:
        status: p.Status | Literal["partial"] = "partial" if warnings else "ok"
        msg = "已读取宿舍电量与用电记录。" if not warnings else "已读取部分宿舍用电数据，其余来源见 warnings。"
        return Result(
            status=status, message=msg, fetched_at=datetime.now(p.TZ),
            electricity=electricity, recharges=recharges, usage_records=usage,
            warnings=warnings or None,
        )
    if login_errors:
        return Result(status="login_required", message="；".join(warnings) or "需要登录复旦 UIS。")
    return Result(status="request_failed", message="；".join(warnings) or "宿舍用电查询失败。")


async def query(request: live.ElectricityQuery) -> Result:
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
        return Result(status="request_failed", message="宿舍用电查询连接失败或超时。")
