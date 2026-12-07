"""Read-only Fudan inter-campus shuttle bus schedule from zlapp.fudan.edu.cn."""
import json
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from . import browser, campus_session, electricity, live, parsers as p

BUS_URL = "https://zlapp.fudan.edu.cn/fudanbus/wap/default/lists"
TIME_RE = re.compile(r"^(\d{1,2})[.:：](\d{2})$")


class BusTrip(BaseModel):
    from_campus: str
    to_campus: str
    depart_at: str


class Result(BaseModel):
    status: p.Status
    message: str
    source: str = BUS_URL
    fetched_at: datetime | None = None
    schedule_type: Literal["workday", "holiday"] | None = None
    from_campus: str | None = None
    to_campus: str | None = None
    trips: list[BusTrip] | None = None


def _norm_campus(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().removesuffix("校区").strip()
    return cleaned or None


def _hhmm(value) -> str | None:
    if value is None:
        return None
    match = TIME_RE.fullmatch(str(value).strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return f"{hour:02d}:{minute:02d}"
    return None


def parse_bus_schedule(body: str) -> list[BusTrip]:
    try:
        data = json.loads(body)
    except ValueError:
        raise p.changed("校车时刻表响应无法解析。") from None
    if not isinstance(data, dict) or data.get("e") != 0:
        msg = data.get("m") if isinstance(data, dict) and isinstance(data.get("m"), str) else None
        raise p.SourceError("request_failed", f"校车系统：{msg}" if msg else "校车系统未返回时刻表。")
    d = data.get("d")
    routes = d.get("data") if isinstance(d, dict) else None
    if not isinstance(routes, list):
        raise p.changed("校车时刻表缺少线路列表。")
    seen: set[tuple[str, str, str]] = set()
    trips: list[BusTrip] = []
    for route in routes:
        if not isinstance(route, dict) or not isinstance(route.get("lists"), list):
            continue
        for raw in route["lists"]:
            if not isinstance(raw, dict):
                continue
            start_c = _norm_campus(raw.get("start"))
            end_c = _norm_campus(raw.get("end"))
            if not start_c or not end_c:
                continue
            st = _hhmm(raw.get("stime"))
            et = _hhmm(raw.get("etime"))
            if st and (start_c, end_c, st) not in seen:
                seen.add((start_c, end_c, st))
                trips.append(BusTrip(from_campus=start_c, to_campus=end_c, depart_at=st))
            if et and (end_c, start_c, et) not in seen:
                seen.add((end_c, start_c, et))
                trips.append(BusTrip(from_campus=end_c, to_campus=start_c, depart_at=et))
    trips.sort(key=lambda t: (t.depart_at, t.from_campus, t.to_campus))
    return trips


def filter_trips(
    trips: list[BusTrip],
    from_campus: str | None = None,
    to_campus: str | None = None,
    after_time: str | None = None,
) -> list[BusTrip]:
    fc = _norm_campus(from_campus)
    tc = _norm_campus(to_campus)
    out = []
    for trip in trips:
        if fc and fc not in trip.from_campus:
            continue
        if tc and tc not in trip.to_campus:
            continue
        if after_time and trip.depart_at < after_time:
            continue
        out.append(trip)
    return out


async def read(context, root, request: live.BusQuery, *, api_only=False) -> Result:
    try:
        is_holiday = request.holiday
        if is_holiday is None:
            is_holiday = datetime.now(p.TZ).weekday() >= 5
        schedule_type: Literal["workday", "holiday"] = "holiday" if is_holiday else "workday"

        async def fetch():
            response = await context.request.post(
                BUS_URL, form={"holiday": "1" if is_holiday else "0"},
                timeout=12000, max_redirects=0,
            )
            return await electricity.zlapp_response(response)

        try:
            text = await fetch()
        except campus_session.BrowserNeeded:
            if api_only:
                if await electricity.authenticate_zlapp_http(context.request, root) is None:
                    raise
            else:
                await electricity._restore_zlapp_session(context, root)
            try:
                text = await fetch()
            except campus_session.BrowserNeeded:
                raise browser.login_required() from None
        trips = parse_bus_schedule(text)

        filtered = filter_trips(trips, request.from_campus, request.to_campus, request.after_time)
        return Result(
            status="ok" if filtered else "empty",
            message=f"已读取校车时刻表（{'双休/节假日' if is_holiday else '工作日'}，共 {len(filtered)} 班）。"
            if filtered else "该筛选条件下没有匹配的校车班次。",
            fetched_at=datetime.now(p.TZ),
            schedule_type=schedule_type,
            from_campus=_norm_campus(request.from_campus),
            to_campus=_norm_campus(request.to_campus),
            trips=filtered,
        )
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return Result(status="request_failed", message="校车时刻表查询连接失败或超时。")


async def query(request: live.BusQuery) -> Result:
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
        return Result(status="request_failed", message="校车时刻表查询连接失败或超时。")
