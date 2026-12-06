import json
import os
import re
import shutil
import stat
import sys
import time
from contextlib import asynccontextmanager, contextmanager, suppress
from pathlib import Path
from urllib.parse import urljoin, urlsplit

if sys.platform == "win32":
    import msvcrt
    try:
        import win32crypt
    except ImportError:
        win32crypt = None
    fcntl = None
else:
    import fcntl
    msvcrt = None
    win32crypt = None

from bs4 import BeautifulSoup
from playwright.async_api import Error as BrowserError, async_playwright

from . import credentials
from .parsers import SourceError

JWGL = "https://fdjwgl.fudan.edu.cn"
WEBVPN = "https://webvpn.fudan.edu.cn"
TIMETABLE_PATH = "/student/for-std/course-table"
WEBVPN_PREFIX = re.compile(r"/https/[a-fA-F0-9]{16,256}")
AUTH_DOMAINS = {"id.fudan.edu.cn", "uis.fudan.edu.cn"}
AUTH_TEXT = {"请先登录", "请重新登录", "登录已过期", "会话已过期", "登录超时", "会话超时"}


class ProfileBusy(SourceError):
    def __init__(self):
        super().__init__("request_failed", "专用浏览器正在登录或处理另一项查询，请稍后再试。")


def state_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/fudan-course-mcp"
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData/Local"
        return base / "fudan-course-mcp"
    return Path.home() / ".local/state/fudan-course-mcp"


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or path.is_symlink():
        raise SourceError("request_failed", "会话目录须由当前运行用户独占，权限须为 0700。")
    if sys.platform != "win32":
        if metadata.st_uid != os.getuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise SourceError("request_failed", "会话目录须由当前运行用户独占，权限须为 0700。")


@contextmanager
def profile_lock():
    if sys.platform != "win32":
        if os.getuid() == 0:
            raise SourceError("request_failed", "请用专用普通用户运行浏览器。")
        os.umask(0o077)
    root = state_dir()
    private_dir(root)
    lock_path = root / "profile.lock"
    if sys.platform == "win32":
        with lock_path.open("a+b") as guard:
            if guard.tell() == 0:
                guard.write(b"0")
                guard.flush()
            guard.seek(0)
            try:
                msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise ProfileBusy() from None
            try:
                yield root
            finally:
                guard.seek(0)
                try:
                    msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    else:
        with lock_path.open("a") as guard:
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ProfileBusy() from None
            yield root


def read_routes(root: Path) -> dict:
    path = root / "routes.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    raise SourceError("request_failed", "浏览器入口配置无法读取，请再次手动登录并确认入口。")


def save_routes(root: Path, routes: dict) -> None:
    temporary = root / ".routes.tmp"
    temporary.write_text(json.dumps(routes), encoding="utf-8")
    temporary.replace(root / "routes.json")


def clear_browser(root: Path) -> None:
    profile = root / "chromium"
    if profile.exists():
        private_dir(profile)
        shutil.rmtree(profile)
    (root / "routes.json").unlink(missing_ok=True)
    (root / ".routes.tmp").unlink(missing_ok=True)
    (root / "library-session.token").unlink(missing_ok=True)
    (root / "library-login.pending").unlink(missing_ok=True)
    (root / "canteen-login.pending").unlink(missing_ok=True)
    (root / "canteen-otp-window.pending").unlink(missing_ok=True)
    (root / "ecard-login.pending").unlink(missing_ok=True)
    (root / "notices-login.pending").unlink(missing_ok=True)
    (root / "elearning-session.json").unlink(missing_ok=True)
    (root / "elearning-login.pending").unlink(missing_ok=True)
    (root / "gateway-session.json").unlink(missing_ok=True)
    (root / "webvpn-manual-login-required").unlink(missing_ok=True)
    (root / "classroom-building-catalog.json").unlink(missing_ok=True)
    (root / "published-exams-text.json").unlink(missing_ok=True)
    (root / "win-session-cookies.dpapi").unlink(missing_ok=True)
    (root / ".win-session-cookies.tmp").unlink(missing_ok=True)


def _is_fudan_cookie(cookie: dict) -> bool:
    domain = str(cookie.get("domain") or "").lstrip(".").lower()
    return domain == "fudan.edu.cn" or domain.endswith(".fudan.edu.cn")


