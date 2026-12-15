import json
import os
from unittest.mock import patch

from test_agent_wake import Base, aw


class RexWaitTests(Base):
    block = "block:11111111-1111-1111-1111-111111111111"
    window = "window:22222222-2222-2222-2222-222222222222"
    origin = "session:33333333-3333-3333-3333-333333333333"
    pending = "session:44444444-4444-4444-4444-444444444444"
    identity = ("codex", "55555555-5555-5555-5555-555555555555")

    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.state.mkdir()
        self.current = self.origin
        self.moves = []
        self.active = self.window
        self.revision = 10
        self.enterContext(patch.dict(os.environ, AGENT_WAKE_REX_FOLLOW_HOST="local"))
        self.app = self.enterContext(patch.object(aw, "rex_front_session", return_value=True))
        self.single_pane = True
        self.phase = "waiting"
        self.enterContext(patch.object(aw, "STATE", self.state))
        self.verify = self.enterContext(patch.object(aw, "rex_hook_owns_block", return_value=True))
        self.enterContext(patch.object(aw, "rex_json", side_effect=self.rex))
        aw.write_record(self.state / "test-wake.json", {
            "id": "test-wake", "trigger": "cmd", "agent": self.identity[0],
            "agent_session": self.identity[1], "phase": self.phase,
        })

    def rex(self, *args):
        match args:
            case ("block", "inspect", _, "-s", _, "--json"):
                return {"session_id": self.current, "block": {"window_id": self.window}}
            case ("block", "ls", "-s", _, "--json"):
                panes = [self.block] if self.single_pane else [self.block, "block:other"]
                return {"blocks": [{"block_id": pane, "window_id": self.window} for pane in panes]}
            case ("ls", "--json"):
                return {"sessions": [{"session_id": self.pending, "label": "Agent Wake Pending"}]}
            case ("focus", "-s", destination, window):
                self.assertEqual(destination, self.current)
                self.active = window
                return {}
            case ("window", "ls", "-s", session, "--json") if session != self.current:
                return {"active_window_id": "remembered", "revision": self.revision}
            case ("window", "ls", "-s", _, "--json"):
                return {"active_window_id": self.active, "revision": self.revision}
            case ("api", "call", "-s", source, "session.transfer_window", payload):
                data = json.loads(payload)
                self.assertEqual(data["window_id"], self.window)
                destination = data["to_session_id"]
                self.focus = data["focus"]
                self.assertEqual(self.current, source)
                self.moves.append((source, destination))
                self.current = destination
                return {"revision": 10}
            case _:
                self.fail(f"Unexpected Rex call {args}")

    def lifecycle(self, action):
        aw.rex_wait_lifecycle(action, self.identity, self.block)

    def test_stop_parks_once_and_next_turn_restores_live_window(self):
        self.lifecycle("stop")
        self.lifecycle("stop")
        self.lifecycle("start")
        self.lifecycle("start")
        self.assertEqual(self.moves, [(self.origin, self.pending), (self.pending, self.origin)])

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
        self.assertEqual(self.moves, [(self.origin, self.pending)])

    def test_follow_in_both_directions(self):
        for action, source, target in [("stop", self.origin, self.pending), ("start", self.pending, self.origin)]:
            self.lifecycle(action)
            self.assertTrue(self.focus)
            self.app.assert_called_with("local", source, target)

    def test_background_tab_never_contacts_app(self):
        self.active = "another"
        self.lifecycle("stop")
        self.assertFalse(self.focus)
        self.app.assert_not_called()

    def test_background_session_moves_quietly(self):
        self.app.return_value = False
        self.lifecycle("stop")
        self.assertFalse(self.focus)
        self.app.assert_called_once_with("local", self.origin)

    def test_switch_during_probe_cancels_follow(self):
        def switch(*args):
            self.active = "another"
            return True
        self.app.side_effect = switch
        self.lifecycle("stop")
        self.assertFalse(self.focus)
        self.assertEqual(self.app.call_count, 1)

    def test_source_changed_after_transfer(self):
        self.revision = 11
        self.lifecycle("stop")
        self.app.assert_called_once_with("local", self.origin)

    def test_unreachable_app_does_not_block_move(self):
        self.app.side_effect = OSError()
        self.lifecycle("stop")
        self.assertFalse(self.focus)
        self.assertEqual(self.current, self.pending)

    def test_rex_restores_its_previous_selection_on_show(self):
        def show(host, source, destination=None):
            if destination:
                self.active = "remembered"
            return True
        self.app.side_effect = show
        for action in ("stop", "start"):
            self.lifecycle(action)
            self.assertEqual(self.active, self.window)

    def test_new_selection_after_show_wins(self):
        def switch(host, source, destination=None):
            if destination:
                self.active = "different"
            return True
        self.app.side_effect = switch
        self.lifecycle("stop")
        self.assertEqual(self.active, "different")
