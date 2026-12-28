import json
import unittest

import httpx

from fdu_mcp import bus, ehall, library_occupancy, school_notices
from fdu_mcp.parsers import SourceError


class CampusExtensionsTest(unittest.TestCase):
    def test_parse_and_filter_bus_schedule(self):
        body = json.dumps({
            "e": 0,
            "d": {
                "data": [
                    {
                        "lists": [
                            {"start": "邯郸校区", "end": "江湾校区", "stime": "7:30", "etime": "17:10"},
                            {"start": "邯郸", "end": "枫林", "stime": "08:00", "etime": ""},
                        ]
                    }
                ]
            },
        })
        trips = bus.parse_bus_schedule(body)
        self.assertEqual(len(trips), 3)
        self.assertEqual((trips[0].from_campus, trips[0].to_campus, trips[0].depart_at), ("邯郸", "江湾", "07:30"))
        filtered = bus.filter_trips(trips, from_campus="江湾", to_campus="邯郸", after_time="12:00")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].depart_at, "17:10")

    def test_parse_library_occupancy(self):
        body = json.dumps({
            "code": "1",
            "data": [
                {"campusName": "理科图书馆", "inNum": "320", "canInNumb": 180, "libraryOpenTime": "08:00-22:00"},
                {"campusName": "文科图书馆", "inNum": 210, "canInNumb": 290, "libraryOpenTime": "08:00-22:00"},
            ],
        })
        halls = library_occupancy.parse_occupancy(body)
        self.assertEqual(len(halls), 2)
        self.assertEqual((halls[0].name, halls[0].inside, halls[0].remaining, halls[0].capacity),
                         ("理科图书馆", 320, 180, 500))

        with self.assertRaises(SourceError):
            library_occupancy.parse_occupancy(json.dumps({"code": "0", "data": []}))

    def test_ehall_app_extraction(self):
        apps = ehall.extract_ehall_apps(
            '<a href="/appShow?appId=9999">奖学金申请</a>'
            '<a href="https://example.invalid/appShow?appId=8888">外部应用链接</a>',
            "https://ehall.fudan.edu.cn/",
            [{"url": "https://ehall.fudan.edu.cn/api/apps", "data": [
                {"appId": "10001", "serviceName": "本科体测预约", "deptName": "体育教学部", "categoryName": "教学服务"},
            ]}],
        )
        self.assertEqual(len(apps), 2)
        matched = ehall.filter_ehall_apps(apps, keyword="体测")
        self.assertEqual((len(matched), matched[0].department), (1, "体育教学部"))

    def test_school_notices_multiple_anchors_and_shared_parent(self):
        html = """<ul><li><a href="/a">测试通知一</a><a href="/a">同一个地址</a>2026-04-01</li>
        <li><a href="/b">测试通知二</a><a href="/c">不同地址三</a>2026-04-02</li>
        <li><a href="/d">缺少日期项</a></li></ul>
        <div><div><a href="/e">外层日期项</a></div>2026-04-03</div>"""
        items = school_notices.parse_notice_list(html, "https://gs.fudan.edu.cn/list.htm")
        self.assertEqual([(i.title, i.date) for i in items], [
            ("外层日期项", "2026-04-03"), ("测试通知一", "2026-04-01")])

    def test_school_notices_sources_and_parsing(self):
        self.assertEqual(school_notices.find_source("未来信息").id, "fit")
        self.assertEqual(school_notices.find_source("研院").id, "gs")
        self.assertGreaterEqual(len(school_notices.SOURCES), 40)

        html = """
        <ul>
          <li><a href="/2026/1205/c1a1/page.htm">关于2026年秋季学期期末考试安排的通知</a><span>2026-12-05</span></li>
          <li><a href="/2026/1130/c1a2/page.htm">关于开展评奖评优工作的通知</a><span>2026-11-30</span></li>
        </ul>
        """
        items = school_notices.parse_notice_list(html, "https://gs.fudan.edu.cn/tzgg/list.htm")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].date, "2026-12-05")

        detail = school_notices.parse_notice_detail(
            """
            <html><head><title>测试通知 - 复旦大学</title></head><body>
            <h1 class="arti_title">关于期末安排的通知</h1>
            <div class="arti_metas">发布日期：2026-12-05</div>
            <div class="wp_articlecontent"><p>请各位同学按时参加考试，具体见附件说明文档。</p><a href="/files/plan.pdf">考试安排表</a><a href="https://example.invalid/extra.pdf">外部附件</a></div>
            </body></html>
            """,
            "https://gs.fudan.edu.cn/2026/1205/page.htm",
        )
        self.assertEqual((detail.status, detail.date, len(detail.attachments)), ("ok", "2026-12-05", 1))


class SchoolNoticeRequestTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_follows_same_source_https_redirects(self):
        urls = []

        def respond(request):
            urls.append(str(request.url))
            if request.url.path == "/old":
                return httpx.Response(302, headers={"Location": "/article"})
            return httpx.Response(200, text="<h1>复旦通知</h1>")

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            response = await school_notices._fetch_notice(client, "https://gs.fudan.edu.cn/old")
            self.assertEqual(response.status_code, 200)
            for url in (
                "http://gs.fudan.edu.cn/old",
                "https://gs.fudan.edu.cn:8443/old",
                "https://ehall.fudan.edu.cn/old",
            ):
                with self.subTest(url=url), self.assertRaises(SourceError) as error:
                    await school_notices._fetch_notice(client, url)
                self.assertEqual(error.exception.status, "invalid_input")
        self.assertEqual(urls, ["https://gs.fudan.edu.cn/old", "https://gs.fudan.edu.cn/article"])

    async def test_redirect_to_another_host_is_never_requested(self):
        urls = []

        def respond(request):
            urls.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://example.invalid/article"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            with self.assertRaises(SourceError) as error:
                await school_notices._fetch_notice(client, "https://gs.fudan.edu.cn/old")
        self.assertEqual(error.exception.status, "request_failed")
        self.assertEqual(urls, ["https://gs.fudan.edu.cn/old"])


class EhallCacheTest(unittest.IsolatedAsyncioTestCase):
    async def test_cached_ehall_catalog_avoids_chromium(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import AsyncMock, patch
        from fdu_mcp import live

        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "chromium").mkdir()
            ehall._write_cached_apps(root, ehall.EHALL_HOME, [
                ehall.EhallApp(name="体测预约", category="体育", url="https://ehall.fudan.edu.cn/tice"),
                ehall.EhallApp(name="成绩查询", category="教务", url="https://ehall.fudan.edu.cn/cj"),
            ])
            with patch.object(ehall.browser, "state_dir", return_value=root), \
                    patch.object(ehall.live, "relay", AsyncMock(return_value=None)), \
                    patch.object(ehall.browser, "browser") as chromium:
                result = await ehall.query_apps(live.EhallAppsQuery(source="ehall_apps", keyword="体测"))
            self.assertEqual(result.status, "ok")
            self.assertEqual(len(result.apps), 1)
            self.assertEqual(result.apps[0].name, "体测预约")
            chromium.assert_not_called()

    async def test_jwc_article_url_routes_to_notices_detail(self):
        from unittest.mock import AsyncMock, patch
        from fdu_mcp import notices

        fake_article = notices.Article(
            status="ok", message="ok", source_url="https://jwc.fudan.edu.cn/12/34/c9397a123456/page.htm",
            title="虚构通知", body="正文内容", attachments=[notices.Attachment(title="附件.pdf", url="https://jwc.fudan.edu.cn/a.pdf")],
        )
        with patch.object(notices, "detail", AsyncMock(return_value=fake_article)) as mock_detail:
            res = await school_notices.query_detail("https://jwc.fudan.edu.cn/12/34/c9397a123456/page.htm")
        self.assertEqual((res.status, res.title, res.text), ("ok", "虚构通知", "正文内容"))
        self.assertEqual(res.attachments[0].name, "附件.pdf")
        mock_detail.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
