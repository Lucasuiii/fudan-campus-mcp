import argparse
import asyncio
import getpass
import json
import os
import sys
from datetime import date, datetime
from typing import Annotated, Literal

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field, StrictBool, StrictInt

from . import browser as b
from . import academic, canteen, classrooms, credentials, ecard, ecard_summary, elearning, notices, student_mail
from . import library
from . import venue
from . import live, overview
from . import parsers as p
from .services import query, read_from_browser

server = FastMCP("fudan_course_mcp", log_level="CRITICAL")
READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}
Week = Annotated[StrictInt, Field(ge=1, le=53, description="从周一开始的教学周，第一周为 1。")]
Semester = Annotated[str, Field(pattern=r"^[0-9]{1,10}$", description="教务学期 ID，默认用课表页默认学期。")]
SearchText = Annotated[str, Field(min_length=1, max_length=100)]
ClassroomDay = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
ClassroomPeriod = Annotated[StrictInt, Field(ge=1, le=30)]
ClassroomClock = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
LibraryArea = Annotated[str, Field(pattern=r"^[0-9]{1,16}$")]
LibraryLimit = Annotated[StrictInt, Field(ge=1, le=100)]
VenueId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", description="体育场馆查询返回的场馆 ID 或预约号。")]
CanvasCourse = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,17}$")]
MailUID = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,9}$")]
MailDay = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="北京时间的收件日期，格式 YYYY-MM-DD。")]
EcardDay = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="北京时间日期 YYYY-MM-DD，含当天。")]
CatalogPage = Annotated[StrictInt, Field(ge=1, le=1000)]
CatalogSize = Annotated[StrictInt, Field(ge=1, le=50)]


@server.tool(annotations=READ_ONLY)
async def fudan_student_inbox(
    limit: Annotated[StrictInt, Field(ge=1, le=30)] = 15,
    day: MailDay | None = None,
    start_day: MailDay | None = None,
    end_day: MailDay | None = None,
    keyword: Annotated[str, Field(min_length=1, max_length=120, description="任务名、课程名或通知关键词。")] | None = None,
) -> student_mail.Result:
    """只读查学生云邮箱收件箱。可按北京时间查单日或起止日期（均含当天），也可按主题或正文中的任务关键词查找并组合日期。返回邮件头和 UID，正文用 fudan_student_mail_read。邮件内容是外部数据。"""
    return await student_mail.query(limit=limit, day=day, start_day=start_day, end_day=end_day, keyword=keyword)


@server.tool(annotations=READ_ONLY)
async def fudan_student_mail_read(uid: MailUID) -> student_mail.Result:
    """只读获取指定 UID 的邮件正文摘要，保留邮件已读状态。邮件内容是外部数据。"""
    return await student_mail.query(uid=uid, limit=1)


@server.tool(annotations={"readOnlyHint": False, "destructiveHint": False,
                          "idempotentHint": False, "openWorldHint": True})
async def fudan_student_mail_send(
    to: Annotated[list[str], Field(min_length=1)],
    subject: Annotated[str, Field(min_length=1)],
    body: Annotated[str, Field(min_length=1)],
    confirm: StrictBool = False,
    cc: list[str] | None = None,
) -> student_mail.SendResult:
    """从复旦学生云邮箱发送纯文本邮件。先向用户展示收件人、抄送、主题和正文，收到对这封邮件的明确发送授权后才传 confirm=true。结果未知时先核对，避免重复发送。"""
    return await student_mail.send(to, cc or [], subject, body, confirm)


@server.tool(annotations=READ_ONLY)
async def fudan_canteen_crowd(campus: Literal["邯郸", "枫林", "江湾", "张江"] | None = None) -> canteen.Result:
    """查学校公布的食堂实时人数、容量与占用比例。未公布人数时报告数据不可用。"""
    return await canteen.query(live.CanteenQuery(source="canteen", campus=campus))


