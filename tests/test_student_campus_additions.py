import json
import unittest
from decimal import Decimal

from fdu_mcp import ecard_balance, electricity, student_record
from fdu_mcp.parsers import SourceError


class StudentRecordTest(unittest.TestCase):
    def test_parse_grade_sheet_and_weighted_gpa(self):
        payload = json.dumps({
            "semesterId2studentGrades": {
                "527": [
                    {"courseName": "工程数学", "lessonCode": "EST20006.01", "credits": 4, "gaGrade": "A", "gp": 4.0, "courseModuleTypeName": "专业必修"},
                    {"courseName": "篮球（一）", "lessonCode": "GEPE10021.19", "credits": 1, "gaGrade": "P", "gp": None},
                ],
                "505": [
                    {"courseName": "高等数学", "courseCode": "MATH101", "credit": "5", "gaGrade": "A-", "gp": "3.7"},
                ],
            }
        })
        sems = student_record.parse_grade_sheet(payload, {"527": "2026-2027学年第一学期", "505": "2025-2026学年第二学期"})
        self.assertEqual([s.semester_id for s in sems], ["527", "505"])
        self.assertEqual(sems[0].gpa, 4.0)
        self.assertEqual(sems[0].credits, 5.0)
        all_courses = [c for s in sems for c in s.courses]
        gpa, total_credits = student_record.weighted_gpa(all_courses)
        self.assertEqual(total_credits, 10.0)
        self.assertAlmostEqual(gpa, round((4.0 * 4 + 3.7 * 5) / 9, 3))

    def test_parse_gpa_rank(self):
        body = json.dumps({
            "data": [
                {"code": "25300000001", "gpa": "3.85", "credit": "42", "ranking": 3, "major": "电子信息", "department": "信息学院", "grade": 2025},
                {"code": "25300000002", "gpa": "3.60", "credit": "40", "ranking": 12},
            ]
        })
        rank = student_record.parse_gpa_rank(body, "25300000001")
        self.assertIsNotNone(rank)
        self.assertEqual((rank.gpa, rank.ranking, rank.total, rank.major), (3.85, 3, 2, "电子信息"))

    def test_gpa_rank_requires_an_exact_student_match(self):
        body = json.dumps({"data": [{"code": "student-b", "gpa": 3.85, "ranking": 1}]})
        self.assertIsNone(student_record.parse_gpa_rank(body, "student-a"))
        self.assertIsNone(student_record.parse_gpa_rank(body, None))
        self.assertEqual(student_record.parse_gpa_rank(body, "student-b").ranking, 1)

    def test_parse_gpa_index_and_major_range_merge(self):
        html = """
        <form id="search-form">
          <select name="startDate">
            <option value="">...</option>
            <option value="2026-03-01">2025-2026学年2学期</option>
            <option value="2025-09-07">2025-2026学年1学期</option>
          </select>
          <select name="endDate">
            <option value="">...</option>
            <option value="2026-07-04">2025-2026学年2学期</option>
            <option value="2026-01-10">2025-2026学年1学期</option>
          </select>
          <input name="grade" value="2025" type="hidden" />
          <input name="departmentAssoc" value="5223" type="hidden" />
        </form>
        <script>
          var majorId = 509;
        </script>
        """
        meta = student_record.parse_gpa_index(html)
        self.assertEqual((meta["grade"], meta["department_id"], meta["major_id"]), ("2025", "5223", "509"))
        self.assertEqual(len(meta["terms"]), 2)
        self.assertEqual((meta["terms"][0].semester, meta["terms"][0].start_date, meta["terms"][0].end_date),
                         ("2025-2026学年2学期", "2026-03-01", "2026-07-04"))

        names = {"505": "2025-2026学年第二学期", "485": "2025-2026学年第一学期"}
        # Automatic semester_id linkage
        self.assertEqual(
            student_record.resolve_rank_dates(meta["terms"], names, "505", None, None),
            ("2026-03-01", "2026-07-04"),
        )
        # Explicit cross-semester range
        self.assertEqual(
            student_record.resolve_rank_dates(meta["terms"], names, None, "2025-2026学年1学期", "2025-2026学年2学期"),
            ("2025-09-07", "2026-07-04"),
        )
        # Direct ISO dates
        self.assertEqual(
            student_record.resolve_rank_dates(meta["terms"], names, None, "2025-09-07", "2026-01-10"),
            ("2025-09-07", "2026-01-10"),
        )
        # Reversed range raises invalid_input
        with self.assertRaises(SourceError) as ctx:
            student_record.resolve_rank_dates(meta["terms"], names, None, "2026-03-01", "2026-01-10")
        self.assertEqual(ctx.exception.status, "invalid_input")
        with self.assertRaises(SourceError) as error:
            student_record.resolve_rank_dates(meta["terms"], names, None, "2026-02-30", None)
        self.assertEqual(error.exception.status, "invalid_input")
        # Unknown explicit semester raises invalid_input
        with self.assertRaises(SourceError) as ctx2:
            student_record.resolve_rank_dates(meta["terms"], names, None, "不存在学期", None)
        self.assertEqual(ctx2.exception.status, "invalid_input")

        dept_rank = student_record.GpaRank(gpa=3.78, credits=50.0, ranking=74, total=215, major="电子信息", department="未来院", grade="2025")
        major_rank = student_record.GpaRank(gpa=3.78, credits=50.0, ranking=29, total=114, major="电子信息", department="未来院", grade="2025")
        merged = student_record.merge_gpa_ranks(
            dept_rank, major_rank, start_date="2025-09-07", end_date="2026-07-04", terms=meta["terms"],
        )
        self.assertIsNotNone(merged)
        self.assertEqual((merged.ranking, merged.total, merged.major_ranking, merged.major_total), (74, 215, 29, 114))
        self.assertEqual((merged.start_date, merged.end_date), ("2025-09-07", "2026-07-04"))
        self.assertEqual(len(merged.available_terms or []), 2)

    def test_parse_curriculum_json_and_html(self):
        j = json.dumps({
            "nameZh": "本科培养方案",
            "requiredCredits": 140,
            "passedCredits": 56,
            "children": [
                {"nameZh": "通识教育", "requiredCredits": 30, "passedCredits": 18, "takingCredits": 4},
                {"nameZh": "专业核心", "requiredCredits": 60, "passedCredits": 20},
            ],
        })
        modules, text = student_record.parse_curriculum_payload(j)
        self.assertEqual(len(modules), 3)
        self.assertEqual(modules[1].remaining_credits, 12.0)
        self.assertEqual(modules[1].taking_credits, 4.0)
        self.assertIn("通识教育", text)

        html = """
        <h2>学分汇总</h2>
        <table>
          <tr><th>模块名称</th><th>要求学分</th><th>已修学分</th><th>尚需学分</th></tr>
          <tr><td>通识基础</td><td>24</td><td>16</td><td>8</td></tr>
          <tr><td>专业必修</td><td>50</td><td>30</td><td>20</td></tr>
        </table>
        """
        h_modules, h_text = student_record.parse_curriculum_payload(html)
        self.assertEqual(len(h_modules), 2)
        self.assertEqual((h_modules[0].name, h_modules[0].remaining_credits), ("通识基础", 8.0))
        self.assertIn("通识基础", h_text)

        fudan_html = """
        <table>
          <tr><th>序号</th><th>代码</th><th>名称</th><th>是否必修</th><th>学分</th><th>完成学分</th><th>成绩</th><th>是否通过</th><th>在读状态</th><th>备注</th></tr>
          <tr><td colspan="4">2+X+Y方案整体修读情况</td><td>123</td><td>50</td><td></td><td>否</td><td></td><td></td></tr>
          <tr><td>1</td><td>GEIP20006</td><td>中国近现代史纲要</td><td>是</td><td>3</td><td>0</td><td>--</td><td>否</td><td></td><td></td></tr>
        </table>
        """
        f_modules, _ = student_record.parse_curriculum_payload(fudan_html)
        self.assertEqual(len(f_modules), 1)
        self.assertEqual((f_modules[0].name, f_modules[0].required_credits, f_modules[0].earned_credits, f_modules[0].remaining_credits),
                         ("2+X+Y方案整体修读情况", 123.0, 50.0, 73.0))


