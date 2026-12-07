"""Read-only grades, GPA, and curriculum completion from Fudan's undergraduate portal."""
import json
import re
from contextlib import suppress
from datetime import date, datetime
from typing import Literal
from urllib.parse import urlencode

from bs4 import BeautifulSoup
from pydantic import BaseModel

from . import browser, live, parsers as p, services

GRADE_SHEET = "/student/for-std/grade/sheet/info/{student_id}"
GPA_INDEX = "/student/for-std/grade/my-gpa/search-index/{student_id}"
GPA_SEARCH = "/student/for-std/grade/my-gpa/search"
PROGRAM_PAGE = "/student/for-std/program-completion-preview"
NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAJOR_ID_RE = re.compile(r"\b(?:var|let|const)\s+majorId\s*=\s*['\"]?(\d+)['\"]?")


class CourseGrade(BaseModel):
    course: str
    code: str | None = None
    credits: float | None = None
    grade: str
    gp: float | None = None
    course_type: str | None = None
    semester: str | None = None


class SemesterGrades(BaseModel):
    semester_id: str
    semester_name: str
    gpa: float | None = None
    credits: float = 0.0
    courses: list[CourseGrade]


class GpaTermRange(BaseModel):
    semester: str
    start_date: str | None = None
    end_date: str | None = None


class GpaRank(BaseModel):
    gpa: float | None = None
    credits: float | None = None
    ranking: int | None = None
    total: int | None = None
    major_ranking: int | None = None
    major_total: int | None = None
    major: str | None = None
    department: str | None = None
    grade: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    available_terms: list[GpaTermRange] | None = None


class GradesResult(BaseModel):
    status: p.Status
    message: str
    source: str = "复旦教务 · 个人成绩与 GPA"
    fetched_at: datetime | None = None
    semester_id: str | None = None
    weighted_gpa: float | None = None
    total_credits: float | None = None
    semesters: list[SemesterGrades] | None = None
    official_gpa: GpaRank | None = None


class CurriculumModule(BaseModel):
    name: str
    required_credits: float | None = None
    earned_credits: float | None = None
    taking_credits: float | None = None
    remaining_credits: float | None = None


class CurriculumResult(BaseModel):
    status: p.Status
    message: str
    source: str = "复旦教务 · 培养方案完成情况"
    fetched_at: datetime | None = None
    modules: list[CurriculumModule] | None = None
    text: str | None = None


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned and NUMBER_RE.fullmatch(cleaned):
            return float(cleaned)
    return None


def _text(value) -> str | None:
    if isinstance(value, str):
        cleaned = " ".join(value.split())
        return cleaned or None
    return None


def weighted_gpa(courses: list[CourseGrade]) -> tuple[float | None, float]:
    total_credits = round(sum(c.credits for c in courses if c.credits is not None), 2)
    counted = [c for c in courses if c.gp is not None and c.credits is not None and c.credits > 0]
    counted_credits = sum(c.credits for c in counted if c.credits is not None)
    if not counted_credits:
        return None, total_credits
    gpa = round(sum((c.gp or 0.0) * (c.credits or 0.0) for c in counted) / counted_credits, 3)
    return gpa, total_credits


def parse_grade_sheet(body: str, semester_names: dict[str, str]) -> list[SemesterGrades]:
    try:
        data = json.loads(body)
    except ValueError:
        raise p.changed("教务系统返回的成绩格式无法解析。") from None
    if not isinstance(data, dict) or not isinstance(data.get("semesterId2studentGrades"), dict):
        raise p.changed("教务系统成绩响应缺少 semesterId2studentGrades 字段。")

    semesters: list[SemesterGrades] = []
    for sid, rows in data["semesterId2studentGrades"].items():
        sid_str = str(sid)
        sem_name = semester_names.get(sid_str) or f"学期 {sid_str}"
        courses: list[CourseGrade] = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                course = _text(row.get("courseName")) or _text(row.get("courseNameEn"))
                if not course:
                    continue
                raw_grade = row.get("gaGrade")
                grade = _text(str(raw_grade)) if raw_grade is not None else None
                code = _text(row.get("lessonCode")) or _text(row.get("courseCode"))
                credits = _num(row.get("credits"))
                if credits is None:
                    credits = _num(row.get("credit"))
                gp = _num(row.get("gp"))
                ctype = _text(row.get("courseModuleTypeName")) or _text(row.get("courseType"))
                courses.append(CourseGrade(
                    course=course, code=code, credits=credits, grade=grade or "未出",
                    gp=gp, course_type=ctype, semester=sem_name,
                ))
        if courses:
            sem_gpa, sem_credits = weighted_gpa(courses)
            semesters.append(SemesterGrades(
                semester_id=sid_str, semester_name=sem_name, gpa=sem_gpa,
                credits=sem_credits, courses=courses,
            ))
    semesters.sort(key=lambda item: int(item.semester_id) if item.semester_id.isdigit() else 0, reverse=True)
    return semesters


