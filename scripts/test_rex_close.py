import base64
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import mock_open, patch

spec = importlib.util.spec_from_file_location("rex_close", Path(__file__).with_name("rex-close.py"))
close = importlib.util.module_from_spec(spec)
spec.loader.exec_module(close)

BLOCK = "block:00000000-0000-4000-8000-000000000011"
UUID = "00000000-0000-4000-8000-000000000022"
OTHER = "00000000-0000-4000-8000-000000000033"


@unittest.skipUnless(sys.platform == "darwin", "reads macOS process state")
class RexCloseTests(unittest.TestCase):
    def test_verified_codex_start_reports_exact_resume_to_its_terminal(self):
        token = "fixture-token-for-rex-resume"
        terminal = mock_open()
        with patch.dict(os.environ, {"OSC7577_TOKEN": token}, clear=True), patch.object(
            close, "open", terminal, create=True
        ), patch.object(time, "time", return_value=1795543200), patch.object(
            close.subprocess, "check_output", return_value="ttys007\n"
        ):
            close.report_codex_resume(100, UUID)
        terminal.assert_called_once_with("/dev/ttys007", "wb")
        frame, = terminal().write.call_args.args
        self.assertTrue(frame.startswith(b"\x1b]7577;"))
        self.assertTrue(frame.endswith(b"\x1b\\"))
        body, digest = frame[7:-2].rsplit(b":mac=", 1)
        self.assertEqual(digest.decode(), hashlib.sha256(body + b":" + token.encode()).hexdigest())
        fields = dict(part.split(b"=", 1) for part in body.split(b":"))
        self.assertEqual(fields[b"pid"], b"100")
        self.assertEqual(fields[b"time"], b"1795543200")
        self.assertEqual([base64.b64decode(arg).decode() for arg in fields[b"argv"].split(b",")],
                         ["codex", "resume", UUID])

    def test_shared_daemon_cannot_claim_another_codex_terminal(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            close, "target", return_value=(100, "start", ["codex", "--no-daemon"])
        ), patch.object(close.subprocess, "check_output", return_value="101 1\n100 1\n"):
            with self.assertRaisesRegex(ValueError, "own foreground"):
                close.register(BLOCK, "codex", UUID, Path(directory), caller_pid=101)

    def test_nested_claude_worker_cannot_claim_its_parents_tab(self):
        # 100 = the tab's Claude, 200 = a `claude -p` worker it started, x01 = their hooks.
        table = "100 1 claude\n101 100 /bin/sh\n150 100 /bin/zsh\n200 150 claude\n201 200 /bin/sh\n"
        with tempfile.TemporaryDirectory() as directory, patch.object(
            close, "target", return_value=(100, "now", ["claude"])
        ), patch.object(close.subprocess, "check_output", return_value=table):
            state = Path(directory)
            self.assertEqual(close.register(BLOCK, "claude", UUID, state, caller_pid=101), 100)
            with self.assertRaises(ValueError):
                close.register(BLOCK, "claude", OTHER, state, caller_pid=201)
            self.assertTrue(close.owns(BLOCK, "claude", UUID, state))

    def test_resume_arguments_must_match_the_native_identity(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            close, "target", return_value=(100, "start", ["codex", "--no-daemon", "resume", UUID])
        ):
            state = Path(directory)
            self.assertTrue(close.owns(BLOCK, "codex", UUID, state))
            self.assertFalse(close.owns(BLOCK, "codex", OTHER, state))

    def test_fresh_registration_cannot_survive_a_program_replacement(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(close, "target") as target:
            state = Path(directory)
            target.return_value = (100, "first", ["codex", "--no-daemon"])
            close.register(BLOCK, "codex", UUID, state)
            self.assertTrue(close.owns(BLOCK, "codex", UUID, state))
            target.return_value = (100, "second", ["codex", "--no-daemon"])
            self.assertFalse(close.owns(BLOCK, "codex", UUID, state))

    def test_in_app_resume_supersedes_the_launch_arguments(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            close, "target", return_value=(100, "start", ["codex", "--no-daemon", "resume", UUID])
        ):
            state = Path(directory)
            close.register(BLOCK, "codex", OTHER, state)
            self.assertFalse(close.owns(BLOCK, "codex", UUID, state))
            self.assertTrue(close.owns(BLOCK, "codex", OTHER, state))

    def test_process_arguments_preserve_one_argument_with_spaces(self):
        with subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()", "resume " + UUID],
            stdin=subprocess.PIPE,
        ) as process:
            try:
                args = close.process_argv(process.pid)
                self.assertEqual(args[-1], "resume " + UUID)
            finally:
                process.stdin.close()

    def test_ambiguous_block_or_missing_native_identity_refuses_close(self):
        with patch.dict(os.environ, {"CODEX_THREAD_ID": UUID}, clear=True), patch.object(close, "rex") as rex:
            with self.assertRaises(SystemExit):
                close.main(["close", "--agent", "codex", "--block", "Default", "--confirmed"])
            rex.assert_not_called()
        with patch.dict(os.environ, {"REX_BLOCK": BLOCK}, clear=True), patch.object(close, "rex") as rex:
            with self.assertRaises(SystemExit):
                close.main(["close", "--agent", "codex", "--confirmed"])
            rex.assert_not_called()


if __name__ == "__main__":
    unittest.main()
