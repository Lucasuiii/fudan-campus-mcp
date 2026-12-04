import unittest

from fdu_mcp import academic, canteen, student_mail


class CampusAdditionsTest(unittest.TestCase):
    def test_canteen_maps_sources_and_ignores_missing_capacity(self):
        html = """<script>
a=['虚构一'];b=[5];c=[10];a=['虚构二'];b=[6];c=[''];
a=['虚构三'];b=[7];c=[10];a=['虚构四'];b=[8];c=[10];
</script>"""
        result = canteen.present(html, "枫林")
        self.assertEqual((result.items[0].current, result.items[0].capacity), (6, None))
        self.assertFalse(canteen.present("<p>仅在用餐时段开放</p>", None).available)

    def test_selected_groups_by_lesson_code(self):
        courses = academic.selected_courses({"activities": [
            {"courseName": "虚构", "lessonCode": "A.01"},
            {"courseName": "虚构", "lessonCode": "A.01", "credits": "2.5"},
            {"courseName": "虚构", "lessonCode": "A.02"},
        ]})
        self.assertEqual([(item.lesson_code, item.credits) for item in courses],
                         [("A.01", 2.5), ("A.02", None)])

    def test_mail_body_is_only_parsed_on_explicit_read(self):
        raw = b"Subject: Sample\r\nFrom: fictional@example.invalid\r\n\r\nBody"
        self.assertIsNone(student_mail.parse_message("5", raw, False).text)
        self.assertEqual(student_mail.parse_message("5", raw, True).text, "Body")
