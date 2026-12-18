import io
import json
import os
import subprocess
from contextlib import redirect_stderr
from unittest.mock import patch

from test_agent_wake import Base, aw


class RexWaitTests(Base):
    block = "block:11111111-1111-1111-1111-111111111111"
    window = "window:22222222-2222-2222-2222-222222222222"
    origin = "session:33333333-3333-3333-3333-333333333333"
    pending = "session:44444444-4444-4444-4444-444444444444"
    review = "session:66666666-6666-6666-6666-666666666666"
    identity = ("codex", "55555555-5555-5555-5555-555555555555")

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.current = self.origin
        self.moves = []
        self.pid = 123
        self.single_pane = True
        self.phase = "waiting"
        self.enterContext(patch.object(aw, "STATE", self.state))
        self.verify = self.enterContext(patch.object(aw, "rex_hook_pid", return_value=123))
        self.enterContext(patch.object(aw, "rex_json", side_effect=self.rex))
        aw.write_record(self.state / "abcd1234.json", {
            "id": "abcd1234", "trigger": "cmd", "agent": self.identity[0],
            "agent_session": self.identity[1], "phase": self.phase,
        })

    def rex(self, *args, env=None):
        if getattr(self, "pane_closed", False) and args[0] == "block":
            raise subprocess.CalledProcessError(3, "rex", stderr=f'Error: block target "{self.block}" not found: x')
        match args:
            case ("block", "call", "-s", self.block, "-b", self.block, "process"):
                return {"foreground": {"pid": self.pid, "user_id": os.getuid(), "name": "codex"}}
            case ("block", "inspect", _, "-s", _, "--json"):
                return {"session_id": self.current, "block": {"window_id": self.window}}
            case ("block", "ls", "-s", _, "--json"):
                panes = [self.block] if self.single_pane else [self.block, "block:other"]
                return {"blocks": [{"block_id": pane, "window_id": self.window} for pane in panes]}
            case ("ls", "--json"):
                return {"sessions": [{"session_id": self.pending, "label": "Agent Wake Pending"},
                                     {"session_id": self.review, "label": "Verdict Review Pending"}]}
            case ("window", "move", _, "-s", source, "--to", destination):
                if getattr(self, "fail_move", False):
                    raise OSError("Rex unavailable")
                self.assertEqual(self.current, source)
                self.moves.append((source, destination))
                self.current = destination
                return {}
            case _:
                self.fail(f"Unexpected Rex call {args}")

    def lifecycle(self, action):
        aw.rex_wait_lifecycle(action, self.identity, self.block)

    def test_publish_messages_and_done_move_exactly_twice(self):
        (self.state / "abcd1234.json").unlink()
        self.enterContext(patch.dict(os.environ, self.env | {
            "AGENT_SHELL": "codex", "CODEX_THREAD_ID": self.identity[1],
            "REX_BLOCK": self.block, "VERDICT_REVIEW_ID": "review-42",
            "VERDICT_URL": "https://verdict.example.test",
        }, clear=True))
        aw.main(["publish-hook"])
        self.assertEqual(self.current, self.review)
        for action, event in [("stop", "Stop"), ("start", "UserPromptSubmit"), ("stop", "Stop")]:
            payload = {"hook_event_name": event, "session_id": self.identity[1]}
            with patch("sys.stdin", io.StringIO(json.dumps(payload))):
                aw.main(["rex-hook", "codex", action])
        self.assertEqual(len(self.moves), 1)
        path, job = next(aw.saved_jobs())
        with patch.object(aw, "verdict_state", return_value=({"status": "done"}, None)), \
             patch.object(aw, "send_saved", return_value=("queued", None, None)):
            aw.advance(path, job["next_check"])
        aw.main(["ack", job["id"]])
        self.assertEqual(self.moves, [(self.origin, self.review), (self.review, self.origin)])

    def test_failed_park_retries_at_stop(self):
        self.fail_move = True
        with self.assertRaises(OSError):
            self.lifecycle("arm")
        self.fail_move = False
        self.lifecycle("stop")
        self.assertEqual(self.current, self.pending)

    def test_messages_during_review_do_not_move_tab(self):
        job = self.state / "abcd1234.json"
        aw.write_record(job, aw.read_record(job) | {"trigger": "verdict"})
        self.lifecycle("stop")
        for _ in range(2):
            self.lifecycle("start")
            self.lifecycle("stop")
        self.assertEqual(self.moves, [(self.origin, self.review)])
        aw.write_record(job, aw.read_record(job) | {"phase": "closed"})
        self.lifecycle("start")
        self.lifecycle("stop")
        self.assertEqual(self.moves, [(self.origin, self.review), (self.review, self.origin)])

    def test_last_cancellation_returns_tab_without_a_prompt(self):
        job = aw.read_record(self.state / "abcd1234.json")
        aw.write_record(self.state / "abcd5678.json", job | {"id": "abcd5678"})
        self.lifecycle("stop")
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.moves, [(self.origin, self.pending)])
        aw.cancel_saved("abcd5678")
        self.assertEqual(self.moves, [(self.origin, self.pending), (self.pending, self.origin)])

    def test_closed_review_returns_idle_tab(self):
        path = self.state / "abcd1234.json"
        aw.write_record(path, aw.read_record(path) | {
            "trigger": "verdict", "next_check": 0, "every": 15, "mode": "native",
        })
        self.lifecycle("stop")
        with patch.object(aw, "verdict_state", return_value=({"status": "closed"}, None)):
            aw.advance(path, 1)
        self.assertEqual(self.current, self.origin)

    def parked(self):
        return (self.state / "rex" / f"{self.block}.json").exists()

    def test_a_closed_pane_is_forgotten_quietly(self):
        self.lifecycle("stop")
        self.pane_closed = True
        errors = io.StringIO()
        with redirect_stderr(errors):
            aw.cancel_saved("abcd1234")
        self.assertEqual((self.parked(), errors.getvalue()), (False, ""))

    def test_worker_start_forgets_closed_panes_with_nothing_waiting(self):
        self.lifecycle("stop")
        path = self.state / "abcd1234.json"
        aw.write_record(path, aw.read_record(path) | {"phase": "acknowledged"})
        self.pane_closed = True
        aw.recover_interrupted()
        self.assertFalse(self.parked())

    def test_a_conversation_seen_in_another_pane_leaves_its_old_tab_behind(self):
        self.lifecycle("stop")
        event = {"hook_event_name": "Stop", "session_id": self.identity[1]}
        for verified, parked in [(False, True), (123, False)]:
            self.verify.return_value = verified
            with patch.dict(os.environ, self.env | {"REX_BLOCK": self.block[:-1] + "2"}, clear=True), \
                 patch("sys.stdin", io.StringIO(json.dumps(event))):
                aw.main(["rex-hook", "codex", "stop"])
            self.assertEqual(self.parked(), parked)
        self.assertEqual(self.moves, [(self.origin, self.pending)])

    def test_replaced_process_never_moves(self):
        self.lifecycle("stop")
        self.pid = 456
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.current, self.pending)

    def test_stop_ignores_wakes_owned_by_another_conversation(self):
        self.identity = ("codex", "other")
        self.lifecycle("stop")
        self.assertEqual(self.moves, [])

    def test_shared_and_unverified_windows_stay_in_place(self):
        self.single_pane = False
        self.lifecycle("stop")
        self.single_pane = True
        self.verify.return_value = False
        self.lifecycle("stop")
        self.assertEqual(self.moves, [])

    def test_manual_move_is_respected(self):
        self.lifecycle("stop")
        self.current = "session:manual"
        self.lifecycle("start")
        self.lifecycle("stop")
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.moves, [(self.origin, self.pending)])

    def test_review_takes_priority_then_restores_remaining_wait_and_origin(self):
        self.lifecycle("arm")
        job = aw.read_record(self.state / "abcd1234.json")
        for key in ("abcd5678", "abcd9012"):
            aw.write_record(self.state / f"{key}.json", job | {"id": key, "trigger": "verdict"})
            self.lifecycle("arm")
        aw.cancel_saved("abcd5678")
        self.assertEqual(self.current, self.review)
        aw.cancel_saved("abcd9012")
        self.assertEqual(self.current, self.pending)
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.moves, [(self.origin, self.pending), (self.pending, self.review),
                                      (self.review, self.pending), (self.pending, self.origin)])

    def test_failed_switch_keeps_original_return_session(self):
        self.lifecycle("arm")
        path = self.state / "abcd1234.json"
        aw.write_record(path, aw.read_record(path) | {"trigger": "verdict"})
        self.fail_move = True
        with self.assertRaises(OSError):
            self.lifecycle("arm")
        self.fail_move = False
        self.lifecycle("stop")
        self.assertEqual(self.current, self.review)
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.current, self.origin)

    def test_worker_start_routes_existing_review_without_a_prompt(self):
        self.lifecycle("arm")
        path = self.state / "abcd1234.json"
        aw.write_record(path, aw.read_record(path) | {"trigger": "verdict", "next_check": 0})
        self.verify.return_value = False
        aw.recover_interrupted()
        self.assertEqual(self.current, self.review)
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.current, self.origin)

    def test_remote_codex_without_inherited_block(self):
        job = aw.read_record(self.state / "abcd1234.json")
        command = f"123 /bin/codex --remote unix:///tmp/test.sock resume {self.identity[1]}\n"
        with patch.dict(os.environ, self.env, clear=True), \
             patch.object(aw.subprocess, "check_output", side_effect=[command, self.block + "\n"]):
            aw.rex_wake_changed(job, "arm")
        self.assertEqual(self.current, self.pending)
        aw.cancel_saved("abcd1234")
        self.assertEqual(self.current, self.origin)

    def test_remote_ambiguous_or_replaced_client_stays_put(self):
        job = aw.read_record(self.state / "abcd1234.json")
        command = f"/bin/codex --remote unix:///tmp/test.sock resume {self.identity[1]}\n"
        with patch.dict(os.environ, self.env, clear=True):
            for rows in ["124 " + command, "123 " + command + "124 " + command,
                         "123 " + command.rstrip() + "0\n"]:
                with patch.object(aw.subprocess, "check_output", side_effect=[rows, self.block + "\n"]):
                    aw.rex_wake_changed(job, "arm")
                self.assertEqual(self.moves, [])

    def test_remote_stop_retries_missed_arm(self):
        command = f"123 /bin/codex --remote unix:///tmp/test.sock resume {self.identity[1]}\n"
        event = {"hook_event_name": "Stop", "session_id": self.identity[1]}
        with patch.dict(os.environ, self.env, clear=True), \
             patch("sys.stdin", io.StringIO(json.dumps(event))), \
             patch.object(aw.subprocess, "check_output", side_effect=[command, self.block + "\n"]):
            aw.main(["rex-hook", "codex", "stop"])
        self.assertEqual(self.current, self.pending)
