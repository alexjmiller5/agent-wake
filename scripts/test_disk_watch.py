"""Exercise the disk watch without moving files, queuing messages or starting launchd."""

import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_agent_wake import aw


class DiskWatchTests(unittest.TestCase):
    def setUp(self):
        self.job = {
            "trigger": "watch-disk",
            "args": ["10"],
            "every": 30,
            "rex_block": "block:00000000-0000-0000-0000-000000000001",
            "agent_session": "session",
            "env": {"AGENT_WAKE_REX_OWNER_COMMAND": '["example-rex-owner"]'},
        }
        self.clock = 0

    def sleep(self, seconds):
        self.clock += seconds

    def watch(self, amounts, ownership=None):
        free = Mock(side_effect=amounts)
        owner = Mock(side_effect=ownership or (["owned"] * len(amounts) + ["gone"]))
        with patch.object(aw, "disk_free_gib", free), patch.object(aw, "rex_disk_owner", owner), \
             patch.object(aw, "deliver", return_value="delivered") as deliver:
            result = aw.run(self.job, self.sleep, lambda: self.clock)
        return result, deliver

    def test_healthy_watch_has_no_deadline_and_stops_on_tab_close(self):
        self.job["deadline"] = 1
        result, deliver = self.watch([20, 20, 20])
        self.assertEqual(result, "pane-gone")
        self.assertEqual(self.clock, 90)
        deliver.assert_not_called()

    def test_hysteresis_and_critical_escalation(self):
        result, deliver = self.watch(
            [20, 9, 9, 10.5, 9, 2, 2, 12, 9],
            ["owned"] * 12 + ["gone"],
        )
        self.assertEqual(result, "pane-gone")
        messages = [call.args[1] for call in deliver.call_args_list]
        self.assertEqual(len(messages), 3)
        self.assertIn("critical", messages[1])

    def test_unknown_ownership_pauses_and_rechecks_before_queue(self):
        result, deliver = self.watch([2], ["unknown", "owned", "gone"])
        self.assertEqual(result, "pane-gone")
        self.assertEqual(self.clock, 30)
        deliver.assert_not_called()

    def test_long_low_episode_gets_bounded_retry(self):
        self.job["every"] = 900
        result, deliver = self.watch([9, 8, 8, 8], ["owned"] * 6 + ["gone"])
        self.assertEqual(result, "pane-gone")
        self.assertEqual(deliver.call_count, 2)

    def test_exact_rex_missing_is_distinguished_from_transport_error(self):
        missing = f'Error: block target "{self.job["rex_block"]}" not found\n'
        proof = json.dumps({"pid": 401, "started": "Mon Dec  7 14:00:00 2026"})
        for response, expected in (
            (SimpleNamespace(returncode=0, stderr="", stdout=proof), "owned"),
            (SimpleNamespace(returncode=1, stderr=missing), "gone"),
            (SimpleNamespace(returncode=1, stderr="Error: connection timed out"), "unknown"),
            (None, "unknown"),
        ):
            with self.subTest(expected=expected), patch.object(aw, "sh", return_value=response):
                self.assertEqual(aw.rex_disk_owner(self.job), expected)

    def test_reopened_same_thread_does_not_inherit_watch(self):
        self.job["rex_process"] = {"pid": 401, "started": "first"}
        reopened = SimpleNamespace(returncode=0, stderr="",
                                   stdout=json.dumps({"pid": 401, "started": "second"}))
        with patch.object(aw, "sh", return_value=reopened):
            self.assertEqual(aw.rex_disk_owner(self.job), "gone")

    def test_original_process_exit_ends_watch_when_rex_is_unreachable(self):
        self.job["rex_process"] = {"pid": 401, "started": "first"}
        missing = SimpleNamespace(returncode=1, stderr="", stdout="")
        with patch.object(aw, "sh", side_effect=[None, missing]):
            self.assertEqual(aw.rex_disk_owner(self.job), "gone")

    def test_native_rex_requires_the_current_process_and_conversation(self):
        self.job["env"] = {"PATH": "/example/bin"}
        record = {"trusted": True, "chosen": True, "program": "codex", "owner": {"pid": 401},
                  "command": ["codex", "resume", "session", "--no-daemon"]}
        foreground = {"user_id": os.getuid(), "pid": 401}
        with patch.object(aw, "rex_json", side_effect=[{"records": [record]}, {"foreground": foreground}]) as rex, \
             patch.object(aw.subprocess, "check_output", return_value="start time\n"):
            self.assertEqual(aw.rex_disk_owner(self.job), "owned")
        self.assertTrue(all(call.kwargs["env"] == self.job["env"] for call in rex.call_args_list))
        self.assertEqual(self.job["rex_process"], {"pid": 401, "started": "start time"})
        record["command"][2] = "different"
        with patch.object(aw, "rex_json", side_effect=[{"records": [record]}, {"foreground": foreground}]):
            self.assertEqual(aw.rex_disk_owner(self.job), "gone")
