import smtplib
import unittest
from unittest.mock import patch

from fdu_mcp import credentials, student_mail


class SendMailTest(unittest.IsolatedAsyncioTestCase):
    async def test_unconfirmed_never_connects(self):
        with patch.object(student_mail, "submit") as submit:
            result = await student_mail.send(["recipient@example.invalid"], [], "Test", "Body", False)
        self.assertEqual(result.status, "invalid_input")
        submit.assert_not_called()

    def test_smtp_uses_configured_from_and_reports_partial_acceptance(self):
        with patch.object(student_mail, "mail_credential", return_value=credentials.Credential(
            "fictional@m.fudan.edu.cn", "fictional",
        )), patch.object(student_mail.smtplib, "SMTP_SSL") as smtp:
            client = smtp.return_value
            client.send_message.return_value = {"copy@example.invalid": (550, b"fixture")}
            result = student_mail.submit(["recipient@example.invalid"], ["copy@example.invalid"], "测试", "正文")
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.accepted_recipients, ["recipient@example.invalid"])
        self.assertEqual(result.rejected_recipients, ["copy@example.invalid"])
        self.assertEqual(str(client.send_message.call_args.args[0]["From"]), "fictional@m.fudan.edu.cn")
        client.send_message.assert_called_once()

    def test_connection_drop_during_send_is_unknown_and_never_retried(self):
        with patch.object(student_mail, "mail_credential", return_value=credentials.Credential(
            "fictional@m.fudan.edu.cn", "fictional",
        )), patch.object(student_mail.smtplib, "SMTP_SSL") as smtp:
            smtp.return_value.send_message.side_effect = smtplib.SMTPServerDisconnected("fixture")
            result = student_mail.submit(["recipient@example.invalid"], [], "测试", "正文")
        self.assertEqual(result.status, "delivery_unknown")
        smtp.return_value.send_message.assert_called_once()
