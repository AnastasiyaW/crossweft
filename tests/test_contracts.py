"""Contracts (crossweft/contracts.py): `check` and `contracts` compare the claims of the
tree with the base commit; every weakening -- a raised tolerance, a changed requires, a
dropped ensures, a new assumption, a looser literal -- is red until the owner approves
exactly that change; a tighter claim is green; a base that cannot be found is not
"no change".

Run: python -m unittest discover -s tests -v   (stdlib only)
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from crossweft import cli, contracts  # noqa: E402

DOC = {
    "schema": "crossweft.contract.v1",
    "id": "gain",
    "entries": [{"lang": "cpp", "path": "src/gain.cpp", "symbol": "Apply"}],
    "requires": [{"id": "gain-range", "on": "gain", "range": [-5, 5]},
                 {"id": "finite-input", "on": "input", "text": "every sample finite"}],
    "ensures": [{"id": "finite-output", "text": "every output finite"},
                {"id": "identity", "text": "gain 0 leaves the frame as it came"}],
    "tolerance": {"abs": 2e-6, "rel": 2e-5},
    "assumptions": [{"id": "range", "kind": "range", "text": "samples within ±65504"},
                    {"id": "space", "kind": "colour-space", "text": "linear RGB"}],
}
CONFIG = {
    "contracts": {
        "include": ["contracts/*.contract.json"],
        "tolerances": {"include": ["tests/*_cases.json"], "keys": ["tolerance", "tol"]},
        "literals": [{"path": "tests/driver.h", "pattern": r"kAbsTol = ([0-9.eE+-]+);",
                      "looser": "higher", "name": "abs-tol"}],
        "assumption_kinds": ["range", "colour-space"],
        "base": "main",
        "registry": "seams/contracts.json",
    },
}


def run(argv: list) -> tuple:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.main(argv)
    return code, out.getvalue()


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
    return done.stdout


class ContractRepo(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        run(["--root", str(self.root), "init"])
        self.write("crossweft.json", self.config(CONFIG["contracts"]))
        self.write("contracts/gain.contract.json", DOC)
        self.write("tests/gain_cases.json", {"cases": [{"name": "one", "tolerance": 1e-5}]})
        (self.root / "tests/driver.h").write_text("constexpr double kAbsTol = 2e-6;\n",
                                                   encoding="utf-8")
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "checkout", "-q", "-b", "work")
        git(self.root, "commit", "-q", "--allow-empty", "-m", "work")
        os.environ.pop("CROSSWEFT_CONTRACTS_BASE", None)

    def config(self, contract_cfg: dict) -> dict:
        cfg = json.loads((self.root / "crossweft.json").read_text(encoding="utf-8"))
        cfg["contracts"] = contract_cfg
        return cfg

    def write(self, rel: str, data) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")

    def doc(self) -> dict:
        return copy.deepcopy(DOC)

    def contracts(self, *extra: str) -> tuple:
        return run(["--root", str(self.root), "contracts", *extra])

    def check_keys(self) -> list:
        """Contract problems `check` raises (an empty test map is red for its own reason)."""
        _, text = run(["--root", str(self.root), "check", "--format", "json"])
        return sorted(p["key"] for p in json.loads(text)["new"] if p["category"] == "contracts")

    def weakened(self) -> list:
        code, text = self.contracts("--json")
        self.assertIn(code, (0, 1), text)
        return [(r["pointer"], r["change"], r["status"]) for r in json.loads(text)["weakened"]]


class Weakenings(ContractRepo):
    def test_unchanged_tree_is_green(self):
        code, text = self.contracts()
        self.assertEqual(code, 0, text)
        self.assertIn("weakened 0", text)

    def test_raised_tolerance_is_red_lowered_is_green(self):
        doc = self.doc()
        doc["tolerance"]["abs"] = 5e-6
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [("/tolerance/abs", "raised", "undecided")])
        doc["tolerance"]["abs"] = 1e-6
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [])

    def test_requires_widened_narrowed_added_dropped(self):
        doc = self.doc()
        doc["requires"][0]["range"] = [-6, 5]
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [("/requires/gain-range", "widened", "undecided")])
        doc["requires"][0]["range"] = [-4, 5]
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [("/requires/gain-range", "narrowed", "undecided")])
        doc = self.doc()
        doc["requires"].pop(1)
        doc["requires"].append({"id": "small", "on": "input", "range": [0, 1]})
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(sorted(self.weakened()),
                         [("/requires/finite-input", "removed", "undecided"),
                          ("/requires/small", "added", "undecided")])

    def test_ensures_dropped_is_red_added_is_green(self):
        doc = self.doc()
        doc["ensures"].pop(1)
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [("/ensures/identity", "removed", "undecided")])
        doc = self.doc()
        doc["ensures"].append({"id": "pointwise", "text": "a pixel depends on itself only"})
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [])

    def test_assumption_added_is_red_removed_is_green(self):
        doc = self.doc()
        doc["assumptions"].append({"id": "mem", "kind": "memory", "text": "fits in RAM"})
        self.write("contracts/gain.contract.json", doc)
        self.assertEqual(self.weakened(), [("/assumptions/mem", "added", "undecided")])

    def test_removed_document_is_red(self):
        (self.root / "contracts/gain.contract.json").unlink()
        self.assertEqual(self.weakened(), [("", "removed", "undecided")])

    def test_tolerance_in_reference_cases(self):
        self.write("tests/gain_cases.json", {"cases": [{"name": "one", "tolerance": 1e-3}]})
        self.assertEqual(self.weakened(), [("/cases/one/tolerance", "raised", "undecided")])
        self.write("tests/gain_cases.json", {"cases": [{"name": "one", "tolerance": 1e-5,
                                                        "tol": 0.1}]})
        self.assertEqual(self.weakened(), [("/cases/one/tol", "added", "undecided")])

    def test_literal_in_code(self):
        (self.root / "tests/driver.h").write_text("constexpr double kAbsTol = 4e-6;\n",
                                                   encoding="utf-8")
        self.assertEqual(self.weakened(), [("literal/abs-tol#1", "raised", "undecided")])
        (self.root / "tests/driver.h").write_text("constexpr double kAbsTol = 1e-6;\n",
                                                   encoding="utf-8")
        self.assertEqual(self.weakened(), [])
        (self.root / "tests/driver.h").write_text("constexpr double kAbs = 1e-6;\n",
                                                   encoding="utf-8")
        self.assertEqual(self.weakened(), [("literal/abs-tol#1", "removed", "undecided")])

    def test_invalid_document_is_red(self):
        doc = self.doc()
        doc["assumptions"] = [a for a in doc["assumptions"] if a["kind"] != "range"]
        self.write("contracts/gain.contract.json", doc)
        code, text = self.contracts()
        self.assertEqual(code, 1, text)
        self.assertIn("no item of kind 'range'", text)


class Decisions(ContractRepo):
    def raise_tolerance(self, value: float = 5e-6) -> None:
        doc = self.doc()
        doc["tolerance"]["abs"] = value
        self.write("contracts/gain.contract.json", doc)

    def test_check_is_red_until_approved_and_only_for_that_change(self):
        self.raise_tolerance()
        code, text = run(["--root", str(self.root), "check"])
        self.assertEqual(code, 1, text)
        self.assertIn("contract:weakened:contracts/gain.contract.json#/tolerance/abs", text)
        key = "contracts/gain.contract.json#/tolerance/abs"
        code, text = self.contracts("propose", key, "--reason", "measured 4e-6 on ARM")
        self.assertEqual(code, 0, text)
        code, text = run(["--root", str(self.root), "check"])
        self.assertEqual(code, 1, text)
        self.assertIn("waits for the owner's decision", text)
        code, text = self.contracts("decide", "CT-0001", "approve", "--reason", "ok", "--by", "owner")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.check_keys(), [])
        # the approval covers 2e-6 -> 5e-6 only: going further is a new change
        self.raise_tolerance(9e-6)
        code, text = run(["--root", str(self.root), "check"])
        self.assertEqual(code, 1, text)

    def test_rejected_is_red(self):
        self.raise_tolerance()
        self.contracts("propose", "--all", "--reason", "x")
        self.contracts("decide", "CT-0001", "reject", "--reason", "fix the code", "--by", "owner")
        code, text = run(["--root", str(self.root), "check"])
        self.assertEqual(code, 1, text)
        self.assertIn("was refused", text)

    def test_signed_approval(self):
        if not shutil.which("ssh-keygen"):
            self.skipTest("no ssh-keygen")
        keys = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, keys, ignore_errors=True)
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(keys / "k")],
                       check=True)
        pub = (keys / "k.pub").read_text(encoding="utf-8").strip()
        (keys / "signers").write_text(f"owner {pub}\n", encoding="utf-8")
        contract_cfg = copy.deepcopy(CONFIG["contracts"])
        contract_cfg["signers"] = str(keys / "signers")
        self.write("crossweft.json", self.config(contract_cfg))
        self.raise_tolerance()
        self.contracts("propose", "--all", "--reason", "x")
        code, text = self.contracts("decide", "CT-0001", "approve", "--reason", "ok", "--by", "o")
        self.assertEqual(code, 2, text)  # no key
        code, text = self.contracts("decide", "CT-0001", "approve", "--reason", "ok", "--by", "o",
                                    "--key", str(keys / "k"))
        self.assertEqual(code, 0, text)
        self.assertEqual(self.check_keys(), [])
        # an agent editing the approval breaks the signature
        reg = json.loads((self.root / "seams/contracts.json").read_text(encoding="utf-8"))
        reg["decisions"][0]["reason"] = "edited"
        self.write("seams/contracts.json", reg)
        code, text = run(["--root", str(self.root), "check"])
        self.assertEqual(code, 1, text)
        self.assertIn("does not verify", text)


class Base(ContractRepo):
    def test_missing_base_is_not_green(self):
        code, text = self.contracts("--base", "no-such-branch")
        self.assertEqual(code, 2, text)
        os.environ["CROSSWEFT_CONTRACTS_BASE"] = "no-such-branch"
        self.addCleanup(os.environ.pop, "CROSSWEFT_CONTRACTS_BASE", None)
        code, text = run(["--root", str(self.root), "check"])
        self.assertEqual(code, 1, text)
        self.assertIn("contracts were not compared", text)

    def test_on_the_base_branch_the_last_commit_is_checked(self):
        git(self.root, "checkout", "-q", "main")
        doc = self.doc()
        doc["tolerance"]["rel"] = 1e-3
        self.write("contracts/gain.contract.json", doc)
        git(self.root, "commit", "-q", "-am", "loosen on main")
        self.assertEqual(self.weakened(), [("/tolerance/rel", "raised", "undecided")])


class Pure(unittest.TestCase):
    def test_glob(self):
        self.assertTrue(contracts.matches("a/b/c_reference_cases.json", ["a/**/*_reference_cases.json"]))
        self.assertTrue(contracts.matches("a/c_reference_cases.json", ["a/**/*_reference_cases.json"]))
        self.assertFalse(contracts.matches("a/b/c.json", ["a/*.json"]))

    def test_validate_document(self):
        self.assertEqual(contracts.validate(DOC, ["range", "colour-space"]), [])
        bad = copy.deepcopy(DOC)
        bad["requires"][0]["range"] = [5, -5]
        self.assertTrue(any("lo <= hi" in e for e in contracts.validate(bad, [])))


if __name__ == "__main__":
    unittest.main()
