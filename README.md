# Agent Wake

Arm a wake when a coding agent is blocked. The local worker saves the wait and delivers a message to the same native conversation when the trigger fires.

Install with Nix or import `homeManagerModules.default` and set `services.agent-wake.enable = true`. Home Manager starts a supervised login worker on macOS. On other systems, supervise `agent-wake worker` as a user service. Sign in through the native CLI for any integration you use, such as Codex or `gh`.

```sh
agent-wake cmd 'test -f /tmp/example-ready' --say 'Continue the import'
agent-wake gh-run owner/repo 1234
agent-wake laptop laptop.example.test
agent-wake status --mine
agent-wake ack WAKE_ID
```

Wake records default to `$XDG_STATE_HOME/agent-wake` or `~/.local/state/agent-wake`. Keep the same state directory when changing how Agent Wake is installed.

## Pending wakes in Rex

Install Agent Wake in the agent's `PATH` and register the commands below as native agent hooks. Codex and Claude pass their hook payload on standard input. Pi calls its commands from its extension lifecycle with `PI_SESSION_FILE` in the child environment.

| Agent | Turn starts | Turn ends |
| --- | --- | --- |
| Codex | `agent-wake rex-hook codex start` on `UserPromptSubmit` | `agent-wake rex-hook codex stop` on `Stop` |
| Claude | `agent-wake rex-hook claude start` on `UserPromptSubmit` | `agent-wake rex-hook claude stop` on `Stop` |
| Pi | `agent-wake rex-hook pi start` on `agent_start` | `agent-wake rex-hook pi stop` when a turn settles idle |

At the end of a turn with a pending wake, Agent Wake moves the agent's single-pane Rex tab to **Agent Wake Pending**. When another turn starts, it returns the live tab to the original session. Split tabs and tabs manually moved to a different session stay where they are. Set `AGENT_WAKE_REX_SESSION` for a different pending session name.

Set `AGENT_WAKE_REX_FOLLOW_HOST` to `local` for a local Rex.app or to the SSH alias of the Mac displaying Rex. Leave it unset for background transfers. The viewer needs Apple Events access to Rex from the calling shell and, for SSH, noninteractive login. To check or renew access, run `osascript -e 'tell application "Rex" to get id of current session'` from that same connection with Rex open and approve the macOS Automation prompt. Rex Remote Control can remain off.

Agent Wake follows the selected tab in either direction only when Rex is frontmost and showing its source session. A change in selection, unavailable viewer or failed check suppresses the follow. The transfer and app selection are separate operations, so the previous session may appear briefly. Manual transfers are outside these hooks.

## Integration settings

- `AGENT_WAKE_LAPTOP_HOST` supplies a default SSH host for `laptop`.
- `AGENT_WAKE_UNLOCK_CHECK` is a local command whose exit status is zero when unlocked.
- `AGENT_WAKE_TRIGGER_ALIASES` maps legacy trigger names to canonical names as a JSON object.
- `VERDICT_URL` and `VERDICT_PROXY_HEADERS_COMMAND` configure the Verdict CLI integration.
- `AGENT_WAKE_HERDR_SESSION_COMMAND` and `AGENT_WAKE_REX_OWNER_COMMAND` accept JSON argument arrays for existing Herdr session lookup and Rex disk-watch ownership adapters.

Run `just test` for the Python suite.
