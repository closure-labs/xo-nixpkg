"""Fast mocked guards. Full builds execute only on hosted runners."""

import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

spec = importlib.util.spec_from_file_location("proof", Path(__file__).resolve().parents[1] / "nix/independent-build-proof.py")
proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proof)
DRV = "/nix/store/" + "a" * 32 + "-dependency.drv"
LATEST_DRV = "/nix/store/" + "b" * 32 + "-latest.drv"
STABLE_DRV = "/nix/store/" + "c" * 32 + "-stable.drv"
ROLLING_DRV = "/nix/store/" + "d" * 32 + "-rolling.drv"
NAR_HASH = "sha256-" + "a" * 43 + "="


class Guards(unittest.TestCase):
    def test_versioned_envelope_and_legacy_exact_path_map(self):
        output = DRV.removesuffix(".drv")
        description = {"version": 4, "outputs": {"out": {"path": output.removeprefix('/nix/store/')}},
                       "env": {"out": output, "doInstallCheck": "1"}}
        mapping = {DRV.removeprefix('/nix/store/'): description}
        self.assertEqual(proof.exact_derivation({"version": 4, "derivations": mapping}, DRV, output), description)
        self.assertEqual(proof.exact_derivation({DRV: description}, DRV, output), description)

    def test_wrong_version_identity_extra_derivation_or_output_rejected(self):
        output = DRV.removesuffix(".drv")
        description = {"version": 4, "outputs": {"out": {"path": output}},
                       "env": {"out": output, "doInstallCheck": "1"}}
        good = {"version": 4, "derivations": {DRV: description}}
        bad = [dict(good, version=5), dict(good, extra=True),
               dict(good, derivations={}), dict(good, derivations={DRV + "x": description}),
               dict(good, derivations={DRV: description, DRV + "x": description})]
        for field in ("outputs", "env"):
            changed = copy.deepcopy(good)
            if field == "outputs":
                changed["derivations"][DRV][field]["out"]["path"] = output + "x"
            else:
                changed["derivations"][DRV][field]["out"] = output + "x"
            bad.append(changed)
        for raw in bad:
            with self.assertRaises(ValueError):
                proof.exact_derivation(raw, DRV, output)

    def test_precise_input_output_selection_legacy_and_v4(self):
        expected = [DRV + "^dev", DRV + "^out"]
        self.assertEqual(proof.inputs({"inputDrvs": {DRV: ["dev", "out"]}}, set()), expected)
        self.assertEqual(proof.inputs({"version": 4, "inputs": {"drvs": {DRV.removeprefix('/nix/store/'): ["dev", "out"]}}}, set()), expected)
        self.assertEqual(proof.inputs({"version": 4, "inputs": {"drvs": {
            DRV.removeprefix('/nix/store/'): {"outputs": ["dev", "out"], "dynamicOutputs": {}}}}}, set()), expected)

    def test_roots_dynamic_and_unknown_inputs_rejected(self):
        for value, roots in [({"inputDrvs": {DRV: ["out"]}}, {DRV}),
                             ({"version": 5, "inputDrvs": {}}, set()),
                             ({"version": 4, "inputs": {"drvs": {DRV: {"dynamicOutputs": {}}}}}, set()),
                             ({"version": 4, "inputs": {"drvs": {DRV: {"outputs": ["out"], "dynamicOutputs": {"out": {}}}}}}, set()),
                             ({"inputDrvs": {DRV: ["out;echo"]}}, set())]:
            with self.assertRaises(ValueError):
                proof.inputs(value, roots)

    def test_existing_and_dangling_roots_cannot_be_reused(self):
        with tempfile.TemporaryDirectory() as name:
            file = Path(name) / "root"
            proof.absent([str(file)])
            file.symlink_to(Path(name) / "missing")
            with self.assertRaises(ValueError):
                proof.absent([str(file)])

    def receipt(self, leg, fallback=True):
        drvs = {"latest": LATEST_DRV, "stable": LATEST_DRV if fallback else STABLE_DRV,
                "rolling": ROLLING_DRV}
        return {"schema": 1, "authorityClaim": False, "leg": leg,
                "revision": "a" * 40, "runId": "1", "runAttempt": "1", "nixVersion": "test",
                "bootId": ("a" if leg == "A" else "b") * 36, "serviceTest": leg == "A",
                "profiles": {profile: {"drv": drv, "output": drv.removesuffix(".drv"),
                                       "narHash": NAR_HASH, "narSize": 10,
                                       "freshOfflineBuild": True, "installChecks": True}
                             for profile, drv in drvs.items()}}

    def test_equal_independent_receipts(self):
        for fallback in (False, True):
            with self.subTest(fallback=fallback):
                result = proof.compare(self.receipt("A", fallback), self.receipt("B", fallback))
                self.assertEqual(result["status"], "matching-independent-builds")
                self.assertEqual(set(result["profiles"]), set(proof.PROFILES))

    def test_builds_an_exact_alias_once_per_leg_and_preserves_each_receipt(self):
        profiles = self.receipt("A")["profiles"]
        plan = {name: dict(item, description={"inputDrvs": {DRV: ["out"]}})
                for name, item in profiles.items()}
        drvs = [LATEST_DRV, ROLLING_DRV]
        outputs = [drv.removesuffix(".drv") for drv in drvs]
        derivers = dict(zip(outputs, drvs))

        def run(args, deadline, seconds=300, capture=True):
            if args[1] == "build":
                return None
            if args[0] == "nix-store":
                return derivers[args[-1]]
            return json.dumps({args[-1]: {"narHash": NAR_HASH, "narSize": 10}})

        with (patch.object(proof, "command", side_effect=run) as command,
              patch.object(proof, "absent") as absent,
              patch.object(proof, "nar_hash", return_value=(NAR_HASH, 10)) as nar_hash):
            self.assertEqual(proof.realize_roots(plan, ["nix"], 1), profiles)
        self.assertEqual([args.args[0][-1] for args in command.call_args_list
                          if "--offline" in args.args[0]], [drv + "^out" for drv in drvs])
        self.assertEqual(absent.call_args_list, [call(outputs), call(outputs),
                                                call([outputs[0]]), call([outputs[1]])])
        self.assertEqual(nar_hash.call_args_list, [call(output, 1) for output in outputs])

    def test_unrelated_or_partial_aliases_never_pass(self):
        for fields in ({"drv": LATEST_DRV}, {"output": LATEST_DRV.removesuffix(".drv")},
                       {"drv": LATEST_DRV, "output": LATEST_DRV.removesuffix(".drv")}):
            first = self.receipt("A")
            second = self.receipt("B")
            for receipt in (first, second):
                receipt["profiles"]["rolling"].update(fields)
            with self.assertRaises(ValueError):
                proof.compare(first, second)

    def test_identical_outputs_require_equal_measurements_in_each_receipt(self):
        first = self.receipt("A")
        second = self.receipt("B")
        for receipt in (first, second):
            receipt["profiles"]["stable"]["narSize"] += 1
        with self.assertRaises(ValueError):
            proof.compare(first, second)

    def test_same_host_attempt_input_hash_or_reuse_never_pass(self):
        original = self.receipt("B")
        for key, value in [("bootId", "a" * 36), ("runAttempt", "2"), ("revision", "b" * 40)]:
            second = copy.deepcopy(original)
            second[key] = value
            with self.assertRaises(ValueError):
                proof.compare(self.receipt("A"), second)
        for key, value in [("narHash", "sha256-" + "b" * 43 + "="), ("freshOfflineBuild", False)]:
            second = copy.deepcopy(original)
            second["profiles"]["latest"][key] = value
            with self.assertRaises(ValueError):
                proof.compare(self.receipt("A"), second)


if __name__ == "__main__":
    unittest.main()
