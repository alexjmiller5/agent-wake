{ lib, python3, writeShellApplication }:

writeShellApplication {
  name = "agent-wake";
  text = ''
    exec ${lib.getExe python3} ${./scripts/agent-wake} "$@"
  '';
  meta = {
    description = "Durable wake notifications for coding agents";
    platforms = lib.platforms.unix;
    mainProgram = "agent-wake";
  };
}
