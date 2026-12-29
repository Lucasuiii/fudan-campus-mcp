from contextlib import closing
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from mcp.server.fastmcp import FastMCP

from fdu_mcp import browser, grab


class TaskSnapshot(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(browser, "state_dir", return_value=self.root))
        self.task = grab.Task(id="fixture", day="2030-01-01", venue_name="example", times=[],
                              phone="private", fire_at=grab._stamp(grab.now() - timedelta(hours=1)))

    async def test_both_modes_preserve_task_and_event_bytes(self):
        grab.save_tasks([self.task])
        path = grab.root_dir() / "tasks.sqlite3"
        before = path.read_bytes()
        for readonly in (True, False):
            server = FastMCP("test", log_level="CRITICAL")
            grab.register(server, read_only=readonly)
            with patch.object(grab, "recover", side_effect=AssertionError):
                for args in ({}, {"task_id": "fixture"}):
                    blocks, result = await server.call_tool("fudan_venue_grab_status", args)
                    self.assertEqual(result["tasks"][0]["status"], "scheduled")
                    self.assertNotIn("private", blocks[0].text)
                    self.assertEqual(path.read_bytes(), before)
        self.assertEqual(grab.due_tasks(), [])
        grab.recover()
        self.assertEqual(grab.overview().tasks[0].status, "expired")

    def test_no_creation_or_migration(self):
        self.assertEqual(grab.overview().status, "empty")
        self.assertFalse(grab.root_dir().exists())
        grab.root_dir().mkdir()
        grab._store().write_text(json.dumps([self.task.model_dump()]))
        self.assertEqual(grab.overview().tasks, [self.task])
        grab._store().write_text("invalid")
        self.assertEqual(grab.overview().status, "request_failed")
        self.assertEqual(list(grab.root_dir().iterdir()), [grab._store()])

    def test_snapshot_during_write_and_tie_order(self):
        tasks = [self.task.model_copy(update={"id": str(i)}) for i in range(12)]
        grab.save_tasks(tasks)
        with closing(sqlite3.connect(grab.root_dir() / "tasks.sqlite3")) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM tasks")
            self.assertEqual(grab.overview().tasks, tasks[:10])
            self.assertEqual(grab.overview("11").tasks, tasks[-1:])
            db.rollback()
            db.execute("BEGIN EXCLUSIVE")
            self.assertEqual(grab.overview().status, "request_failed")
