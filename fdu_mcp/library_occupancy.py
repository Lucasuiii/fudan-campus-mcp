"""Read-only Fudan library real-time occupancy (no login required)."""
import json
from datetime import datetime

import httpx
from pydantic import BaseModel

from . import http_session, parsers as p

OCCUPANCY_URL = "https://mlibrary.fudan.edu.cn/api/common/h5/getspaceseat"


class LibraryHall(BaseModel):
    name: str
    inside: int | None = None
    remaining: int | None = None
    capacity: int | None = None
    open_time: str | None = None


class Result(BaseModel):
    status: p.Status
    message: str
    source: str = OCCUPANCY_URL
    fetched_at: datetime | None = None
    halls: list[LibraryHall] | None = None


def _nonneg_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def parse_occupancy(body: str) -> list[LibraryHall]:
    try:
        data = json.loads(body)
    except ValueError:
        raise p.changed("图书馆实时人数接口返回无法解析的 JSON。") from None
    if not isinstance(data, dict) or str(data.get("code")) != "1" or not isinstance(data.get("data"), list):
        raise p.SourceError("request_failed", "图书馆实时人数接口暂时不可用。")
    halls: list[LibraryHall] = []
    for row in data["data"]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("campusName") or "").strip()
        if not name:
            continue
        inside = _nonneg_int(row.get("inNum"))
        remaining = _nonneg_int(row.get("canInNumb"))
        cap = (inside + remaining) if (inside is not None and remaining is not None) else None
        open_time = str(row.get("libraryOpenTime") or "").strip() or None
        halls.append(LibraryHall(name=name, inside=inside, remaining=remaining, capacity=cap, open_time=open_time))
    return halls


async def query(keyword: str | None = None) -> Result:
    if keyword is not None and not keyword.strip():
        return Result(status="invalid_input", message="请提供非空的馆区关键词。")
    try:
        async with http_session.direct_client(scope="library-occupancy", timeout=12.0,
                                              follow_redirects=False) as client:
            resp = await client.post(OCCUPANCY_URL)
        if resp.status_code >= 400:
            return Result(status="request_failed", message=f"图书馆人数接口返回 HTTP {resp.status_code}。")
        halls = parse_occupancy(resp.text)
        if keyword and keyword.strip():
            kw = keyword.strip()
            halls = [h for h in halls if kw in h.name]
        return Result(
            status="ok" if halls else "empty",
            message="已读取复旦各图书馆实时在馆人数。" if halls else "未匹配到指定馆区的在馆人数记录。",
            fetched_at=datetime.now(p.TZ),
            halls=halls,
        )
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (httpx.HTTPError, OSError, ValueError):
        return Result(status="request_failed", message="图书馆实时人数查询连接失败或超时。")
