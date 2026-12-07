import asyncio
import base64
import json
import re
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

if sys.platform == "win32":
    try:
        import win32crypt
    except ImportError:
        win32crypt = None
else:
    win32crypt = None

from playwright.async_api import Error as BrowserError

from .parsers import SourceError

ATTEMPT = "automatic-login.pending"
WIN_CREDENTIAL_FILE = "uis-credential.dpapi"
WIN_OTP_FILE = "uis-otp.dpapi"
RN_HELPER = Path("/opt/fudan-course-mcp/deploy/read-rn-credential")
RN_FORUM_HELPER = RN_HELPER.with_name("read-rn-forum-credential")
ACCOUNT_SELECTOR = (
    'input[autocomplete="username"]:visible, input[name="username"]:visible, '
    'input[placeholder*="学工号"]:visible, input[placeholder*="学号"]:visible, '
    'input[placeholder*="账号"]:visible, input[placeholder*="用户名"]:visible'
)
VERIFY_SELECTOR = (
    'input[autocomplete="one-time-code"]:visible, input[placeholder*="验证码"]:visible, '
    'input[name*="captcha" i]:visible, iframe[src*="captcha" i]:visible, '
    '[class*="geetest_panel"]:visible'
)


@dataclass(frozen=True, repr=False)
class Credential:
    username: str
    password: str


def win_credential(
    root: Path,
    action: str,
    payload: bytes | None = None,
    *,
    filename: str = WIN_CREDENTIAL_FILE,
) -> bytes | None:
    path = root / filename
    if action == "remove":
        path.unlink(missing_ok=True)
        if filename == WIN_CREDENTIAL_FILE:
            (root / WIN_OTP_FILE).unlink(missing_ok=True)
        return None
    if win32crypt is None:
        if action == "read":
            return None
        raise SourceError("request_failed", "当前环境缺少 pywin32，无法访问 Windows DPAPI 凭据保护。")
    if action == "read":
        if not path.is_file():
            return None
        try:
            data = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 0)[1]
            return data if 0 < len(data) <= 4096 else None
        except Exception:
            return None
    if action == "store":
        if payload is None:
            raise SourceError("invalid_input", "缺少凭据内容。")
        try:
            encrypted = win32crypt.CryptProtectData(payload, None, None, None, None, 0)
            temporary = root / f".{filename}.tmp"
            temporary.write_bytes(encrypted)
            temporary.replace(path)
            return b""
        except Exception:
            raise SourceError("request_failed", "无法使用 Windows DPAPI 保存登录凭据。") from None
    raise SourceError("invalid_input", f"不支持的凭据操作：{action}")


def normalize_totp_secret(secret: str) -> str:
    cleaned = re.sub(r"[\s-]+", "", str(secret or "")).upper()
    if not cleaned or len(cleaned) > 512:
        raise SourceError("invalid_input", "TOTP 密钥不能为空且长度不能超过 512。")
    try:
        decoded = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8), casefold=False)
    except (ValueError, TypeError):
        raise SourceError("invalid_input", "TOTP 密钥不是有效的 Base32 字符串。") from None
    if not decoded:
        raise SourceError("invalid_input", "TOTP 密钥无效。")
    return cleaned


def store_otp(root: Path, secret: str) -> None:
    if sys.platform != "win32":
        raise SourceError("unsupported", "当前平台请按 deploy/uis-totp.md 使用 Linux 凭据助手托管 TOTP。")
    raw_account = read_credential(root)
    if raw_account is None:
        raise SourceError("invalid_input", "请先运行 store-login 保存复旦 UIS 学号与密码。")
    try:
        account = Credential(**json.loads(raw_account))
    except (ValueError, TypeError):
        raise SourceError("invalid_input", "已保存的 UIS 凭据格式无效，请重新运行 store-login。") from None
    cleaned = normalize_totp_secret(secret)
    payload = json.dumps({"username": account.username, "secret": cleaned}).encode()
    win_credential(root, "store", payload, filename=WIN_OTP_FILE)
    reset_attempt(root, attempt_file="canteen-login.pending")


def read_otp_credential(root: Path) -> bytes | None:
    if sys.platform != "win32":
        return None
    return win_credential(root, "read", filename=WIN_OTP_FILE)