def _load_win_cookies(root: Path) -> list[dict]:
    if sys.platform != "win32" or win32crypt is None:
        return []
    path = root / "win-session-cookies.dpapi"
    if not path.is_file():
        return []
    try:
        raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 0)[1]
        items = json.loads(raw.decode("utf-8"))
    except Exception:
        return []
    if not isinstance(items, list):
        return []
    now = time.time()
    valid = []
    for item in items:
        if not isinstance(item, dict) or not _is_fudan_cookie(item):
            continue
        expires = item.get("expires", -1)
        if isinstance(expires, (int, float)) and (expires == -1 or expires > now):
            valid.append(item)
    return valid


def _save_win_cookies(root: Path, cookies: list[dict]) -> None:
    if sys.platform != "win32" or win32crypt is None:
        return
    now = time.time()
    merged: dict[tuple[str, str, str], dict] = {}
    for item in _load_win_cookies(root):
        key = (str(item.get("domain", "")), str(item.get("path", "/")), str(item.get("name", "")))
        merged[key] = item
    for item in cookies:
        if not isinstance(item, dict) or not _is_fudan_cookie(item):
            continue
        expires = item.get("expires", -1)
        if isinstance(expires, (int, float)) and (expires == -1 or expires > now):
            key = (str(item.get("domain", "")), str(item.get("path", "/")), str(item.get("name", "")))
            merged[key] = item
    if not merged:
        return
    try:
        payload = json.dumps(list(merged.values())).encode("utf-8")
        encrypted = win32crypt.CryptProtectData(payload, None, None, None, None, 0)
        temporary = root / ".win-session-cookies.tmp"
        temporary.write_bytes(encrypted)
        temporary.replace(root / "win-session-cookies.dpapi")
    except Exception:
        pass


def prepare_browser(root: Path) -> Path:
    profile = root / "chromium"
    private_dir(profile)
    default = profile / "Default"
    default.mkdir(exist_ok=True)
    preferences = default / "Preferences"
    data = json.loads(preferences.read_text(encoding="utf-8")) if preferences.exists() else {}
    data["credentials_enable_service"] = False
    data.setdefault("profile", {})["password_manager_enabled"] = False
    data.setdefault("autofill", {}).update(profile_enabled=False, credit_card_enabled=False)
    preferences.write_text(json.dumps(data), encoding="utf-8")
    return profile


@asynccontextmanager
async def browser(root: Path, *, manual: bool = False):
    profile = root / "chromium"
    if not manual and not profile.exists():
        raise login_required()
    profile = prepare_browser(root)
    # Default to direct connection for *.fudan.edu.cn; set FDU_MCP_KEEP_PROXY=1 to keep system proxy.
    direct = [] if os.environ.get("FDU_MCP_KEEP_PROXY") else ["--no-proxy-server"]
    args = ["--disable-sync", "--disable-background-networking", "--disable-crash-reporter",
            "--disable-breakpad", "--disk-cache-size=1", "--renderer-process-limit=3", *direct]
    async with async_playwright() as playwright:
        options = (
            {"channel": "chrome"}
            if sys.platform in {"darwin", "win32"} or Path("/usr/bin/google-chrome").is_file()
            else {"executable_path": "/usr/bin/chromium"}
        )
        context = await playwright.chromium.launch_persistent_context(
            profile, headless=not manual, chromium_sandbox=True, args=args, service_workers="block",
            accept_downloads=False, timezone_id="Asia/Shanghai", locale="zh-CN", **options,
        )
        try:
            saved_cookies = _load_win_cookies(root)
            if saved_cookies:
                with suppress(BrowserError, ValueError):
                    await context.add_cookies(saved_cookies)
            if not manual:
                # Disables browser HTTP caching for queries. The API requests also send no-cache.
                await context.route("**/*", lambda route: route.continue_())
            yield context
        finally:
            if sys.platform == "win32":
                with suppress(BrowserError, OSError, ValueError):
                    _save_win_cookies(root, await context.cookies())
            await context.close()


def login_required() -> SourceError:
    return SourceError("login_required", "需要重新登录。请在运行环境的专用浏览器手动登录复旦 UIS，必要时使用官方 WebVPN。")


def https_parts(value: str):
    parts = urlsplit(value)
    if (parts.scheme != "https" or parts.username is not None or parts.password is not None
            or parts.port not in (443, None)):
        raise ValueError
    return parts


