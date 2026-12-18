{ config, lib, pkgs, ... }:

let
  cfg = config.services.agent-wake;
  settings = cfg.environment // { AGENT_WAKE_STATE_DIR = cfg.stateDir; };
  executable = pkgs.symlinkJoin {
    name = "agent-wake-configured";
    paths = [ cfg.package ];
    nativeBuildInputs = [ pkgs.makeWrapper ];
    postBuild = ''
      wrapProgram "$out/bin/agent-wake" ${lib.escapeShellArgs (lib.flatten
        (lib.mapAttrsToList (key: value: [ "--set-default" key value ]) settings))}
    '';
    meta.mainProgram = "agent-wake";
  };
in {
  options.services.agent-wake = {
    enable = lib.mkEnableOption "the Agent Wake CLI and login worker";
    package = lib.mkOption {
      type = lib.types.package;
      default = pkgs.callPackage ./package.nix { };
      description = "Agent Wake package to install.";
    };
    stateDir = lib.mkOption {
      type = lib.types.str;
      default = "${config.xdg.stateHome}/agent-wake";
      description = "Directory for durable wake records and Rex tab move state.";
    };
    environment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = { };
      description = "Nonsecret defaults for the interactive CLI and login worker.";
    };
    enableZshIntegration = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Title Rex tabs after the running shell command in interactive zsh.";
    };
    launchdLabel = lib.mkOption {
      type = lib.types.str;
      default = "org.agent-wake.worker";
      description = "Label for the macOS login worker.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    { home.packages = [ executable ]; }
    (lib.mkIf cfg.enableZshIntegration {
      programs.zsh.initContent = "source ${cfg.package}/share/agent-wake/rex-title.zsh";
    })
    (lib.mkIf pkgs.stdenv.hostPlatform.isDarwin {
      launchd.agents.agent-wake = {
        enable = true;
        config = {
          Label = cfg.launchdLabel;
          ProgramArguments = [ (lib.getExe executable) "worker" ];
          RunAtLoad = true;
          KeepAlive = true;
          ThrottleInterval = 10;
          StandardErrorPath = "${config.home.homeDirectory}/Library/Logs/agent-wake.log";
        };
      };
    })
  ]);
}
