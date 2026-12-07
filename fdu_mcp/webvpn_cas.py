"""Fudan's password-only CAS flow, based on iCourseNotes' WebVPN client."""

import asyncio
import base64
import html
import re
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key

from .browser import WEBVPN, auth_html
from .campus_gateway import FORUM as FORUM_GATEWAY, VPN_HOST
from .parsers import SourceError, changed

UIS = "https://id.fudan.edu.cn"
MANUAL = "需要登录复旦 WebVPN。请在 RN 专用浏览器完成 UIS 登录。"
TICKET_LINK = re.compile(r'''https://webvpn\.fudan\.edu\.cn/login\?[^\s"'<>]+''')


class CallbackTimeout(Exception):
    """The one-use CAS ticket was sent but the WebVPN session was not verified."""

    def __init__(self, stage):
        self.stage = stage


CALLBACK_ERRORS = {
    "no_headers": "复旦 WebVPN 的 CAS 回跳超时，未收到响应头。",
    "no_cookie": "复旦 WebVPN 已响应 CAS 回跳，但没有可复用的网关 Cookie。",
    "verification_failed": "复旦 WebVPN 回跳后，茶楼分区接口未通过会话校验。",
}


def trusted(url, host):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == host


async def auth_context(client):
    url = UIS + "/idp/authCenter/authenticate"
    for attempt in range(3):
        params = {"service": WEBVPN + "/login?cas_login=true"} if attempt == 0 else None
        response = await client.get(url, params=params)
        location = response.headers.get("location")
        if not response.is_redirect or not location:
            break
        url = urljoin(url, location)
        parts = urlsplit(url)
        if not trusted(url, "id.fudan.edu.cn") or parts.path not in ("/ac/", "/idp/authCenter/authenticate"):
            raise SourceError("request_failed", "复旦 UIS 返回了意外的登录跳转。")
        fragment, _, query = parts.fragment.partition("?")
        if parts.fragment and (parts.path != "/ac/" or fragment != "/index"):
            raise SourceError("request_failed", "复旦 UIS 返回了意外的登录跳转。")
        fields = parse_qs("&".join((parts.query, query)))
        context = fields.get("lck", [])
        if "ticket" not in fields and len(context) == 1 and 0 < len(context[0]) <= 4096:
            return context[0]
    raise changed("复旦 UIS 未返回可识别的 CAS 登录上下文。")


def object_response(response):
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError:
        if auth_html(response.text):
            raise SourceError("login_required", MANUAL) from None
        raise changed("复旦 UIS 返回了无法识别的登录响应。") from None
    if not isinstance(payload, dict):
        raise changed("复旦 UIS 返回了无法识别的登录响应。")
    return payload


async def issue_ticket(client, credential):
    context = {"lck": await auth_context(client), "entityId": WEBVPN}
    methods = object_response(await client.post(UIS + "/idp/authn/queryAuthMethods", json=context))
    chain = next((entry.get("authChainCode") for entry in methods.get("data", [])
                  if isinstance(entry, dict) and entry.get("moduleCode") == "userAndPwd"), None)
    if not chain:
        raise SourceError("login_required", MANUAL)
    public_key = object_response(await client.get(UIS + "/idp/authn/getJsPublicKey")).get("data")
    key = load_der_public_key(base64.b64decode(public_key, validate=True))
    if not isinstance(key, rsa.RSAPublicKey):
        raise changed("复旦 UIS 未返回 RSA 公钥。")
    encrypted = key.encrypt(credential.password.encode(), padding.PKCS1v15())
    response = object_response(await client.post(UIS + "/idp/authn/authExecute", json={
        **context, "authModuleCode": "userAndPwd", "authChainCode": chain,
        "requestType": methods.get("requestType", "chain_type"),
        "authPara": {"loginName": credential.username, "password": base64.b64encode(encrypted).decode(),
                     "verifyCode": ""},
    }))
    login_token = response.get("loginToken")
    if str(response.get("code")) != "200" or response.get("second") or not isinstance(login_token, str) or not login_token:
        raise SourceError("login_required", MANUAL)
    callback = await client.post(UIS + "/idp/authCenter/authnEngine", data={"loginToken": login_token})
    callback.raise_for_status()
    for match in TICKET_LINK.findall(callback.text):
        ticket = html.unescape(match)
        values = parse_qs(urlsplit(ticket).query)
        if len(values.get("ticket", [])) == 1:
            return ticket
    raise changed("复旦 UIS 未返回指向官方 WebVPN 的 CAS 票据。")


