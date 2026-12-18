import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().with_name("rex-tab-title.py")
spec = importlib.util.spec_from_file_location("rex_tab_title", SCRIPT)
titles = importlib.util.module_from_spec(spec)
spec.loader.exec_module(titles)

BLOCK = "block:00000000-0000-4000-8000-000000000001"
WINDOW = "window:00000000-0000-4000-8000-000000000002"
SESSION = "session:00000000-0000-4000-8000-000000000003"


class RexTitles(unittest.TestCase):
    def test_title_rules(self):
        self.assertEqual(titles.task_title("calendar sync"), "Calendar Sync")
        self.assertEqual(titles.task_title("Payment Retry"), "Payment Retry")
        self.assertEqual(titles.task_title("women's clothes"), "Women's Clothes")
        for title in ("loginname", "Work Independently", "Start Approved", "Calendar Sync Job", "Extremelylongword Longword"):
            with self.assertRaises(ValueError, msg=title):
                titles.task_title(title)
        self.assertEqual(titles.shell_title("git status\n--short", "loginname"), "git status --short")
        self.assertEqual(titles.shell_title("", "loginname"), "loginname")
        fixture = "synthetic-value"
        self.assertEqual(titles.shell_title(f"curl --token={fixture}", "loginname"), "curl")
        self.assertEqual(titles.shell_title("printf \\a\x1b", "loginname"), "printf \\a")

    def test_automatic_labels_and_manual_override(self):
        window = {"label": "Window 00000002", "focused_block_id": BLOCK}
        block = {"session_id": SESSION, "block": {"block_id": BLOCK, "window_id": WINDOW}}
        def rex(*args):
            if args[0] == "block":
                return block
            if args[0] == "window":
                return window.copy()
            self.assertEqual(args[:2], ("api", "call"))
            window["label"] = json.loads(args[-1])["label"]
            return {}

        with tempfile.TemporaryDirectory() as state, patch.object(titles, "rex", side_effect=rex):
            path = Path(state)
            self.assertTrue(titles.rename(BLOCK, "loginname", "shell", path))
            self.assertTrue(titles.rename(BLOCK, "git status", "shell", path))
            self.assertTrue(titles.rename(BLOCK, "New Session", "agent", path))
            first = "00000000-0000-4000-8000-000000000004"
            resumed = "00000000-0000-4000-8000-000000000005"
            self.assertTrue(titles.rename(BLOCK, "Calendar Sync", "task", path, first))
            self.assertFalse(titles.rename(BLOCK, "New Session", "agent", path))
            self.assertEqual(window["label"], "Calendar Sync")
            self.assertFalse(titles.rename(BLOCK, "Second Title", "task", path))
            self.assertFalse(titles.rename(BLOCK, "Second Title", "task", path, first))
            self.assertEqual(window["label"], "Calendar Sync")
            self.assertTrue(titles.rename(BLOCK, "cdx", "agent", path, resumed))
            self.assertTrue(titles.rename(BLOCK, "Gift Research", "task", path, resumed))
            self.assertTrue(titles.rename(BLOCK, "git log", "shell", path))
            self.assertTrue(titles.rename(BLOCK, "cdx", "agent", path, first))
            self.assertEqual(window["label"], "Calendar Sync")
            self.assertFalse(titles.rename(BLOCK, "Third Title", "task", path, first))
            window["label"] = "My custom tab"
            self.assertFalse(titles.rename(BLOCK, "git log", "shell", path))
            window["label"] = "Terminal"
            self.assertFalse(titles.rename(BLOCK, "git log", "shell", path))
            window["label"] = "Window 00000002"
            window["focused_block_id"] = "other"
            self.assertFalse(titles.rename(BLOCK, "loginname", "shell", path))

    def test_unnamed_guidance_stops_after_naming_or_manual_override(self):
        session_id = "00000000-0000-4000-8000-000000000004"
        window = {"label": "Terminal", "focused_block_id": BLOCK}

        def rex(*args):
            if args[0] == "block":
                return {"session_id": SESSION, "block": {"block_id": BLOCK, "window_id": WINDOW}}
            if args[0] == "window":
                return window.copy()
            window["label"] = json.loads(args[-1])["label"]
            return {}

        with tempfile.TemporaryDirectory() as directory, patch.object(titles, "rex", side_effect=rex):
            path = Path(directory)
            self.assertEqual(titles.rename(BLOCK, "New Session", "agent", path, session_id, report_unnamed=True), True)
            self.assertEqual(titles.rename(BLOCK, "New Session", "agent", path, session_id, report_unnamed=True), True)
            titles.rename(BLOCK, "Budget Review", "task", path, session_id)
            titles.rename(BLOCK, "claude", "shell", path)
            self.assertFalse(titles.rename(BLOCK, "New Session", "agent", path, session_id, report_unnamed=True))
            self.assertEqual(window["label"], "Budget Review")
            window["label"] = "My custom tab"
            self.assertFalse(titles.rename(BLOCK, "New Session", "agent", path, session_id, report_unnamed=True))
            self.assertEqual(window["label"], "My custom tab")

    def test_shell_keeps_last_command_and_initializes_agents(self):
        hook = SCRIPT.with_name("rex-title.zsh")
        command = """
            rex-tab-title() {
                if [[ $1 == shell ]]; then
                    printf '%s|%s\n' "$1" "$(cat)"
                else
                    printf '%s|%s\n' "$1" "$2"
                fi
            }
            source "$1"
            _rex_command_precmd
            _rex_command_preexec 'git status --short'
            _rex_command_precmd
            _rex_command_preexec 'cdx resume fixture'
            _rex_command_preexec 'cdx "Fixture prompt stays out of the shell title"'
            _rex_command_precmd
        """
        result = subprocess.run(["zsh", "-f", "-c", command, "test", str(hook)],
                                env={"REX_BLOCK": BLOCK, "PATH": "/usr/bin:/bin"}, capture_output=True,
                                text=True, check=True)
        self.assertEqual(result.stdout.splitlines(), [
            "shell|", "shell|git status --short", "shell|git status --short",
            "codex|fixture", "codex|", "shell|cdx",
        ])


if __name__ == "__main__":
    unittest.main()
