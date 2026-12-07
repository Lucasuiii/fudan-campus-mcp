"""Pure Python httpx adapter implementing Playwright APIRequestContext semantics."""

from http.cookiejar import Cookie, CookieJar
import httpx

from . import browser


class _Response:
    """Wrap httpx.Response with Playwright APIResponse attributes and async methods."""

    def __init__(self, response: httpx.Response):
        self._response = response
        self.status = response.status_code
        self.ok = 200 <= response.status_code < 300
        self.url = str(response.url)
        self.headers = response.headers

    async def text(self) -> str:
        return self._response.text

    async def json(self):
        return self._response.json()

    async def dispose(self) -> None:
        return None


def _build_cookie(item: object) -> Cookie:
    if not isinstance(item, dict):
        raise browser.BrowserError("Invalid cookie entry in session snapshot.")
    name = item.get("name")
    value = item.get("value")
    domain = item.get("domain")
    path = item.get("path", "/")
    expires = item.get("expires", -1)
    secure = item.get("secure", False)
    http_only = item.get("httpOnly", False)
    if (
        not isinstance(name, str) or not name
        or not isinstance(value, str)
        or not isinstance(domain, str) or not domain
        or not isinstance(path, str) or not path
        or not isinstance(expires, (int, float))
        or isinstance(secure, bool) is False
        or isinstance(http_only, bool) is False
    ):
        raise browser.BrowserError("Malformed cookie fields in session snapshot.")
    expiry = None if expires == -1 else int(expires)
    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path=path,
        path_specified=True,
        secure=secure,
        expires=expiry,
        discard=expiry is None,
        comment=None,
        comment_url=None,
        rest={"HttpOnly": None} if http_only else {},
        rfc2109=False,
    )


def _cookie_dict(cookie: Cookie) -> dict:
    return {
        "name": cookie.name,
        "value": cookie.value or "",
        "domain": cookie.domain,
        "path": cookie.path,
        "expires": -1 if cookie.expires is None else cookie.expires,
        "httpOnly": any(key.lower() == "httponly" for key in cookie._rest),
        "secure": bool(cookie.secure),
    }


def _timeout_seconds(timeout: int | float | None) -> float:
    if timeout is None:
        return 12.0
    return timeout / 1000.0 if timeout > 60 else float(timeout)


class Client:
    """Drop-in pure httpx replacement for Playwright APIRequestContext."""

    def __init__(self, jar: CookieJar, *, user_agent: str = "Mozilla/5.0"):
        self._client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            cookies=jar,
            headers={"User-Agent": user_agent},
        )

    async def fetch(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict | None = None,
        data: object = None,
        form: dict | None = None,
        max_redirects: int | None = None,
        timeout: int | float | None = 12000,
    ) -> _Response:
        kwargs: dict = {
            "headers": headers,
            "timeout": _timeout_seconds(timeout),
            "follow_redirects": bool(max_redirects is not None and max_redirects > 0),
        }
        if form is not None:
            kwargs["data"] = form
        elif data is not None:
            if isinstance(data, (dict, list)):
                kwargs["json"] = data
            else:
                kwargs["content"] = data
        try:
            response = await self._client.request(method.upper(), url, **kwargs)
        except httpx.HTTPError as error:
            raise browser.BrowserError(str(error)) from None
        return _Response(response)

    async def get(self, url: str, **kwargs) -> _Response:
        return await self.fetch(url, method="GET", **kwargs)

    async def post(self, url: str, **kwargs) -> _Response:
        return await self.fetch(url, method="POST", **kwargs)

    async def storage_state(self) -> dict:
        return {"cookies": [_cookie_dict(c) for c in self._client.cookies.jar], "origins": []}

    async def dispose(self) -> None:
        await self._client.aclose()


async def new_context(*, storage_state: dict | None = None, user_agent: str = "Mozilla/5.0") -> Client:
    jar = CookieJar()
    if storage_state is not None:
        if not isinstance(storage_state, dict) or not isinstance(storage_state.get("cookies"), list):
            raise browser.BrowserError("Invalid storage_state payload.")
        for item in storage_state["cookies"]:
            jar.set_cookie(_build_cookie(item))
    return Client(jar, user_agent=user_agent)
