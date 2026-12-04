import asyncio
import json
import re
import subprocess
import sys
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError

from .parsers import SourceError

ATTEMPT = "automatic-login.pending"
RN_HELPER = Path("/opt/fudan-course-mcp/deploy/read-rn-credential")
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


def keychain(root: Path, action: str, payload: bytes | None = None) -> bytes | None:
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
    if sys.platform == "darwin":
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
