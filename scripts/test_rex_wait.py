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
            case ("window", "move", _, "-s", source, "--to", destination):
                self.assertEqual(self.current, source)
                self.moves.append((source, destination))
                self.current = destination
                return {}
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
