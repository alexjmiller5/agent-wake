# Agent Wake

Agent Wake is a local Python CLI and worker. Preserve native conversation identity, wake state compatibility, and idempotent delivery. Keep the script and its tests in `scripts/`. Run `just test` and `nix flake check` before shipping changes.

The package and Home Manager module ship from this repository. Inject machine settings and credentials from the installer's environment. Keep user-specific data and settings out of source and test fixtures.
