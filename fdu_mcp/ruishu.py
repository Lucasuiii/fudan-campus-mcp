"""Lightweight RuiShu WAF challenge solver and HTTP session for booking.fudan.edu.cn.

Adapted from DanXi-Dev/DanXi-swift PR #647: executes the server-supplied $_ts
challenge scripts in a minimal synchronous DOM/BOM sandbox (ruishu_env.js)
using Node.js `vm`, writes the resulting verification cookies into an httpx
session, and sends all HTTP traffic directly (trust_env=False).

Verified against booking.fudan.edu.cn:
* GET endpoints succeed after solving the initial 412 $_ts challenge.
* POST endpoints (/reservation/site/resource/launch and appointment-cancel)
  do not require a JS-injected dynamic URL suffix, but MUST include matching
  Origin and Referer headers (otherwise the gateway responds with HTTP 400).
* A single verification cookie can trigger HTTP 412 on back-to-back POSTs;
  412 $_ts responses are solved and retried once automatically.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import http_session
from .parsers import SourceError


class PreSendError(SourceError):
    """Failure guaranteed to happen before the target request reaches the server."""


class ChallengeError(PreSendError):
    """Failed to fetch or execute the challenge script."""


class BootstrapError(PreSendError):
    """Pre-request cookie-free bootstrap failed."""


DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko)"
)
BOOTSTRAP_PATH = "/reservation/api/site/info"
ENV_SCRIPT = Path(__file__).with_name("ruishu_env.js")

_NODE_RUNNER = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const envCode = fs.readFileSync(input.envPath, "utf8");
function nativeParseURL(address) {
  try {
    const parsed = new URL(String(address), input.pageURL);
    return {
      href: parsed.href,
      protocol: parsed.protocol,
      host: parsed.host,
      hostname: parsed.hostname,
      port: parsed.port,
      pathname: parsed.pathname,
      search: parsed.search,
      hash: parsed.hash,
      origin: parsed.origin,
    };
  } catch {
    return {};
  }
}
const context = vm.createContext({
  nativeParseURL,
  pageURL: input.pageURL,
  pageUserAgent: input.pageUserAgent,
  pageElements: input.pageElements,
  initialCookies: input.initialCookies,
});
vm.runInContext(envCode, context, { filename: "ruishu_env.js" });
for (let i = 0; i < input.scripts.length; i++) {
  vm.runInContext(input.scripts[i], context, { filename: `challenge_${i}.js` });
}
const cookieUpdates = vm.runInContext("cookieUpdates", context);
process.stdout.write(JSON.stringify({ cookieUpdates }));
"""


def is_available() -> bool:
    """Return True when a Node.js binary is available to evaluate challenge JS."""
    return shutil.which("node") is not None


def is_challenge(response: httpx.Response) -> bool:
    """Return True when response is a RuiShu 412 $_ts challenge page."""
    return response.status_code == 412 and "$_ts" in response.text


def is_empty_gateway_rejection(response: httpx.Response) -> bool:
    """Return True when a stale cookie produces an empty HTML 400 from the gateway."""
    content_type = (response.headers.get("content-type") or "").lower()
    return (
        response.status_code == 400
        and "text/html" in content_type
        and not response.text.strip()
    )


def parse_challenge_html(html: str) -> tuple[list[dict], list[tuple[str | None, str]]]:
    """Extract <meta>/<script> element metadata and script sources from a 412 page."""
    soup = BeautifulSoup(html, "html.parser")
    elements: list[dict] = []
    scripts: list[tuple[str | None, str]] = []
    for tag in soup.select("meta, script"):
        attrs = {
            key: (value if isinstance(value, str) else " ".join(value))
            for key, value in tag.attrs.items()
        }
        elements.append({"tag": tag.name.upper(), "attributes": attrs})
        if tag.name != "script":
            continue
        src = attrs.get("src", "")
        if src:
            scripts.append((src, ""))
        else:
            scripts.append((None, tag.string or ""))
    return elements, scripts


def _cookie_expired(expires_value: str) -> bool:
    if not expires_value:
        return False
    try:
        expires_at = parsedate_to_datetime(expires_value)
    except (TypeError, ValueError):
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= datetime.now(timezone.utc)


