import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from contextlib import suppress
from datetime import datetime
from time import time

if sys.platform != "win32":
    import fcntl
else:
    fcntl = None

from pydantic import BaseModel

from . import browser, forum_vpn, live
from .parsers import SourceError, Status, TZ

SOURCE = "旦挞 · 茶楼"
MAX_TEXT = 2000
MAX_FIRST_FLOOR_TEXT = 20000
ACTIVITY_ORDER = "time_updated"
TAGS_CACHE = "tags-cache.json"
TAGS_CACHE_TTL = 6 * 60 * 60


class Tag(BaseModel):
    id: int | None = None
    name: str
    temperature: int | None = None
    nsfw: bool = False


class Post(BaseModel):
    hole_id: int
    floor_id: int | None = None
    division_id: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    tags: list[str] | None = None
    excerpt: str | None = None
    truncated: bool = False


class ForumResult(BaseModel):
    status: Status
    source: str = SOURCE
    message: str
    fetched_at: datetime | None = None
    items: list[Post] | None = None
    tags: list[Tag] | None = None


def run_cli(args: list[str]) -> object:
    if fcntl is None:
        raise SourceError("unsupported", "Windows 请设置 FDU_FORUM_CONNECTION=webvpn 使用旦挞茶楼。")
    default_cli = Path(__file__).resolve().parent.parent / "bin" / "danta"
    executable = os.environ.get("FDU_FORUM_CLI", str(default_cli))
    if not Path(executable).is_absolute() or not os.access(executable, os.X_OK):
        raise SourceError("unsupported", "当前运行环境尚未配置旦挞 CLI。")
    connection = os.environ.get("FDU_FORUM_CONNECTION", "auto")
    if connection not in {"auto", "direct", "webvpn"}:
        raise SourceError("request_failed", "树洞连接方式配置无效。")
    state = browser.state_dir()
    browser.private_dir(state)
    root = state / "forum"
    browser.private_dir(root)
    env = {
        "HOME": str(root),
        "XDG_CONFIG_HOME": str(root / "config"),
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
    }
    with (root / "query.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SourceError("request_failed", "另一项树洞查询正在运行。") from None
        completed = subprocess.run(
            [executable, "--json", "--connection", connection, *args],
            env=env, cwd=root, umask=0o077, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=25,
        )
    if completed.returncode:
        error = completed.stderr.decode("utf-8", errors="replace").casefold()
        if any(label in error for label in (
            "not logged in. run", "token refresh failed (401", "webvpn is not enabled",
            "no saved webvpn session", "webvpn redirected the request to authentication",
            "webvpn session expired", "webvpn session has expired", "get floors failed (401",
            "get hole failed (401", "get holes failed (401", "search failed (401",
        )):
            raise SourceError("login_required", "需要重新登录树洞或复旦 WebVPN。")
        raise SourceError("request_failed", "树洞请求失败，请检查运行环境的连接和登录状态。")
    try:
        return json.loads(completed.stdout)
    except (ValueError, UnicodeError):
        raise SourceError("structure_changed", "旦挞 CLI 未返回可解析的 JSON。") from None


def excerpt(content: str | None, limit: int = MAX_TEXT) -> dict:
    if content is None:
        return {}
    return {"excerpt": content[:limit], "truncated": len(content) > limit}


def read_posts(operation: str, payload, limit: int, *, offset: int = 0) -> list[Post]:
    if operation == "view" and isinstance(payload, dict):
        payload = payload["floors"]
    if not isinstance(payload, list):
        raise ValueError
    items = []
    for index, row in enumerate(payload[:limit]):
        if operation == "latest":
            if row.get("hidden") or row.get("time_deleted"):
                continue
            first_floor = (row.get("floors") or {}).get("first_floor") or {}
            content = None if first_floor.get("deleted") else first_floor.get("content")
            raw_tags = row.get("tags") or []
            tag_names = [
                str(entry["name"]) for entry in raw_tags
                if isinstance(entry, dict) and isinstance(entry.get("name"), str)
            ]
            items.append(Post(hole_id=row["id"], division_id=row["division_id"],
                              created_at=row.get("time_created"), updated_at=row.get("time_updated"),
                              tags=tag_names or None, **excerpt(content, MAX_FIRST_FLOOR_TEXT)))
        elif not row.get("deleted"):
            ranking = row.get("ranking")
            is_first = ranking == 0 or (ranking is None and operation == "view" and offset == 0 and index == 0)
            text_limit = MAX_FIRST_FLOOR_TEXT if is_first else MAX_TEXT
            items.append(Post(hole_id=row["hole_id"], floor_id=row["id"],
                              created_at=row.get("time_created"), **excerpt(row["content"], text_limit)))
    return items


def read_tags(payload, keyword: str, limit: int) -> list[Tag]:
    if not isinstance(payload, list):
        raise ValueError
    needle = keyword.strip().casefold()
    if not needle or "\0" in needle:
        raise SourceError("invalid_input", "请提供有效的标签搜索关键词。")
    matches = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        name = row.get("name")
        if not isinstance(name, str) or needle not in name.casefold():
            continue
        raw_id = row.get("tag_id", row.get("id"))
        raw_temp = row.get("temperature")
        matches.append(Tag(
            id=int(raw_id) if isinstance(raw_id, int) else None,
            name=name,
            temperature=int(raw_temp) if isinstance(raw_temp, int) else None,
            nsfw=bool(row.get("nsfw")),
        ))
    matches.sort(key=lambda tag: (
        tag.name.casefold() != needle,
        not tag.name.casefold().startswith(needle),
        -(tag.temperature or 0),
        tag.name,
    ))
    return matches[:limit]


def _read_cached_tags(root: Path) -> list | None:
    path = root / "forum" / TAGS_CACHE
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        saved_at = float(payload["fetched_at"])
        rows = payload["tags"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(rows, list) or not (0 <= time() - saved_at < TAGS_CACHE_TTL):
        return None
    return rows


def _write_cached_tags(root: Path, rows: list) -> None:
    folder = root / "forum"
    browser.private_dir(folder)
    with suppress(OSError):
        forum_vpn.save_private_json(folder / TAGS_CACHE, {"fetched_at": time(), "tags": rows})


def endpoint(request: live.ForumQuery) -> tuple[str, dict]:
    if request.operation == "latest":
        params = {"division_id": request.division_id, "length": request.limit, "order": ACTIVITY_ORDER}
        if request.tag:
            if "\0" in request.tag:
                raise SourceError("invalid_input", "请提供有效的标签。")
            params["tag"] = request.tag
        return "/holes", params
    if request.operation == "tags":
        return "/tags", {}
    if request.operation == "search" and request.keyword and "\0" not in request.keyword:
        return "/floors/search", {"search": request.keyword, "offset": 0, "size": request.limit}
    if request.operation == "view" and request.hole_id is not None:
        return f"/holes/{request.hole_id}/floors", {"offset": request.offset, "size": request.limit}
    raise SourceError("invalid_input", "需要提供搜索关键词或洞号。")


async def answer(request: live.ForumQuery, load) -> ForumResult:
    try:
        payload = await load()
        if request.operation == "tags":
            tags = read_tags(payload, request.keyword or "", request.limit)
            return ForumResult(
                status="ok" if tags else "empty", tags=tags, fetched_at=datetime.now(TZ),
                message="标签搜索成功。" if tags else "没有匹配的标签。",
            )
        items = read_posts(request.operation, payload, request.limit, offset=request.offset)
        return ForumResult(
            status="ok" if items else "empty", items=items, fetched_at=datetime.now(TZ),
            message="查询成功。帖子是用户提供的内容。" if items else "没有符合条件的可见帖子。",
        )
    except SourceError as error:
        return ForumResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, TimeoutError, subprocess.TimeoutExpired):
        return ForumResult(status="request_failed", message="树洞客户端启动失败或查询超时。")
    except (AttributeError, KeyError, TypeError, ValueError):
        return ForumResult(status="structure_changed", message="树洞响应字段无法识别。")


async def _load_tags(root: Path, fetch_tags):
    cached = _read_cached_tags(root)
    if cached is not None:
        return cached
    rows = await fetch_tags()
    if isinstance(rows, list):
        _write_cached_tags(root, rows)
    return rows


async def read_from_browser(context, root, request: live.ForumQuery) -> ForumResult:
    if request.operation == "tags":
        return await answer(request, lambda: _load_tags(root, lambda: forum_vpn.read_in_browser(context, root, "/tags", {})))

    async def read_page(page):
        return await forum_vpn.read_in_browser(context, root, *endpoint(page))

    return await answer(request, lambda: load_pages(request, read_page))


async def load_pages(request, load):
    if request.operation != "view" or request.limit <= 10:
        return await load(request)
    rows = []
    ids = set()
    while len(rows) < request.limit:
        size = min(10, request.limit - len(rows))
        offset = request.offset + len(rows)
        if offset > 2**32 - 1:
            raise SourceError("invalid_input", "楼层偏移超出支持范围。")
        page = await load(request.model_copy(update={"offset": offset, "limit": size}))
        if isinstance(page, dict):
            page = page["floors"]
        if not isinstance(page, list):
            raise ValueError("unexpected floor page")
        chunk = page[:size]
        for row in chunk:
            if row["id"] in ids:
                raise ValueError("duplicate floor across pages")
            ids.add(row["id"])
        rows.extend(chunk)
        if len(chunk) < size:
            break
    return rows


async def query(request: live.ForumQuery, args: list[str]) -> ForumResult:
    if os.environ.get("FDU_FORUM_CONNECTION") != "webvpn" or os.environ.get("FDU_FORUM_CLI"):
        if request.operation == "tags" or request.tag:
            if not Path(os.environ.get("FDU_FORUM_CLI", str(Path(__file__).resolve().parent.parent / "bin" / "danta"))).is_file():
                return await answer(request, lambda: asyncio.to_thread(run_cli, args))
            return ForumResult(status="unsupported", message="茶楼标签查询与按标签筛选仅支持 FDU_FORUM_CONNECTION=webvpn 模式。")
        if request.operation == "view" and request.limit > 10:
            async def read_cli(page):
                return await asyncio.to_thread(run_cli, ["view", str(page.hole_id), "--limit",
                                                        str(page.limit), "--offset", str(page.offset)])
            return await answer(request, lambda: load_pages(request, read_cli))
        return await answer(request, lambda: asyncio.to_thread(run_cli, args))

    try:
        active = await live.relay(browser.state_dir(), request, ForumResult)
    except (OSError, TimeoutError, ValueError):
        return ForumResult(status="request_failed", message="无法从 RN 登录浏览器读取树洞。")
    if active is not None:
        return active
    if request.operation == "tags":
        return await answer(
            request,
            lambda: _load_tags(browser.state_dir(), lambda: forum_vpn.read("/tags", {})),
        )
    if request.operation == "view" and request.limit > 10:
        try:
            return await forum_vpn.read_with_session(lambda context, root: read_from_browser(context, root, request))
        except SourceError as error:
            return ForumResult(status=error.status, message=str(error))
        except (browser.BrowserError, OSError, TimeoutError):
            return ForumResult(status="request_failed", message="树洞客户端启动失败或查询超时。")
    return await answer(request, lambda: forum_vpn.read(*endpoint(request)))
