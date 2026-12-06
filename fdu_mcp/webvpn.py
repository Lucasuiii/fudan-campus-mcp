import asyncio
import json
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile

from playwright.async_api import APIRequestContext, async_playwright

from . import browser, campus_gateway, credentials, webvpn_cas
from .parsers import SourceError

MISSING_VPN = webvpn_cas.MANUAL
VPN_AUTO_LOCK = asyncio.Lock()


class BrowserRequired(Exception):
    """Resume through the existing browser and sign-in path."""


class GatewayRequest:
    def __init__(self, request: APIRequestContext):
        self.request = request

    async def cookies(self, _url):
        return (await self.request.storage_state())["cookies"]


def save_private_json(path: Path, payload):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as output:
            temporary = Path(output.name)
            json.dump(payload, output)
            output.flush()
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def saved_vpn_cookies(root):
    path = root / "gateway-session.json"
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    if not isinstance(stored, list):
        return []
    now = time.time()
    return [cookie for cookie in stored if isinstance(cookie, dict)
            and cookie.get("domain") in (webvpn_cas.VPN_HOST, "." + webvpn_cas.VPN_HOST)
            and isinstance(cookie.get("expires", -1), (int, float))
            and (cookie.get("expires", -1) == -1 or cookie["expires"] > now)]


async def restore_vpn(context, root):
    cookies = saved_vpn_cookies(root)
    if cookies:
        await context.add_cookies(cookies)


async def remember_vpn(context, root):
    cookies = [cookie for cookie in await context.cookies(browser.WEBVPN)
               if cookie["domain"].lstrip(".") == campus_gateway.VPN_HOST]
    if cookies:
        save_private_json(root / "gateway-session.json", cookies)


async def sign_in_vpn(context, root):
    guard = root / "webvpn-manual-login-required"
    if guard.exists():
        raise SourceError("login_required", MISSING_VPN)
    raw = await asyncio.to_thread(credentials.read_credential, root)
    if raw is None:
        raise SourceError("login_required", MISSING_VPN)
    try:
        credential = credentials.Credential(**json.loads(raw))
    except (TypeError, ValueError):
        raise SourceError("login_required", MISSING_VPN) from None
    try:
        cookies = await webvpn_cas.establish(credential)
    except SourceError as error:
        if error.status == "login_required":
            guard.touch(mode=0o600)
        raise
    await context.add_cookies(cookies)
    save_private_json(root / "gateway-session.json", cookies)


async def using_vpn(context, root, load):
    try:
        response = await load()
    except SourceError as error:
        if error.status != "login_required" or str(error) != MISSING_VPN:
            raise
        if isinstance(context, GatewayRequest):
            raise BrowserRequired from None
        async with VPN_AUTO_LOCK:
            await sign_in_vpn(context, root)
            response = await load()
    (root / "webvpn-manual-login-required").unlink(missing_ok=True)
    return response


async def read_with_session(load):
    with browser.profile_lock() as root:
        cookies = saved_vpn_cookies(root)
        if cookies:
            try:
                async with async_playwright() as playwright:
                    try:
                        request = await playwright.request.new_context(storage_state={"cookies": cookies, "origins": []})
                    except browser.BrowserError as error:
                        # The browser profile can still contain a usable session
                        # if a previously persisted snapshot is malformed.
                        cookies = []
                        raise BrowserRequired from error
                    try:
                        return await load(GatewayRequest(request), root)
                    finally:
                        await request.dispose()
            except BrowserRequired:
                pass
        async with browser.browser(root) as context:
            if cookies:
                await restore_vpn(context, root)
            return await load(context, root)