def apply_cookie_updates(
    client: httpx.AsyncClient, updates: Iterable[str], *, host: str
) -> int:
    """Apply document.cookie update strings returned by the challenge sandbox."""
    applied = 0
    for raw in updates:
        parsed = SimpleCookie()
        try:
            parsed.load(raw)
        except Exception:
            continue
        for name, morsel in parsed.items():
            domain = (morsel["domain"] or "").lstrip(".")
            if domain and domain != host:
                continue
            path = morsel["path"] or "/"
            if _cookie_expired(morsel["expires"]):
                client.cookies.delete(name, domain=host, path=path)
            else:
                client.cookies.set(name, morsel.value, domain=host, path=path)
                applied += 1
    return applied


async def _run_node_sandbox(
    *,
    page_url: str,
    user_agent: str,
    elements: list[dict],
    initial_cookies: dict[str, str],
    scripts: list[str],
    timeout: float,
) -> list[str]:
    node = shutil.which("node")
    if node is None:
        raise ChallengeError("request_failed", "未找到 Node.js，无法执行预约平台验证脚本。")
    payload = json.dumps(
        {
            "envPath": str(ENV_SCRIPT),
            "pageURL": page_url,
            "pageUserAgent": user_agent,
            "pageElements": elements,
            "initialCookies": initial_cookies,
            "scripts": scripts,
        }
    ).encode("utf-8")
    proc = await asyncio.create_subprocess_exec(
        node,
        "-e",
        _NODE_RUNNER,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=timeout)
    except asyncio.TimeoutError as error:
        proc.kill()
        await proc.wait()
        raise ChallengeError("request_failed", "预约平台验证脚本执行超时。") from error
    if proc.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip().splitlines()
        hint = detail[-1] if detail else f"exit {proc.returncode}"
        raise ChallengeError("request_failed", f"预约平台验证脚本执行失败（{hint}）。")
    try:
        result = json.loads(stdout.decode("utf-8"))
    except ValueError as error:
        raise ChallengeError("request_failed", "预约平台验证脚本返回无效结果。") from error
    updates = result.get("cookieUpdates")
    if not isinstance(updates, list) or not updates:
        raise ChallengeError("request_failed", "预约平台验证脚本未生成 Cookie。")
    return [str(item) for item in updates]


async def solve_challenge(
    client: httpx.AsyncClient,
    response: httpx.Response,
    *,
    user_agent: str = DEFAULT_UA,
    timeout: float = 10.0,
) -> list[str]:
    """Solve a 412 $_ts challenge response and persist the cookies on ``client``."""
    page_url = str(response.url)
    parsed_page = urlsplit(page_url)
    origin_host = parsed_page.hostname or ""
    if parsed_page.scheme != "https" or not origin_host:
        raise ChallengeError("request_failed", "预约平台验证地址无效。")

    elements, raw_scripts = parse_challenge_html(response.text)
    scripts: list[str] = []
    for src, inline_code in raw_scripts:
        if src is None:
            scripts.append(inline_code)
            continue
        script_url = urljoin(page_url, src)
        parsed_script = urlsplit(script_url)
        if parsed_script.scheme != "https" or parsed_script.hostname != origin_host:
            raise ChallengeError("request_failed", "预约平台验证脚本的地址无效。")
        try:
            script_response = await client.get(
                script_url,
                headers={"User-Agent": user_agent, "Referer": page_url},
            )
        except httpx.HTTPError as error:
            raise ChallengeError("request_failed", "预约平台验证脚本加载失败。") from error
        if script_response.status_code != 200:
            raise ChallengeError("request_failed", "预约平台验证脚本加载失败。")
        scripts.append(script_response.text)

    initial_cookies = {
        cookie.name: cookie.value or ""
        for cookie in client.cookies.jar
        if not cookie.has_nonstandard_attr("HttpOnly")
        and (
            (cookie.domain or "").lstrip(".") == origin_host
            or origin_host.endswith("." + (cookie.domain or "").lstrip("."))
        )
    }
    updates = await _run_node_sandbox(
        page_url=page_url,
        user_agent=user_agent,
        elements=elements,
        initial_cookies=initial_cookies,
        scripts=scripts,
        timeout=timeout,
    )
    apply_cookie_updates(client, updates, host=origin_host)
    return updates