def parse_gpa_rank(body: str, student_number: str | None) -> GpaRank | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    rows = data.get("data")
    if not isinstance(rows, list):
        return None
    if not student_number:
        return None
    me = next((row for row in rows if isinstance(row, dict) and _student_code(row) == student_number), None)
    if me is None:
        return None
    ranking_num = _num(me.get("ranking"))
    return GpaRank(
        gpa=_num(me.get("gpa")),
        credits=_num(me.get("credit")),
        ranking=int(ranking_num) if ranking_num is not None else None,
        total=len(rows),
        major=_text(me.get("major")),
        department=_text(me.get("department")),
        grade=_text(str(me.get("grade"))) if me.get("grade") is not None else None,
    )


def parse_gpa_index(html: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    grade_inp = soup.select_one('input[name="grade"]')
    dept_inp = soup.select_one('input[name="departmentAssoc"]')
    major_inp = soup.select_one('input[name="majorAssoc"], select[name="majorAssoc"]')
    grade_val = _text(grade_inp.get("value")) if grade_inp else None
    dept_val = _text(dept_inp.get("value")) if dept_inp else None
    major_val = _text(major_inp.get("value")) if major_inp else None
    if not major_val:
        match = MAJOR_ID_RE.search(html)
        if match and match.group(1) != "0":
            major_val = match.group(1)

    term_map: dict[str, dict[str, str | None]] = {}
    order: list[str] = []
    for field_name, attr in (("startDate", "start_date"), ("endDate", "end_date")):
        sel = soup.select_one(f'select[name="{field_name}"]')
        if sel is None:
            continue
        for opt in sel.select("option"):
            val = _text(opt.get("value"))
            label = _text(opt.get_text(" ", strip=True))
            if not val or not DATE_RE.fullmatch(val) or not label:
                continue
            if label not in term_map:
                term_map[label] = {"start_date": None, "end_date": None}
                order.append(label)
            term_map[label][attr] = val

    terms = [
        GpaTermRange(semester=label, start_date=term_map[label]["start_date"], end_date=term_map[label]["end_date"])
        for label in order
    ]
    return {
        "grade": grade_val,
        "department_id": dept_val,
        "major_id": major_val,
        "terms": terms,
    }


def _norm_term_label(label: str) -> str:
    text = re.sub(r"\s+", "", label)
    text = text.replace("第一学期", "1学期").replace("第二学期", "2学期").replace("第三学期", "3学期")
    return text


def _match_term_date(
    spec: str,
    bound: Literal["start", "end"],
    terms: list[GpaTermRange],
    semester_names: dict[str, str],
) -> str | None:
    cleaned = spec.strip()
    if DATE_RE.fullmatch(cleaned):
        try:
            return date.fromisoformat(cleaned).isoformat()
        except ValueError:
            return None
    candidate_label = semester_names.get(cleaned, cleaned)
    norm_target = _norm_term_label(candidate_label)
    attr = "start_date" if bound == "start" else "end_date"
    for term in terms:
        if _norm_term_label(term.semester) == norm_target:
            return getattr(term, attr)
    return None


def resolve_rank_dates(
    terms: list[GpaTermRange],
    semester_names: dict[str, str],
    semester_id: str | None,
    rank_start: str | None,
    rank_end: str | None,
) -> tuple[str | None, str | None]:
    explicit = rank_start is not None or rank_end is not None
    start_date: str | None = None
    end_date: str | None = None
    if explicit:
        available = "、".join(t.semester for t in terms) if terms else "无"
        if rank_start is not None:
            start_date = _match_term_date(rank_start, "start", terms, semester_names)
            if not start_date:
                raise p.SourceError("invalid_input", f"未找到起始学期 {rank_start!r}；可选学期：{available}，或传 YYYY-MM-DD 日期。")
        if rank_end is not None:
            end_date = _match_term_date(rank_end, "end", terms, semester_names)
            if not end_date:
                raise p.SourceError("invalid_input", f"未找到结束学期 {rank_end!r}；可选学期：{available}，或传 YYYY-MM-DD 日期。")
    elif semester_id:
        start_date = _match_term_date(semester_id, "start", terms, semester_names)
        end_date = _match_term_date(semester_id, "end", terms, semester_names)
        if not (start_date and end_date):
            start_date = None
            end_date = None

    if start_date and end_date and start_date > end_date:
        raise p.SourceError("invalid_input", f"起始日期 {start_date} 不能晚于结束日期 {end_date}。")
    return start_date, end_date


def merge_gpa_ranks(
    dept_rank: GpaRank | None,
    major_rank: GpaRank | None,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    terms: list[GpaTermRange] | None = None,
) -> GpaRank | None:
    if dept_rank is None and major_rank is None:
        return None
    primary = dept_rank or major_rank
    assert primary is not None
    return GpaRank(
        gpa=primary.gpa if primary.gpa is not None else (major_rank.gpa if major_rank else None),
        credits=primary.credits if primary.credits is not None else (major_rank.credits if major_rank else None),
        ranking=dept_rank.ranking if dept_rank else None,
        total=dept_rank.total if dept_rank else None,
        major_ranking=major_rank.ranking if major_rank else None,
        major_total=major_rank.total if major_rank else None,
        major=primary.major or (major_rank.major if major_rank else None),
        department=primary.department or (major_rank.department if major_rank else None),
        grade=primary.grade or (major_rank.grade if major_rank else None),
        start_date=start_date,
        end_date=end_date,
        available_terms=terms or None,
    )


def _student_code(record: dict) -> str | None:
    code = record.get("code")
    if type(code) in (int, str):
        return str(code).strip() or None
    return None


def _semester_names(html: str) -> tuple[dict[str, str], list[str]]:
    _, entries = p.semester_entries(html)
    names: dict[str, str] = {}
    ids: list[str] = []
    for sid, entry in entries.items():
        ids.append(sid)
        name = _text(entry.get("nameZh")) or _text(entry.get("name")) or f"学期 {sid}"
        names[sid] = name
    ids.sort(key=lambda s: int(s) if s.isdigit() else 0, reverse=True)
    return names, ids


async def _load_student_context(context, page, root):
    routes = browser.read_routes(root)
    if not routes.get("jwgl"):
        raise browser.login_required()
    base = browser.configured_jwgl(routes)
    html = await services.timetable_page(context, page, base, root=root)
    names, ordered_ids = _semester_names(html)
    semester_id, _ = p.semester(html)
    url = base + browser.TIMETABLE_PATH
    body = await browser.get_body(context, f"{url}/semester/{semester_id}/print-data", url)
    table = p.student_table(body)
    student_id = p.student_id(table)
    return base, student_id, _student_code(table), names, ordered_ids


async def read_grades(context, root, request: live.GradesQuery, *, api_only=False) -> GradesResult:
    page = None
    try:
        if not api_only:
            page = await context.new_page()
        base, student_id, stu_no, names, ordered_ids = await _load_student_context(context, page, root)
        referer = base + browser.TIMETABLE_PATH
        sheet_base = base + GRADE_SHEET.format(student_id=student_id)

        if request.semester_id:
            body = await browser.get_body(context, f"{sheet_base}?semester={request.semester_id}", referer, xhr=True)
            semesters = parse_grade_sheet(body, names)
        else:
            body = await browser.get_body(context, f"{sheet_base}?semester=", referer, xhr=True)
            semesters = parse_grade_sheet(body, names)
            if not semesters:
                collected: list[SemesterGrades] = []
                for sid in ordered_ids[:12]:
                    part = await browser.get_body(context, f"{sheet_base}?semester={sid}", referer, xhr=True)
                    collected.extend(parse_grade_sheet(part, names))
                semesters = collected

        all_courses = [c for sem in semesters for c in sem.courses]
        overall_gpa, overall_credits = weighted_gpa(all_courses)

        rank = None
        if request.include_rank and stu_no:
            idx_url = base + GPA_INDEX.format(student_id=student_id)
            idx_meta = None
            with suppress(p.SourceError, browser.BrowserError, OSError, ValueError):
                idx_html = await browser.get_body(context, idx_url, referer)
                idx_meta = parse_gpa_index(idx_html)

            if idx_meta is not None:
                terms = idx_meta["terms"]
                start_date, end_date = resolve_rank_dates(
                    terms, names, request.semester_id,
                    request.rank_start_semester, request.rank_end_semester,
                )
                grade_val = idx_meta["grade"]
                dept_val = idx_meta["department_id"]
                major_val = idx_meta["major_id"]
                rank_range_available = (
                    not request.semester_id or start_date is not None or end_date is not None
                )
                if grade_val and dept_val and rank_range_available:
                    base_params: list[tuple[str, str]] = [
                        ("studentAssoc", student_id),
                        ("grade", grade_val),
                        ("departmentAssoc", dept_val),
                    ]
                    if start_date:
                        base_params.append(("startDate", start_date))
                    if end_date:
                        base_params.append(("endDate", end_date))

                    dept_rank = None
                    major_rank = None
                    with suppress(p.SourceError, browser.BrowserError, OSError, ValueError):
                        dept_url = f"{base}{GPA_SEARCH}?{urlencode(base_params + [('majorAssoc', '')])}"
                        dept_body = await browser.get_body(context, dept_url, idx_url, xhr=True)
                        dept_rank = parse_gpa_rank(dept_body, stu_no)
                    if major_val:
                        with suppress(p.SourceError, browser.BrowserError, OSError, ValueError):
                            major_url = f"{base}{GPA_SEARCH}?{urlencode(base_params + [('majorAssoc', major_val)])}"
                            major_body = await browser.get_body(context, major_url, idx_url, xhr=True)
                            major_rank = parse_gpa_rank(major_body, stu_no)
                    rank = merge_gpa_ranks(
                        dept_rank, major_rank,
                        start_date=start_date, end_date=end_date, terms=terms,
                    )

        message = "已查询个人成绩。" if semesters else "教务系统暂无已公布的成绩记录。"
        if request.include_rank and rank is None:
            message += "暂未取得可核对归属及统计区间的官方 GPA 或排名。"
        return GradesResult(
            status="ok" if semesters else "empty",
            message=message,
            fetched_at=datetime.now(p.TZ),
            semester_id=request.semester_id,
            weighted_gpa=overall_gpa,
            total_credits=overall_credits,
            semesters=semesters,
            official_gpa=rank,
        )
    except p.SourceError as error:
        return GradesResult(status=error.status, message=str(error), semester_id=request.semester_id)
    except (browser.BrowserError, OSError, ValueError):
        return GradesResult(status="request_failed", message="教务成绩查询连接失败或超时。", semester_id=request.semester_id)
    finally:
        if page is not None and not page.is_closed():
            with suppress(browser.BrowserError):
                await page.close()


# ------------------------------------------------------------ curriculum parsing


def _extract_tables(html: str) -> list[tuple[str | None, list[str], list[list[str]]]]:
    soup = BeautifulSoup(html, "html.parser")
    tables = []
    for table in soup.find_all("table"):
        raw_rows = []
        th_row_idx = None
        for idx, tr in enumerate(table.find_all("tr")):
            cells = [" ".join(td.get_text(" ", strip=True).split()) for td in tr.find_all(["th", "td"])]
            if any(cells):
                if th_row_idx is None and tr.find("th"):
                    th_row_idx = len(raw_rows)
                raw_rows.append(cells)
        if len(raw_rows) < 2:
            continue
        header_idx = th_row_idx if th_row_idx is not None else 0
        header = raw_rows[header_idx]
        body_rows = [r for i, r in enumerate(raw_rows) if i != header_idx][:200]
        caption_el = table.find("caption")
        caption = _text(caption_el.get_text(" ", strip=True)) if caption_el else None
        if not caption:
            prev = table.find_previous(["h1", "h2", "h3", "h4", "legend"])
            caption = _text(prev.get_text(" ", strip=True)) if prev else None
        tables.append((caption, header, body_rows))
    return tables


def _tables_to_text(tables, max_chars: int = 9000) -> str:
    blocks = []
    for caption, header, rows in tables:
        lines = []
        if caption:
            lines.append(f"【{caption}】")
        lines.append(" | ".join(header))
        for row in rows:
            lines.append(" | ".join(row))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)[:max_chars]