def vpn_cookies(client):
    return [cookie for cookie in client.cookies.jar if cookie.domain.lstrip(".") == VPN_HOST]


def _cookie_dict(cookie):
    return dict(
        name=cookie.name, value=cookie.value, domain=cookie.domain,
        path=cookie.path, secure=cookie.secure,
        httpOnly=any(key.lower() == "httponly" for key in cookie._rest),
        **({"expires": cookie.expires} if cookie.expires is not None else {}),
    )


def _drop_route_cookie(client):
    for cookie in list(client.cookies.jar):
        if cookie.domain.lstrip(".") == VPN_HOST and cookie.name == "route":
            client.cookies.jar.clear(cookie.domain, cookie.path, cookie.name)


async def select_healthy_route(client, *, attempts: int = 8, probe_timeout: float = 3.5) -> bool:
    """Probe WebVPN login until the load balancer assigns a responsive backend node."""
    for _ in range(attempts):
        _drop_route_cookie(client)
        try:
            response = await client.get(WEBVPN + "/login?cas_login=true", timeout=probe_timeout)
        except httpx.TimeoutException:
            continue
        if response.status_code < 400:
            return True
    return False


async def probe_healthy_route(*, attempts: int = 8, probe_timeout: float = 3.5) -> dict | None:
    """Fetch a fresh responsive WebVPN route cookie independently of any session cookies."""
    try:
        async with httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=probe_timeout,
            headers={"User-Agent": "Mozilla/5.0"},
        ) as client:
            if not await select_healthy_route(client, attempts=attempts, probe_timeout=probe_timeout):
                return None
            route = next(
                (cookie for cookie in vpn_cookies(client) if cookie.name == "route"),
                None,
            )
            return _cookie_dict(route) if route is not None else None
    except httpx.HTTPError:
        return None


async def redeem_ticket(client, ticket):
    received_headers = False
    destination = None
    try:
        # Read headers only. An accepted ticket and its cookie can arrive
        # even if the gateway stalls while returning its HTML.
        async with client.stream("GET", ticket, timeout=14) as response:
            received_headers = True
            if response.status_code not in (200, 302, 303):
                raise SourceError("request_failed", "复旦 WebVPN 拒绝接收 CAS 回跳。")
            if response.is_redirect:
                location = response.headers.get("location")
                if location and urljoin(ticket, location) == WEBVPN + "/":
                    destination = WEBVPN + "/"
                else:
                    raise CallbackTimeout("verification_failed")
    except httpx.TimeoutException:
        pass
    if not received_headers and not vpn_cookies(client):
        raise CallbackTimeout("no_headers")
    try:
        if destination is not None:
            async with client.stream("GET", destination, timeout=7) as response:
                if response.status_code != 200:
                    raise CallbackTimeout("verification_failed")
        if not vpn_cookies(client):
            raise CallbackTimeout("no_cookie")
        response = await client.get(FORUM_GATEWAY + "/divisions", headers={"Accept": "application/json"}, timeout=7)
        if response.status_code not in (200, 401):
            raise CallbackTimeout("verification_failed")
        payload = response.json()
        if not isinstance(payload, list if response.status_code == 200 else dict):
            raise CallbackTimeout("verification_failed")
    except httpx.TimeoutException:
        raise CallbackTimeout("verification_failed") from None
    except ValueError:
        raise CallbackTimeout("verification_failed") from None
    return vpn_cookies(client)


async def establish(credential):
    last_stage = None
    try:
        async with asyncio.timeout(55):
            for attempt in range(2):
                if attempt:
                    await asyncio.sleep(2)
                async with httpx.AsyncClient(
                    trust_env=False, follow_redirects=False, timeout=8,
                    headers={"User-Agent": "Mozilla/5.0", "Origin": UIS, "Referer": f"{UIS}/ac/"},
                ) as client:
                    ticket = await issue_ticket(client, credential)
                    if not await select_healthy_route(client):
                        last_stage = "no_headers"
                        continue
                    try:
                        cookies = await redeem_ticket(client, ticket)
                    except CallbackTimeout as error:
                        last_stage = error.stage
                        continue
                    return [_cookie_dict(cookie) for cookie in cookies]
    except (TimeoutError, httpx.TimeoutException):
        raise SourceError("request_failed", "复旦 WebVPN 登录请求超时。") from None
    except httpx.HTTPError:
        raise SourceError("request_failed", "复旦 WebVPN 登录请求失败。") from None
    except (TypeError, ValueError):
        raise changed("复旦 UIS 的登录响应无法识别。") from None
    raise SourceError("request_failed", CALLBACK_ERRORS[last_stage])
