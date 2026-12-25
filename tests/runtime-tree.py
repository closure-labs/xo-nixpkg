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

    def rest_fixture(self, code):
        self.package("packages/xo-server", "xo-server", dependencies={"@xen-orchestra/rest-api": "1"})
        rest = self.package("@xen-orchestra/rest-api", "@xen-orchestra/rest-api",
                            dependencies={"tsoa": "^6.6.0"})
        self.package("node_modules/@tsoa/runtime", "@tsoa/runtime", version="6.6.0")
        self.package("node_modules/tsoa", "tsoa", dependencies={"@tsoa/cli": "6"})
        (self.root / "node_modules/@xen-orchestra").mkdir()
        (self.root / "node_modules/@xen-orchestra/rest-api").symlink_to(rest)
        (rest / "dist").mkdir()
        (rest / "dist/controller.mjs").write_text(code)
        (rest / "dist/controller.mjs.map").write_text("{}")
        return rest

    def test_only_compiled_rest_imports_use_runtime(self):
        code = "import { Controller, Get, } from 'tsoa';\n"
        source = self.rest_fixture(code)
        test_code = "import { fetchMiddlewares } from 'tsoa';\n"
        (source / "dist/controller.test.mjs").write_text(test_code)
        self.run_stage()
        rest = self.out / "@xen-orchestra/rest-api"
        self.assertEqual((source / "dist/controller.mjs").read_text(), code)
        self.assertEqual((rest / "dist/controller.mjs").read_text(), code.replace("tsoa", "@tsoa/runtime"))
        self.assertEqual((rest / "dist/controller.test.mjs").read_text(), test_code.replace("tsoa", "@tsoa/runtime"))
        self.assertTrue((rest / "dist/controller.mjs.map").is_file())
        self.assertEqual(json.loads((rest / "package.json").read_text())["dependencies"],
                         {"@tsoa/runtime": "^6.6.0"})
        self.assertFalse((self.out / "node_modules/tsoa").exists())
        self.assertTrue((self.out / "node_modules/@tsoa/runtime/package.json").is_file())

    def test_unreviewed_tsoa_imports_fail(self):
        rest = self.rest_fixture("")
        for code in ("import { generateRoutes } from 'tsoa';", "import('tsoa');",
                     "require('@tsoa/cli');", "import 'tsoa/dist/cli';", ""):
            (rest / "dist/controller.mjs").write_text(code)
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, "tsoa"):
                self.run_stage()

    def test_new_tsoa_runtime_requires_review(self):
        self.rest_fixture("import { Get } from 'tsoa';\n")
        self.package("node_modules/@tsoa/runtime", "@tsoa/runtime", version="6.7.0")
        with self.assertRaisesRegex(ValueError, "review updated @tsoa/runtime"):
            self.run_stage()

    def test_skip_only_reviewed_dependency_edges(self):
        self.package("packages/xo-server", "xo-server",
                     dependencies={"@xmpp/client": "0", "fetch-blob": "3", "@babel/core": "7"})
        self.package("node_modules/@xmpp/client", "@xmpp/client", version="0.13.6",
                     dependencies={"@babel/core": "7", "@babel/cli": "7", "@xmpp/tls": "0"})
        self.package("node_modules/@babel/core", "@babel/core")
        self.package("node_modules/@xmpp/tls", "@xmpp/tls")
        self.package("node_modules/fetch-blob", "fetch-blob", version="3.2.0",
                     dependencies={"web-streams-polyfill": "3"})
        self.run_stage()
        self.assertTrue((self.out / "node_modules/@babel/core").is_dir())
        self.assertTrue((self.out / "node_modules/@xmpp/tls").is_dir())
        self.package("node_modules/fetch-blob", "fetch-blob", version="3.2.1",
                     dependencies={"web-streams-polyfill": "3"})
        with self.assertRaisesRegex(ValueError, "missing web-streams-polyfill"):
            self.run_stage()

    def test_platform_variants_preserve_node_and_unknown_exports(self):
        self.package("packages/xo-server", "xo-server", dependencies={
            "@azure/client": "1", "@azure/new": "1", "openpgp": "5"})
        variants = {"import": "esm", "require": "commonjs", "browser": "browser",
                    "react-native": "react-native"}
        entries = {mode: {"default": f"./dist/{path}/index.js"} for mode, path in variants.items()}
        changed = entries | {"node": "./dist/browser/index.js"}
        for name, exports in (("@azure/client", entries), ("@azure/new", changed)):
            root = self.package("node_modules/" + name, name, exports={".": exports})
            for path in variants.values():
                (root / "dist" / path).mkdir(parents=True)
                (root / "dist" / path / "index.js").touch()
        pgp = self.package("node_modules/openpgp", "openpgp", version="5.11.3",
                           main="dist/node/openpgp.min.js", module="dist/node/openpgp.min.mjs")
        (pgp / "dist/node").mkdir(parents=True)
        (pgp / "dist/openpgp.min.js").touch()
        (pgp / "dist/node/openpgp.min.js").touch()
        (pgp / "LICENSE").touch()
        self.run_stage()
        modules = self.out / "node_modules"
        self.assertEqual({p.name for p in (modules / "@azure/client/dist").iterdir()}, {"esm", "commonjs"})
        self.assertTrue((modules / "@azure/new/dist/browser/index.js").is_file())
        self.assertTrue((modules / "openpgp/LICENSE").is_file())
        self.assertTrue((modules / "openpgp/dist/node/openpgp.min.js").is_file())
        self.assertFalse((modules / "openpgp/dist/openpgp.min.js").exists())

    def test_redundant_builds_require_exact_node_entry_points(self):
        variants = {
            "xml2js": (dict(version="0.6.2", main="./lib/xml2js"),
                       ["lib/xml2js.bc.js"], ["lib/xml2js.js", "lib/parser.js"]),
            "moment": (dict(version="2.30.1", main="./moment.js"),
                       ["min/locales.js", "min/moment.min.js"], ["moment.js", "locale/fr.js"]),
            "moment-timezone": (dict(version="0.5.48", main="./index.js"),
                                ["builds/moment-timezone-with-data.js"],
                                ["index.js", "moment-timezone.js", "data/packed/latest.json"]),
            "handlebars": (dict(version="4.7.9", main="lib/index.js"),
                           ["dist/handlebars.js", "dist/handlebars.runtime.amd.min.js"],
                           ["lib/index.js", "dist/cjs/handlebars.js", "dist/cjs/handlebars.runtime.js"]),
            "openpgp": (dict(version="5.11.3", main="dist/node/openpgp.min.js", module="dist/node/openpgp.min.mjs"),
                        ["dist/node/openpgp.js", "dist/node/openpgp.mjs"],
                        ["dist/node/openpgp.min.js", "dist/node/openpgp.min.mjs", "dist/node/openpgp.min.js.map"]),
        }
        self.package("packages/xo-server", "xo-server", dependencies=dict.fromkeys(variants, "*"))
        for name, (fields, omit, keep) in variants.items():
            root = self.package("node_modules/" + name, name, **fields)
            for path in [*omit, *keep, "LICENSE"]:
                (root / path).parent.mkdir(parents=True, exist_ok=True)
                (root / path).touch()
        self.run_stage()
        for name, (_, omit, keep) in variants.items():
            root = self.out / "node_modules" / name
            for path in omit:
                self.assertFalse((root / path).exists(), path)
                self.assertTrue((self.root / "node_modules" / name / path).is_file(), path)
            for path in [*keep, "LICENSE"]:
                self.assertTrue((root / path).is_file(), path)

        for key, value in (("version", "99.0.0"), ("main", "other.js"), ("module", "other.mjs"),
                           ("exports", {".": "./other.js"}), ("imports", {"#entry": "./other.js"})):
            with self.subTest(field=key):
                self.out = self.root.parent / key
                for name, (fields, _, _) in variants.items():
                    self.package("node_modules/" + name, name, **(fields | {key: value}))
                self.run_stage()
                for name, (_, omit, _) in variants.items():
                    for path in omit:
                        self.assertTrue((self.out / "node_modules" / name / path).is_file(), path)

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
