import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fdu_mcp import credentials


class CredentialTests(unittest.IsolatedAsyncioTestCase):
    def test_only_official_modern_login_origin(self):
        self.assertTrue(credentials.uis_sign_in("https://id.fudan.edu.cn/ac/#/index"))
        for url in (
            "http://id.fudan.edu.cn/ac/", "https://id.fudan.edu.cn.example/ac/",
            "https://id.fudan.edu.cn@other.example/ac/", "https://id.fudan.edu.cn/password/change",
        ):
            self.assertFalse(credentials.uis_sign_in(url))

    async def test_submission_runs_once_and_uses_keychain(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            account, password, challenge, submit = [AsyncMock() for _ in range(4)]
            for control in (account, password, submit):
                control.count.return_value = 1
            challenge.count.return_value = 0
            page = FakePage(account, password, challenge, submit)
            payload = json.dumps({"username": "fictional-user", "password": "fictional-secret"}).encode()
            with patch.object(credentials, "read_credential", return_value=payload) as storage:
                self.assertTrue(await credentials.submit_password(page, root))
                self.assertFalse(await credentials.submit_password(page, root))
                storage.assert_called_once_with(root)
                password.fill.assert_awaited_once_with("fictional-secret", timeout=2000)
                submit.click.assert_awaited_once()

    async def test_verification_does_not_read_keychain(self):
        with tempfile.TemporaryDirectory() as folder:
            account, password, challenge, submit = [AsyncMock() for _ in range(4)]
            for control in (account, password, challenge, submit):
                control.count.return_value = 1
            with patch.object(credentials, "read_credential") as storage:
                self.assertFalse(await credentials.submit_password(
                    FakePage(account, password, challenge, submit), Path(folder),
                ))
                storage.assert_not_called()
                submit.click.assert_not_awaited()


class FakePage:
    url = "https://id.fudan.edu.cn/ac/#/index"

    def __init__(self, account, password, challenge, submit):
        self.controls = {
            credentials.ACCOUNT_SELECTOR: account,
            'input[type="password"]:visible': password,
            credentials.VERIFY_SELECTOR: challenge,
        }
        self.submit = submit

    def locator(self, selector):
        return self.controls[selector]

    def get_by_role(self, role, name):
        return self.submit
