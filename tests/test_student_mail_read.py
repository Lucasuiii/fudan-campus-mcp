from datetime import date
import unittest
from unittest.mock import patch

from fdu_mcp import credentials, student_mail


class ReadMailTest(unittest.IsolatedAsyncioTestCase):
    async def test_filters_before_applying_limit_and_uses_beijing_dates(self):
        with patch.object(student_mail, "mail_credential", return_value=credentials.Credential(
            "fictional@m.fudan.edu.cn", "fictional",
        )), patch.object(student_mail.imaplib, "IMAP4_SSL") as imap:
            client = imap.return_value
            payload = b"Subject: Sample\r\n\r\n"
            body = "Subject: Sample\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n课程任务".encode()
            client.select.return_value = ("OK", [b"2"])
            client.uid.side_effect = [
                ("OK", [b"10 11"]),
                ("OK", [
                    (b'11 (UID 11 INTERNALDATE "10-Sep-2042 17:00:00 +0000" BODY {19}', payload),
                    b")",
                    (b'10 (UID 10 BODY {19}', payload),
                    b' INTERNALDATE "09-Sep-2042 17:00:00 +0000")',
                ]),
                ("OK", [(b'10 (UID 10 BODY[]<0> {70}', body), b")"]),
            ]
            result = await student_mail.query(limit=1, day="2042-09-10", keyword="课程任务")
        self.assertEqual(result.status, "ok")
        self.assertEqual([item.uid for item in result.items], ["10"])
        self.assertEqual(result.items[0].received_at.date(), date(2042, 9, 10))
        client.select.assert_called_once_with("INBOX", readonly=True)
        self.assertEqual(client.uid.call_args_list[0].args,
                         ("SEARCH", "SINCE", "09-Sep-2042",
                          "BEFORE", "12-Sep-2042"))
        self.assertIn("BODY.PEEK", client.uid.call_args_list[1].args[2])
        self.assertEqual(client.uid.call_args_list[2].args[1], "10")
        self.assertIsNone(result.items[0].text)

    def test_capped_keyword_search_reports_incomplete(self):
        with patch.object(student_mail, "search_ids", return_value=["2", "1"]), \
                patch.object(student_mail, "KEYWORD_SCAN_LIMIT", 1), \
                patch.object(student_mail, "fetch_messages", side_effect=[
                    [student_mail.Message(uid="2", subject="其他"), student_mail.Message(uid="1", subject="任务")],
                    [student_mail.Message(uid="2", subject="其他", text="不同正文")],
                ]):
            self.assertEqual(student_mail.search_messages(None, 15, None, None, "任务"), ([], True))

    async def test_invalid_filters_never_connect(self):
        with patch.object(student_mail, "inbox") as inbox:
            for filters in ({"day": "2042-02-30"}, {"day": "2042-09-10", "end_day": "2042-09-12"},
                            {"start_day": "2042-09-10", "end_day": "2042-09-09"},
                            {"keyword": "abc\r\nUID"}):
                with self.subTest(filters=filters):
                    result = await student_mail.query(**filters)
                    self.assertEqual(result.status, "invalid_input")
        inbox.assert_not_called()
