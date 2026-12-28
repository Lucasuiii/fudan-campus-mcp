import unittest
from unittest.mock import patch

import httpx

from fdu_mcp import notices, parsers


def page(*rows, next_path=None):
    entries = "".join(f'<tr><td><a href="{url}">{title}</a></td><td class="ti">{day}</td></tr>'
                      for day, title, url in rows)
    following = f'<a class="next" href="{next_path}">下一页</a>' if next_path else ""
    return f'<table class="wp_article_list_table">{entries}</table>{following}'


class NoticeTest(unittest.IsolatedAsyncioTestCase):
    def test_article_extracts_body_date_and_only_official_attachments(self):
        url = notices.ORIGIN + "/ab/cd/c123a456/page.psp"
        article = notices.parse_article("""
        <h1 class="arti_title">示例通知</h1><p class="arti_metas">发布时间 2042-09-08</p>
        <div class="wp_articlecontent"><p>截止时间 17:00</p>
        <a href="/_upload/article/files/demo.pdf">示例附件</a>
        <a href="https://example.invalid/_upload/article/files/unsafe.pdf">外部链接</a></div>
        """, url)
        self.assertEqual((article.title, article.date.isoformat()), ("示例通知", "2042-09-08"))
        self.assertIn("17:00", article.body)
        self.assertEqual([item.url for item in article.attachments], [notices.ORIGIN + "/_upload/article/files/demo.pdf"])

    async def test_non_article_address_is_rejected_before_network(self):
        with patch.object(notices.httpx, "AsyncClient") as client:
            for url in ("https://example.invalid/ab/cd/c123a456/page.psp",
                        notices.ORIGIN + "/ab/cd/c123a456/page.htm?ticket=demo",
                        notices.ORIGIN + "/gzdt/list.htm"):
                self.assertEqual((await notices.detail(url)).status, "invalid_input")
        client.assert_not_called()

    async def test_paginates_deduplicates_and_filters_by_date_and_title(self):
        actual = []
        documents = {
            "/gzdt/list.htm": page(("2026-12-04", "虚构 选课 A", "/a/page.htm"),
                                   ("2026-12-03", "期末考", "/b/page.htm"), next_path="/gzdt/list2.htm"),
            "/gzdt/list2.htm": page(("2026-12-04", "虚构 选课 A", "/a/page.htm"),
                                    ("2026-11-01", "过去 选课 Ａ", "/c/page.htm"), next_path="/gzdt/list3.htm"),
        }
        def reply(request):
            actual.append(request.url.path)
            return httpx.Response(200, text=documents[request.url.path])
        client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(notices.httpx, "AsyncClient", return_value=client):
            result = await notices.query("选课 ａ", "2026-12-01")
        self.assertEqual(result.status, "ok")
        self.assertEqual([item.url for item in result.items], [notices.ORIGIN + "/a/page.htm"])
        self.assertEqual(actual, ["/gzdt/list.htm", "/gzdt/list2.htm"])
        self.assertTrue(result.has_more_pages)

    def test_multiple_classes_and_nested_titles_keep_pagination(self):
        html = """<nav><a href="/bad" class="next-page">上一页</a></nav>
            <div class="list wp_article_list_table block">
            <table><tr><td><a href="/demo.htm"><b>中文</b>标题</a></td>
            <td class="date ti other">2031-02-03</td></tr></table></div>
            <div><a class="page next enabled" href="list2.htm">下一页</a></div>"""
        items, following = notices.parse_page(html)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title.replace(" ", ""), "中文标题")
        self.assertEqual(items[0].url, notices.ORIGIN + "/demo.htm")
        self.assertEqual(following, notices.INDEX + "list2.htm")

    def test_incomplete_or_invalid_listing_is_not_cached_as_empty(self):
        for html in ('<table class="wp_article_list_table"></table>',
                     page(("2030-01-01", "通知标题", "/post"), next_path="list2.htm?q=1"),
                     page(("2030-02-30", "非法日期", "/post"))):
            with self.assertRaises(parsers.SourceError) as err:
                notices.parse_page(html)
            self.assertEqual(err.exception.status, "structure_changed")

    def test_invalid_markup_is_distinct_from_no_matches(self):
        with self.assertRaises(parsers.SourceError) as error:
            notices.parse_page("<title>虚构</title>")
        self.assertEqual(error.exception.status, "structure_changed")
