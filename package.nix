{ lib, python3, stdenvNoCC, makeWrapper }:

stdenvNoCC.mkDerivation {
  pname = "agent-wake";
  version = "0";
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [ ./scripts ./pi ];
  };
  nativeBuildInputs = [ makeWrapper ];
  installPhase = ''
    runHook preInstall
    share=$out/share/agent-wake
    mkdir -p $out/bin $share/pi
    cp scripts/agent-wake scripts/rex-tab-title.py scripts/rex-close.py scripts/rex-title.zsh $share/
    cp pi/agent-wake.ts $share/pi/
    makeWrapper ${lib.getExe python3} $out/bin/agent-wake --add-flags $share/agent-wake
    makeWrapper ${lib.getExe python3} $out/bin/rex-tab-title --add-flags $share/rex-tab-title.py
    makeWrapper ${lib.getExe python3} $out/bin/rex-close --add-flags $share/rex-close.py
    # Claude and Codex hooks: rex-session-start <agent>, rex-title-stop [prompt]
    install -m755 scripts/rex-session-start.sh $out/bin/agent-wake-rex-session-start
    install -m755 scripts/rex-title-stop.sh $out/bin/agent-wake-rex-title-stop
    substituteInPlace $out/bin/agent-wake-rex-title-stop --replace-fail 'exec python3' 'exec ${lib.getExe python3}'
    runHook postInstall
  '';
  meta = {
    description = "Durable wake notifications and Rex session hooks for coding agents";
    platforms = lib.platforms.unix;
    mainProgram = "agent-wake";
  };
}