class ElectricityAndCardBalanceTest(unittest.TestCase):
    def test_parse_zlapp_info_and_recharges(self):
        info = electricity.parse_zlapp_info(json.dumps({
            "e": 0,
            "d": {"xq": "邯郸", "ssmc": "北区10号楼", "fjmc": "305", "fj_surplus": "42.5", "fj_used": 120.2, "fj_all": 162.7, "fj_update_time": "2026-12-06 20:00:00"},
        }))
        self.assertEqual((info.campus, info.building, info.room, info.surplus_kwh), ("邯郸", "北区10号楼", "305", 42.5))

        recharges = electricity.parse_zlapp_recharges(json.dumps({
            "e": 0,
            "d": {
                "0": {"JYSJ": "2026-11-20 12:00:00", "money": 50, "room": "邯郸/北区10号楼/305", "xq": "邯郸"},
                "1": {"JYSJ": "2026-10-01 09:30:00", "money": 100, "room": "邯郸/北区10号楼/305", "xq": "邯郸"},
            },
        }), limit=5)
        self.assertEqual(len(recharges), 2)
        self.assertEqual(recharges[0].amount_cny, 50.0)

    def test_parse_my_usage(self):
        usage = electricity.parse_my_usage(json.dumps({
            "data": [["2026-12-05", "北区10号楼 305", "3.45"], ["2026-12-04", "北区10号楼 305", "2.80"]],
        }), limit=5)
        self.assertEqual(len(usage), 2)
        self.assertEqual((usage[0].date, usage[0].kwh), ("2026-12-05", 3.45))

        usage6 = electricity.parse_my_usage(json.dumps({
            "data": [["邯郸校区", "南区", "21号楼", "502", "2026-12-05 00:00:00", 0.41]],
        }), limit=5)
        self.assertEqual(len(usage6), 1)
        self.assertEqual((usage6[0].date, usage6[0].dorm, usage6[0].kwh), ("2026-12-05", "邯郸校区 南区 21号楼 502", 0.41))

    def test_parse_card_balance(self):
        res = ecard_balance.parse_card_info(json.dumps({
            "data": [["123456", "张三", "正常", "邯郸,江湾", "2029-07-01", "128.50"]],
        }))
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.balance_cny, Decimal("128.50"))
        self.assertEqual(res.card_status, "正常")

        empty = ecard_balance.parse_card_info(json.dumps({"data": []}))
        self.assertEqual(empty.status, "empty")

        with self.assertRaises(SourceError):
            ecard_balance.parse_card_info("not json")


if __name__ == "__main__":
    unittest.main()
