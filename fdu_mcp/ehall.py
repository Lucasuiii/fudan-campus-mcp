"""Read-only Fudan eHall app discovery and generic *.fudan.edu.cn page reader."""
import asyncio
import json
import re
from contextlib import suppress
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
try:
    from cryptography.hazmat.decrepit.ciphers.modes import CFB as _CFB
except ImportError:
    from cryptography.hazmat.primitives.ciphers.modes import CFB as _CFB
from pydantic import BaseModel

from . import browser, credentials, live, parsers as p, webvpn

EHALL_HOME = "https://ehall.fudan.edu.cn/"
EHALL_ATTEMPT = "ehall-login.pending"
WEBVPN_HOST = "webvpn.fudan.edu.cn"
WEBVPN_KEY = b"wrdvpnisthebest!"
_HOST_ENC_CACHE: dict[str, str] = {}
NAV_JUNK = re.compile(
    r"^(首页|登录|退出|注销|帮助|更多|返回|全部|上一页|下一页|查看详情|个人中心|消息中心|待办|我的收藏|english|中文)$",
    re.I,
)
BAD_PATH = re.compile(r"(?:/login|/logout|\.(?:css|js|png|jpe?g|gif|svg|ico|woff2?))(?:\?|$)", re.I)
CAMPUS_IP = re.compile(r"^10\.\d{1,3}\.\d{1,3}\.\d{1,3}$")
SECRET_KEY = re.compile(r"(?:^|_|-)(?:token|secret|password|passwd|cookie|session|ticket|csrf|auth)(?:$|_|-)", re.I)


class EhallApp(BaseModel):
    id: str | None = None
    name: str
    category: str | None = None
    department: str | None = None
    url: str
    description: str | None = None


class PageTable(BaseModel):
    headers: list[str]
    rows: list[list[str]]


class PageLink(BaseModel):
    text: str
    url: str


class ApiPayload(BaseModel):
    url: str
    data: Any


class AppsResult(BaseModel):
    status: p.Status
    message: str
    source: str = EHALL_HOME
    fetched_at: datetime | None = None
    total: int | None = None
    apps: list[EhallApp] | None = None


class PageResult(BaseModel):
    status: p.Status
    message: str
    source: str = EHALL_HOME
    fetched_at: datetime | None = None
    url: str | None = None
    title: str | None = None
    text: str | None = None
    truncated: bool = False
    tables: list[PageTable] | None = None
    links: list[PageLink] | None = None
    api_data: list[ApiPayload] | None = None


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


def _encrypt_webvpn_host(host: str) -> str:
    cached = _HOST_ENC_CACHE.get(host)
    if cached:
        return cached
    pad_len = (16 - len(host) % 16) % 16
    padded = (host + "0" * pad_len).encode("utf-8")
    cipher = Cipher(algorithms.AES(WEBVPN_KEY), _CFB(WEBVPN_KEY))
    enc = cipher.encryptor()
    encrypted = enc.update(padded) + enc.finalize()
    out = WEBVPN_KEY.hex() + encrypted.hex()[: len(host) * 2]
    _HOST_ENC_CACHE[host] = out
    return out


def to_webvpn_url(url: str) -> str:
    parts = urlsplit(url)
    scheme = parts.scheme
    segment = f"{scheme}-{parts.port}" if parts.port else scheme
    host = parts.hostname or ""
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"https://{WEBVPN_HOST}/{segment}/{_encrypt_webvpn_host(host)}{path}{query}"


