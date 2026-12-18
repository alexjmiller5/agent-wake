"""Apply a title to an exact Rex sidebar tab while preserving custom labels."""

import argparse
from contextlib import ExitStack
import fcntl
import getpass
import json
import os
from pathlib import Path
import re
from string import capwords
import subprocess
import sys
from uuid import UUID


def task_title(value):
    title = capwords(value)
    generic = {"Continue Task", "New Session", "Start Approved", "Work Independently"}
    if (
        title in generic
        or len(title) > 24
        or not re.fullmatch(r"[^\W\d_]+(?:[-'][^\W\d_]+)* [^\W\d_]+(?:[-'][^\W\d_]+)*", title)
    ):
        raise ValueError("Use two short words that describe the task")
    return title


def shell_title(command, username):
    title = " ".join("".join(char if char.isprintable() else " " for char in command).split())
    if re.search(r"(?i)\b(?:[\w-]*[_-])?(?:password|passphrase|secret|key|token|bearer)\b|://\S+@", title):
        executable = title.split()[0]
        return "Shell Command" if "=" in executable or "://" in executable else executable[:120]
    return title[:120] or username


def rex(*args):
    command = ["rex", "--autostart=false", "--timeout=2s", *args]
    return json.loads(subprocess.check_output(command, text=True, stderr=subprocess.PIPE, timeout=3))


def rename(block_id, label, kind, state_dir, resume_id="", *, report_unnamed=False):
    prefix, _, identifier = block_id.partition(":")
    if prefix != "block" or str(UUID(identifier)) != identifier:
        raise ValueError("An exact Rex block ID is required")
    details = rex("block", "inspect", "--json", block_id)
    block = details["block"]
    session = details["session_id"]
    window_id = block.get("window_id")
    if block["block_id"] != block_id or not window_id:
        return False

    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        receipt = stack.enter_context((state_dir / UUID(window_id.removeprefix("window:")).hex).open("a+"))
        fcntl.flock(receipt, fcntl.LOCK_EX)
        receipt.seek(0)
        previous_label = receipt.readline().rstrip("\n")
        previous_kind = receipt.readline().rstrip("\n")
        previous_id = receipt.readline().strip()
        window = rex("window", "inspect", "--json", "-s", session, window_id)
        current = window["label"]
        default = current in ("Terminal", "Window " + window_id[-8:])
        if window.get("focused_block_id") != block_id or (
            current != previous_label and (previous_label or not default)
        ):
            return False
        saved = None
        if kind in {"agent", "task"}:
            if previous_kind == "task" and (not resume_id or resume_id == previous_id):
                return False
            resume_id = resume_id or (previous_id if kind == "task" else "")
            if resume_id and str(UUID(resume_id)) == resume_id:
                # Keep the existing title files so older Codex sessions retain their names.
                saved_titles = state_dir / "codex"
                saved_titles.mkdir(exist_ok=True, mode=0o700)
                saved = stack.enter_context((saved_titles / resume_id).open("a+"))
                fcntl.flock(saved, fcntl.LOCK_EX)
                saved.seek(0)
                first_title = saved.read()
                if first_title:
                    label = task_title(first_title)
                    kind = "task"
                    saved = None
        if current != label:
            rex("api", "call", "session.set_window_label", json.dumps(
                {"session_id": session, "window_id": window_id, "label": label}
            ))
        if kind == "task" and saved is not None:
            saved.write(label)
            saved.flush()
        receipt.seek(0)
        receipt.truncate()
        receipt.write(label + "\n" + kind + "\n" + resume_id)
        return kind == "agent" if report_unnamed else current != label


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--block", default=os.environ.get("REX_BLOCK"))
    parser.add_argument("kind", choices=("task", "agent", "codex", "shell"))
    parser.add_argument("value", nargs="?", default="")
    parser.add_argument("--resume-id", default="")
    parser.add_argument("--report-unnamed", action="store_true")
    args = parser.parse_args()
    if not args.block:
        parser.error("An exact Rex block ID is required")
    try:
        kind = args.kind
        resume_id = str(UUID(args.resume_id)) if args.resume_id else ""
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        titles = state / "rex" / "tab-titles"
        if kind == "codex":
            label, kind = "cdx", "agent"
            if args.value and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", args.value):
                resume_id = args.value
        elif kind == "agent":
            label = "New Session"
        elif kind == "task":
            label = task_title(args.value)
        else:
            label = shell_title(sys.stdin.read(), getpass.getuser())
        os.umask(0o077)
        if rename(args.block, label, kind, titles, resume_id, report_unnamed=args.report_unnamed) and args.report_unnamed:
            print("unnamed")
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        if args.kind == "task" or args.report_unnamed:
            parser.exit(1, f"Rex tab title: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