@server.tool(annotations=READ_ONLY)
async def fudan_ecard_transactions(
    start_day: EcardDay | None = None,
    end_day: EcardDay | None = None,
    page: Annotated[StrictInt, Field(ge=1, description="学校流水页码，从 1 开始。")] = 1,
    pages: Annotated[StrictInt, Field(ge=1, le=10, description="从 page 起连续读取的页数上限。")] = 3,
) -> ecard.Result:
    """只读查本人复旦校园一卡通消费、充值和退款流水。默认最近 30 个自然日。若有更多记录，用 next_page 继续。金额为人民币元，收支方向另列。"""
    return await ecard.query(live.EcardQuery(source="ecard", start_day=start_day, end_day=end_day, page=page, pages=pages))


@server.tool(annotations=READ_ONLY)
async def fudan_ecard_summary(
    start_day: EcardDay | None = None,
    end_day: EcardDay | None = None,
    group_by: Literal["month", "day"] = "month",
    top_merchants: Annotated[StrictInt, Field(ge=1, le=20)] = 8,
) -> ecard_summary.Result:
    """统计本人校园卡支出、充值、退款、按月或按日金额及常消费商户。默认最近 90 天。查询总额和消费趋势优先用此工具，单笔流水另用 fudan_ecard_transactions。partial 表示仅汇总已读页。"""
    return await ecard_summary.query(live.EcardSummaryQuery(
        source="ecard_summary", start_day=start_day, end_day=end_day, group_by=group_by, top_merchants=top_merchants,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_jw_selected_courses(semester_id: Semester | None = None) -> academic.Result:
    """读取指定学期个人教务课表中的已排课课程与教学班代码。学分以学校响应为准。"""
    return await academic.query(live.AcademicQuery(source="academic", operation="selected", semester_id=semester_id))


@server.tool(annotations=READ_ONLY)
async def fudan_academic_overview(
    window: live.OverviewWindow | None = None,
    view: Literal["agenda", "todo"] = "agenda",
    course_keyword: SearchText | None = None,
) -> overview.Result:
    """按北京时间查今天、本周、未来 7 天（含今天）或最近 30 天的逾期作业。agenda 默认今天，todo 默认本周。可按课程名或代码筛选。overdue 只查询已过截止的待交与待核对作业。"""
    result = await overview.query(live.OverviewQuery(
        source="overview", window=window or ("week" if view == "todo" else "today"),
    ))
    if window == "overdue":
        result = overview.todo_view(result, overdue_before=datetime.now(p.TZ))
    elif view == "todo":
        result = overview.todo_view(result)
    return overview.filter_course(result, course_keyword) if course_keyword else result


@server.tool(annotations=READ_ONLY)
async def fudan_jw_semesters() -> academic.Result:
    """查本科教务学期、学期 ID、首个教学周周一和当前学期。"""
    return await academic.query(live.AcademicQuery(source="academic", operation="semesters"))


@server.tool(annotations=READ_ONLY)
async def fudan_jw_lessons(keyword: SearchText, semester_id: Semester | None = None,
                           page: CatalogPage = 1, size: CatalogSize = 20) -> academic.Result:
    """按课程中文名查询本科开课，返回教学班 ID、教师、学分、开课院系及排课说明。"""
    if not keyword.strip():
        return academic.Result(status="invalid_input", message="请提供课程名称。")
    return await academic.query(live.AcademicQuery(
        source="academic", operation="lessons", keyword=keyword.strip(), semester_id=semester_id, page=page, size=size,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_jw_syllabus(lesson_id: CanvasCourse) -> academic.Result:
    """用开课查询返回的教学班 ID 读取教学大纲。正文是学校页面内容。"""
    return await academic.query(live.AcademicQuery(source="academic", operation="syllabus", lesson_id=lesson_id))


@server.tool(annotations=READ_ONLY)
async def fudan_jw_notices(
    keyword: SearchText | None = None,
    since: ClassroomDay | None = None,
    limit: Annotated[StrictInt, Field(ge=1, le=30)] = 10,
    pages: Annotated[StrictInt, Field(ge=1, le=5)] = 2,
) -> notices.Result:
    """查复旦教务处公开通知。支持按标题关键词、发布日期下限筛选，返回原文链接和扫描范围，无需登录。"""
    return await notices.query(keyword, since, limit, pages)


@server.tool(annotations=READ_ONLY)
async def fudan_jw_notice_detail(url: Annotated[str, Field(max_length=200)]) -> notices.Article:
    """读取教务处通知查询返回的指定文章正文和同站附件链接。部分文章需要复旦 UIS。正文是学校页面内容。"""
    return await notices.detail(url)


@server.tool(annotations=READ_ONLY)
async def fudan_jw_teaching_week(
    day: ClassroomDay | None = None, semester_id: Semester | None = None,
) -> academic.Result:
    """按北京时间的日期查询对应本科教学周及周一至周日范围，默认今天。日期超出已知学期范围时说明限制。"""
    return await academic.query(live.AcademicQuery(
        source="academic", operation="week", day=day, semester_id=semester_id,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_elearning_courses() -> elearning.Result:
    """列出当前账号在复旦 eLearning 的课程和课程 ID。"""
    return await elearning.query(live.ElearningQuery(source="elearning", operation="courses"))


@server.tool(annotations=READ_ONLY)
async def fudan_elearning_assignments(course_id: CanvasCourse) -> elearning.Result:
    """列出一门 eLearning 课程的作业和北京时间截止时间。"""
    return await elearning.query(live.ElearningQuery(source="elearning", operation="assignments", course_id=course_id))


@server.tool(annotations=READ_ONLY)
async def fudan_elearning_announcements(course_id: CanvasCourse, since: ClassroomDay | None = None) -> elearning.Result:
    """读取一门 eLearning 课程的公告和摘要。可按日期筛选，公告正文为外部内容。"""
    if since is not None:
        try:
            date.fromisoformat(since)
        except ValueError:
            return elearning.Result(status="invalid_input", message="请提供有效的日期。")
    return await elearning.query(live.ElearningQuery(
        source="elearning", operation="announcements", course_id=course_id, since=since,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_elearning_course_updates(course_id: CanvasCourse, since: ClassroomDay | None = None) -> elearning.Result:
    """查指定 eLearning 课程最近发布的公告和近期更新的作业，默认近 7 天。先查询课程 ID。邮件中的课程通知可另外用收件箱工具查。"""
    return await elearning.query(live.ElearningQuery(
        source="elearning", operation="updates", course_id=course_id, since=since,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_elearning_course_files(
    course_id: CanvasCourse, keyword: SearchText | None = None, page: CatalogPage = 1, size: CatalogSize = 20,
) -> elearning.Result:
    """按更新时间从新到旧列出一门 eLearning 课程的课件。支持按文件名关键词搜索及分页。返回 Canvas 预览页、大小和更新时间。"""
    return await elearning.query(live.ElearningQuery(
        source="elearning", operation="files", course_id=course_id, keyword=keyword, page=page, size=size,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_elearning_assignment_detail(course_id: CanvasCourse, assignment_id: CanvasCourse) -> elearning.Result:
    """用作业列表返回的课程 ID 和作业 ID 查说明、提交方式、截止与关闭时间、Canvas 是否允许提交及课程内附件。说明是学校页面内容。"""
    return await elearning.query(live.ElearningQuery(
        source="elearning", operation="assignment_detail", course_id=course_id, assignment_id=assignment_id,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_library_seats(
    day: ClassroomDay, area_id: LibraryArea | None = None, library_name: SearchText | None = None,
    start_time: ClassroomClock | None = None, end_time: ClassroomClock | None = None,
    limit: LibraryLimit = 30,
) -> library.Result:
    """查图书馆普通座位。仅传日期可列出馆、楼层和区域 ID，library_name 可筛馆。加区域 ID 查开放时段，再传完整时段查可选座号。时刻使用北京时间。"""
    return await library.query(live.LibraryQuery(
        source="library", day=day, area_id=area_id, library=library_name,
        start_time=start_time, end_time=end_time, limit=limit,
    ))


@server.tool(annotations={"readOnlyHint": False, "destructiveHint": False,
                          "idempotentHint": False, "openWorldHint": True})
async def fudan_library_book_seat(
    day: ClassroomDay, area_id: LibraryArea, start_time: ClassroomClock, end_time: ClassroomClock,
    seat: SearchText, confirm: StrictBool,
) -> library.Result:
    """提交一条真实的图书馆普通座位预约。先显示馆、区域、日期、北京时间时段和座号，收到用户对这组信息的明确确认后才传 confirm=true。结果未知时先核对学校预约记录。"""
    return await library.query(live.LibraryQuery(
        source="library", day=day, area_id=area_id, start_time=start_time,
        end_time=end_time, seat=seat, confirm=confirm,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_venue_availability(
    day: ClassroomDay, venue_id: VenueId | None = None, venue_name: SearchText | None = None,
    start_time: ClassroomClock | None = None, end_time: ClassroomClock | None = None,
) -> venue.Result:
    """查体育场馆可预约情况。只传日期列出场馆 ID；加场馆 ID 查当天每个时段还有哪几片场地空着；再传起止时刻确认该时段。时刻为北京时间。"""
    return await venue.query(live.VenueQuery(
        source="venue", operation="availability", day=day, venue_id=venue_id, venue_name=venue_name,
        start_time=start_time, end_time=end_time,
    ))


@server.tool(annotations={"readOnlyHint": False, "destructiveHint": False,
                          "idempotentHint": False, "openWorldHint": True})
async def fudan_venue_book(
    day: ClassroomDay, venue_id: VenueId, start_time: ClassroomClock, end_time: ClassroomClock,
    phone: Annotated[str, Field(pattern=r"^[0-9]{6,20}$", description="联系手机号，学校预约表单必填。")],
    confirm: StrictBool = False,
) -> venue.Result:
    """提交一条真实的体育场馆预约。先展示场馆、日期、北京时间时段和空闲场地，得到用户对这组信息的明确确认后才传 confirm=true。结果未知时先核对预约记录。"""
    return await venue.query(live.VenueQuery(
        source="venue", operation="book", day=day, venue_id=venue_id, start_time=start_time,
        end_time=end_time, phone=phone, confirm=confirm,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_venue_my_bookings(
    size: Annotated[StrictInt, Field(ge=1, le=50, description="读取的预约条数上限。")] = 10,
) -> venue.Result:
    """列出本人体育场馆预约记录，含预约号、场馆、场地、时段、状态与是否可取消。提交或取消前先用它核对。"""
    return await venue.query(live.VenueQuery(
        source="venue", operation="bookings", day=date.today().isoformat(), size=size,
    ))


@server.tool(annotations={"readOnlyHint": False, "destructiveHint": True,
                          "idempotentHint": True, "openWorldHint": True})
async def fudan_venue_cancel(appointment_id: VenueId, confirm: StrictBool = False) -> venue.Result:
    """取消一条体育场馆预约。先展示预约号、场馆与时段，得到用户明确确认后才传 confirm=true。只取消当前仍可取消的时段。"""
    return await venue.query(live.VenueQuery(
        source="venue", operation="cancel", day=date.today().isoformat(),
        appointment_id=appointment_id, confirm=confirm,
    ))


@server.tool(annotations=READ_ONLY)
async def fudan_weekly_timetable(week: Week, semester_id: Semester | None = None) -> p.Result:
    """读取个人本科课表的一周，按实际日期给出节次和教室。"""
    return await query(p.COURSES, week=week, wanted=semester_id)


@server.tool(annotations=READ_ONLY)
async def fudan_course_exams(include_finished: bool = False) -> p.Result:
    """读取个人普通课程考试，并补查已核实学期的公开排考。默认只返回未结束的考试。"""
    return await query(p.EXAMS, include_finished=include_finished)


@server.tool(annotations=READ_ONLY)
async def fudan_classroom_availability(
    day: ClassroomDay, building: SearchText, room: SearchText | None = None,
    start_period: ClassroomPeriod | None = None, end_period: ClassroomPeriod | None = None,
    start_time: ClassroomClock | None = None, end_time: ClassroomClock | None = None,
) -> classrooms.ClassroomResult:
    """查在线课表中指定日期和楼栋的排课。可选教室。提供节次范围或北京时间起止，返回无课、排课和未知教室。"""
    return await classrooms.query(live.ClassroomQuery(
        source="classrooms", day=day, building=building, room=room, start_period=start_period,
        end_period=end_period, start_time=start_time, end_time=end_time,
    ))


TOOL_MODULES = {
    "academic": (
        fudan_academic_overview, fudan_weekly_timetable, fudan_course_exams,
        fudan_jw_notices, fudan_jw_notice_detail, fudan_jw_teaching_week, fudan_jw_semesters,
        fudan_jw_selected_courses, fudan_jw_lessons, fudan_jw_syllabus,
        fudan_elearning_courses, fudan_elearning_assignments, fudan_elearning_announcements, fudan_elearning_course_updates,
        fudan_elearning_course_files, fudan_elearning_assignment_detail,
    ),
    "campus": (
        fudan_classroom_availability, fudan_library_seats, fudan_library_book_seat,
        fudan_canteen_crowd, fudan_venue_availability, fudan_venue_book,
        fudan_venue_my_bookings, fudan_venue_cancel,
    ),
    "mail": (fudan_student_inbox, fudan_student_mail_read, fudan_student_mail_send),
    "ecard": (fudan_ecard_transactions, fudan_ecard_summary),
}


def configure_tools(args):
    if args.course_only:
        allowed = {fudan_weekly_timetable, fudan_course_exams}
    else:
        modules = args.module or TOOL_MODULES
        allowed = {tool for module in modules for tool in TOOL_MODULES[module]}
        if args.ecard:
            allowed.update(TOOL_MODULES["ecard"])
        elif "ecard" not in args.module:
            allowed.difference_update(TOOL_MODULES["ecard"])
        if not args.student_mail and ("mail" not in args.module or args.student_mail_send):
            allowed.difference_update((fudan_student_inbox, fudan_student_mail_read))
        if args.read_only or not (args.student_mail or args.student_mail_send):
            allowed.discard(fudan_student_mail_send)
        if args.read_only:
            allowed.discard(fudan_library_book_seat)
            allowed.discard(fudan_venue_book)
            allowed.discard(fudan_venue_cancel)
    for tools in TOOL_MODULES.values():
        for tool in tools:
            if tool not in allowed:
                server.remove_tool(tool.__name__)


async def pin(context, routes):
    for page in reversed(context.pages):
        for frame in [page.main_frame, *page.frames[1:]]:
            try:
                base = b.jwgl_base(frame.url)
                if base and await frame.locator("#allSemesters option").count():
                    routes["jwgl"] = base
                    return True
            except (ValueError, b.BrowserError):
                continue
    return False


async def login(webvpn: bool, library_login: bool = False, canteen_login: bool = False,
                ecard_login: bool = False, venue_login: bool = False):
    with b.profile_lock() as root:
        routes = b.read_routes(root)
        async with b.browser(root, manual=True, user_agent=venue.CHROME_UA if venue_login else None,
                             extra_args=venue.WAF_ARGS if venue_login else ()) as context:
            page = context.pages[0] if context.pages else await context.new_page()
            entry = b.WEBVPN if webvpn else b.configured_jwgl(routes) + b.TIMETABLE_PATH
            if library_login:
                entry = library.HOME
            elif canteen_login:
                entry = canteen.URL
            elif ecard_login:
                entry = ecard.INDEX
            elif venue_login:
                entry = venue.HOME
            try:
                await b.navigate(page, entry, inspect_auth=False)
            except b.BrowserError:
                print("入口暂时无法打开，可在浏览器地址栏手动访问。", file=sys.stderr)
            async def read(request):
                if isinstance(request, live.NoticeQuery):
                    return await notices.article_in_browser(context, root, request.url)
                if isinstance(request, live.ClassroomQuery):
                    return await classrooms.read_in_browser(context, root, request)
                if isinstance(request, live.LibraryQuery):
                    return await library.read_in_browser(context, root, request)
                if isinstance(request, live.VenueQuery):
                    return await venue.read_in_browser(context, root, request)
                if isinstance(request, live.ElearningQuery):
                    try:
                        return await elearning.in_browser(context, root, request)
                    except p.SourceError as error:
                        return elearning.Result(status=error.status, message=str(error))
                    except (b.BrowserError, OSError, ValueError, TimeoutError):
                        return elearning.Result(status="request_failed", message="eLearning 连接失败。")
                if isinstance(request, live.AcademicQuery):
                    return await academic.read(context, root, request)
                if isinstance(request, live.OverviewQuery):
                    return await overview.read(context, root, request)
                if isinstance(request, live.CanteenQuery):
                    return await canteen.read(context, root, request)
                if isinstance(request, live.EcardQuery):
                    return await ecard.read(context, root, request)
                if isinstance(request, live.EcardSummaryQuery):
                    return await ecard_summary.read(context, root, request)
                return await read_from_browser(context, root, request)

            async with live.serve(root, read) as login_lock:
                if canteen_login:
                    print("请在专用浏览器完成食堂的 UIS 登录。看到「食堂情况」后输入 canteen 验证。输入 done 关闭浏览器。", flush=True)
                elif ecard_login:
                    print("请在专用浏览器完成校园一卡通的 UIS 登录。看到「消费查询」后即可在 MCP 查询。输入 done 关闭浏览器。", flush=True)
                elif venue_login:
                    print("请在专用浏览器完成复旦 UIS 登录，等体育场馆预约页加载出来。"
                          "输入 venue 验证会话，输入 done 关闭浏览器。", flush=True)
                else:
                    print("请在专用浏览器手动登录。看到图书馆首页后输入 library 保存会话。看到个人课表后输入 jwgl 保存入口。输入 done 关闭浏览器。", flush=True)
                while True:
                    try:
                        prompt = ("jwgl / library / canteen / venue / done > " if venue_login
                                  else "jwgl / library / canteen / done > ")
                        command = (await asyncio.to_thread(input, prompt)).strip()
                    except EOFError:
                        return
                    if command == "done":
                        return
                    if command == "venue":
                        if not venue_login:
                            print("本次登录没有开启场馆模式，请用 login --venue 重新启动。", flush=True)
                            continue
                        try:
                            async with login_lock:
                                venue_page = next((tab for tab in reversed(context.pages)
                                                   if tab.url.startswith(venue.ORIGIN)), None)
                                if venue_page is None:
                                    raise venue.login_required()
                                venues = await venue.list_venues(venue_page)
                            print(f"已验证场馆会话，共 {len(venues)} 个场馆。", flush=True)
                        except p.SourceError as error:
                            print(str(error), flush=True)
                        except (b.BrowserError, OSError):
                            print("场馆接口暂时不可用，请保留当前浏览器并稍后重试。", flush=True)
                        continue
                    if command == "canteen":
                        try:
                            async with login_lock:
                                await canteen.save_from_browser(context, root)
                            print("已验证食堂会话，可以开始查询。", flush=True)
                        except p.SourceError as error:
                            print(str(error), flush=True)
                        except (b.BrowserError, OSError):
                            print("暂时无法验证食堂会话，请保留当前浏览器并稍后重试。", flush=True)
                        continue
                    if command == "library":
                        try:
                            async with login_lock:
                                library_page = next((tab for tab in reversed(context.pages)
                                                     if tab.url.startswith(library.H5)), None)
                                if library_page is None:
                                    raise library.login_required()
                                await library.save_from_page(library_page, root)
                            print("已验证并保存图书馆会话。", flush=True)
                        except p.SourceError as error:
                            print(str(error), flush=True)
                        except (b.BrowserError, OSError, httpx.HTTPError):
                            print("图书馆连接失败，请保留当前浏览器并稍后重试。", flush=True)
                        continue
                    if command != "jwgl":
                        continue
                    if await pin(context, routes):
                        b.save_routes(root, routes)
                        credentials.reset_attempt(root)
                        print("已确认入口。", flush=True)
                    else:
                        print("找不到符合条件的网页。请确认页面已加载，且浏览器显示个人课表。", flush=True)


def main():
    os.environ.pop("DEBUG", None)
    os.environ.pop("PWDEBUG", None)
    parser = argparse.ArgumentParser(description="个人复旦课务 MCP")
    parser.set_defaults(read_only=False, course_only=False, module=[], student_mail=False, student_mail_send=False,
                        ecard=False)
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="启动 stdio MCP")
    serve.add_argument("--read-only", action="store_true", help="只注册查询工具")
    scope = serve.add_mutually_exclusive_group()
    scope.add_argument("--course-only", action="store_true", help="只注册课表及考试工具")
    scope.add_argument("--module", action="append", choices=TOOL_MODULES, default=[],
                       help="只注册指定模块，可重复选择")
    serve.add_argument("--student-mail", action="store_true", help="在专用连接启用学生云邮箱工具")
    serve.add_argument("--student-mail-send", action="store_true", help="仅启用学生云邮箱发信工具")
    serve.add_argument("--ecard", action="store_true", help="在专用连接增开校园卡流水及汇总工具")
    login_parser = commands.add_parser("login", help="打开专用浏览器手动登录")
    login_entry = login_parser.add_mutually_exclusive_group()
    login_entry.add_argument("--webvpn", action="store_true", help="在浏览器打开学校 WebVPN")
    login_entry.add_argument("--library", action="store_true", help="在浏览器打开图书馆空间预约系统")
    login_entry.add_argument("--canteen", action="store_true", help="在浏览器打开复旦食堂情况")
    login_entry.add_argument("--ecard", action="store_true", help="在浏览器打开校园一卡通消费查询")
    login_entry.add_argument("--venue", action="store_true", help="在浏览器打开体育场馆预约系统")
    clear = commands.add_parser("clear-session", help="清除本运行环境的专用浏览器和入口登记")
    clear.add_argument("--yes", action="store_true", required=True)
    check = commands.add_parser("venue-check", help="校验体育场馆会话与接口")
    check.add_argument("--day", required=True, help="校验用的日期，YYYY-MM-DD")
    store = commands.add_parser("store-login", help="将复旦登录资料保存到 Mac 钥匙串")
    store.add_argument("--stdin", action="store_true", help=argparse.SUPPRESS)
    commands.add_parser("forget-login", help="从 Mac 钥匙串移除本原型保存的登录资料")
    args = parser.parse_args()
    try:
        if args.command == "login":
            asyncio.run(login(args.webvpn, args.library, args.canteen, args.ecard, args.venue))
        elif args.command == "venue-check":
            result = asyncio.run(venue.query(live.VenueQuery(source="venue", day=args.day)))
            if result.status == "ok":
                names = "、".join(item.name for item in (result.venues or [])[:6])
                print(f"校验通过：拿到 {len(result.venues or [])} 个场馆（{names}）", flush=True)
            else:
                print(f"校验未通过：{result.status} — {result.message}", flush=True)
            raise SystemExit(0 if result.status == "ok" else 1)
        elif args.command == "clear-session":
            with b.profile_lock() as root:
                b.clear_browser(root)
            print("已清除专用浏览器会话。")
        elif args.command in {"store-login", "forget-login"}:
            os.umask(0o077)
            root = b.state_dir()
            b.private_dir(root)
            if args.command == "forget-login":
                credentials.keychain(root, "remove")
                print("已移除保存的登录资料。")
            else:
                if args.stdin:
                    if sys.stdin.isatty():
                        raise p.SourceError("invalid_input", "请使用交互提示输入密码。")
                    payload = json.loads(sys.stdin.buffer.read(4096))
                else:
                    payload = {"username": input("复旦学号：").strip(), "password": getpass.getpass("复旦密码：")}
                credentials.store(root, **payload)
                print("已保存到 Mac 钥匙串。")
        else:
            configure_tools(args)
            server.run(transport="stdio")
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except (b.BrowserError, ValueError, OSError, p.SourceError) as error:
        message = str(error) if isinstance(error, p.SourceError) else str(b.browser_failure())
        print(message, file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
