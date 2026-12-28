from pathlib import Path
import runpy
import unittest
from unittest.mock import Mock, patch


class ReleaseCheck(unittest.TestCase):
    def setUp(self):
        self.check = runpy.run_path(str(Path(__file__).resolve().parents[1] / "deploy" / "wait-tunnel-ready.py"))
        self.metric = 'commands_poll_last_successful_timestamp_seconds{channel="mock"} '

    def test_ignore_unrelated_stale_or_invalid_metrics(self):
        recent = self.check["recent_poll"]
        for value in ("0", "939", "1001", "nan", "inf", "bad"):
            self.assertFalse(recent(self.metric + value, 1000))
        self.assertFalse(recent("other_" + self.metric + "1000", 1000))
        self.assertTrue(recent(self.metric + "9.995e2", 1000))

    def test_ready_alone_is_not_enough(self):
        get = Mock(side_effect=["", "ok", self.metric + "0", "ok", self.metric + "998"])
        main = self.check["main"]
        with patch.dict(main.__globals__, {"read": get}), patch("time.time", return_value=1000), \
                patch("time.sleep"), patch("builtins.print"):
            main()
        self.assertEqual(get.call_count, 5)

    def test_idle_requires_unambiguous_recent_metrics(self):
        idle = self.check["idle_count"]
        good = (self.metric + "999\ncommands_queue_length 0\n"
                "dispatcher_worker_pool_occupancy 0\ncommands_polled_total 8")
        with patch("time.time", return_value=1000):
            self.assertEqual(idle(good), 8)
            for bad in ("", good + "\ncommands_queue_length 0", good.replace("999", "1"),
                        good.replace(" 0", " 1"), good.replace(" 8", " nan"),
                        good.replace(" 8", " -1"), good.replace("commands_queue", "other")):
                with self.assertRaises(ValueError):
                    idle(bad)

    def test_reload_rejects_activity_and_only_signals_pinned_child(self):
        reload_idle = self.check["reload_idle"]
        for changed, grab, pids in [(True, "inactive", [2, 2]), (False, "active", [2]),
                                    (False, "inactive", [2, 3]), (False, "inactive", [2, 2, 3, 3])]:
            send = Mock()
            close = Mock()
            with patch.dict(reload_idle.__globals__, {
                "read": Mock(return_value="ok"), "idle_count": Mock(side_effect=[1, 2 if changed else 1]),
                "worker": Mock(side_effect=pids), "signal": Mock(pidfd_send_signal=send, SIGTERM=15),
                "os": Mock(pidfd_open=Mock(return_value=42), close=close),
                "subprocess": Mock(check_output=Mock(side_effect=["1", grab]))
            }), patch("time.sleep"), patch("builtins.print"):
                if len(pids) < 4:
                    with self.assertRaises(ValueError):
                        reload_idle()
                    send.assert_not_called()
                else:
                    reload_idle()
                    send.assert_called_once_with(42, 15)
                close.assert_called_once_with(42)
