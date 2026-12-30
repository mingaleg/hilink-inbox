{ pkgs, self }:

let
  python = pkgs.python3.withPackages (p: [ p.xmltodict ]);
in
pkgs.testers.runNixOSTest {
  name = "hilink-inbox";

  nodes.machine = {
    imports = [ self.nixosModules.default ];
    systemd.services.fake-modem = {
      wantedBy = [ "multi-user.target" ];
      serviceConfig.ExecStart = "${python}/bin/python ${../tests/fake_modem.py} 8001";
    };
    services.hilink-inbox = {
      enable = true;
      modemUrl = "http://127.0.0.1:8001/";
    };
    environment.systemPackages = [ pkgs.curl ];
  };

  testScript = ''
    page = "http://127.0.0.1:8097"
    machine.wait_for_unit("hilink-inbox.service")
    machine.wait_for_open_port(8097)

    code = machine.succeed(f"curl -s -o /dev/null -w '%{{http_code}} %{{redirect_url}}' {page}/")
    assert code.endswith("/setup"), code
    machine.succeed(f"curl -sf -c jar -o /dev/null -d 'password=correct horse&confirm=correct horse' {page}/setup")
    machine.wait_until_succeeds(f"curl -sf -b jar {page}/ | grep 'Hello from the fake modem'", timeout=60)
    machine.fail(f"curl -s {page}/ | grep 'Hello from the fake modem'")

    machine.succeed(f"curl -sf -b jar --data-urlencode 'phone=07700 900002' --data-urlencode 'text=sent & <received>' {page}/new")
    machine.wait_until_succeeds(
        "curl -s -H '__RequestVerificationToken: x' -d '<request><PageIndex>1</PageIndex><ReadCount>9</ReadCount><BoxType>2</BoxType></request>'"
        " http://127.0.0.1:8001/api/sms/sms-list | grep -F 'sent &amp; &lt;received&gt;'", timeout=30)
    machine.wait_until_succeeds(f"curl -sf -b jar {page}/c/2/part | grep 'bubble out sent'", timeout=30)

    # Survives a restart, and the modem going away.
    machine.succeed("systemctl stop fake-modem.service", "systemctl restart hilink-inbox.service")
    machine.wait_for_open_port(8097)
    machine.wait_until_succeeds(f"curl -sf -b jar {page}/list/part | grep 'out of reach'", timeout=60)
    machine.succeed(f"curl -sf -b jar {page}/ | grep 'Hello from the fake modem'")
    mode = machine.succeed("stat -c '%a %U' /var/lib/hilink-inbox /var/lib/hilink-inbox/inbox.db").split("\n")
    assert mode[:2] == ["700 hilink-inbox", "600 hilink-inbox"], mode
    machine.fail("journalctl -u hilink-inbox | grep Traceback")
  '';
}
