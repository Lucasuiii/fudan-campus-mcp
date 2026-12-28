from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from fdu_mcp import parsers, published_exams

DOCUMENT = ("选课序号 课程名称 考试时间\nMATH101.01 虚构数学 2\n考试日期: 2026-12-20\n"
            "考试时间: 08:30-10:30\n")
TABLE = {"activities": [{"lessonCode": "MATH101.01", "courseName": "虚构数学"}]}


class PublishedExamsTest(unittest.IsolatedAsyncioTestCase):
    async def test_empty_table_avoids_download_and_parse(self):
        with TemporaryDirectory() as directory, patch.object(published_exams, "download_text") as download, \
                patch.object(published_exams, "parse") as parse:
            items, report = await published_exams.supplement(
                {"activities": []}, date(2026, 9, 7), [], True, root=Path(directory))
            self.assertEqual((items, report.status, report.cached), ([], "empty", False))
            download.assert_not_called()
            parse.assert_not_called()

    async def test_document_cache_reuses_fetch_time_and_applies_current_personal_exclusions(self):
        with TemporaryDirectory() as directory, patch.object(
            published_exams, "download_text", return_value=(DOCUMENT, None),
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

    async def test_index_uses_original_page_and_never_keeps_personal_choices(self):
        extra = DOCUMENT.replace("MATH101", "DEMO102").replace("虚构数学", "虚构化学")
        doc = "说明\f" + DOCUMENT + "不保存的无关内容\n\f" + extra
        monday = date(2026, 9, 7)
        with TemporaryDirectory() as directory, patch.object(
            published_exams, "download_text", return_value=(doc, None),
        ), patch.object(published_exams.shutil, "which", return_value="dummy"):
            root = Path(directory)
            table = {"activities": [*TABLE["activities"], {"lessonCode": "hidden", "courseName": "个人选择"}]}
            items, _ = await published_exams.supplement(table, monday, [], True, root=root)
            self.assertTrue(items[0].source_url.endswith("#page=2"))
            path = root / published_exams.CACHE_NAME
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("text", data)
            self.assertNotIn("个人选择", str(data))
            self.assertNotIn("不保存的无关内容", str(data))
            with patch.object(published_exams, "exam_rows", side_effect=AssertionError):
                other = {"activities": [{"lessonCode": "DEMO102.01", "courseName": "虚构化学"}]}
                items, hit = await published_exams.supplement(other, monday, [], True, root=root)
                self.assertTrue(hit.cached)
                self.assertTrue(items[0].source_url.endswith("#page=3"))
            data["exam_rows_v1"][0][3] = [None]
            path.write_text(json.dumps(data), encoding="utf-8")
            self.assertIsNone(published_exams.cached_document(path, datetime.now(parsers.TZ)))

    async def test_existing_public_cache_and_unrelated_bad_times(self):
        malformed = DOCUMENT.replace("MATH101", "DEMO102").replace("08:30", "wrong")
        with TemporaryDirectory() as directory, patch.object(published_exams, "download_text") as download:
            root = Path(directory)
            path = root / published_exams.CACHE_NAME
            now = datetime.now(parsers.TZ)
            path.write_text(json.dumps({"source": published_exams.AUTUMN_2026_PDF,
                                         "fetched_at": now.isoformat(), "text": DOCUMENT + "\f" + malformed}),
                            encoding="utf-8")
            items, hit = await published_exams.supplement(TABLE, date(2026, 9, 7), [], True, root=root)
            self.assertEqual((len(items), hit.cached, hit.fetched_at), (1, True, now))
            download.assert_not_called()
        with self.assertRaises(parsers.SourceError):
            published_exams.parse(malformed, {"demo102.01": ("DEMO102.01", "虚构数学")})
        with self.assertRaises(parsers.SourceError):
            published_exams.parse(DOCUMENT + "\f" + DOCUMENT.replace("08:30", "08:20"),
                                  {"math101.01": ("MATH101.01", "虚构数学")})

    def test_not_modified_requires_a_valid_matching_validator(self):
        for given, sent, ok in [('"v1"', '"v1"', True), ('"v1"', '"v2"', False),
                                (None, None, False), ('"x"\nBad: x', None, False)]:
            with patch.object(published_exams, "build_opener") as build, \
                    patch.object(published_exams.subprocess, "run") as convert:
                target = published_exams.AUTUMN_2026_PDF
                build.return_value.open.side_effect = HTTPError(target, 304, "", {"ETag": sent}, None)
                if ok:
                    self.assertEqual(published_exams.download_text("unused", given), (None, given))
                else:
                    with self.assertRaises(parsers.SourceError):
                        published_exams.download_text("unused", given)
                request = build.return_value.open.call_args.args[0]
                self.assertEqual(request.get_header("If-none-match"), published_exams.valid_etag(given))
                convert.assert_not_called()

    async def test_revalidation_changes_renews_or_reports_error(self):
        monday = date(2026, 9, 7)
        now = datetime.now(parsers.TZ)
        record = {"source": published_exams.AUTUMN_2026_PDF, "fetched_at": (now - timedelta(hours=7)).isoformat(),
                  "exam_rows_v1": published_exams.exam_rows(DOCUMENT), "etag": '"old"'}
        with TemporaryDirectory() as directory, patch.object(published_exams, "download_text") as download, \
                patch.object(published_exams.shutil, "which", return_value="dummy"):
            root = Path(directory)
            path = root / published_exams.CACHE_NAME
            path.write_text(json.dumps(record), encoding="utf-8")
            download.side_effect = [parsers.SourceError("request_failed", "offline"), (None, '"old"'),
                                    (DOCUMENT.replace("08:30", "08:20"), '"new"')]
            rows, error = await published_exams.supplement(TABLE, monday, [], True, root=root)
            self.assertEqual((rows, error.status), ([], "request_failed"))
            self.assertIsNone(published_exams.cached_document(path, now))
            with patch.object(published_exams, "exam_rows", side_effect=AssertionError):
                rows, report = await published_exams.supplement(TABLE, monday, [], True, root=root)
                self.assertTrue(report.cached)
                self.assertGreaterEqual(report.fetched_at, now)
                self.assertEqual(rows[0].starts_at.minute, 30)
                await published_exams.supplement(TABLE, monday, [], True, root=root)
            self.assertEqual(download.call_count, 2)
            path.write_text(json.dumps(record), encoding="utf-8")
            rows, report = await published_exams.supplement(TABLE, monday, [], True, root=root)
            self.assertFalse(report.cached)
            self.assertEqual(rows[0].starts_at.minute, 20)
            self.assertEqual(download.call_args.args[1], '"old"')
            self.assertEqual(published_exams.cached_document(path, report.fetched_at).etag, '"new"')

    async def test_failed_download_creates_no_cache(self):
        with TemporaryDirectory() as directory, patch.object(
            published_exams, "download_text", side_effect=parsers.SourceError("request_failed", "示例故障"),
        ), patch.object(published_exams.shutil, "which", return_value="/bin/pdftotext"):
            root = Path(directory)
            items, report = await published_exams.supplement(TABLE, date(2026, 9, 7), [], True, root=root)
            self.assertEqual(items, [])
            self.assertEqual(report.status, "request_failed")
            self.assertFalse((root / published_exams.CACHE_NAME).exists())