def resolve_campus_url(raw: str, *, use_webvpn: bool = False) -> tuple[str, bool]:
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise p.SourceError("invalid_input", "只支持有效的 http / https 网址。")
    if parts.username or parts.password:
        raise p.SourceError("invalid_input", "网址中不能包含用户名或密码。")
    if parts.hostname == WEBVPN_HOST:
        return parts.geturl(), True
    if use_webvpn:
        if not _is_fudan_host(parts.hostname) and not CAMPUS_IP.fullmatch(parts.hostname):
            raise p.SourceError("invalid_input", "仅允许读取复旦网站（*.fudan.edu.cn）或校园内网（10.x.x.x）页面。")
        return to_webvpn_url(parts.geturl()), True
    if not _is_fudan_host(parts.hostname):
        raise p.SourceError("invalid_input", "仅允许读取复旦网站（*.fudan.edu.cn）页面；内网地址请传 webvpn=true。")
    return parts.geturl(), False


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


def _trim_json(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:400] + "…" if len(value) > 400 else value
    if depth >= 5:
        return "…"
    if isinstance(value, list):
        head = [_trim_json(x, depth + 1) for x in value[:25]]
        if len(value) > 25:
            head.append(f"…（共 {len(value)} 项）")
        return head
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        count = 0
        for k, v in value.items():
            ks = str(k)
            if SECRET_KEY.search(ks):
                continue
            count += 1
            if count > 35:
                out["…"] = "其余字段已省略"
                break
            out[ks] = _trim_json(v, depth + 1)
        return out
    return None


def extract_page(html: str, url: str, page_title: str, api_responses: list[dict[str, Any]],
                 *, max_chars: int = 12000) -> PageResult:
    soup = BeautifulSoup(html, "html.parser")
    title = _str(page_title) or _str(soup.title.string if soup.title else None)
    if not title:
        h1 = soup.find("h1")
        title = _str(h1.get_text(" ", strip=True)) if h1 else None
    for tag in soup.select("script, style, noscript, svg, template"):
        tag.decompose()

    tables: list[PageTable] = []
    for tbl in soup.find_all("table")[:20]:
        all_rows: list[list[str]] = []
        trs = tbl.find_all("tr")[:81]
        for tr in trs:
            cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.find_all(["th", "td"], recursive=False)]
            if any(cells):
                all_rows.append(cells)
        if not all_rows:
            continue
        first_is_header = bool(trs and trs[0].find("th", recursive=False)) or len(all_rows) > 1
        headers = all_rows[0] if first_is_header else []
        rows = all_rows[1:80] if first_is_header else all_rows[:80]
        if len(headers) + len(rows) >= 2:
            tables.append(PageTable(headers=headers, rows=rows))

    seen_links: set[str] = set()
    links: list[PageLink] = []
    base_no_hash = url.split("#")[0]
    for a in soup.select("a[href]"):
        if len(links) >= 40:
            break
        full = resolve_fudan_url(a.get("href"), url)
        if not full or full == base_no_hash or full in seen_links:
            continue
        label = _str(a.get_text(" ", strip=True) or a.get("title"))
        if not label or len(label) < 2:
            continue
        seen_links.add(full)
        links.append(PageLink(text=label[:80], url=full))

    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.select("p, div, li, tr, h1, h2, h3, h4, h5, h6, section, article, dt, dd"):
        block.append("\n")
    body_el = soup.body or soup
    raw_lines = [" ".join(line.split()) for line in body_el.get_text().splitlines()]
    raw_text = "\n".join(line for line in raw_lines if line)
    truncated = len(raw_text) > max_chars
    text = raw_text[:max_chars] if truncated else raw_text

    api_data: list[ApiPayload] = []
    budget = 12000
    for item in api_responses:
        if budget <= 0:
            break
        trimmed = _trim_json(item.get("data"))
        encoded_len = len(json.dumps(trimmed, ensure_ascii=False))
        if encoded_len <= 2:
            continue
        if encoded_len > budget and api_data:
            continue
        api_data.append(ApiPayload(url=str(item.get("url", "")), data=trimmed))
        budget -= encoded_len

    return PageResult(
        status="ok",
        message="已只读提取页面内容。",
        source=url,
        fetched_at=datetime.now(p.TZ),
        url=url,
        title=title,
        text=text,
        truncated=truncated,
        tables=tables,
        links=links,
        api_data=api_data or None,
    )


