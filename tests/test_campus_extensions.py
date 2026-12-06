import json
import unittest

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

    def test_ehall_url_guard_and_extraction(self):
        url, vpn = ehall.resolve_campus_url("https://ehall.fudan.edu.cn/appShow?appId=12345")
        self.assertEqual((url, vpn), ("https://ehall.fudan.edu.cn/appShow?appId=12345", False))

        vpn_url, vpn2 = ehall.resolve_campus_url("http://10.64.130.6/day.asp?b=H3", use_webvpn=True)
        self.assertTrue(vpn2 and vpn_url.startswith("https://webvpn.fudan.edu.cn/http/"))

        with self.assertRaises(SourceError):
            ehall.resolve_campus_url("https://example.com/test")

        apps = ehall.extract_ehall_apps(
            '<a href="/appShow?appId=9999">奖学金申请</a>',
            "https://ehall.fudan.edu.cn/",
            [{"url": "https://ehall.fudan.edu.cn/api/apps", "data": [
                {"appId": "10001", "serviceName": "本科体测预约", "deptName": "体育教学部", "categoryName": "教学服务"},
            ]}],
        )
        self.assertEqual(len(apps), 2)
        matched = ehall.filter_ehall_apps(apps, keyword="体测")
        self.assertEqual((len(matched), matched[0].department), (1, "体育教学部"))

        page = ehall.extract_page(
            "<html><head><title>测试页</title></head><body><table><tr><th>项目</th><th>值</th></tr><tr><td>状态</td><td>正常</td></tr></table></body></html>",
            "https://ehall.fudan.edu.cn/test",
            "测试页",
            [{"url": "https://ehall.fudan.edu.cn/api", "data": {"token": "secret", "status": "ok"}}],
        )
        self.assertEqual(page.status, "ok")
        self.assertEqual(len(page.tables), 1)
        self.assertNotIn("token", page.api_data[0].data)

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
            <div class="wp_articlecontent"><p>请各位同学按时参加考试，具体见附件说明文档。</p><a href="/files/plan.pdf">考试安排表</a></div>
            </body></html>
            """,
            "https://gs.fudan.edu.cn/2026/1205/page.htm",
        )
        self.assertEqual((detail.status, detail.date, len(detail.attachments)), ("ok", "2026-12-05", 1))


if __name__ == "__main__":
    unittest.main()
