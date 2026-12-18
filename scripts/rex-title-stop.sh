#!/bin/sh
# Claude hook for a Rex tab that still has the placeholder title: with `prompt` (UserPromptSubmit)
# tell the agent to name it first; otherwise (Stop) block the first stop.
[ -n "${REX_BLOCK:-}" ] || exit 0
exec python3 -c '
import json, os, subprocess, sys
p = json.load(sys.stdin)
sid, block = p.get("session_id", ""), os.environ["REX_BLOCK"]
if p.get("stop_hook_active") or not sid:
    sys.exit()
try:
    out = subprocess.run(["rex-tab-title", "--block", block, "--report-unnamed", "agent", "--resume-id", sid],
                         capture_output=True, text=True, timeout=10).stdout.strip()
except Exception:
    sys.exit()
name = f"rex-tab-title --block {block} task <Two Words> --resume-id {sid} (two Title Case words describing this session task)"
if out == "unnamed" and sys.argv[1:] == ["prompt"]:
    print(f"This Rex tab is still named New Session. Before anything else, as your first tool call, name it: {name}.")
elif out == "unnamed":
    print(json.dumps({"decision": "block", "reason":
        f"This Rex tab is still named New Session. Name it now: {name}, then finish."}))
' "$@"
