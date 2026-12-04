"""Read the fixed Fudan classroom timetable through WebVPN."""

from urllib.parse import parse_qsl, urlsplit

from .browser import WEBVPN
from .parsers import SourceError

VPN_HOST = "webvpn.fudan.edu.cn"
TIMETABLE = WEBVPN + "/http/77726476706e69737468656265737421a1a70fca737e39032e46df/"
TIMETABLE_PATH = urlsplit(TIMETABLE).path


def is_timetable(soup):
    return soup.title is not None and soup.title.get_text(strip=True) == "在线课表"


async def fetch(context, url):
    parts = urlsplit(url)
    if (parts.scheme, parts.netloc, parts.path) != ("https", VPN_HOST, TIMETABLE_PATH) or parts.fragment:
        raise SourceError("invalid_input", "该地址不在复旦在线课表访问范围内。")
    try:
        keys = {key for key, _ in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=8)}
    except ValueError:
        raise SourceError("invalid_input", "在线课表查询参数无法识别。") from None
    if not keys <= {"b", "building", "c", "p", "day"}:
        raise SourceError("invalid_input", "该参数不在复旦在线课表访问范围内。")
    return await context.request.fetch(url, method="GET", max_redirects=0, timeout=12000)
