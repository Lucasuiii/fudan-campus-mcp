"""Read-only Fudan eHall application catalog."""
import asyncio
import json
import re
from contextlib import suppress
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel

from . import browser, credentials, forum_vpn, live, parsers as p

EHALL_HOME = "https://ehall.fudan.edu.cn/"
EHALL_HOST = "ehall.fudan.edu.cn"
EHALL_ATTEMPT = "ehall-login.pending"
CACHE_FILE = "ehall-apps-cache.json"
CACHE_TTL = 6 * 60 * 60
NAV_JUNK = re.compile(
    r"^(首页|登录|退出|注销|帮助|更多|返回|全部|上一页|下一页|查看详情|个人中心|消息中心|待办|我的收藏|english|中文)$",
    re.I,
)
BAD_PATH = re.compile(r"(?:/login|/logout|\.(?:css|js|png|jpe?g|gif|svg|ico|woff2?))(?:\?|$)", re.I)


class EhallApp(BaseModel):
    id: str | None = None
    name: str
    category: str | None = None
    department: str | None = None
    url: str
    description: str | None = None


class AppsResult(BaseModel):
    status: p.Status
    message: str
    source: str = EHALL_HOME
    fetched_at: datetime | None = None
    total: int | None = None
    apps: list[EhallApp] | None = None


def _is_fudan_host(host: str | None) -> bool:
    if not host:
        return False
    h = host.lower()
    return h == "fudan.edu.cn" or h.endswith(".fudan.edu.cn")


def _str(value: Any) -> str | None:
    if isinstance(value, str):
        cleaned = " ".join(value.split())
        return cleaned or None
    return None


def resolve_fudan_url(raw: str | None, base: str) -> str | None:
    if not raw or raw.startswith("#") or raw.lower().startswith("javascript:"):
        return None
    try:
        full = urljoin(base, raw.strip())
        parts = urlsplit(full)
        if parts.scheme not in ("http", "https") or not _is_fudan_host(parts.hostname):
            return None
        if BAD_PATH.search(parts.path):
            return None
        return parts._replace(fragment="").geturl()
    except ValueError:
        return None


def _apps_from_json(data: Any, base: str, out: list[EhallApp], depth: int = 0) -> None:
    if data is None or depth > 5:
        return
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            name = (
                _str(item.get("name")) or _str(item.get("title")) or _str(item.get("serviceName"))
                or _str(item.get("appName")) or _str(item.get("fwmc")) or _str(item.get("displayName"))
            )
            raw_id = item.get("id") or item.get("wid") or item.get("appId") or item.get("serviceId")
            app_id = str(raw_id).strip() if isinstance(raw_id, (str, int)) and str(raw_id).strip() else None
            raw_url = (
                _str(item.get("url")) or _str(item.get("serviceUrl")) or _str(item.get("appUrl"))
                or _str(item.get("fwdz")) or _str(item.get("link")) or _str(item.get("pcUrl"))
                or _str(item.get("href"))
                or (f"https://ehall.fudan.edu.cn/appShow?appId={app_id}" if app_id and re.fullmatch(r"\d{4,}", app_id) else None)
            )
            url = resolve_fudan_url(raw_url, base)
            if name and url and 2 <= len(name) <= 60 and not NAV_JUNK.fullmatch(name):
                out.append(EhallApp(
                    id=app_id,
                    name=name,
                    category=_str(item.get("category")) or _str(item.get("categoryName")) or _str(item.get("typeName")) or _str(item.get("fwfl")),
                    department=_str(item.get("department")) or _str(item.get("departmentName")) or _str(item.get("deptName")) or _str(item.get("zgdw")),
                    url=url,
                    description=_str(item.get("description")) or _str(item.get("summary")) or _str(item.get("fwjj")),
                ))
            else:
                _apps_from_json(item, base, out, depth + 1)
        return
    if isinstance(data, dict):
        for val in data.values():
            _apps_from_json(val, base, out, depth + 1)


def _apps_from_html(html: str, base: str, out: list[EhallApp]) -> None:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select("script, style, noscript"):
        tag.decompose()
    for a in soup.select("a[href]"):
        url = resolve_fudan_url(a.get("href"), base)
        if not url or url == base:
            continue
        name = _str(a.get("title") or a.get_text(" ", strip=True))
        if not name or not (2 <= len(name) <= 45) or NAV_JUNK.fullmatch(name):
            continue
        out.append(EhallApp(name=name, url=url))


def extract_ehall_apps(html: str, url: str, api_responses: list[dict[str, Any]]) -> list[EhallApp]:
    raw: list[EhallApp] = []
    for res in api_responses:
        _apps_from_json(res.get("data"), url, raw)
    _apps_from_html(html, url, raw)
    by_url: dict[str, EhallApp] = {}
    for app in raw:
        prev = by_url.get(app.url)
        if prev is None or (not prev.department and app.department) or (not prev.category and app.category):
            by_url[app.url] = app
    return sorted(by_url.values(), key=lambda x: x.name)


def filter_ehall_apps(apps: list[EhallApp], keyword: str | None = None,
                      category: str | None = None, limit: int = 30) -> list[EhallApp]:
    words = [w for w in (keyword or "").strip().lower().split() if w]
    cat = (category or "").strip().lower()
    out = []
    for app in apps:
        if cat and cat not in (app.category or "").lower():
            continue
        if words:
            hay = f"{app.name} {app.category or ''} {app.department or ''} {app.description or ''}".lower()
            if not all(w in hay for w in words):
                continue
        out.append(app)
        if len(out) >= limit:
            break
    return out


