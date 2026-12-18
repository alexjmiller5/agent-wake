"""Prove ownership before closing the exact Rex block of this conversation."""

import argparse
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import struct
import sys
import tempfile
import time

ID_ENV = {"codex": "CODEX_THREAD_ID", "claude": "AGENT_OP_SESSION", "pi": "PI_SESSION_FILE"}
BLOCK_ID = re.compile(r"block:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
CODEX_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def rex(*args):
    return subprocess.check_output(
        ["rex", "--autostart=false", "--timeout=5s", *args], text=True, timeout=8
    )


def process_argv(pid):
    # ps joins arguments with spaces, so it cannot distinguish an exact resume
    # argument from those same words inside an opening prompt.
    if sys.platform != "darwin":
        data = Path(f"/proc/{pid}/cmdline").read_bytes()
        return [os.fsdecode(arg) for arg in data.rstrip(b"\0").split(b"\0")]
    sysctl = ctypes.CDLL(None, use_errno=True).sysctl
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t()
    if sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
        raise OSError(ctypes.get_errno(), "Cannot determine Rex agent arguments")
    buffer = ctypes.create_string_buffer(size.value)
    if sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        raise OSError(ctypes.get_errno(), "Cannot read Rex agent arguments")
    data = buffer.raw[:size.value]
    (argc,) = struct.unpack_from("i", data)
    _, _, args = data[struct.calcsize("i"):].partition(b"\0")
    return [os.fsdecode(arg) for arg in args.lstrip(b"\0").split(b"\0", argc)[:argc]]


def target(block, agent):
    process = json.loads(rex("block", "call", "-b", block, "process", "{}"))["foreground"]
    if not process or process["user_id"] != os.getuid():
        raise ValueError("Could not prove who owns the Rex foreground process")
    accepted = {"codex": {"codex"}, "claude": {"claude", "node"}, "pi": {"pi", "node", "bun"}}
    pid = process["pid"]
    args = process_argv(pid)
    if process["name"] not in accepted[agent] or not any(
        Path(arg).name in {agent, f"{agent}-coding-agent"} for arg in args[:3]
    ):
        raise ValueError("The Rex block does not have the expected agent in the foreground")
    started = subprocess.check_output(["ps", "-o", "lstart=", "-p", str(pid)], text=True).strip()
    if not started:
        raise ValueError("The Rex foreground process disappeared")
    return pid, started, args


def in_process_tree(pid, root):
    output = subprocess.check_output(["ps", "-axo", "pid=,ppid="], text=True)
    parents = dict(tuple(map(int, row.split())) for row in output.splitlines())
    while pid > 1:
        if pid == root:
            return True
        pid = parents.get(pid, 0)
    return False


def nearest_claude(pid):
    output = subprocess.check_output(["ps", "-axo", "pid=,ppid=,comm="], text=True)
    table = {int(row[0]): (int(row[1]), row[2]) for row in (line.split(None, 2) for line in output.splitlines()) if len(row) == 3}
    while pid in table:
        parent, name = table[pid]
        if Path(name.strip()).name == "claude":
            return pid
        pid = parent
    return None


def register(block, agent, session, state, caller_pid=None):
    pid, started, args = target(block, agent)
    if agent == "codex" and "--no-daemon" not in args:
        raise ValueError("Fresh Codex ownership requires a direct --no-daemon terminal")
    if agent == "codex" and caller_pid is not None and not in_process_tree(caller_pid, pid):
        raise ValueError("Codex hook did not run under this block's own foreground process")
    # A `claude -p` worker inherits REX_BLOCK, so its nearest Claude must be the tab's own.
    if agent == "claude" and caller_pid is not None and nearest_claude(caller_pid) not in (pid, None):
        raise ValueError("Claude hook belongs to a nested worker, not this block's own session")
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=state, delete=False) as file:
        json.dump({"agent": agent, "session": session, "pid": pid, "started": started}, file)
    Path(file.name).replace(state / block.removeprefix("block:"))
    return pid


def report_codex_resume(pid, session):
    token = os.environ.get("OSC7577_TOKEN")
    if not token:
        return
    # Codex hooks have no controlling terminal. Use the verified process's PTY.
    argv = ",".join(
        base64.b64encode(arg.encode()).decode() for arg in ("codex", "resume", session)
    )
    body = f"pid={pid}:time={int(time.time())}:argv={argv}"
    digest = hashlib.sha256(f"{body}:{token}".encode()).hexdigest()
    try:
        tty = subprocess.check_output(["ps", "-o", "tty=", "-p", str(pid)], text=True).strip()
        if not re.fullmatch(r"ttys[0-9]+|pts/[0-9]+", tty):
            return
        with open(f"/dev/{tty}", "wb") as terminal:
            terminal.write(f"\x1b]7577;{body}:mac={digest}\x1b\\".encode())
    except (OSError, subprocess.SubprocessError):
        pass


def owns(block, agent, session, state, *, process=None):
    pid, started, args = target(block, agent) if process is None else process
    resume = {"codex": "resume", "claude": "--resume", "pi": "--session"}[agent]
    path = state / block.removeprefix("block:")
    try:
        record = json.loads(path.read_text())
    except FileNotFoundError:
        record = {}
    if (record.get("agent"), record.get("pid"), record.get("started")) == (agent, pid, started):
        return record.get("session") == session
    return any(option == resume and value == session for option, value in zip(args, args[1:]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("register", "close"))
    parser.add_argument("--agent", choices=ID_ENV, required=True)
    parser.add_argument("--block", default=os.environ.get("REX_BLOCK"))
    confirmation = parser.add_mutually_exclusive_group()
    confirmation.add_argument("--confirmed", action="store_true")
    confirmation.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    if not args.block or not BLOCK_ID.fullmatch(args.block):
        parser.error("An exact Rex block ID is required")

    session = os.environ.get(ID_ENV[args.agent], "")
    if args.agent == "claude":
        session = session.removeprefix("claude-")
    if args.action == "register" and args.agent != "pi":
        event = json.load(sys.stdin)
        if event.get("hook_event_name") != "SessionStart" or event.get("agent_id"):
            parser.error("Registration requires a native session start event")
        session = event.get("session_id", "")
    if not session or (args.agent == "codex" and not CODEX_ID.fullmatch(session)):
        parser.error("The native session identity is unavailable")

    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    state = state / "rex" / "session-owners"
    try:
        if args.action == "register":
            if args.block != os.environ.get("REX_BLOCK"):
                parser.error("Registration requires the hook's own Rex block")
            pid = register(args.block, args.agent, session, state, caller_pid=os.getpid())
            if args.agent == "codex":
                report_codex_resume(pid, session)
            print(session)
        else:
            if not (args.confirmed or args.dry_run):
                parser.error("Use --dry-run or --confirmed after the completion gate")
            process = target(args.block, args.agent)
            if not owns(args.block, args.agent, session, state, process=process):
                raise ValueError("Native identity did not match the Rex block")
            if args.dry_run:
                print(json.dumps({"block": args.block, "session": session, "action": "would_close",
                                  "pid": process[0], "started": process[1]}))
            else:
                rex("block", "close", args.block)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Rex ownership check: {error}\n")


if __name__ == "__main__":
    main()
