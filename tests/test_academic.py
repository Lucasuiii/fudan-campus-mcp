import json
import unittest
from datetime import date
from unittest.mock import patch

from fdu_mcp import academic


class AcademicTest(unittest.TestCase):
    def test_catalog_uses_lesson_id_and_preserves_pagination(self):
        lessons, pagination = academic.parse_catalog(json.dumps({
            "data": [{"id": 8, "code": "FICTIONAL.01", "course": {"nameZh": "虚构课程", "code": "FAKE", "credits": 2},
                      "limitCount": 50, "stdCount": 31, "examMode": {"nameZh": "考试"}}],
            "_page_": {"currentPage": 1, "totalPages": 3, "totalRows": 42},
        }))
        self.assertEqual((lessons[0].id, lessons[0].credits), ("8", 2))
        self.assertEqual(pagination, [1, 3, 42])
        self.assertEqual((lessons[0].course_code, lessons[0].limit_count, lessons[0].selected_count,
                          lessons[0].exam_mode), ("FAKE", 50, 31, "考试"))

    def test_syllabus_parses_literal_without_page_execution(self):
        model = {"structuredDocument": {"paragraphs": [
            {"titleZh": "虚构内容", "contentZh": "<p>示例内容</p>"},
        ]}, "examGradeList": [{"criteria": "虚构作业", "percentage": 45}]}
        sections, assessments = academic.syllabus_data("const model = " + json.dumps(model) + ";")
        self.assertEqual(sections[0].text, "示例内容")
        self.assertEqual(assessments[0].percent, 45)

    def test_syllabus_accepts_school_javascript_literal_syntax(self):
        source = r"let model = {structuredDocument: {paragraphs: [{titleZh: '示例', contentZh: 'A\'B'}],},};"
        sections, _ = academic.syllabus_data(source)
        self.assertEqual(sections[0].text, "A'B")
        self.assertIsNone(academic.literal("let model = {value: getExternalData()};", "model"))

    def test_teaching_week_uses_term_boundaries_for_requested_day(self):
        rows = {"1": {"startDate": "2026-09-06", "endDate": "2027-01-09"},
                "2": {"startDate": "2027-02-21", "endDate": "2027-06-26"}}
        with patch.object(academic.parsers, "semester_entries", return_value=("2", rows)):
            result = academic.teaching_week("", date(2026, 12, 4), None)
            self.assertEqual((result.semester_id, result.week, result.week_start, result.week_end),
                             ("1", 13, date(2026, 11, 30), date(2026, 12, 6)))
            self.assertEqual(academic.teaching_week("", date(2027, 2, 6), None).status, "empty")
