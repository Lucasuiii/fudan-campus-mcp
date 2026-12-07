"""Complete the official UIS flow for the canteen when a TOTP seed is enrolled."""

import asyncio
import base64
import hmac
import html
import json
import re
import sys
import time
from urllib.parse import parse_qs, urljoin, urlsplit, urlunsplit

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_der_public_key

from . import browser, credentials, parsers

UIS = "https://id.fudan.edu.cn"
CANTEEN_ORIGIN = "https://my.fudan.edu.cn"
CANTEEN_URL = CANTEEN_ORIGIN + "/simple_list/stqk"
OTP_HELPER = credentials.RN_HELPER.with_name("read-rn-otp-credential")
AUTH_EXECUTE = UIS + "/idp/authn/authExecute"
OTP_WINDOW = "canteen-otp-window.pending"
CALLBACK = re.compile(r'''https://my\.fudan\.edu\.cn/simple_list/stqk\?[^\s"'<>]+''')
HUMAN_CHECK_FIELDS = ("verifyCodeRequired", "needVerifyCode", "showVerifyCode", "captchaRequired")
CAPTCHA_SELECTOR = (
    'input[name*="captcha" i]:visible, iframe[src*="captcha" i]:visible, '
    '[class*="geetest_panel"]:visible'
)


def login_required(message="请在专用浏览器完成复旦食堂的 UIS 登录及增强认证。"):
    return parsers.SourceError("login_required", message)


def login_context(url, *, entity_id: str | None = CANTEEN_ORIGIN, host: str | None = None):
    parts = urlsplit(url)
    route, _, fragment_query = parts.fragment.partition("?")
    if not credentials.uis_sign_in(url) or parts.path not in ("/ac", "/ac/") or route != "/index":
        return None
    fields = parse_qs("&".join((parts.query, fragment_query)))
    contexts = fields.get("lck", [])
    raw_entities = fields.get("entityId", [])
    if len(raw_entities) != 1 or len(contexts) != 1 or len(contexts[0]) > 4096:
        return None
    raw_entity = raw_entities[0]
    if entity_id is not None and raw_entity != entity_id:
        return None
    if host is not None:
        entity_parts = urlsplit(raw_entity)
        if entity_parts.scheme != "https" or entity_parts.netloc != host:
            return None
    return {"lck": contexts[0], "entityId": raw_entity}


def enrolled_credentials(root):
    raw = (
        credentials.read_otp_credential(root)
        if sys.platform == "win32"
        else credentials.read_rn_credential(OTP_HELPER)
    )
    if raw is None:
        return None
    try:
        otp = json.loads(raw)
        account = credentials.Credential(**json.loads(credentials.read_credential(root) or b"null"))
        seed = otp["secret"]
        if account.username != otp["username"] or not isinstance(seed, str):
            return None
        cleaned = re.sub(r"[\s-]+", "", seed).upper()
        key = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))
        return (account, key) if key else None
    except (ValueError, TypeError, KeyError):
        return None


def totp(key, window):
    digest = hmac.digest(key, window.to_bytes(8, "big"), "sha1")
    offset = digest[-1] & 15
    number = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