async def _inspect_page(context, root, target_url: str, *, wait_seconds: int = 3, max_api: int = 20):
    page = await context.new_page()
    api_responses: list[dict[str, Any]] = []

    async def on_response(response):
        if len(api_responses) >= max_api:
            return
        try:
            if response.request.method != "GET" or response.status != 200:
                return
            ctype = (response.headers.get("content-type") or "").lower()
            if "json" not in ctype:
                return
            host = urlsplit(response.url).hostname
            if not _is_fudan_host(host):
                return
            text = await response.text()
            if len(text) <= 300_000:
                data = json.loads(text)
                api_responses.append({"url": response.url, "data": data})
        except Exception:
            pass

    page.on("response", lambda resp: asyncio.create_task(on_response(resp)))
    try:
        await page.goto(target_url, wait_until="domcontentloaded", timeout=25000)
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

        await page.wait_for_timeout(max(1, wait_seconds) * 1000)
        final_url = page.url
        if not _is_fudan_host(urlsplit(final_url).hostname):
            raise p.SourceError("invalid_input", "页面跳转到了复旦以外的域名，已停止读取。")
        html = await page.content()
        if browser.auth_url(final_url) or browser.auth_html(html):
            raise browser.login_required()
        title = await page.title()
        return final_url, title, html, api_responses
    finally:
        with suppress(browser.BrowserError):
            await page.close()


async def read_apps(context, root, request: live.EhallAppsQuery) -> AppsResult:
    try:
        final_url, _, html, api_responses = await _inspect_page(context, root, EHALL_HOME, wait_seconds=4, max_api=25)
        all_apps = extract_ehall_apps(html, final_url, api_responses)
        filtered = filter_ehall_apps(all_apps, request.keyword, request.category, request.limit)
        return AppsResult(
            status="ok" if filtered else "empty",
            message=f"共发现 {len(all_apps)} 个 eHall 应用，返回匹配项 {len(filtered)} 个。" if filtered else "未匹配到符合条件的 eHall 应用。",
            source=final_url,
            fetched_at=datetime.now(p.TZ),
            total=len(all_apps),
            apps=filtered,
        )
    except p.SourceError as error:
        return AppsResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return AppsResult(status="request_failed", message="eHall 服务大厅连接失败或超时。")


async def read_page(context, root, request: live.EhallReadQuery) -> PageResult:
    try:
        target_url, via_vpn = resolve_campus_url(request.url, use_webvpn=request.webvpn)
        if via_vpn:
            await webvpn.restore_vpn(context, root)
        final_url, title, html, api_responses = await _inspect_page(
            context, root, target_url, wait_seconds=request.wait_seconds, max_api=15,
        )
        return extract_page(html, final_url, title, api_responses, max_chars=request.max_chars)
    except p.SourceError as error:
        return PageResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return PageResult(status="request_failed", message="校内页面只读抓取连接失败或超时。")


async def query_apps(request: live.EhallAppsQuery) -> AppsResult:
    try:
        shared = await live.relay(browser.state_dir(), request, AppsResult)
        if shared is not None:
            return shared
        with browser.profile_lock() as root:
            if not (root / "chromium").exists():
                raise browser.login_required()
            async with browser.browser(root) as context:
                return await read_apps(context, root, request)
    except p.SourceError as error:
        return AppsResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return AppsResult(status="request_failed", message="eHall 服务大厅连接失败或超时。")


async def query_page(request: live.EhallReadQuery) -> PageResult:
    try:
        resolve_campus_url(request.url, use_webvpn=request.webvpn)
        shared = await live.relay(browser.state_dir(), request, PageResult)
        if shared is not None:
            return shared
        with browser.profile_lock() as root:
            if not (root / "chromium").exists():
                raise browser.login_required()
            async with browser.browser(root) as context:
                return await read_page(context, root, request)
    except p.SourceError as error:
        return PageResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return PageResult(status="request_failed", message="校内页面只读抓取连接失败或超时。")