class RuiShuSession:
    """Serialized direct HTTP session that transparently solves RuiShu challenges."""

    def __init__(
        self,
        origin: str,
        *,
        referer: str | None = None,
        user_agent: str = DEFAULT_UA,
        bootstrap_path: str = BOOTSTRAP_PATH,
        client: httpx.AsyncClient | None = None,
        scope: str | None = "ruishu",
        timeout: float = 20.0,
    ):
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("origin must be an https URL")
        self.origin = origin.rstrip("/")
        self.host = parsed.hostname
        self.referer = referer or f"{self.origin}/"
        self.user_agent = user_agent
        self.bootstrap_path = bootstrap_path
        self._owns_client = client is None
        self.client = client or http_session.direct_client(
            scope=scope,
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": self.user_agent},
        )
        self._lock = asyncio.Lock()
        self._prepared = False
        self._post_ready = False

    async def __aenter__(self) -> "RuiShuSession":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def _build_url(self, path: str) -> str:
        if path.startswith("https://") or path.startswith("http://"):
            parsed = urlsplit(path)
            if parsed.scheme != "https" or parsed.hostname != self.host:
                raise SourceError("request_failed", "拒绝向非预约站点发起请求。")
            return path
        return f"{self.origin}{path if path.startswith('/') else '/' + path}"

    async def _bootstrap_unlocked(self) -> None:
        url = self._build_url(self.bootstrap_path)
        # Send a cookie-free GET so stale verification cookies cannot trigger 400.
        try:
            response = await self.client.get(
                url,
                headers={"User-Agent": self.user_agent, "Cookie": ""},
            )
        except httpx.HTTPError as error:
            raise BootstrapError("request_failed", "预约平台的访问验证连接失败。") from error
        if is_challenge(response):
            await solve_challenge(self.client, response, user_agent=self.user_agent)
            self._prepared = True
            self._post_ready = True
            return
        if 200 <= response.status_code < 300:
            self._prepared = True
            self._post_ready = True
            return
        raise BootstrapError("request_failed", f"预约平台的访问验证失败（HTTP {response.status_code}）。")

    async def bootstrap(self) -> None:
        async with self._lock:
            await self._bootstrap_unlocked()

    async def request(
        self,
        method: str,
        path: str,
        *,
        fields: dict[str, str] | None = None,
        timeout: float = 40.0,
    ) -> httpx.Response:
        verb = method.upper()
        is_read = verb in ("GET", "HEAD")
        url = self._build_url(path)
        headers = {"User-Agent": self.user_agent}
        if not is_read:
            # Gateway returns empty HTTP 400 for POSTs without matching Origin/Referer.
            headers["Origin"] = self.origin
            headers["Referer"] = self.referer
        files = (
            {key: (None, str(value)) for key, value in fields.items()}
            if fields is not None
            else None
        )

        async with self._lock:
            if not is_read and not self._post_ready:
                await self._bootstrap_unlocked()
            response = await self.client.request(
                verb, url, headers=headers, files=files, timeout=timeout
            )
            # Server may invalidate/rotate the challenge cookie after a request;
            # require a fresh bootstrap before the next write.
            self._post_ready = False
            if is_challenge(response):
                await solve_challenge(self.client, response, user_agent=self.user_agent)
                response = await self.client.request(
                    verb, url, headers=headers, files=files, timeout=timeout
                )
            elif is_read and is_empty_gateway_rejection(response):
                await self._bootstrap_unlocked()
                response = await self.client.request(
                    verb, url, headers=headers, files=files, timeout=timeout
                )
                self._post_ready = False
            if 200 <= response.status_code < 400:
                self._prepared = True
            return response

    async def get(self, path: str, *, timeout: float = 20.0) -> tuple[int, str]:
        response = await self.request("GET", path, timeout=timeout)
        return response.status_code, response.text

    async def post(
        self, path: str, fields: dict[str, str], *, timeout: float = 40.0
    ) -> tuple[int, str]:
        response = await self.request("POST", path, fields=fields, timeout=timeout)
        return response.status_code, response.text
