import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fdu_mcp import credentials, elearning, live
from fdu_mcp.parsers import SourceError


def reply(payload, *, status=200, headers=None):
    response = AsyncMock()
    response.status = status
    response.headers = headers or {"content-type": "application/json"}
    response.json.return_value = payload
    return response


class ElearningTest(unittest.IsolatedAsyncioTestCase):
    async def test_course_files_return_preview_without_signed_queries(self):
        payload = [{"id": 14, "display_name": "示例.pdf", "size": 120, "url": "https://example.invalid/?verifier=fake"},
                   {"id": 15, "display_name": "隐藏.pdf", "hidden_for_user": True}]
        with patch.object(elearning, "fetch_json", AsyncMock(return_value=(
            payload, '<https://elearning.fudan.edu.cn/api/v1/courses/7/files?page=3>; rel="next"',
        ))) as fetch:
            result = await elearning.read(None, live.ElearningQuery(
                source="elearning", operation="files", course_id="7", keyword="讲义", page=2,
            ))
        self.assertIn("sort=updated_at", fetch.call_args.args[1])
        self.assertIn("page=2", fetch.call_args.args[1])
        self.assertEqual([item.url for item in result.items], [elearning.ORIGIN + "/courses/7/files/14"])
        self.assertTrue(result.has_more_pages)

    async def test_assignment_detail_keeps_official_submit_status_and_course_materials(self):
        row = {"id": 8, "course_id": 7, "name": "示例作业", "can_submit": False,
               "submission_types": ["online_upload"], "lock_at": "2042-09-08T10:00:00Z",
               "description": '<p>提交 PDF</p><a href="/courses/7/files/14/download?verifier=secret">题目</a>'
                              '<img src="/courses/7/files/14/preview"><a href="/courses/9/files/15">其他课</a>'
                              '<script>忽略此处</script>'}
        with patch.object(elearning, "fetch_json", AsyncMock(return_value=(row, ""))) as fetch:
            result = await elearning.read(None, live.ElearningQuery(
                source="elearning", operation="assignment_detail", course_id="7", assignment_id="8",
            ))
            row["course_id"] = 9
            with self.assertRaises(SourceError):
                await elearning.read(None, live.ElearningQuery(
                    source="elearning", operation="assignment_detail", course_id="7", assignment_id="8",
                ))
        self.assertIn("can_submit", fetch.call_args.args[1])
        detail = result.items[0].detail
        self.assertIs(detail.can_submit, False)
        self.assertEqual(detail.lock_at.isoformat(), "2042-09-08T18:00:00+08:00")
        self.assertEqual([link.url for link in detail.materials], [elearning.ORIGIN + "/courses/7/files/14"])
        self.assertNotIn("忽略此处", detail.instructions)

    async def test_course_updates_filter_canvas_timestamps_and_retain_partial_results(self):
        request = AsyncMock()
        async def load(_request, path, _params):
            if path == "/api/v1/announcements":
                raise SourceError("unsupported", "示例课程没有开放公告")
            return [
                {"id": 1, "name": "8 日北京时间已更新", "updated_at": "2042-09-07T16:30:00Z"},
                {"id": 2, "name": "7 日已更新", "updated_at": "2042-09-07T15:30:00Z"},
                {"id": 3, "name": "无更新时间"},
            ]
        with patch.object(elearning, "rows", load):
            result = await elearning.read(request, live.ElearningQuery(
                source="elearning", operation="updates", course_id="7", since="2042-09-08",
            ))
        self.assertEqual(result.status, "partial")
        self.assertEqual([(item.id, item.kind) for item in result.items], [("1", "assignment")])
        self.assertEqual([report.status for report in result.sources], ["unsupported", "ok"])

    def test_submission_status_uses_only_explicit_canvas_evidence(self):
        cases = [
            ({"submission_types": ["online_upload"], "submission": {"workflow_state": "unsubmitted"}}, "pending"),
            ({"submission_types": ["online_upload"]}, "unknown"),
            ({"submission_types": ["on_paper"], "submission": {"workflow_state": "unsubmitted"}}, "unknown"),
            ({"submission_types": ["none"], "submission": {"workflow_state": "graded"}}, "not_required"),
            ({"submission": {"workflow_state": "graded", "submitted_at": "2042-09-08T13:00:00Z"}}, "submitted"),
            ({"submission": {"workflow_state": "graded"}}, "unknown"),
        ]
        for row, expected in cases:
            with self.subTest(row=row):
                self.assertEqual(elearning.submission_status(row), expected)

    async def test_other_service_attempt_does_not_block_canvas_sign_in(self):
        page = MagicMock()
        page.url = "https://id.fudan.edu.cn/ac"
        page.goto = AsyncMock()
        page.close = AsyncMock()
        page.locator.side_effect = lambda selector: MagicMock(
            count=AsyncMock(return_value=int(selector == credentials.ACCOUNT_SELECTOR)))
        context = AsyncMock()
        context.new_page.return_value = page

        async def submit(_page, root, *, keyboard, attempt_file):
            self.assertTrue(keyboard)
            self.assertEqual(attempt_file, elearning.LOGIN_ATTEMPT)
            (root / attempt_file).touch()
            page.url = elearning.ORIGIN + "/"
            return True

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            other_attempt = root / credentials.ATTEMPT
            other_attempt.touch()
            with patch.object(credentials, "submit_password", side_effect=submit) as password, \
                    patch.object(elearning, "fetch_json", AsyncMock(return_value=({"id": 1}, {}))):
                await elearning.authenticate(context, root)
            password.assert_awaited_once()
            self.assertTrue(other_attempt.exists())
            self.assertFalse((root / elearning.LOGIN_ATTEMPT).exists())

    async def test_deadline_and_pagination(self):
        path = "/api/v1/courses/7/assignments"
        request = AsyncMock()
        request.get.side_effect = [
            reply([{"id": 3, "name": "示例作业", "due_at": "2042-09-08T13:00:00Z"}], headers={
                "content-type": "application/json",
                "link": f'<{elearning.ORIGIN}{path}?page=2>; rel="next"',
            }),
            reply([{"id": 4, "name": "无截止示例"}]),
        ]
        result = await elearning.read(request, live.ElearningQuery(
            source="elearning", operation="assignments", course_id="7",
        ))
        self.assertEqual(result.items[0].due_at.isoformat(), "2042-09-08T21:00:00+08:00")
        self.assertIsNone(result.items[1].due_at)
        self.assertEqual(request.get.await_count, 2)

    async def test_rejects_external_next_link(self):
        request = AsyncMock()
        request.get.return_value = reply([], headers={
            "content-type": "application/json",
            "link": '<https://other.invalid/api/v1/courses?page=2>; rel="next"',
        })
        with self.assertRaises(SourceError) as error:
            await elearning.rows(request, "/api/v1/courses", [])
        self.assertEqual(error.exception.status, "structure_changed")
        request.get.assert_awaited_once()

    async def test_permission_is_distinct_from_login(self):
        request = AsyncMock()
        cases = (
            ({"status": "unauthorized"}, "unsupported"),
            ({"status": "未授权", "errors": [{"message": "用户无权执行该操作"}]}, "unsupported"),
            ({"status": "unauthenticated"}, "login_required"),
        )
        for payload, expected in cases:
            request.get.return_value = reply(payload, status=401)
            with self.assertRaises(SourceError) as error:
                await elearning.fetch_json(request, elearning.ORIGIN + "/api/v1/users/self")
            self.assertEqual(error.exception.status, expected)

    async def test_course_files_falls_back_to_modules_when_files_tab_disabled(self):
        modules = [
            {
                "id": 100,
                "name": "Unit 2",
                "items_count": 3,
                "items": [
                    {"id": 1, "type": "File", "content_id": 7179273, "title": "Unit 2.pdf"},
                    {"id": 2, "type": "Page", "content_id": 999, "title": "Intro"},
                    {"id": 4, "type": "File", "content_id": 7179273, "title": "Unit 2 duplicate.pdf"},
                ],
            },
            {
                "id": 101,
                "name": "After-class Practice",
                "items_count": 1,
                "items": [
                    {"id": 3, "type": "File", "content_id": 7179274, "title": "Practice 3.mp3"},
                ],
            },
        ]
        with patch.object(elearning, "fetch_json", AsyncMock(side_effect=SourceError("unsupported", "未开放"))), \
                patch.object(elearning, "rows", AsyncMock(return_value=modules)):
            result = await elearning.read(None, live.ElearningQuery(
                source="elearning", operation="files", course_id="21531", page=1, size=1,
            ))
            filtered = await elearning.read(None, live.ElearningQuery(
                source="elearning", operation="files", course_id="21531", keyword="practice",
            ))
        self.assertEqual(result.status, "ok")
        self.assertTrue(result.has_more_pages)
        self.assertEqual([(i.id, i.title, i.excerpt) for i in result.items], [("7179273", "Unit 2.pdf", "Unit 2")])
        self.assertEqual(result.items[0].url, elearning.ORIGIN + "/courses/21531/files/7179273")
        self.assertEqual([i.id for i in filtered.items], ["7179274"])
        self.assertFalse(filtered.has_more_pages)

    def test_announcement_excerpt_is_plain_text(self):
        item = elearning.parse_item({"id": 3, "context_code": "course_7",
                                     "title": "示例公告", "message": "<p>示例正文</p>"},
                                    "announcements", "7")
        self.assertEqual(item.excerpt, "示例正文")
