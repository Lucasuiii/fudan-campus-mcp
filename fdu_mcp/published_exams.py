import asyncio
import json
import re
import shutil
import subprocess
from collections import defaultdict
from contextlib import suppress
from datetime import date, datetime, timedelta
from urllib.request import HTTPRedirectHandler, build_opener

from . import parsers as p
from .forum_vpn import save_private_json

SOURCE = "复旦大学 · 本科生课程表（公开排考）"
AUTUMN_2026_PDF = (
    "https://philosophy.fudan.edu.cn/_upload/article/files/a5/1f/130bff53477bb395e8ca5c841d6d/"
    "76c218e1-6e11-44bd-9482-0a0fddab3b8d.pdf"
)
LESSON = re.compile(r"^([A-Z][A-Z0-9]*\d[A-Z0-9]*\.[A-Z0-9]+)\s+\S", re.I)
EXAM_FIELD = re.compile(r"^(考试日期|考试时间)\s*[:：]\s*(.+)$")
EXAM_TYPES = {"闭卷", "开卷", "半开卷", "口试", "机考"}
MAX_DOCUMENT_BYTES = 12 * 1024 * 1024
CACHE_NAME = "published-exams-text.json"
CACHE_TTL = timedelta(hours=6)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_text(command: str) -> str:
    try:
        with build_opener(NoRedirect()).open(AUTUMN_2026_PDF, timeout=8) as response:
            pdf = response.read(MAX_DOCUMENT_BYTES + 1)
    except (OSError, ValueError):
        raise p.SourceError("request_failed", "公开课表 PDF 暂时无法下载。") from None
    if len(pdf) > MAX_DOCUMENT_BYTES or not pdf.startswith(b"%PDF-"):
        raise p.changed("公开课表附件的大小或格式已变化。")
    try:
        return subprocess.run(
            [command, "-raw", "-enc", "UTF-8", "-", "-"],
            input=pdf, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=10,
        ).stdout.decode("utf-8")
    except (subprocess.SubprocessError, OSError, UnicodeError):
        raise p.changed("无法提取公开课表的文本。") from None


def parse(text: str, lessons: dict[str, tuple[str, str]]) -> list[p.Item]:
    matches = defaultdict(list)
    found_header = False
    for page_number, page in enumerate(text.split("\f"), start=1):
        found_header |= all(label in page for label in ("选课序号", "课程名称", "考试时间"))
        if "选课序号" not in page or "课程名称" not in page:
            continue
        lines = page.splitlines()
        rows = [(index, match[1].casefold()) for index, line in enumerate(lines)
                if (match := LESSON.match(line.strip()))]
        for (start, code), (end, _) in zip(rows, rows[1:] + [(len(lines), "")]):
            if code not in lessons:
                continue
            course_code, course_name = lessons[code]
            if not lines[start].strip().split(maxsplit=1)[1].startswith(course_name + " "):
                continue
            section = [line.strip() for line in lines[start + 1:end]]
            fields = [match.groups() for line in section if (match := EXAM_FIELD.fullmatch(line))]
            if not fields:
                continue
            dates = [value for label, value in fields if label == "考试日期"]
            times = [value for label, value in fields if label == "考试时间"]
            try:
                if len(dates) != 1 or len(times) > 1 or not p.DATE.fullmatch(dates[0]):
                    raise ValueError
                if times and not re.fullmatch(r"\d{1,2}:\d{2}\s*[-–—]\s*\d{1,2}:\d{2}", times[0]):
                    raise ValueError
                dates_and_times = p.exam_times(dates[0], times[0] if times else None)
            except ValueError:
                raise p.changed("公开课表中匹配到的考试日期或时间无法识别。") from None
            types = EXAM_TYPES.intersection(section)
            matches[code].append(p.Item(
                category="普通课程考试", source=SOURCE, source_url=f"{AUTUMN_2026_PDF}#page={page_number}",
                title=course_name, course_code=course_code, exam_type=next(iter(types)) if len(types) == 1 else None,
                **dates_and_times,
            ))
    if not found_header:
        raise p.changed("未找到公开课表的选课序号与考试列。")
    results = []
    for entries in matches.values():
        if len({(item.date, item.starts_at, item.ends_at) for item in entries}) > 1:
            raise p.changed("公开课表为同一选课序号给出了不同的排考时间。")
        results.append(entries[0])
    return results


def cached_document(path, now):
    if path is None:
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        fetched_at = datetime.fromisoformat(saved["fetched_at"])
        if (saved["source"] == AUTUMN_2026_PDF and fetched_at.tzinfo is not None
                and timedelta(0) <= now - fetched_at < CACHE_TTL and isinstance(saved["text"], str)):
            return saved["text"], fetched_at
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


async def supplement(table, monday, personal, include_finished, *, root=None) -> tuple[list[p.Item], p.SourceReport]:
    try:
        if monday != date(2026, 9, 7):
            raise p.SourceError("unsupported", "当前只支持补查 2026 年秋季公开排考。")
        lessons = {}
        personal_codes = {item.course_code.casefold() for item in personal if item.course_code}
        activities = table.get("activities")
        if not isinstance(activities, list) or any(not isinstance(activity, dict) for activity in activities):
            raise p.changed("个人课表缺少可用于匹配公开排考的活动。")
        for activity in activities:
            code, title = activity.get("lessonCode"), activity.get("courseName")
            if isinstance(code, str) and isinstance(title, str) and code and title:
                if code.casefold() not in personal_codes:
                    lessons[code.casefold()] = (code, title)
        now = datetime.now(p.TZ)
        path = root / CACHE_NAME if root is not None else None
        cached = cached_document(path, now)
        if cached:
            document, fetched_at = cached
        else:
            command = shutil.which("pdftotext")
            if command is None:
                raise p.SourceError("unsupported", "本机缺少公开排考所用的 pdftotext。")
            document = await asyncio.wait_for(asyncio.to_thread(download_text, command), timeout=19)
            fetched_at = datetime.now(p.TZ)
        items = [
            item for item in parse(document, lessons)
            if monday <= item.date < monday + timedelta(weeks=26)
            and (include_finished or (item.ends_at >= now if item.ends_at else item.date >= now.date()))
        ]
        if cached is None and path is not None:
            with suppress(OSError):
                save_private_json(path, {"source": AUTUMN_2026_PDF, "fetched_at": fetched_at.isoformat(), "text": document})
        return items, p.SourceReport(
            source=SOURCE, status="ok" if items else "empty", fetched_at=fetched_at, cached=cached is not None,
            message="已核对公开课表。公开排考时间可能调整，考场以学校个人考试页为准。",
        )
    except TimeoutError:
        return [], p.SourceReport(source=SOURCE, status="request_failed", message="补查公开排考超时。")
    except p.SourceError as error:
        return [], p.SourceReport(source=SOURCE, status=error.status, message=str(error))
