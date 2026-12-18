# Agent Wake

Agent Wake is a local Python CLI and worker. It also ships the Rex session tooling: `rex-tab-title`, `rex-close`, the Claude/Codex hooks `agent-wake-rex-session-start` and `agent-wake-rex-title-stop`, the zsh tab titler (`enableZshIntegration`) and the Pi extension at `share/agent-wake/pi/agent-wake.ts` (wake inbox, Rex hooks, tab naming; other extensions report approval dialogs on the `agent-wake:approval` event). Preserve native conversation identity, wake state compatibility, and idempotent delivery. Keep the script and its tests in `scripts/`. Run `just test` and `nix flake check` before shipping changes.

The package and Home Manager module ship from this repository. Inject machine settings and credentials from the installer's environment. Keep user-specific data and settings out of source and test fixtures.