async def next_code(root, key):
    now = time.time()
    if 30 - now % 30 < 3:
        await asyncio.sleep(30 - now % 30 + 0.2)
    window = int(time.time() // 30)
    (root / OTP_WINDOW).write_text(str(window), encoding="ascii")
    return totp(key, window)


async def response_json(response):
    if not response.ok:
        raise parsers.SourceError("request_failed", f"复旦 UIS 返回 HTTP {response.status}。")
    try:
        data = await response.json()
    except ValueError:
        raise parsers.changed("无法读取食堂的 UIS 认证响应。") from None
    if not isinstance(data, dict):
        raise parsers.changed("无法识别食堂的 UIS 认证响应。")
    return data


def requires_human(data):
    return any(data.get(field) in (True, 1, "1", "true") for field in HUMAN_CHECK_FIELDS)


def callback_url(document, *, host: str | None = None):
    if host is None:
        for candidate in CALLBACK.findall(html.unescape(document)):
            parts = urlsplit(candidate)
            if (urlunsplit((parts.scheme, parts.netloc, parts.path, "", "")) == CANTEEN_URL
                    and len(parse_qs(parts.query).get("ticket", [])) == 1):
                return candidate
        raise parsers.changed("复旦 UIS 没有返回食堂的官方回跳地址。")
    pattern = re.compile(rf'''https://{re.escape(host)}/[^\s"'<>]+''')
    for candidate in pattern.findall(html.unescape(document)):
        parts = urlsplit(candidate)
        if parts.scheme == "https" and parts.netloc == host and len(parse_qs(parts.query).get("ticket", [])) == 1:
            return candidate
    raise parsers.changed(f"复旦 UIS 没有返回 {host} 的官方回跳地址。")


def _password_enrollment(root):
    raw = credentials.read_credential(root)
    if raw is None:
        return None
    try:
        account = credentials.Credential(**json.loads(raw))
    except (ValueError, TypeError):
        return None
    return (account, None)


async def authenticate(page, root, attempt_file, enrollment):
    info = login_context(page.url)
    if info is None:
        raise login_required()

    async def check_browser():
        if login_context(page.url) != info or await page.locator(CAPTCHA_SELECTOR).count():
            raise login_required()

    callback = await _authenticate(page.context.request, info, root, attempt_file, enrollment, check_browser)
    await page.goto(callback, wait_until="commit", timeout=14000)


async def _authenticate(client, info, root, attempt_file, enrollment, before_submit=None, *, resolve_callback=callback_url):
    account, key = enrollment
    headers = {"Origin": UIS, "Referer": UIS + "/ac/"}
    methods = await response_json(await client.post(UIS + "/idp/authn/queryAuthMethods", data=info,
                                                  headers=headers, timeout=8000, max_redirects=0))
    entries = methods.get("data")
    if not isinstance(entries, list) or requires_human(methods):
        raise login_required()

    supplement_chain = None
    if methods.get("second") and methods.get("requestNumber"):
        supplement_chain = next(
            (
                entry for entry in entries
                if isinstance(entry, dict)
                and entry.get("authChainCode")
                and not requires_human(entry)
                and isinstance(entry.get("moduleCodes"), list)
                and "userAndOtp" in entry.get("moduleCodes")
            ),
            None,
        )

    chain = None if supplement_chain else next(
        (entry for entry in entries if isinstance(entry, dict) and entry.get("moduleCode") == "userAndPwd"),
        None,
    )
    if supplement_chain is None and (not chain or not chain.get("authChainCode") or requires_human(chain)):
        raise login_required()

    password = None
    if supplement_chain is None:
        public_key = await response_json(await client.get(UIS + "/idp/authn/getJsPublicKey",
                                                          headers=headers, timeout=8000, max_redirects=0))
        try:
            public_key = load_der_public_key(base64.b64decode(public_key["data"], validate=True))
            if not isinstance(public_key, rsa.RSAPublicKey):
                raise ValueError
            password = base64.b64encode(public_key.encrypt(account.password.encode(), padding.PKCS1v15())).decode()
        except (KeyError, TypeError, ValueError):
            raise parsers.changed("无法识别复旦 UIS 公钥。") from None

    marker = root / attempt_file
    if before_submit is not None:
        await before_submit()
    window_file = root / OTP_WINDOW
    if (key is not None and window_file.exists()
            and window_file.read_text(encoding="ascii") == str(int(time.time() // 30))):
        raise parsers.SourceError("request_failed", "本轮 UIS 动态口令已提交，请等待下个口令周期再试。")
    try:
        marker.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        raise login_required() from None
    active_chain = supplement_chain or chain
    request_type = methods.get("requestType") or active_chain.get("requestType") or "chain_type"

    async def execute(payload):
        response = await response_json(await client.post(AUTH_EXECUTE,
            data={**info, "requestType": request_type, **payload}, headers=headers, timeout=8000, max_redirects=0))
        if str(response.get("code")) != "200" or requires_human(response):
            raise login_required()
        return response

    if supplement_chain is not None:
        if key is None or methods.get("userName") not in (None, "", account.username):
            raise login_required()
        code = await next_code(root, key)
        first = await execute({
            "authModuleCode": "userAndOtp",
            "authChainCode": supplement_chain["authChainCode"],
            "requestNumber": methods["requestNumber"],
            "authPara": {"loginName": account.username, "otpCode": code},
        })
    else:
        first = await execute({"authModuleCode": "userAndPwd", "authChainCode": chain["authChainCode"],
                               "authPara": {"loginName": account.username, "password": password, "verifyCode": ""}})
        if first.get("second"):
            modules = first.get("moduleCodes")
            if (key is None or not isinstance(modules, list) or "userAndOtp" not in modules
                    or not first.get("authChainCode") or not first.get("requestNumber")
                    or first.get("userName") not in (None, "", account.username)):
                raise login_required()
            code = await next_code(root, key)
            first = await execute({"authModuleCode": "userAndOtp", "authChainCode": first["authChainCode"],
                                   "requestNumber": first["requestNumber"],
                                   "authPara": {"loginName": account.username, "otpCode": code}})
    token = first.get("loginToken")
    if first.get("second") or not isinstance(token, str) or not token:
        raise login_required()
    redirect = await client.post(UIS + "/idp/authCenter/authnEngine", form={"loginToken": token},
                                 headers=headers, timeout=8000, max_redirects=0)
    if redirect.status in (302, 303):
        target = redirect.headers.get("location", "")
    elif redirect.ok:
        target = await redirect.text()
    else:
        raise parsers.SourceError("request_failed", "复旦 UIS 的食堂回跳失败。")
    return resolve_callback(target)


async def authenticate_service_http(
    client, root, attempt_file,
    *, entry_url: str, target_host: str, allow_password_only: bool = False,
    resolve_callback=None,
):
    """Establish a campus HTTP session via official UIS CAS without launching Chromium."""
    marker = root / attempt_file
    if marker.exists():
        return False
    enrollment = await asyncio.to_thread(enrolled_credentials, root)
    if enrollment is None and allow_password_only:
        enrollment = await asyncio.to_thread(_password_enrollment, root)
    if enrollment is None:
        return False

    url = entry_url
    for expected in ("/authserver/login", "/idp/authCenter/authenticate", "/ac/"):
        response = await client.get(url, timeout=8000, max_redirects=0)
        try:
            location = response.headers.get("location")
            if not 300 <= response.status < 400 or not location:
                return False
            url = urljoin(url, location)
        finally:
            await response.dispose()
        try:
            parts = browser.https_parts(url)
        except ValueError:
            return False
        if parts.netloc != "id.fudan.edu.cn" or parts.path != expected:
            return False

    info = login_context(
        url,
        entity_id=CANTEEN_ORIGIN if entry_url == CANTEEN_URL else None,
        host=target_host,
    )
    if info is None:
        return False
    callback_fn = resolve_callback or (
        callback_url if entry_url == CANTEEN_URL else (lambda doc: callback_url(doc, host=target_host))
    )
    try:
        url = await _authenticate(
            client, info, root, attempt_file, enrollment, resolve_callback=callback_fn,
        )
    except parsers.SourceError:
        if marker.exists():
            raise
        return False

    for _ in range(5):
        response = await client.get(url, timeout=8000, max_redirects=0)
        try:
            if response.status == 200:
                if browser.auth_html(await response.text()):
                    break
                return True
            location = response.headers.get("location")
            if not 300 <= response.status < 400 or not location:
                break
            url = urljoin(url, location)
            if browser.https_parts(url).netloc != target_host:
                break
        finally:
            await response.dispose()
    raise login_required()


async def authenticate_http(client, root, attempt_file):
    """Establish the my.fudan session via its official canteen UIS service."""
    return await authenticate_service_http(
        client, root, attempt_file,
        entry_url=CANTEEN_URL, target_host="my.fudan.edu.cn", resolve_callback=callback_url,
    )