def _modules_from_tables(tables) -> list[CurriculumModule]:
    out: list[CurriculumModule] = []
    for _, header, rows in tables:
        def find_col(pattern):
            for i, col in enumerate(header):
                if re.search(pattern, col):
                    return i
            return -1

        name_i = find_col(r"类别|模块|课程组|名称|分类")
        req_i = find_col(r"要求|应修|最低")
        earned_i = find_col(r"已(获|修|得|完成)|实修|获得|完成学分")
        rem_i = find_col(r"还需|差额|尚需|未完成|缺")
        is_fudan_detail = len(header) >= 8 and any("完成学分" in h for h in header)
        if not is_fudan_detail and (name_i < 0 or (req_i < 0 and earned_i < 0)):
            continue
        for row in rows:
            if is_fudan_detail and len(row) < len(header) and len(row) >= 3:
                # 复旦 2+X+Y 培养方案表中的模块汇总行（前若干列 colspan 合并为模块名称，后紧跟应修学分、完成学分）
                mod_name = row[0].strip()
                req = _num(row[1])
                earned = _num(row[2])
                if mod_name and (req is not None or earned is not None):
                    rem = round(max(0.0, req - earned), 2) if (req is not None and earned is not None) else None
                    out.append(CurriculumModule(
                        name=mod_name, required_credits=req, earned_credits=earned, remaining_credits=rem,
                    ))
                continue
            if is_fudan_detail:
                continue
            if name_i >= len(row) or not row[name_i]:
                continue
            req = _num(row[req_i]) if 0 <= req_i < len(row) else None
            earned = _num(row[earned_i]) if 0 <= earned_i < len(row) else None
            rem = _num(row[rem_i]) if 0 <= rem_i < len(row) else None
            if rem is None and req is not None and earned is not None:
                rem = round(max(0.0, req - earned), 2)
            out.append(CurriculumModule(
                name=row[name_i], required_credits=req, earned_credits=earned, remaining_credits=rem,
            ))
    return out[:80]


