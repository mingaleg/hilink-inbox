{ self }:
{
  config,
  lib,
  pkgs,
  ...
}:

let
  cfg = config.services.hilink-inbox;
  dataDir = "/var/lib/hilink-inbox";
in
{
  options.services.hilink-inbox = {
    enable = lib.mkEnableOption ''
      hilink-inbox, which keeps a Huawei HiLink modem's SMS. The password and
      Telegram are set up on its page and kept in ${dataDir}
    '';

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.default;
      defaultText = lib.literalExpression "hilink-inbox.packages.\${system}.default";
    };

    modemUrl = lib.mkOption {
      type = lib.types.str;
      default = "http://192.168.8.1/";
      description = "The modem's address.";
    };

    countryCode = lib.mkOption {
      type = lib.types.str;
      default = "44";
      description = "For numbers written with a leading 0.";
    };

    cleanAt = lib.mkOption {
      type = lib.types.ints.positive;
      default = 300;
      description = ''
        From this many messages on the modem, the oldest are deleted from it
        once stored here. The E3372 holds 500 and then stops receiving.
      '';
    };

    cleanTo = lib.mkOption {
      type = lib.types.ints.unsigned;
      default = 200;
      description = "How many to leave on the modem then.";
    };

    listen = {
      address = lib.mkOption {
        type = lib.types.str;
        default = "127.0.0.1";
        description = "Where the page listens. Put a web server in front of it.";
      };
      port = lib.mkOption {
        type = lib.types.port;
        default = 8097;
      };
    };

    extraArgs = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
    };
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      {
        assertion = cfg.cleanTo < cfg.cleanAt;
        message = "services.hilink-inbox: cleanTo must be below cleanAt.";
      }
    ];

    users.users.hilink-inbox = {
      isSystemUser = true;
      group = "hilink-inbox";
    };
    users.groups.hilink-inbox = { };

    systemd.services.hilink-inbox = {
      description = "SMS from the HiLink modem";
      wantedBy = [ "multi-user.target" ];
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];

      serviceConfig = {
        User = "hilink-inbox";
        Group = "hilink-inbox";
        StateDirectory = "hilink-inbox";
        StateDirectoryMode = "0700";
        UMask = "0077";
        # One process, always: a second one would send and import everything twice.
        ExecStart = lib.escapeShellArgs (
          [
            (lib.getExe cfg.package)
            "--data"
            dataDir
            "--modem"
            cfg.modemUrl
            "--host"
            cfg.listen.address
            "--port"
            (toString cfg.listen.port)
            "--country-code"
            cfg.countryCode
            "--clean-at"
            (toString cfg.cleanAt)
            "--clean-to"
            (toString cfg.cleanTo)
          ]
          ++ cfg.extraArgs
        );
        Restart = "on-failure";
        RestartSec = 5;
        # Time to hear back about a message being sent.
        TimeoutStopSec = 90;

        CapabilityBoundingSet = "";
        NoNewPrivileges = true;
        PrivateTmp = true;
        PrivateDevices = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        ProtectClock = true;
        ProtectHostname = true;
        ProtectKernelLogs = true;
        ProtectKernelModules = true;
        ProtectKernelTunables = true;
        ProtectControlGroups = true;
        RestrictAddressFamilies = [
          "AF_UNIX"
          "AF_INET"
          "AF_INET6"
        ];
        RestrictNamespaces = true;
        RestrictRealtime = true;
        RestrictSUIDSGID = true;
        LockPersonality = true;
        MemoryDenyWriteExecute = true;
        SystemCallArchitectures = "native";
      };
    };
  };
}
