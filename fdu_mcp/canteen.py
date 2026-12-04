"""Read the school's live canteen counts."""
import asyncio
import re
from contextlib import suppress
from datetime import datetime
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from pydantic import BaseModel

from . import academic, browser, credentials, live, parsers as p

URL = "https://my.fudan.edu.cn/simple_list/stqk"
ATTEMPT = "canteen-login.pending"
CAMPUSES = ("邯郸", "枫林", "江湾", "张江")
ARRAY = re.compile(r"""\[(?:[^\[\]'"]|'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*")*\]""", re.S)
CLOSED = re.compile(r"(?:仅|只)(?:在|于)?[^。]{0,100}(?:开放|提供|显示|更新)")


class Canteen(BaseModel):
    campus: str
    name: str
    current: int
    capacity: int | None = None
    occupancy: float | None = None


class Result(BaseModel):
    status: p.Status
    message: str
    source: str = URL
    fetched_at: datetime | None = None
    available: bool | None = None
    items: list[Canteen] | None = None


def count(value):
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        return int(value)
    return value if type(value) is int and value >= 0 else None


def parse(html):
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.find_all("script"):
        arrays = []
        for match in ARRAY.finditer(script.string or ""):
            with suppress(ValueError):
                arrays.append(academic.javascript_literal(match[0], 0))
        groups = []
        for names, people, capacities in zip(arrays, arrays[1:], arrays[2:]):
            if (names and len(names) == len(people) == len(capacities)
                    and all(isinstance(name, str) and re.search(r"[\u4e00-\u9fff]", name) for name in names)
                    and all(count(n) is not None for n in people)
                    and all(n in (None, "") or count(n) is not None for n in capacities)):
                groups.append(list(zip(names, people, capacities)))
        if len(groups) == len(CAMPUSES):
            output = []
            for campus, group in zip(CAMPUSES, groups):
                for name, raw_current, raw_capacity in group:
                    current, capacity = count(raw_current), count(raw_capacity)
                    output.append(Canteen(campus=campus, name=" ".join(name.split()), current=current,
                                          capacity=capacity, occupancy=current / capacity if capacity else None))
            return True, output, "已读取食堂实时人数。"
    text = soup.get_text(" ", strip=True)
    if len(text) <= 300 and CLOSED.search(text):
        return False, [], text
    raise p.changed("食堂页面未返回可识别的人数或开放说明。")


def present(html, campus):
    available, items, message = parse(html)
    if campus:
        items = [item for item in items if item.campus == campus]
    return Result(status="ok" if items else "empty", message=message, items=items,
                  available=available, fetched_at=datetime.now(p.TZ))


async def read(context, root, operation):
    page = None
    try:
        try:
            return present(await browser.get_body(context, URL, URL), operation.campus)
        except p.SourceError as error:
            if error.status not in {"login_required", "structure_changed"}:
                raise
        page = await context.new_page()
        await page.goto(URL, wait_until="commit", timeout=14000)
        submitted = False
        loop = asyncio.get_running_loop()
        until = loop.time() + 30
        while loop.time() < until:
            with suppress(browser.BrowserError):
                if credentials.uis_sign_in(page.url) and not submitted:
                    if await page.locator(credentials.VERIFY_SELECTOR).count():
                        raise browser.login_required()
                    if (root / ATTEMPT).exists() and await page.locator(credentials.ACCOUNT_SELECTOR).count():
                        raise browser.login_required()
                    submitted = await credentials.submit_password(page, root, keyboard=True, attempt_file=ATTEMPT)
                if urlsplit(page.url).netloc == "my.fudan.edu.cn":
                    with suppress(p.SourceError):
                        result = present(await page.content(), operation.campus)
                        credentials.reset_attempt(root, attempt_file=ATTEMPT)
                        return result
            await asyncio.sleep(0.35)
        if browser.auth_url(page.url):
            raise browser.login_required()
        raise p.changed("食堂页面未返回可识别的数据。")
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError, TimeoutError):
        return Result(status="request_failed", message="食堂人数查询连接失败或超时。")
    finally:
        if page is not None:
            with suppress(browser.BrowserError):
                await page.close()


async def query(operation):
    try:
        shared = await live.relay(browser.state_dir(), operation, Result)
        if shared is not None:
            return shared
        with browser.profile_lock() as root:
            async with browser.browser(root) as context:
                return await read(context, root, operation)
    except p.SourceError as error:
        return Result(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError, TimeoutError):
        return Result(status="request_failed", message="食堂人数查询连接失败或超时。")