def _modules_from_json(data) -> list[CurriculumModule]:
    out: list[CurriculumModule] = []

    def pick(obj: dict, pattern: str) -> float | None:
        for k, v in obj.items():
            if re.search(pattern, k, re.I):
                val = _num(v)
                if val is not None:
                    return val
        return None

    def name_of(obj: dict) -> str | None:
        for key in ("nameZh", "name", "typeName", "moduleName", "courseTypeName", "groupName", "title"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                return " ".join(val.split())
            if isinstance(val, dict) and isinstance(val.get("nameZh"), str) and val["nameZh"].strip():
                return " ".join(val["nameZh"].split())
        return None

    def walk(value, depth: int):
        if len(out) >= 80 or depth > 8:
            return
        if isinstance(value, list):
            for item in value:
                walk(item, depth)
            return
        if not isinstance(value, dict):
            return
        name = name_of(value)
        req = pick(value, r"^(require|required|min|need)\w*credit")
        earned = pick(value, r"^(passed|acquired|finished|completed|obtain|earned|got)\w*credit")
        taking = pick(value, r"^(taking|studying|selected|inProgress|current)\w*credit")
        next_depth = depth
        if name and (req is not None or earned is not None):
            rem = round(max(0.0, req - earned), 2) if (req is not None and earned is not None) else None
            prefix = "　" * min(depth, 3)
            out.append(CurriculumModule(
                name=f"{prefix}{name}",
                required_credits=req,
                earned_credits=earned,
                taking_credits=taking,
                remaining_credits=rem,
            ))
            next_depth = depth + 1
        for child in value.values():
            if isinstance(child, (dict, list)):
                walk(child, next_depth)

    walk(data, 0)
    return out


def _flatten_json(data, max_lines: int = 350, max_chars: int = 9000) -> str:
    lines: list[str] = []

    def walk(val, prefix: str, depth: int):
        if len(lines) >= max_lines or depth > 8:
            return
        if isinstance(val, list):
            for i, item in enumerate(val[:120]):
                walk(item, f"{prefix}[{i}]", depth + 1)
        elif isinstance(val, dict):
            for k, v in val.items():
                walk(v, f"{prefix}.{k}" if prefix else str(k), depth + 1)
        elif val is not None and val != "":
            lines.append(f"{prefix}: {str(val)[:100]}")

    walk(data, "", 0)
    return "\n".join(lines)[:max_chars]


def parse_curriculum_payload(body: str) -> tuple[list[CurriculumModule], str]:
    with suppress(ValueError):
        data = json.loads(body)
        if isinstance(data, (dict, list)):
            modules = _modules_from_json(data)
            return modules, _flatten_json(data)
    tables = _extract_tables(body)
    if tables:
        return _modules_from_tables(tables), _tables_to_text(tables)
    return [], ""


async def read_curriculum(context, root, request: live.CurriculumQuery, *, api_only=False) -> CurriculumResult:
    page = None
    try:
        if not api_only:
            page = await context.new_page()
        base, student_id, _, _, _ = await _load_student_context(context, page, root)
        referer = base + browser.TIMETABLE_PATH
        try:
            body = await browser.get_body(context, f"{base}{PROGRAM_PAGE}/new-info/{student_id}", referer)
        except p.SourceError as error:
            if error.status == "login_required":
                raise
        else:
            modules, text = parse_curriculum_payload(body)
            if modules and text:
                return CurriculumResult(
                    status="ok", message="已读取培养方案完成情况。",
                    fetched_at=datetime.now(p.TZ), modules=modules, text=text,
                )
        if api_only:
            raise services.BrowserNeeded()

        fallback: tuple[list[CurriculumModule], str] | None = None

        for suffix in (f"/json/{student_id}", f"/info/{student_id}"):
            url = base + PROGRAM_PAGE + suffix
            try:
                body = await browser.get_body(context, url, referer, xhr=True)
            except p.SourceError as error:
                if error.status == "login_required":
                    raise
                continue
            modules, text = parse_curriculum_payload(body)
            if len(modules) > 1:
                return CurriculumResult(
                    status="ok", message="已读取培养方案完成情况。",
                    fetched_at=datetime.now(p.TZ), modules=modules, text=text,
                )
            if modules or text:
                fallback = (modules, text)

        await browser.navigate(page, base + PROGRAM_PAGE)
        for _ in range(20):
            html = await page.content()
            if "<table" in html.lower() and "学分" in html:
                tables = _extract_tables(html)
                if tables:
                    modules = _modules_from_tables(tables)
                    text = _tables_to_text(tables)
                    if not modules and fallback and fallback[0]:
                        modules = fallback[0]
                    return CurriculumResult(
                        status="ok", message="已读取培养方案完成情况。",
                        fetched_at=datetime.now(p.TZ), modules=modules, text=text,
                    )
            await page.wait_for_timeout(400)

        if fallback:
            modules, text = fallback
            return CurriculumResult(
                status="ok" if (modules or text) else "empty",
                message="已读取培养方案汇总信息。" if (modules or text) else "教务系统未返回培养方案明细。",
                fetched_at=datetime.now(p.TZ), modules=modules, text=text,
            )
        return CurriculumResult(status="empty", message="教务系统未返回培养方案完成情况（可能尚未开放）。",
                                fetched_at=datetime.now(p.TZ), modules=[], text="")
    except p.SourceError as error:
        return CurriculumResult(status=error.status, message=str(error))
    except (browser.BrowserError, OSError, ValueError):
        return CurriculumResult(status="request_failed", message="培养方案查询连接失败或超时。")
    finally:
        if page is not None and not page.is_closed():
            with suppress(browser.BrowserError):
                await page.close()


async def query_grades(request: live.GradesQuery) -> GradesResult:
    async with services.QUERY_LOCK:
        try:
            active = await live.relay(browser.state_dir(), request, GradesResult)
            if active is not None:
                return active
            with browser.profile_lock() as root:
                if not (root / "chromium").exists():
                    raise browser.login_required()
                return await services.read_with_jwgl_session(root, request, read_grades)
        except p.SourceError as error:
            return GradesResult(status=error.status, message=str(error), semester_id=request.semester_id)
        except (browser.BrowserError, OSError, ValueError):
            return GradesResult(status="request_failed", message="教务成绩查询连接失败或超时。", semester_id=request.semester_id)


async def query_curriculum(request: live.CurriculumQuery) -> CurriculumResult:
    async with services.QUERY_LOCK:
        try:
            active = await live.relay(browser.state_dir(), request, CurriculumResult)
            if active is not None:
                return active
            with browser.profile_lock() as root:
                if not (root / "chromium").exists():
                    raise browser.login_required()
                return await services.read_with_jwgl_session(root, request, read_curriculum)
        except p.SourceError as error:
            return CurriculumResult(status=error.status, message=str(error))
        except (browser.BrowserError, OSError, ValueError):
            return CurriculumResult(status="request_failed", message="培养方案查询连接失败或超时。")
