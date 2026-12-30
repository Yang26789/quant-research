"""Local P0 acceptance fixtures. Never run a research experiment."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tempfile
import unittest
from unittest.mock import patch

import candidate
from model import ledger
import research

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "hypothesis.json").read_text())


class BoundaryAcceptanceTests(unittest.TestCase):
    def test_first_validation_bar_is_361_and_fit_stops_before_embargo(self):
        development = [{"bar": i, "open_cents": 10_000, "close_cents": 10_000}
                       for i in range(540)]
        with patch.object(candidate, "fit", wraps=candidate.fit) as fit, \
             patch.object(candidate, "evaluate", wraps=candidate.evaluate) as evaluate:
            candidate.score(development, CONFIG, 1)
        self.assertEqual([bar["bar"] for bar in fit.call_args.args[0]], list(range(360)))
        self.assertEqual([call.args[1:3] for call in evaluate.call_args_list],
                         [(0, 360), (361, 540)])

    def test_candidate_count_limit_stops_before_invoking_worker_callback(self):
        development = [{"bar": i, "open_cents": 10_000, "close_cents": 10_000}
                       for i in range(540)]
        with patch.object(candidate, "score") as worker:
            with self.assertRaisesRegex(ValueError, "candidate count"):
                research.freeze({**CONFIG, "windows": [1, 2, 3]}, development, worker)
            worker.assert_not_called()


class CostAcceptanceTests(unittest.TestCase):
    def test_cash_boundary_includes_fees_and_slippage(self):
        bars = [{"bar": 1, "open_cents": 100, "close_cents": 100}]
        order = {"bar": 1, "signal_bar": 0, "quantity": 1}
        config = {**CONFIG, "initial_cash": 1, "quantity": 1,
                  "commission_bps": 0, "slippage_bps": 0}
        fills, _ = ledger(bars, [order], config)
        self.assertEqual(fills[0]["cash_micro"], 0)
        for key in ("commission_bps", "slippage_bps"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "cash or position"):
                ledger(bars, [order], {**config, key: 1})

    def test_positive_half_microdollar_commission_rounds_up(self):
        order = {"bar": 1, "signal_bar": 0, "quantity": 1}
        config = {**CONFIG, "initial_cash": 1, "quantity": 1,
                  "commission_bps": 125, "slippage_bps": 1}
        for cents, fee in ((39, 4875), (40, 5001), (41, 5126)):
            with self.subTest(cents=cents):
                bars = [{"bar": 1, "open_cents": cents, "close_cents": cents}]
                fills, _ = ledger(bars, [order], config)
                self.assertEqual(fills[0]["fee_micro"], fee)


class CheckoutAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
        self.git("init", "--quiet", "--template=", "--initial-branch=main")
        for name in research.INPUTS:
            (self.root / name).write_bytes((ROOT / name).read_bytes())
        self.commit("Acceptance fixture")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env,
                                       text=True, stderr=subprocess.PIPE, timeout=5).strip()

    def commit(self, title):
        self.git("add", "--", *research.INPUTS)
        self.git("-c", "user.name=Local Fixture", "-c", "user.email=fixture@localhost",
                 "commit", "--quiet", "--no-gpg-sign", "-m", title)

    def cli(self):
        return subprocess.run([sys.executable, "-E", "-s", "-B", "research.py"],
                              cwd=self.root, env=self.env, capture_output=True,
                              text=True, timeout=5)

    def set_seed(self, seed):
        (self.root / "hypothesis.json").write_text(json.dumps({**CONFIG, "seed": seed}))
        self.commit("Set fixture seed")

    def test_tracked_commit_divergence_hidden_by_git_index_is_rejected(self):
        self.git("update-index", "--assume-unchanged", "model.py")
        path = self.root / "model.py"
        path.write_bytes(path.read_bytes() + b"\n# different bytes hidden from status\n")
        self.assertEqual(self.git("status", "--porcelain"), "")
        proc = self.cli()
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("differs from committed bytes", proc.stderr)

    def test_controller_keeps_lock_if_cli_parent_is_killed(self):
        # Hold only a local Git preflight in a throwaway checkout.
        shim_dir = self.root / "fixture-bin"
        shim_dir.mkdir()
        shim = shim_dir / "git"
        native_git = shutil.which("git", path=os.defpath)
        self.assertIsNotNone(native_git)
        shim.write_text(
            f"#!{sys.executable}\n"
            "import os, sys, time\nfrom pathlib import Path\n"
            "if 'status' in sys.argv:\n"
            "    Path('fixture-preflight').touch()\n"
            "    deadline = time.monotonic() + 4\n"
            "    while not Path('fixture-release').exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.01)\n"
            f"os.execv({native_git!r}, [{native_git!r}, *sys.argv[1:]])\n")
        shim.chmod(0o700)
        env = {**self.env, "PATH": str(shim_dir) + os.pathsep + os.defpath}
        entry = [sys.executable, "-E", "-s", "-B", "research.py"]
        parent = subprocess.Popen(entry, cwd=self.root, env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 3
            while not (self.root / "fixture-preflight").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue((self.root / "fixture-preflight").exists())
            parent.kill()
            parent.wait(timeout=3)
            other = self.cli()
            self.assertEqual(other.returncode, 2, other.stderr)
            self.assertIn("another controller holds", other.stderr)
        finally:
            (self.root / "fixture-release").touch()
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=3)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                finished = self.cli()
                if "another controller holds" not in finished.stderr:
                    break
                time.sleep(0.02)
        self.assertIn("dataset has already been reserved", finished.stderr)
        self.assertFalse((self.root / ".git" / "research-attempts").exists())

    def test_history_dedup_and_budget_are_enforced_across_cli_processes(self):
        registry = self.root / ".git" / "research-attempts"
        duplicate = self.cli()
        self.assertEqual(duplicate.returncode, 2, duplicate.stderr)
        self.assertIn("dataset has already been reserved", duplicate.stderr)
        self.set_seed(49)
        closed = self.cli()
        self.assertEqual(closed.returncode, 2, closed.stderr)
        self.assertIn("no verified", closed.stderr)
        self.assertFalse(registry.exists())
        self.assertFalse((self.root / "runs").exists())
        for index, seed in enumerate((41, 42)):
            identity = f"{index + 1:064x}"
            claim = registry / identity
            claim.mkdir(parents=True)
            reservation = {"fingerprint": identity, "dataset_key": research.dataset_key(
                {**CONFIG, "seed": seed}), "status": "running"}
            (claim / "claim.json").write_text(json.dumps(reservation))
            record = self.root / "runs" / identity
            record.mkdir(parents=True)
            (record / "record.json").write_text(json.dumps({**reservation, "status": "completed"}))
        limited = self.cli()
        self.assertEqual(limited.returncode, 2, limited.stderr)
        self.assertIn("attempt budget exhausted", limited.stderr)
        self.assertEqual(len(list(registry.iterdir())), 2)
        self.assertEqual(len(list((self.root / "runs").iterdir())), 2)
