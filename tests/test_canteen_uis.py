import base64
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlencode
import unittest
from unittest.mock import AsyncMock, patch

from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from fdu_mcp import canteen_uis as uis
from fdu_mcp.credentials import Credential
from fdu_mcp.parsers import SourceError


def reply(data=None, *, document="", status=200):
    return SimpleNamespace(ok=status == 200, status=status, headers={},
                           json=AsyncMock(return_value=data), text=AsyncMock(return_value=document))


class CanteenUisTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        public = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
        key = base64.b64encode(public.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()
        methods = reply({"data": [{"moduleCode": "userAndPwd", "authChainCode": "fake-chain"}]})
        self.password_reply = {"code": 200, "second": True, "authChainCode": "fake-second",
                               "requestNumber": "fake-request", "userName": "fictional"}
        self.methods = methods
        self.client = SimpleNamespace(post=AsyncMock(), get=AsyncMock(return_value=reply({"data": key})))
        url = f"{uis.UIS}/ac/#/index?" + urlencode({"entityId": uis.CANTEEN_ORIGIN, "lck": "fake-context"})
        self.page = SimpleNamespace(url=url, context=SimpleNamespace(request=self.client), goto=AsyncMock(),
                                    locator=lambda _selector: SimpleNamespace(count=AsyncMock(return_value=0)))
        self.enrollment = (Credential("fictional", "example-password"), b"12345678901234567890")

    def test_totp_and_callback_scope(self):
        self.assertEqual(uis.totp(b"12345678901234567890", 1), "287082")
        self.assertIsNone(uis.login_context(self.page.url.replace("my.fudan.edu.cn", "example.invalid")))
        with self.assertRaises(SourceError):
            uis.callback_url(f"{uis.CANTEEN_ORIGIN}/other?ticket=fake-ticket")

    async def test_submits_one_totp_and_follows_only_official_canteen_callback(self):
        challenge = reply({**self.password_reply, "moduleCodes": ["userAndSms", "userAndOtp"]})
        callback = uis.CANTEEN_URL + "?ticket=fake-ticket"
        self.client.post.side_effect = [self.methods, challenge, reply({"code": 200, "loginToken": "fake-token"}),
                                        reply(document=f'<script>location.href="{callback}";</script>')]
        with patch.object(uis, "next_code", AsyncMock(return_value="123456")):
            await uis.authenticate(self.page, self.root, "login.pending", self.enrollment)
        otp = self.client.post.await_args_list[2].kwargs["data"]
        self.assertEqual(otp["authModuleCode"], "userAndOtp")
        self.assertEqual(otp["authPara"], {"loginName": "fictional", "otpCode": "123456"})
        self.page.goto.assert_awaited_once_with(callback, wait_until="commit", timeout=14000)

    async def test_sms_and_verification_checks_make_no_otp_request(self):
        for fields in ({"moduleCodes": ["userAndSms"]}, {"moduleCodes": ["userAndOtp"], "captchaRequired": True}):
            with self.subTest(fields=fields):
                self.client.post.reset_mock()
                self.client.post.side_effect = [self.methods, reply({**self.password_reply, **fields})]
                marker = self.root / "login.pending"
                marker.unlink(missing_ok=True)
                with patch.object(uis, "next_code", AsyncMock()) as next_code:
                    with self.assertRaises(SourceError) as error:
                        await uis.authenticate(self.page, self.root, marker.name, self.enrollment)
                self.assertEqual(error.exception.status, "login_required")
                self.assertEqual(self.client.post.await_count, 2)
                next_code.assert_not_awaited()
                self.assertTrue(marker.exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows DPAPI OTP storage test")
    def test_windows_dpapi_otp_enrollment_and_cleanup(self):
        from fdu_mcp import credentials

        credentials.store(self.root, "fictional", "example-password")
        credentials.store_otp(self.root, "gezd gnbs gv2w q33n")
        enrolled = uis.enrolled_credentials(self.root)
        self.assertIsNotNone(enrolled)
        account, key = enrolled
        self.assertEqual(account.username, "fictional")
        self.assertTrue(key)
        credentials.remove_otp(self.root)
        self.assertIsNone(uis.enrolled_credentials(self.root))
        credentials.store_otp(self.root, "GEZDGNBVGY3TQOJQ")
        credentials.keychain(self.root, "remove")
        self.assertIsNone(uis.enrolled_credentials(self.root))

    async def test_supplement_type_submits_otp_directly(self):
        supplement = reply({
            "code": 200,
            "second": True,
            "requestType": "supplement_type",
            "requestNumber": "supp-req",
            "userName": "fictional",
            "data": [{"authChainCode": "supp-chain", "moduleCode": None, "moduleCodes": ["qr", "userAndOtp"]}],
        })
        callback = uis.CANTEEN_URL + "?ticket=supp-ticket"
        self.client.post.side_effect = [
            supplement,
            reply({"code": 200, "loginToken": "supp-token"}),
            reply(document=f'<script>location.href="{callback}";</script>'),
        ]
        with patch.object(uis, "next_code", AsyncMock(return_value="654321")):
            await uis.authenticate(self.page, self.root, "supp.pending", self.enrollment)
        otp = self.client.post.await_args_list[1].kwargs["data"]
        self.assertEqual(otp["requestType"], "supplement_type")
        self.assertEqual(otp["authModuleCode"], "userAndOtp")
        self.assertEqual(otp["authChainCode"], "supp-chain")
        self.assertEqual(otp["requestNumber"], "supp-req")
        self.assertEqual(otp["authPara"], {"loginName": "fictional", "otpCode": "654321"})
        self.page.goto.assert_awaited_once_with(callback, wait_until="commit", timeout=14000)

    async def test_password_only_service_can_sign_in_after_another_service_used_totp(self):
        (self.root / uis.OTP_WINDOW).write_text("100", encoding="ascii")
        callback = uis.CANTEEN_URL + "?ticket=fixture"
        with (patch.object(uis.time, "time", return_value=3005),
              patch.object(uis, "next_code", AsyncMock()) as next_code):
            self.client.post.side_effect = [self.methods]
            with self.assertRaises(SourceError) as blocked:
                await uis._authenticate(
                    self.client, uis.login_context(self.page.url), self.root,
                    "with-otp.pending", self.enrollment,
                )
            self.assertEqual(blocked.exception.status, "request_failed")
            self.client.post.assert_awaited_once()
            self.client.post.reset_mock()
            self.client.post.side_effect = [
                self.methods, reply({"code": 200, "loginToken": "fixture"}),
                reply(document=f'<script>location.href="{callback}";</script>'),
            ]
            result = await uis._authenticate(
                self.client, uis.login_context(self.page.url), self.root,
                "password-only.pending", (self.enrollment[0], None),
            )
        self.assertEqual(result, callback)
        self.assertEqual(self.client.post.await_args_list[1].kwargs["data"]["authModuleCode"], "userAndPwd")
        next_code.assert_not_awaited()

    async def test_http_login_does_not_follow_off_site_redirect(self):
        response = reply(status=302)
        response.headers["location"] = "https://example.invalid/authserver/login"
        response.dispose = AsyncMock()
        self.client.get = AsyncMock(return_value=response)
        with patch.object(uis, "enrolled_credentials", return_value=self.enrollment):
            self.assertFalse(await uis.authenticate_http(self.client, self.root, "http.pending"))
        self.client.get.assert_awaited_once_with(uis.CANTEEN_URL, timeout=8000, max_redirects=0)
        response.dispose.assert_awaited_once()
        self.client.post.assert_not_awaited()

    async def test_http_login_redeems_only_a_same_site_callback(self):
        from unittest.mock import call

        def redirect(location):
            response = reply(status=302)
            response.headers["location"] = location
            response.dispose = AsyncMock()
            return response

        callback = uis.CANTEEN_URL + "?ticket=fixture"
        landing = reply(document="<html>食堂情况</html>")
        landing.dispose = AsyncMock()
        urls = [uis.UIS + "/authserver/login", uis.UIS + "/idp/authCenter/authenticate",
                self.page.url, callback, uis.CANTEEN_URL]
        self.client.get = AsyncMock(side_effect=[
            redirect(urls[0]), redirect(urls[1]), redirect(urls[2]), redirect(urls[4]), landing,
        ])
        with (patch.object(uis, "enrolled_credentials", return_value=self.enrollment),
              patch.object(uis, "_authenticate", AsyncMock(return_value=callback)) as authenticate):
            self.assertTrue(await uis.authenticate_http(self.client, self.root, "http.pending"))
        authenticate.assert_awaited_once()
        self.assertEqual(self.client.get.await_args_list,
                         [call(url, timeout=8000, max_redirects=0) for url in [uis.CANTEEN_URL, *urls[:2], *urls[3:]]])