def jwgl_base(url: str) -> str | None:
    parts = https_parts(url)
    if not parts.path.endswith(TIMETABLE_PATH):
        return None
    prefix = parts.path[:-len(TIMETABLE_PATH)]
    if parts.hostname == "fdjwgl.fudan.edu.cn" and not prefix:
        return JWGL
    if parts.hostname == "webvpn.fudan.edu.cn" and WEBVPN_PREFIX.fullmatch(prefix):
        return WEBVPN + prefix
    return None


def configured_jwgl(routes: dict) -> str:
    base = routes.get("jwgl", JWGL)
    if isinstance(base, str) and jwgl_base(base + TIMETABLE_PATH) == base:
        return base
    raise SourceError("request_failed", "教务入口配置无效，请在登录浏览器重新确认。")


def auth_url(url: str) -> bool:
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    if parts.hostname in AUTH_DOMAINS:
        return True
    if parts.hostname == "fdjwgl.fudan.edu.cn":
        return path == "/student/sso/login"
    if parts.hostname == "webvpn.fudan.edu.cn":
        prefix, separator, tail = path.partition("/student/sso/login")
        return path in {"", "/login", "/cas/login"} or (
            bool(separator) and not tail and bool(WEBVPN_PREFIX.fullmatch(prefix))
        )
    return False


def auth_html(html: str) -> bool:
    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one("input[type=password]"):
        return True
    for meta in soup.select("meta[http-equiv]"):
        if meta["http-equiv"].lower() == "refresh" and any(host in meta.get("content", "") for host in AUTH_DOMAINS):
            return True
    return any(line.strip("。！! ") in AUTH_TEXT for line in soup.stripped_strings)


def check_status(url: str, status: int) -> None:
    if auth_url(url) or status == 401:
        raise login_required()
    if not 200 <= status < 300:
        raise SourceError("request_failed", f"学校站点返回 HTTP {status}。")


async def navigate(page, url: str, *, inspect_auth: bool = True):
    try:
        response = await page.goto(url, wait_until="commit", timeout=20000)
    except BrowserError:
        if inspect_auth and auth_url(page.url):
            raise login_required() from None
        raise
    if response is None:
        raise SourceError("request_failed", "学校页面未返回有效 HTTP 响应。")
    if inspect_auth:
        check_status(page.url, response.status)
    return response


async def timetable_html(page, base: str, root: Path) -> str:
    """Let the official browser SSO complete using the current UIS session."""
    try:
        response = await navigate(page, base + TIMETABLE_PATH, inspect_auth=False)
    except BrowserError:
        if auth_url(page.url):
            raise login_required() from None
        raise
    if not auth_url(response.url):
        check_status(response.url, response.status)
        return await response.text()

    def back_at_timetable(url: str) -> bool:
        try:
            return jwgl_base(url) == base
        except ValueError:
            return False

    try:
        await page.wait_for_url(back_at_timetable, wait_until="commit", timeout=8000)
    except BrowserError:
        if not auth_url(page.url):
            raise
        if base != JWGL or not await credentials.submit_password(page, root, keyboard=True):
            raise login_required() from None
        try:
            await page.wait_for_url(
                lambda address: urlsplit(address).netloc == "fdjwgl.fudan.edu.cn",
                wait_until="commit", timeout=14000,
            )
        except BrowserError:
            raise login_required() from None
        if not back_at_timetable(page.url):
            response = await navigate(page, base + TIMETABLE_PATH)
            body = await response.text()
            if auth_html(body):
                raise login_required()
            credentials.reset_attempt(root)
            return body
    await page.wait_for_load_state("domcontentloaded", timeout=12000)
    body = await page.content()
    if not auth_html(body):
        credentials.reset_attempt(root)
    return body


async def get_body(context, url: str, referer: str, *, xhr: bool = False) -> str:
    headers = {"Cache-Control": "no-cache", "Pragma": "no-cache", "Referer": referer}
    if xhr:
        headers.update({"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
    response = await context.request.get(
        url, timeout=12000, max_redirects=0, headers=headers,
    )
    try:
        if 300 <= response.status < 400:
            target = urljoin(url, response.headers.get("location", ""))
            if auth_url(target):
                raise login_required()
        check_status(response.url, response.status)
        body = await response.text()
        if body.lstrip().startswith("<") and auth_html(body):
            raise login_required()
        return body
    finally:
        await response.dispose()


def browser_failure() -> SourceError:
    return SourceError("request_failed", "无法启动专用浏览器，或学校站点请求超时、连接失败。")
