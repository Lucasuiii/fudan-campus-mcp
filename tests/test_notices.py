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

    def test_invalid_markup_is_distinct_from_no_matches(self):
        with self.assertRaises(parsers.SourceError) as error:
            notices.parse_page("<title>虚构</title>")
        self.assertEqual(error.exception.status, "structure_changed")
