{ pkgs, xen-orchestra-ce }:

let
  root = "${xen-orchestra-ce}/libexec/xen-orchestra";
  fuse2 = pkgs.callPackage ../fuse2-compat { };
  # Read through the installed native binding. An ABI or helper-path check
  # alone cannot tell whether a guest can actually mount and unmount.
  fuseTest = pkgs.writeText "xo-fuse-read.cjs" ''
    const assert = require('node:assert/strict')
    const fs = require('node:fs/promises')
    const { promisify } = require('node:util')
    const Fuse = require('${root}/node_modules/fuse-native')
    async function test() {
      const dir = await fs.mkdtemp('/tmp/xo-fuse-')
      const data = Buffer.from('XO restore fixture')
      const volume = new Fuse(dir, {
        getattr(path, cb) {
          if (path === '/') return cb(0, { mode: 0o40755 })
          if (path === '/fixture') return cb(0, { mode: 0o100444, size: data.length })
          cb(Fuse.ENOENT)
        },
        open(path, flags, cb) { cb(0, 1) },
        read(path, fd, buffer, length, offset, cb) {
          cb(offset >= data.length ? 0 : data.copy(buffer, 0, offset, offset + length))
        },
      })
      await promisify(volume.mount).call(volume)
      try {
        assert.deepEqual(await fs.readFile(dir + '/fixture'), data)
      } finally {
        await promisify(volume.unmount).call(volume)
      }
      await fs.rmdir(dir)
    }
    test().catch(error => { console.error(error); process.exit(1) })
  '';
in
pkgs.testers.runNixOSTest {
  name = "xo-server-service";

  nodes.machine = {
    boot.kernelModules = [ "fuse" ];
    services.redis.servers.xo = {
      enable = true;
      port = 6379;
    };

    users.groups.xo = { };
    users.users.xo = {
      isSystemUser = true;
      group = "xo";
      home = "/var/lib/xo";
    };

    environment.etc."xo-server/config.toml".text = ''
      datadir = '/var/lib/xo/data'

      [http.listen.0]
      hostname = '127.0.0.1'
      port = 8080

      # Only this loopback test VM exposes the assets without a login.
      # app-conf resolves relative paths against the config file's directory.
      [http.publicMounts]
      '/test-xo5' = '${root}/packages/xo-web/dist/'
      '/test-xo6' = '${root}/@xen-orchestra/web/dist/'
      '/test-docs' = '${root}/docs/build-embed/'

      [redis]
      uri = 'redis://127.0.0.1:6379/0'
    '';

    systemd.services.xo-server = {
      description = "Xen Orchestra Server";
      wantedBy = [ "multi-user.target" ];
      after = [
        "network.target"
        "redis-xo.service"
      ];
      requires = [ "redis-xo.service" ];
      path = [ pkgs.openssl ];

      environment.HOME = "/var/lib/xo";
      serviceConfig = {
        Type = "simple";
        ExecStart = "${xen-orchestra-ce}/bin/xo-server";
        User = "xo";
        Group = "xo";
        StateDirectory = "xo";
        RuntimeDirectory = "xo-server";
      };
    };
  };

  testScript = ''
    from datetime import timedelta

    machine.wait_for_unit("redis-xo.service")
    machine.wait_for_unit("xo-server.service")
    machine.wait_for_open_port(8080)
    root = "${root}"
    url = "http://127.0.0.1:8080"
    ready = timedelta(minutes=2)
    machine.wait_until_succeeds(
        f"curl -fsS --max-time 10 {url}/rest/v0/docs/swagger.json -o /tmp/swagger.json"
        " && ${pkgs.jq}/bin/jq -e '.openapi and .paths' /tmp/swagger.json",
        timeout=ready,
    )
    # XO can serve the API before it has registered the static mounts.
    for mount, directory in [
        ("test-xo5", "packages/xo-web/dist"),
        ("test-xo6", "@xen-orchestra/web/dist"),
        ("test-docs", "docs/build-embed"),
    ]:
        machine.wait_until_succeeds(
            f"curl -fsS --max-time 10 {url}/{mount}/index.html"
            f" | ${pkgs.diffutils}/bin/cmp - {root}/{directory}/index.html",
            timeout=ready,
        )
    for asset in ["lunr-index.json", "search-doc.json"]:
        machine.succeed(
            f"curl -fsS --max-time 10 {url}/test-docs/{asset}"
            f" | ${pkgs.diffutils}/bin/cmp - {root}/docs/build-embed/{asset}"
        )
    # Exercise the packaged fusermount without falling back to guest tools.
    machine.succeed(
        "PATH=${pkgs.lib.getBin fuse2}/bin ${pkgs.coreutils}/bin/timeout 45 "
        "${xen-orchestra-ce.nodejs}/bin/node ${fuseTest}"
    )
    machine.succeed(f"{root}/@xen-orchestra/vmware-explorer/vectura/vectura --version")
    plugins = machine.succeed(f"cd {root}/packages && printf '%s\\n' xo-server-*").splitlines()
    assert "xo-server-backup-reports" in plugins
    for plugin in plugins:
        name = plugin.removeprefix("xo-server-")
        machine.wait_until_succeeds(f"journalctl -u xo-server.service -o cat | grep -F 'successfully register {name}'")
    machine.fail("journalctl -u xo-server.service -o cat | grep -F 'failed register '")
    machine.succeed("systemctl status xo-server.service --no-pager")
    machine.succeed("systemctl is-active --quiet xo-server.service")
  '';
}
