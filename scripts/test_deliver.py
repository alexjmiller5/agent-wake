"""Tests for `agent-wake deliver`: messages from other services to live and closed conversations."""

import io
import json
import subprocess
import os
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from test_agent_wake import Base, aw, tool

SESSION = "11111111-2222-4333-8444-555555555555"
BLOCK = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"


class DeliverTests(Base):
    def setUp(self):
        super().setUp()
        self.state = self.tmp / "state"
        self.addCleanup(patch.stopall)
        patch.object(aw, "STATE", self.state).start()
        self.env.update(AGENT_WAKE_REX_REOPEN_SESSION="Work", AGENT_WAKE_CLAUDE_COMMAND='["router", "run", "claude"]')
        patch.dict(os.environ, self.env, clear=True).start()
        self.projects = self.tmp / ".claude" / "projects" / "-tmp"
        self.projects.mkdir(parents=True)
        (self.projects / f"{SESSION}.jsonl").touch()
        self.sessions = self.tmp / ".claude" / "sessions"
        self.sessions.mkdir()
        tool(self.bin, "router", "#!/bin/sh\n")
        self.rex()

    def rex(self, run="echo '{\"block_ids\": [\"b\"]}'"):
        tool(self.bin, "rex", f"""#!/bin/sh
case "$*" in
  *" ls --json") echo '{{"sessions": [{{"label": "Work", "session_id": "session:1"}}]}}' ;;
  *" run "*) printf '%s\\n' "$@" >> "$(dirname "$0")/run.log"; {run} ;;
esac
""")

    def send(self, *extra, agent="claude", session=SESSION, key="task-1"):
        with redirect_stdout(io.StringIO()) as out:
            aw.main(["deliver", agent, session, "--key", key, "--say", "new mail", "--cwd", str(self.tmp), *extra])
        return out.getvalue()

    def jobs(self):
        return [job for _, job in aw.saved_jobs()]

    def step(self):
        for path, job in list(aw.saved_jobs()):
            aw.advance(path, (job.get("next_check") or 0) + 1)

    def runs(self):
        log = self.bin / "run.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_closed_conversation_reopens_once_with_the_message(self):
        self.send()
        self.step()
        (job,) = self.jobs()
        self.assertEqual((job["phase"], job["error"]), ("queued", None))
        args = self.runs()
        self.assertEqual(args[args.index("-s") + 1], "session:1")
        self.assertEqual(args[args.index("-c") + 1], str(self.tmp))
        tail = args[args.index("--shell=none"):]
        self.assertEqual(tail[1:8], ["--json", "--", str(self.bin / "router"), "run", "claude", "--resume", SESSION])
        self.assertTrue(tail[-1].startswith("new mail After handling this wake, run `agent-wake ack "))
        self.step()
        self.assertEqual(self.runs(), args)

    def test_a_running_conversation_is_never_opened_twice(self):
        (self.sessions / "1.json").write_text(json.dumps({"sessionId": SESSION, "pid": os.getpid()}))
        self.send()
        with patch.object(aw.subprocess, "run", wraps=aw.subprocess.run) as run:
            run.side_effect = lambda argv, **kw: (
                aw.subprocess.CompletedProcess(argv, 0, "/opt/claude\n") if argv[0] == "/bin/ps" else None)
            self.step()
        self.assertEqual(self.jobs()[0]["phase"], "ready")
        self.assertEqual(self.runs(), [])

    def test_an_ordinary_wake_never_reopens_a_conversation(self):
        self.send()
        ((path, job),) = aw.saved_jobs()
        aw.write_record(path, job | {"trigger": "cmd", "args": ["true"]})
        self.step()
        self.assertEqual((self.jobs()[0]["phase"], self.runs()), ("ready", []))

    def test_unknown_liveness_waits(self):
        self.send()
        with patch.object(aw, "claude_running", return_value=None):
            self.step()
        self.assertEqual((self.jobs()[0]["phase"], self.runs()), ("ready", []))

    def test_a_dead_process_record_does_not_block_reopening(self):
        try:
            subprocess.run(["/bin/ps", "-p", "1"], capture_output=True, timeout=5)
        except OSError:
            self.skipTest("this sandbox cannot run ps")
        (self.sessions / "1.json").write_text(json.dumps({"sessionId": SESSION, "pid": 999999}))
        self.assertIs(aw.claude_running(SESSION), False)

    def test_failed_reopen_is_retried(self):
        self.rex(run="exit 1")
        self.send()
        self.step()
        (job,) = self.jobs()
        self.assertEqual(job["phase"], "ready")
        self.assertIn("Could not reopen", job["error"])
        self.rex()
        self.step()
        self.assertEqual(self.jobs()[0]["phase"], "queued")

    def test_live_pane_gets_the_message_typed(self):
        (self.state / "rex").mkdir(parents=True)
        aw.write_record(aw.rex_turn_path(BLOCK), {"session": SESSION, "state": "idle", "at": 1})
        self.send()
        self.assertEqual(self.jobs()[0]["rex_block"], BLOCK)
        with patch.object(aw, "rex_claude_send", return_value="delivered") as send:
            self.step()
        send.assert_called_once()
        self.assertEqual((self.jobs()[0]["phase"], self.runs()), ("queued", []))

    def test_unsent_messages_with_one_key_collapse(self):
        self.assertIn("saved", self.send())
        self.assertIn("reused", self.send())
        self.assertIn("saved", self.send(key="task-2"))
        self.assertEqual(len(self.jobs()), 2)
        self.step()
        self.assertIn("saved", self.send())

    def test_a_conversation_without_a_transcript_exits_4(self):
        for agent in ("claude", "codex"):
            with self.subTest(agent), self.assertRaises(SystemExit) as stop, redirect_stderr(io.StringIO()):
                self.send(agent=agent, session=SESSION.replace("1", "9"))
            self.assertEqual(stop.exception.code, 4)
        self.assertEqual(self.jobs(), [])

    def test_codex_is_queued_and_resumed(self):
        day = self.tmp / ".codex/sessions/2026/12/23"
        day.mkdir(parents=True)
        (day / f"rollout-x-{SESSION}.jsonl").touch()
        self.send(agent="codex")
        self.step()
        (line,) = self.queued()
        self.assertIn(f"--thread {SESSION}", line)
        self.assertTrue(line.endswith("--resume"))

    def test_message_is_not_a_trigger_to_arm(self):
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            aw.main(["message", "x"])

    def test_a_nested_claude_does_not_take_over_the_pane(self):
        me = os.getppid()
        for table, nested in ((f"{me} 50 /bin/sh\n50 1 /opt/claude\n", False),
                              (f"{me} 50 claude\n50 40 /bin/zsh\n40 1 /opt/claude\n", True)):
            with self.subTest(nested), patch.object(aw.subprocess, "check_output", return_value=table):
                self.assertIs(aw.nested_claude(), nested)
        event = io.StringIO(json.dumps({"hook_event_name": "Stop", "session_id": "nested"}))
        with patch.dict(os.environ, REX_BLOCK=BLOCK), patch.object(aw, "nested_claude", return_value=True), \
                patch("sys.stdin", event):
            aw.rex_hook(["claude", "stop"])
        self.assertFalse(aw.rex_turn_path(BLOCK).exists())


if __name__ == "__main__":
    import unittest
    unittest.main()
