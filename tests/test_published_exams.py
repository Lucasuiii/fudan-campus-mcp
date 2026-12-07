from datetime import date, datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fdu_mcp import parsers, published_exams

DOCUMENT = ("选课序号 课程名称 考试时间\nMATH101.01 虚构数学 2\n考试日期: 2026-12-20\n"
            "考试时间: 08:30-10:30\n")
TABLE = {"activities": [{"lessonCode": "MATH101.01", "courseName": "虚构数学"}]}


class PublishedExamsTest(unittest.IsolatedAsyncioTestCase):
    async def test_document_cache_reuses_fetch_time_and_applies_current_personal_exclusions(self):
        with TemporaryDirectory() as directory, patch.object(
            published_exams, "download_text", return_value=DOCUMENT,
        ) as download, patch.object(published_exams.shutil, "which", return_value="/bin/pdftotext"):
            root = Path(directory)
            monday = date(2026, 9, 7)
            items, first = await published_exams.supplement(TABLE, monday, [], True, root=root)
            later, hit = await published_exams.supplement(TABLE, monday, items, True, root=root)
            self.assertEqual(len(items), 1)
            self.assertEqual(later, [])
            self.assertFalse(first.cached)
            self.assertTrue(hit.cached)
            self.assertEqual(hit.fetched_at, first.fetched_at)
            download.assert_called_once()
            path = root / published_exams.CACHE_NAME
            if sys.platform != "win32":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            else:
                self.assertTrue(path.is_file())
            self.assertIsNone(published_exams.cached_document(path, datetime.now(parsers.TZ) + timedelta(hours=7)))

    async def test_failed_download_creates_no_cache(self):
        with TemporaryDirectory() as directory, patch.object(
            published_exams, "download_text", side_effect=parsers.SourceError("request_failed", "示例故障"),
        ), patch.object(published_exams.shutil, "which", return_value="/bin/pdftotext"):
            root = Path(directory)
            items, report = await published_exams.supplement(TABLE, date(2026, 9, 7), [], True, root=root)
            self.assertEqual(items, [])
            self.assertEqual(report.status, "request_failed")
            self.assertFalse((root / published_exams.CACHE_NAME).exists())