def remove_otp(root: Path) -> None:
    if sys.platform != "win32":
        raise SourceError("unsupported", "当前平台请按 deploy/uis-totp.md 移除托管 TOTP。")
    win_credential(root, "remove", filename=WIN_OTP_FILE)


def keychain(root: Path, action: str, payload: bytes | None = None) -> bytes | None:
    if sys.platform == "win32":
        return win_credential(root, action, payload)
    helper = root / "keychain-helper"
    if sys.platform != "darwin" or not helper.is_file():
        if action == "read":
            return None
        raise SourceError("request_failed", "请先在 Mac 运行 deploy/build-keychain-mac。")
    try:
        result = subprocess.run(
            [str(helper), action], input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=8, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise SourceError("request_failed", "无法访问 Mac 钥匙串。") from None
    if result.returncode == 44 and action == "read":
        return None
    if result.returncode != 0:
        raise SourceError("request_failed", "无法访问 Mac 钥匙串。")
    return result.stdout


def store(root: Path, username: str, password: str) -> None:
    if not username or not password or len(username) > 100 or len(password) > 512:
        raise ValueError("Invalid school credential")
    payload = json.dumps({"username": username, "password": password}).encode()
    keychain(root, "store", payload)
    reset_attempt(root)


def read_credential(root: Path) -> bytes | None:
    if sys.platform in {"darwin", "win32"}:
        return keychain(root, "read")
    return read_rn_credential(RN_HELPER)


def read_rn_credential(helper: Path) -> bytes | None:
    if sys.platform != "linux" or not helper.is_file():
        return None
    try:
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", str(helper)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 and 0 < len(result.stdout) <= 4096 else None


def reset_attempt(root: Path, *, attempt_file: str = ATTEMPT) -> None:
    (root / attempt_file).unlink(missing_ok=True)


def uis_sign_in(url: str) -> bool:
    parts = urlsplit(url)
    return (
        parts.scheme == "https" and parts.netloc == "id.fudan.edu.cn"
        and (parts.path == "/ac" or parts.path.startswith("/ac/"))
    )


async def submit_password(page, root: Path, *, keyboard: bool = False, attempt_file: str = ATTEMPT) -> bool:
    attempt_path = root / attempt_file
    if attempt_path.exists() or not uis_sign_in(page.url):
        return False

    account = page.locator(ACCOUNT_SELECTOR)
    password = page.locator('input[type="password"]:visible')
    submit = page.get_by_role("button", name=re.compile(r"^\s*登\s*录\s*$"))
    challenge = page.locator(VERIFY_SELECTOR)
    if (await account.count(), await password.count(), await submit.count()) != (1, 1, 1):
        return False
    if await challenge.count():
        return False
    if keyboard:
        # The Canvas UIS entry initializes its login form after the inputs first appear.
        await asyncio.sleep(2.5)
        if not uis_sign_in(page.url) or await challenge.count():
            return False

    try:
        payload = await asyncio.to_thread(read_credential, root)
        if payload is None or not uis_sign_in(page.url):
            return False
        credential = Credential(**json.loads(payload))
    except (SourceError, TypeError, ValueError):
        return False

    # Only one submission before manual recovery, even across processes.
    try:
        attempt_path.touch(mode=0o600, exist_ok=False)
    except FileExistsError:
        return False
    try:
        if keyboard:
            await account.fill("", timeout=6500)
            await account.press_sequentially(credential.username, delay=40, timeout=8000)
        else:
            await account.fill(credential.username, timeout=2000)
        if not uis_sign_in(page.url) or await challenge.count():
            return False
        if keyboard:
            await password.fill("", timeout=6500)
            await password.press_sequentially(credential.password, delay=40, timeout=8000)
            await password.press("Tab")
        else:
            await password.fill(credential.password, timeout=2000)
        if not uis_sign_in(page.url) or await challenge.count():
            if uis_sign_in(page.url):
                await password.fill("", timeout=500)
            return False
        await submit.click(timeout=9000 if keyboard else 3000)
        return True
    except BrowserError:
        if uis_sign_in(page.url):
            with suppress(BrowserError):
                await password.fill("", timeout=500)
        return False
