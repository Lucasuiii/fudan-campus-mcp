import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, model_validator

from . import parsers as p


SOURCES = {"courses": p.COURSES, "exams": p.EXAMS}
SOURCE_KEYS = {source: key for key, source in SOURCES.items()}
SOCKET_NAME = "browser.sock"


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["courses", "exams"]
    week: StrictInt | None = Field(default=None, ge=1, le=53)
    wanted: str | None = Field(default=None, pattern=r"^[0-9]{1,10}$")
    include_finished: bool = False


class ClassroomQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["classrooms"]
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    building: str = Field(min_length=1, max_length=100)
    room: str | None = Field(default=None, min_length=1, max_length=100)
    start_period: StrictInt | None = Field(default=None, ge=1, le=30)
    end_period: StrictInt | None = Field(default=None, ge=1, le=30)
    start_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class LibraryQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["library"]
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    area_id: str | None = Field(default=None, pattern=r"^[0-9]{1,16}$")
    library: str | None = Field(default=None, min_length=1, max_length=100)
    start_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    seat: str | None = Field(default=None, min_length=1, max_length=100)
    confirm: bool = False
    limit: StrictInt = Field(default=30, ge=1, le=100)


class ElearningQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["elearning"]
    operation: Literal["courses", "assignments", "announcements", "updates", "files", "assignment_detail"]
    course_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,17}$")
    since: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    assignment_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,17}$")
    keyword: str | None = Field(default=None, min_length=1, max_length=100)
    page: StrictInt = Field(default=1, ge=1, le=1000)
    size: StrictInt = Field(default=20, ge=1, le=50)


class AcademicQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["academic"]
    operation: Literal["semesters", "lessons", "syllabus", "selected", "week"]
    semester_id: str | None = Field(default=None, pattern=r"^[0-9]{1,10}$")
    lesson_id: str | None = Field(default=None, pattern=r"^[1-9][0-9]{0,17}$")
    keyword: str | None = Field(default=None, min_length=1, max_length=100)
    page: StrictInt = Field(default=1, ge=1, le=1000)
    size: StrictInt = Field(default=20, ge=1, le=50)
    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


OverviewWindow = Literal["today", "week", "next_7_days", "overdue"]


class OverviewQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["overview"]
    window: OverviewWindow


class CanteenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["canteen"]
    campus: Literal["邯郸", "枫林", "江湾", "张江"] | None = None


class EcardDateRange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    start_day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class EcardQuery(EcardDateRange):
    source: Literal["ecard"]
    page: StrictInt = Field(default=1, ge=1)
    pages: StrictInt = Field(default=3, ge=1, le=10)


class EcardSummaryQuery(EcardDateRange):
    source: Literal["ecard_summary"]
    group_by: Literal["month", "day"] = "month"
    top_merchants: StrictInt = Field(default=8, ge=1, le=20)


class NoticeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["notice"]
    url: str = Field(max_length=200)


class GradesQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["grades"]
    semester_id: str | None = Field(default=None, pattern=r"^[0-9]{1,10}$")
    include_rank: bool = True
    rank_start_semester: str | None = Field(default=None, min_length=1, max_length=40)
    rank_end_semester: str | None = Field(default=None, min_length=1, max_length=40)


class CurriculumQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["curriculum"]


class ElectricityQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["electricity"]
    records_limit: StrictInt = Field(default=10, ge=0, le=100)
    recharge_limit: StrictInt = Field(default=10, ge=0, le=50)


class EcardBalanceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["ecard_balance"]


class BusQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["bus"]
    from_campus: str | None = Field(default=None, min_length=1, max_length=40)
    to_campus: str | None = Field(default=None, min_length=1, max_length=40)
    holiday: bool | None = None
    after_time: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class EhallAppsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["ehall_apps"]
    keyword: str | None = Field(default=None, min_length=1, max_length=120)
    category: str | None = Field(default=None, min_length=1, max_length=60)
    limit: StrictInt = Field(default=30, ge=1, le=100)


class EhallReadQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    source: Literal["ehall_read"]
    url: str = Field(min_length=8, max_length=500)
    webvpn: bool = False
    wait_seconds: StrictInt = Field(default=3, ge=1, le=15)
    max_chars: StrictInt = Field(default=12000, ge=1000, le=50000)


Request = (Query | ClassroomQuery | LibraryQuery | ElearningQuery | AcademicQuery
           | OverviewQuery | CanteenQuery | EcardQuery | EcardSummaryQuery | EcardBalanceQuery
           | NoticeQuery | GradesQuery | CurriculumQuery | ElectricityQuery | BusQuery
           | EhallAppsQuery | EhallReadQuery)
REQUEST = TypeAdapter(Request)


@asynccontextmanager
async def serve(root: Path, read):
    """Keep data access inside the manually authenticated browser's process."""
    socket_path = root / SOCKET_NAME
    lock = asyncio.Lock()

    async def handle(reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            request = REQUEST.validate_json(line)
            async with lock:
                result = await read(request)
            writer.write(result.model_dump_json().encode() + b"\n")
            await writer.drain()
        except (ValueError, TimeoutError, OSError):
            # Protocol errors may contain unrelated local input. Do not log or echo it.
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    socket_path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(handle, path=socket_path, limit=4096)
    try:
        socket_path.chmod(0o600)
        async with server:
            yield lock
    finally:
        socket_path.unlink(missing_ok=True)


async def relay(root: Path, request: Request, result_model=p.Result):
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(root / SOCKET_NAME, limit=1024 * 1024), timeout=3,
        )
    except (FileNotFoundError, ConnectionRefusedError):
        return None
    try:
        writer.write(request.model_dump_json().encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=82)
        if not line:
            return None
        return result_model.model_validate_json(line)
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
