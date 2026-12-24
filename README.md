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

## One list for every Mac

By default each Mac keeps its own wakes in files. Set `AGENT_WAKE_URL` and the wakes are kept by the Agent Wake service in `cloud/` (a Cloudflare Worker with a D1 database) in place of those files:

- Every Mac sees the same list in `agent-wake status`, with the Mac that hosts each wake.
- A Mac's worker checks and delivers the wakes of the conversations it hosts. Nothing is lost when a Mac is wiped or replaced.
- A conversation resumed on another Mac brings its open wakes along. A wake cannot follow a conversation that exists on no other Mac.
- While the service is unreachable, no wake can be armed, acknowledged or listed. A worker keeps checking and delivering the wakes it already holds and saves the results when the service answers again.

The legacy transient jobs and the session-bound disk watch stay in local files either way.

To run the service: create the D1 database, put its ID in `cloud/wrangler.jsonc`, then `just migrate` and `just deploy`. Enroll each Mac with its own token and store it where only that Mac's user can read it:

```sh
cd cloud && ../scripts/client-token.py my-mac            # prints the token once
cd cloud && ../scripts/client-token.py my-mac --revoke
```

Then set, for both the CLI and the worker (the Home Manager module's `environment` option does this):

- `AGENT_WAKE_URL`: the service's address.
- `AGENT_WAKE_TOKEN_COMMAND`: a JSON argument array that prints this Mac's token, or `AGENT_WAKE_TOKEN` for the token itself.
- `AGENT_WAKE_HOST`: this Mac's name in the list. The default is its host name.

The worker moves the wakes saved on the Mac into the service when it first starts with the address set, and keeps the old files in `migrated/` under the state directory. `agent-wake migrate` does the same by hand. `agent-wake doctor` shows when each Mac's worker last asked the service.

## Messages from other services

```sh
agent-wake deliver claude SESSION_ID --key task-42 --say 'New email arrived' --cwd ~/work
```

`deliver` sends a message to an existing Claude or Codex conversation. A live session gets it like any other wake. A closed Claude conversation reopens in a new Rex tab with the message as its next prompt, but only once no process on this Mac has it open. An unsent message with the same `--key` is not repeated. Exit code 4 means the conversation cannot be resumed on this Mac.

## Pending wakes in Rex

Install Agent Wake in the agent's `PATH` and register the commands below as native agent hooks. Codex and Claude pass their hook payload on standard input. Pi calls its commands from its extension lifecycle with `PI_SESSION_FILE` in the child environment.

| Agent | Turn starts | Turn ends |
| --- | --- | --- |
| Codex | `agent-wake rex-hook codex start` on `UserPromptSubmit` | `agent-wake rex-hook codex stop` on `Stop` |
| Claude | `agent-wake rex-hook claude start` on `UserPromptSubmit` | `agent-wake rex-hook claude stop` on `Stop` |
| Pi | `agent-wake rex-hook pi start` on `agent_start` | `agent-wake rex-hook pi stop` when a turn settles idle |

A single-pane Rex tab moves to **Verdict Review Pending** while any Verdict review is waiting. Other waits use **Agent Wake Pending**. When the last review clears, the tab moves to Agent Wake Pending if another wait remains. When all waits clear, it returns to its original session without taking focus. Messages leave the tab parked. Turn hooks retry missed moves. Split tabs and tabs manually moved to a different session stay where they are. Set `AGENT_WAKE_REX_VERDICT_SESSION` and `AGENT_WAKE_REX_SESSION` to customize the two names.

Claude in Rex gets live delivery through Rex itself. Its `rex-hook claude start|stop` hooks record whether the session is between turns. When a wake fires and the session is idle with an empty input box, Agent Wake types the message into that Rex block and presses Enter. If a turn is running, a dialog is open, or the user has typed into the box, the wake is held and retried the moment the next turn ends. It never types into a block whose recorded session or foreground program differs.

For Codex app-server sessions without `REX_BLOCK`, Agent Wake matches the exact thread to a single local `codex --remote unix://… resume <thread>` client and verifies its foreground process in Rex. Missing or ambiguous clients leave tabs in place. Wake delivery works independently of tab placement.

## Integration settings

- `AGENT_WAKE_LAPTOP_HOST` supplies a default SSH host for `laptop`.
- `AGENT_WAKE_UNLOCK_CHECK` is a local command whose exit status is zero when unlocked.
- `AGENT_WAKE_TRIGGER_ALIASES` maps legacy trigger names to canonical names as a JSON object.
- `AGENT_WAKE_CLAUDE_COMMAND` is a JSON argument array that starts Claude when `deliver` reopens a conversation. The default is `["claude"]`.
- `AGENT_WAKE_REX_REOPEN_SESSION` names the Rex session for reopened conversations. It is created if missing.
- `VERDICT_URL` and `VERDICT_PROXY_HEADERS_COMMAND` configure the Verdict CLI integration.
- `AGENT_WAKE_REX_OWNER_COMMAND` accepts a JSON argument array for a Rex disk-watch ownership adapter.

Run `just test` for the Python and service suites.

## Rex session tooling

The package also installs `rex-tab-title` (name an exact Rex tab), `rex-close` (prove ownership and close the conversation's own Rex block), and two agent hooks: `agent-wake-rex-session-start <claude|codex>` for SessionStart and `agent-wake-rex-title-stop [prompt]` for Claude's Stop and UserPromptSubmit. The Home Manager module sources the zsh tab titler unless `enableZshIntegration = false`. Pi users load `share/agent-wake/pi/agent-wake.ts` as an extension.
