import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from fdu_mcp import browser, credentials, jwgl_cas, parsers


class DirectJwglLoginTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_redirect_before_contacting_unexpected_host(self):
        calls = []

        def respond(request):
            calls.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://example.invalid/login"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.assertIsNone(await jwgl_cas._login_context(client))
        self.assertEqual(calls, [jwgl_cas.TIMETABLE])

    async def test_uis_challenge_leaves_password_submission_guard(self):
        public_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
        der = public_key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
        calls = []

        def respond(request):
            calls.append(request.url.path)
            replies = {
                "/idp/authn/queryAuthMethods": {
                    "data": [{"authChainCode": "pwd", "moduleCode": "userAndPwd"}],
                },
                "/idp/authn/getJsPublicKey": {"data": base64.b64encode(der).decode()},
                "/idp/authn/authExecute": {"code": 200, "second": True},
            }
            return httpx.Response(200, json=replies[request.url.path])

        with (tempfile.TemporaryDirectory() as temp,
              patch.object(jwgl_cas, "_login_context", AsyncMock(return_value={"entityId": browser.JWGL, "lck": "fixture"}))):
            marker = Path(temp) / credentials.ATTEMPT
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                with self.assertRaises(parsers.SourceError) as failed:
                    await jwgl_cas._authenticate(client, credentials.Credential("fixture", "fixture"), marker)
            self.assertEqual(failed.exception.status, "login_required")
            self.assertTrue(marker.exists())
        self.assertEqual(calls[-1], "/idp/authn/authExecute")

    async def test_redeems_ticket_through_school_redirects_only(self):
        visited = []

        def respond(request):
            visited.append(str(request.url))
            if len(visited) == 1:
                return httpx.Response(302, headers={"Location": "/student/sso/login"})
            return httpx.Response(302, headers={"Location": "https://example.invalid/"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(parsers.SourceError):
                await jwgl_cas._redeem(client, jwgl_cas.PORTAL_LOGIN + "?ticket=fixture")
        self.assertEqual(visited, [jwgl_cas.PORTAL_LOGIN + "?ticket=fixture", jwgl_cas.PORTAL_LOGIN])

    def test_callback_is_bound_to_the_official_portal_path(self):
        request = httpx.Request("POST", jwgl_cas.UIS + "/idp/authCenter/authnEngine")
        valid = jwgl_cas.PORTAL_LOGIN + "?ticket=fixture"
        ok = httpx.Response(302, request=request, headers={"Location": valid})
        self.assertEqual(jwgl_cas._ticket(ok), valid)
        for destination in ("https://example.invalid/student/sso/login?ticket=fixture",
                            browser.JWGL + "/other?ticket=fixture"):
            with self.subTest(destination=destination), self.assertRaises(parsers.SourceError):
                jwgl_cas._ticket(httpx.Response(302, request=request, headers={"Location": destination}))
