import asyncio
from contextlib import suppress
from datetime import datetime

from . import browser as b
from . import live
from . import parsers as p
from . import published_exams

QUERY_LOCK = asyncio.Lock()


async def timetable_page(context, page, base: str, *, root=None):
    url = base + b.TIMETABLE_PATH
    try:
        html = await b.get_body(context, url, url)
    except p.SourceError as error:
        if error.status != "login_required":
            raise
        html = await asyncio.wait_for(b.timetable_html(page, base, root or b.state_dir()), timeout=52)
        if b.auth_html(html):
            raise b.login_required()
        if b.jwgl_base(page.url) != base:
            raise p.changed("课表页跳转到了无法识别的位置。")
    return html


async def timetable_data(context, page, base: str, wanted: str | None = None, *, root=None):
    html = await timetable_page(context, page, base, root=root)
    url = base + b.TIMETABLE_PATH
    semester_id, monday = p.semester(html, wanted)
    body = await b.get_body(context, f"{url}/semester/{semester_id}/print-data", url)
    return p.student_table(body), semester_id, monday


async def personal_exams(context, base: str, table: dict, include_finished: bool):
    url = f"{base}/student/for-std/exam-arrange/info/{p.student_id(table)}"
    return p.regular_exams(await b.get_body(context, url, base + b.TIMETABLE_PATH), include_finished)


def query_failure(source: str, error: Exception, **metadata) -> p.Result:
    problem = error if isinstance(error, p.SourceError) else b.browser_failure()
    return p.Result(status=problem.status, message=str(problem), source=source, **metadata)


async def read_from_browser(context, root, request: live.Query) -> p.Result:
    source = live.SOURCES[request.source]
    metadata = {}
    page = None
    try:
        routes = b.read_routes(root)
        if not routes.get("jwgl"):
            raise b.login_required()
        if source == p.COURSES and request.week is None:
            raise p.SourceError("invalid_input", "需要指定教学周。")
        base = b.configured_jwgl(routes)
        page = await context.new_page()
        await page.set_extra_http_headers({"Cache-Control": "no-cache", "Pragma": "no-cache"})
        if source == p.COURSES:
            table, semester_id, monday = await timetable_data(context, page, base, request.wanted, root=root)
            metadata.update(semester_id=semester_id, semester_start=monday, week=request.week)
            items = p.classes(table, monday, request.week)
        else:
            table, semester_id, monday = await timetable_data(context, page, base, root=root)
            metadata["semester_id"] = semester_id
            items = await personal_exams(context, base, table, request.include_finished)
            additional, report = await published_exams.supplement(table, monday, items, request.include_finished, root=root)
            metadata["supplement"] = report
            items.extend(additional)
            items.sort(key=lambda item: (item.date is None, item.date, item.starts_at is None, item.starts_at))
        return p.Result(
            status="ok" if items else "empty", source=source, items=items, fetched_at=datetime.now(p.TZ),
            stale=False, message="查询成功。" if items else "该来源在查询范围内没有事项。", **metadata,
        )
    except (p.SourceError, b.BrowserError, OSError, ValueError) as error:
        return query_failure(source, error, **metadata)
    finally:
        if page is not None and not page.is_closed():
            with suppress(b.BrowserError):
                await page.close()


async def query(source: str, *, week: int | None = None, wanted: str | None = None,
                include_finished: bool = False) -> p.Result:
    request = live.Query(source=live.SOURCE_KEYS[source], week=week, wanted=wanted,
                         include_finished=include_finished)
    async with QUERY_LOCK:
        try:
            active = await live.relay(b.state_dir(), request)
            if active is not None:
                return active
            with b.profile_lock() as root:
                if not (root / "chromium").exists():
                    raise b.login_required()
                async with b.browser(root) as context:
                    return await read_from_browser(context, root, request)
        except (p.SourceError, b.BrowserError, OSError, ValueError) as error:
            return query_failure(source, error)