def _is_catalog_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname == EHALL_HOST and parts.port in (None, 443)


async def _inspect_catalog(context, root) -> tuple[str, str, list[dict[str, Any]]]:
    page = await context.new_page()
    api_responses: list[dict[str, Any]] = []

    async def on_response(response):
        if len(api_responses) >= 25:
            return
        try:
            if response.request.method != "GET" or response.status != 200:
                return
            ctype = (response.headers.get("content-type") or "").lower()
            if "json" not in ctype:
                return
            if not _is_catalog_url(response.url):
                return
            text = await response.text()
            if len(text) <= 300_000:
                data = json.loads(text)
                api_responses.append({"url": response.url, "data": data})
        except Exception:
            pass

    page.on("response", lambda resp: asyncio.create_task(on_response(resp)))
    try:
        await page.goto(EHALL_HOME, wait_until="domcontentloaded", timeout=25000)
        submitted = False
        loop = asyncio.get_running_loop()
        auth_until = loop.time() + 24
        while loop.time() < auth_until:
            cur_url = page.url
            if not browser.auth_url(cur_url):
                credentials.reset_attempt(root, attempt_file=EHALL_ATTEMPT)
                break
            if credentials.uis_sign_in(cur_url) and not submitted:
                if await page.locator(credentials.VERIFY_SELECTOR).count():
                    raise browser.login_required()
                if await page.locator(credentials.ACCOUNT_SELECTOR).count():
                    if (root / EHALL_ATTEMPT).exists():
                        raise browser.login_required()
                    submitted = await credentials.submit_password(
                        page, root, keyboard=True, attempt_file=EHALL_ATTEMPT,
                    )
                    if not submitted:
                        raise browser.login_required()
            await asyncio.sleep(0.4)
        else:
            if browser.auth_url(page.url):
                raise browser.login_required()

        with suppress(browser.BrowserError):
            await page.wait_for_load_state("networkidle", timeout=3500)
        final_url = page.url
        if browser.auth_url(final_url):
            raise browser.login_required()
        if not _is_catalog_url(final_url):
            raise p.SourceError("request_failed", "eHall 跳转到了应用目录以外的站点。")
        html = await page.content()
        if browser.auth_html(html):
            raise browser.login_required()
        return final_url, html, api_responses
    finally:
        with suppress(browser.BrowserError):
            await page.close()


class _AppCatalog(BaseModel):
    fetched_at: float
    source: str
    apps: list[EhallApp]


def _read_cached_apps(root) -> _AppCatalog | None:
    try:
        catalog = _AppCatalog.model_validate_json((root / CACHE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    age = datetime.now(p.TZ).timestamp() - catalog.fetched_at
    return catalog if catalog.apps and 0 <= age < CACHE_TTL else None


def _write_cached_apps(root, source: str, apps: list[EhallApp]) -> None:
    if not apps:
        return
    payload = _AppCatalog(fetched_at=datetime.now(p.TZ).timestamp(), source=source, apps=apps)
    with suppress(OSError):
        forum_vpn.save_private_json(root / CACHE_FILE, payload.model_dump(mode="json"))


async def read_apps(context, root, request: live.EhallAppsQuery) -> AppsResult:
    try:
        cached = _read_cached_apps(root)
        if cached is not None:
            all_apps = cached.apps
            source = cached.source
            fetched_at = datetime.fromtimestamp(cached.fetched_at, p.TZ)
        else:
            final_url, html, api_responses = await _inspect_catalog(context, root)
            all_apps = extract_ehall_apps(html, final_url, api_responses)
            _write_cached_apps(root, final_url, all_apps)
            source = final_url
            fetched_at = datetime.now(p.TZ)
        filtered = filter_ehall_apps(all_apps, request.keyword, request.category, request.limit)
        return AppsResult(
            status="ok" if filtered else "empty",
            message=f"共发现 {len(all_apps)} 个 eHall 应用，返回匹配项 {len(filtered)} 个。" if filtered else "未匹配到符合条件的 eHall 应用。",
            source=source,
            fetched_at=fetched_at,
            total=len(all_apps),
            apps=filtered,
        )
    except p.SourceError as error:
        return AppsResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return AppsResult(status="request_failed", message="eHall 服务大厅连接失败或超时。")


async def query_apps(request: live.EhallAppsQuery) -> AppsResult:
    try:
        shared = await live.relay(browser.state_dir(), request, AppsResult)
        if shared is not None:
            return shared
        with browser.profile_lock() as root:
            if not (root / "chromium").exists():
                raise browser.login_required()
            cached = _read_cached_apps(root)
            if cached is not None:
                filtered = filter_ehall_apps(cached.apps, request.keyword, request.category, request.limit)
                return AppsResult(
                    status="ok" if filtered else "empty",
                    message=(f"共发现 {len(cached.apps)} 个 eHall 应用，返回匹配项 {len(filtered)} 个。"
                             if filtered else "未匹配到符合条件的 eHall 应用。"),
                    source=cached.source,
                    fetched_at=datetime.fromtimestamp(cached.fetched_at, p.TZ),
                    total=len(cached.apps),
                    apps=filtered,
                )
            async with browser.browser(root) as context:
                return await read_apps(context, root, request)
    except p.SourceError as error:
        return AppsResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return AppsResult(status="request_failed", message="eHall 服务大厅连接失败或超时。")
