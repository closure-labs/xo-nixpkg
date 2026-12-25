#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise actual workspace layout, dependency selection and inventory edges."""
import json
from pathlib import Path
import runpy
import tempfile
import unittest


NIX = Path(__file__).resolve().parents[1] / "nix"
inventory = runpy.run_path(NIX / "supply-inventory.py")
stage = runpy.run_path(NIX / "runtime-tree.py")["stage"]


class RuntimeTree(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "source"
        self.out = self.root.parent / "out"
        self.package(".", "fixture", workspaces=["@*/*", "packages/*"])
        self.package("packages/xo-server", "xo-server")
        self.package("@xen-orchestra/backup-archive", "@xen-orchestra/backup-archive")

    def package(self, path, name, **fields):
        directory = self.root / path
        directory.mkdir(exist_ok=True, parents=True)
        data = dict(name=name, version="1.0.0")
        (directory / "package.json").write_text(json.dumps(data | fields))
        return directory

    def run_stage(self):
        stage(self.root, self.out, inventory["module_candidates"])

    def test_plugins_versions_peers_optional_and_workspaces(self):
        self.package("packages/xo-server", "xo-server",
                     dependencies={"dep": "1", "@org/lib": "1"},
                     devDependencies={"builder": "1"},
                     optionalDependencies={"platform": "1", "absent": "1", "available": "1"})
        self.package("packages/xo-server-extra", "xo-server-extra", dependencies={"dep": "2"})
        self.package("@xen-orchestra/server-extra", "@xen-orchestra/server-extra")
        self.package("packages/xo-web", "xo-web")
        lib = self.package("@org/lib", "@org/lib", dependencies={"xo-server": "1"},
                           peerDependencies={"peer": "1", "absent": "1"},
                           peerDependenciesMeta={"absent": {"optional": True}})
        self.package("node_modules/peer", "peer")
        self.package("node_modules/dep", "dep")
        self.package("node_modules/available", "available", cpu=["!arm64"], os=["linux"])
        self.package("node_modules/platform", "platform", os=["!linux"])
        self.package("node_modules/builder", "builder")
        self.package("packages/xo-server-extra/node_modules/dep", "dep", version="2.0.0")
        self.package("packages/xo-server-extra/node_modules/unneeded", "unneeded")
        (self.root / "node_modules/@org").mkdir()
        (self.root / "node_modules/@org/lib").symlink_to(lib)
        (self.root / "node_modules/xo-server").symlink_to("../packages/xo-server")
        (lib / "LICENSE").touch()
        (lib / ".turbo").mkdir()
        (lib / ".turbo/turbo-build.log").touch()
        self.run_stage()
        self.assertTrue((self.out / "node_modules/@org/lib/LICENSE").samefile(self.out / "@org/lib/LICENSE"))
        self.assertTrue((self.out / "node_modules/xo-server").samefile(self.out / "packages/xo-server"))
        self.assertFalse((self.out / "@org/lib/.turbo").exists())
        result = inventory["collect"](self.out, "0" * 40)
        names = {c["name"] for c in result["components"]}
        self.assertEqual(names, {"fixture", "xo-server", "xo-server-extra", "@org/lib",
                                 "@xen-orchestra/server-extra", "@xen-orchestra/backup-archive",
                                 "dep", "peer", "available"})
        by_id = {c["bom-ref"]: (c["name"], c["version"]) for c in result["components"]}
        edges = {by_id[row["ref"]][0]: {by_id[key] for key in row["dependsOn"]}
                 for row in result["dependencies"]}
        self.assertEqual(edges["xo-server-extra"], {("dep", "2.0.0")})
        self.assertIn(("dep", "1.0.0"), edges["xo-server"])
        self.assertIn(("peer", "1.0.0"), edges["@org/lib"])

    def test_tar_stream_bare_condition(self):
        self.package("packages/xo-server", "xo-server", dependencies={"tar-stream": "3"})
        path = "node_modules/tar-stream"
        self.package(path, "tar-stream", dependencies={"bare-fs": "4"})
        with self.assertRaisesRegex(ValueError, "requires missing bare-fs"):
            self.run_stage()
        self.package(path, "tar-stream", dependencies={"bare-fs": "4"},
                     imports={"fs": {"bare": "bare-fs", "default": "fs"}})
        self.package("node_modules/bare-fs", "bare-fs")
        self.run_stage()
        self.assertTrue((self.out / path).is_dir())
        self.assertFalse((self.out / "node_modules/bare-fs").exists())

    def test_missing_dependencies_fail(self):
        for field in ("dependencies", "peerDependencies"):
            self.package("packages/xo-server", "xo-server", **{field: {"missing": "1"}})
            with self.assertRaisesRegex(ValueError, "requires missing missing"):
                self.run_stage()

    def test_escaping_link_fails(self):
        self.package("packages/xo-server", "xo-server", dependencies={"outside": "1"})
        outside = self.package("../outside", "outside")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules/outside").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "escapes workspace"):
            self.run_stage()

    def test_invalid_module_names_fail(self):
        for name in ("../escape", "..", "@scope/..", "/etc", "nested/path"):
            with self.assertRaisesRegex(ValueError, "invalid dependency name"):
                list(inventory["module_candidates"](self.root, self.root, name))


if __name__ == "__main__":
    unittest.main()
