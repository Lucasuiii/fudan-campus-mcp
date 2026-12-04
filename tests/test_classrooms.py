from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from bs4 import BeautifulSoup

from fdu_mcp import classrooms, live
from fdu_mcp.parsers import SourceError


PAGE = """<title>在线课表</title><select>
<option value="?b=AAOrBB&c=&p=&day=">虚构校区</option>
<option value="?b=AA&c=&p=&day=">虚构教学楼</option></select>
<table><tr><td id="td001">一 8:00 - 8:45</td>
<td id="td002">二 8:55 - 9:40</td><td id="td003">三 9:55 - 10:40</td></tr>
<tr><td id="r1"><a href="room2.asp?id=1">AA101</a></td><td>45</td>
<td>虚构课程</td><td>&nbsp;</td><td>未知</td></tr>
<tr><td id="r2"><a href="room2.asp?id=2">AA102</a></td><td>50</td>
<td></td><td></td><td></td></tr></table>"""


class ClassroomTest(unittest.TestCase):
    def setUp(self):
        self.page = BeautifulSoup(PAGE, "html.parser")
        self.slots = classrooms.schedule_periods(self.page)

    def test_building_codes_are_discovered_from_document(self):
        self.assertEqual(classrooms.building_parameters(self.page, "虚构教学楼")[0],
                         ("虚构教学楼", {"b": "AA"}))
        self.assertEqual(classrooms.building_parameters(self.page, "bb")[0], ("BB", {"b": "BB"}))
        self.assertIsNone(classrooms.building_parameters(self.page, "任意地址")[0])

    def test_clock_overlap_and_unknown_room(self):
        request = live.ClassroomQuery(source="classrooms", day="2042-09-08", building="AA",
                                      start_time="08:45", end_time="10:00")
        periods = classrooms.select_periods(self.slots, request)
        self.assertEqual([item.period for item in periods], [2, 3])
        rooms = classrooms.room_rows(self.page, len(self.slots), periods)
        self.assertEqual((rooms[0].occupied_periods, rooms[0].unknown_periods), ([], [3]))
        self.assertEqual((rooms[1].occupied_periods, rooms[1].unknown_periods), ([], []))
        self.assertEqual(classrooms.matching_rooms(rooms, "101", {"b": "AA"})[0].room, "AA101")

    def test_handan_second_teaching_building_alias(self):
        page = BeautifulSoup('<select><option value="?b=H2">二教</option></select>', "html.parser")
        for alias in ("邯郸二教", "邯郸校区第二教学楼"):
            self.assertEqual(classrooms.building_parameters(page, alias)[0], ("二教", {"b": "H2"}))

    def test_campus_and_building_names_preserve_school_mapping(self):
        page = BeautifulSoup("""<select>
          <option value="?b=H4">四教</option><option value="?b=HGD">光华东</option>
          <option value="?b=JAOrJB">江湾</option><option value="?b=JA&amp;building=JA">JA</option>
          <option value="?b=F1">F1</option></select>""", "html.parser")
        for name, expected in {
            "邯郸校区第４教学楼": ("四教", {"b": "H4"}),
            "邯郸光华楼东辅楼": ("光华东", {"b": "HGD"}),
            "江湾校区": ("江湾", {"b": "JAOrJB"}),
            "江湾 A 教学楼": ("JA", {"b": "JA", "building": "JA"}),
            "枫林校区F1": ("F1", {"b": "F1"}),
            "江湾四教": None,
            "邯郸一教": None,
        }.items():
            self.assertEqual(classrooms.building_parameters(page, name)[0], expected)

    def test_malformed_room_row_does_not_appear_free(self):
        self.page.select_one("td#r2").parent.find_all("td")[-1].decompose()
        with self.assertRaises(SourceError) as error:
            classrooms.room_rows(self.page, 3, [self.slots[1]])
        self.assertEqual(error.exception.status, "structure_changed")


class ClassroomCatalogTest(unittest.IsolatedAsyncioTestCase):
    async def test_cached_building_uses_one_fresh_request_on_another_day(self):
        catalog = BeautifulSoup(PAGE, "html.parser")
        target = BeautifulSoup(PAGE.replace('value="?b=AA&', 'selected value="?b=AA&'), "html.parser")
        with TemporaryDirectory() as temp, patch.object(
            classrooms, "page", AsyncMock(side_effect=[catalog, target, target]),
        ) as fetch:
            root = Path(temp)
            for day in (date(2042, 9, 8), date(2042, 9, 9)):
                match, _, soup = await classrooms.building_page(None, root, day, "虚构教学楼")
                self.assertEqual(match, ("虚构教学楼", {"b": "AA"}))
                self.assertIs(soup, target)
            self.assertEqual([call.args[3] for call in fetch.call_args_list],
                             [{"b": "HQ"}, {"b": "AA"}, {"b": "AA"}])
            self.assertEqual(fetch.call_args.args[2], date(2042, 9, 9))
            self.assertNotIn("虚构课程", (root / classrooms.CATALOG_FILE).read_text())

    async def test_mismatched_target_selection_refreshes_mapping(self):
        old = BeautifulSoup(PAGE, "html.parser")
        new = BeautifulSoup(PAGE.replace("?b=AA&", "?b=CC&"), "html.parser")
        with TemporaryDirectory() as temp, patch.object(
            classrooms, "page", AsyncMock(side_effect=[old, new, new]),
        ) as fetch:
            root = Path(temp)
            classrooms.cache_buildings(root, classrooms.building_catalog(old))
            match, _, _ = await classrooms.building_page(None, root, date(2042, 9, 8), "虚构教学楼")
            self.assertEqual(match[1], {"b": "CC"})
            self.assertEqual([call.args[3] for call in fetch.call_args_list],
                             [{"b": "AA"}, {"b": "HQ"}, {"b": "CC"}])
