"""P0 regression fixtures. Tests never write to the research ledger."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from model import ledger, orders_for, synthetic
from candidate import score
from compare import compare, expect_events, mismatch
from supervisor import supervise
import research

CONFIG = json.loads(Path(__file__).with_name("hypothesis.json").read_text())


def fixture():
    bars = [{"bar": i, "open_cents": opening, "close_cents": closing}
            for i, (opening, closing) in enumerate([(10000, 9900), (10000, 10000),
                                                    (11000, 9500), (9900, 9900)])]
    return bars, orders_for(bars, 2, 4, 1, 10, 50)


class InputTests(unittest.TestCase):
    def test_negative_cost_refused(self):
        bars, orders = fixture()
        for key in ("commission_bps", "slippage_bps"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                ledger(bars[2:], orders, {**CONFIG, key: -4})

    def test_gap_and_duplicate_refused(self):
        bars, _ = fixture()
        for bar_id in (2, 4):
            corrupted = deepcopy(bars)
            corrupted[-1]["bar"] = bar_id
            with self.subTest(bar_id=bar_id), self.assertRaisesRegex(ValueError, "contiguous"):
                ledger(corrupted[2:], [], CONFIG)

    def test_open_gap_prices_fill_but_does_not_change_order(self):
        bars, orders = fixture()
        fill, _ = ledger(bars[2:], orders, CONFIG)
        self.assertEqual(fill[0]["fill_price_micro"], 110033000)
        changed = deepcopy(bars)
        changed[2].update(open_cents=10100, close_cents=12000)
        self.assertEqual(orders[:1], orders_for(changed, 2, 4, 1, 10, 50)[:1])
        revised_fill, _ = ledger(changed[2:], orders[:1], CONFIG)
        self.assertEqual(revised_fill[0]["fill_price_micro"], 101030300)

    def test_injected_current_close_is_detected(self):
        bars, _ = fixture()

        def future_order(rows, start, stop, window, threshold, quantity):
            result = []
            for index in range(start, stop):
                if rows[index].get("close_cents", 0) > 9000:
                    result.append({"bar": index, "signal_bar": index - 1, "quantity": quantity})
            return result

        with patch.object(research, "orders_for", side_effect=future_order):
            with self.assertRaisesRegex(ValueError, "look-ahead"):
                research.prefix_check(bars, 2, 4, 1, 10, 50, future_order(bars, 2, 4, 1, 10, 50))


def candidates(config, development):
    return [score(development, config, window) for window in config["windows"]]


class BoundaryTests(unittest.TestCase):
    def test_supervisor_times_out_during_preflight_and_cleans_descendant(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            worker = ("from pathlib import Path; import time; "
                      "Path('ready').touch(); time.sleep(0.8); Path('leak').touch()")
            controller = ("import subprocess, sys, time; "
                          f"subprocess.Popen([sys.executable, '-I', '-B', '-c', {worker!r}]); "
                          "time.sleep(0.8); open('late-controller', 'w').close()")
            started = time.monotonic()
            with self.assertRaisesRegex(TimeoutError, "process group"):
                supervise([sys.executable, "-I", "-B", "-c", controller], started + 0.4, cwd=path)
            self.assertLess(time.monotonic() - started, 0.95)
            self.assertTrue((path / "ready").exists())
            time.sleep(0.6)
            self.assertFalse((path / "leak").exists())
            self.assertFalse((path / "late-controller").exists())

    def test_lock_excludes_concurrent_process_and_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            git_dir = Path(temp)
            code = ("from pathlib import Path; import sys; from research import repository_lock; "
                    "\nwith repository_lock(Path(sys.argv[1])): print('acquired')")
            command = [sys.executable, "-B", "-c", code, temp]
            with research.repository_lock(git_dir):
                other = subprocess.run(command, capture_output=True, text=True, timeout=2)
                self.assertIn("another controller holds", other.stderr)
                self.assertNotEqual(other.returncode, 0)
            other = subprocess.run(command, capture_output=True, text=True, timeout=2)
            self.assertEqual(other.stdout.strip(), "acquired", other.stderr)

    def test_config_rejects_labels_and_zero_embargo(self):
        config = {**CONFIG, "embargo_bars": 1, "label_horizon_bars": 0}
        research.validate_config(config)
        for key, value in (("label_horizon_bars", 1), ("embargo_bars", 0), ("seed", True),
                           ("min_test_return", float("nan")), ("commission_bps", -4)):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                research.validate_config({**config, key: value})

    def test_previous_seed_rejected_across_code_and_protocol_changes(self):
        key = research.dataset_key(CONFIG)
        changed = {**CONFIG, "embargo_bars": 5, "commission_bps": 9}
        self.assertEqual(key, research.dataset_key(changed))
        baseline = research.history(research.ROOT / ".git")
        with self.assertRaisesRegex(ValueError, "already been reserved"):
            research.reserve(baseline, "different-code", key)

    def test_orphan_reservation_blocks_retry_and_other_seeds(self):
        with tempfile.TemporaryDirectory() as temp:
            git_dir = Path(temp)
            path = git_dir / "research-attempts" / "isolated-test-claim"
            path.mkdir(parents=True)
            key = research.dataset_key({**CONFIG, "seed": 42})
            (path / "claim.json").write_text(json.dumps(
                {"fingerprint": path.name, "dataset_key": key, "status": "running"}))
            history = research.history(git_dir)
            with self.assertRaisesRegex(ValueError, "already been reserved"):
                research.reserve(history, "changed-code", key)
            with self.assertRaisesRegex(ValueError, "interrupted"):
                research.reserve(history, "another-code", "different-data")

    def test_holdout_variations_leave_selection_invariant(self):
        bars = synthetic(CONFIG)
        cut = CONFIG["train_bars"] + CONFIG["validation_bars"]
        changed = deepcopy(bars)
        changed[cut].update(open_cents=1, close_cents=1)
        variants = [bars, changed, bars[:cut], bars + [bars[-1]]]
        selections = []
        for variant in variants:
            stream = iter(variant)
            with patch.object(research, "now", return_value="fixture"):
                selections.append(research.freeze(CONFIG, list(research.islice(stream, cut)), candidates))
        self.assertTrue(all(result == selections[0] for result in selections))
        self.assertEqual(selections[0]["holdout_scored_from"], cut + CONFIG["embargo_bars"])
        with self.assertRaisesRegex(ValueError, "development"):
            score(bars, CONFIG, 1)

    def test_holdout_first_read_follows_frozen_selection_and_release_receipt(self):
        # Tiny synthetic fixture, no production controller, seed or ledger.
        config = {**CONFIG, "train_bars": 8, "validation_bars": 6, "test_bars": 6}
        boundary = 14
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)

            def stream():
                for index, bar in enumerate(synthetic(config)):
                    if index == boundary:
                        self.assertTrue((output / "selection.json").is_file())
                        record = json.loads((output / "record.json").read_text())
                        self.assertIn("holdout_release_started_at", record)
                        self.assertFalse((output / "dataset.json").exists())
                    yield bar

            def inspect(cfg, development):
                self.assertEqual(len(development), boundary)
                self.assertNotIn("seed", cfg)
                self.assertNotIn("test_bars", cfg)
                self.assertFalse((output / "dataset.json").exists())
                self.assertFalse((output / "selection.json").exists())
                return candidates(cfg, development)

            research.execute(config, stream(), output, {}, inspect)
            replay = json.loads((output / "replay-input.json").read_text())
            self.assertEqual(replay["bars"][0]["bar"], boundary + config["embargo_bars"])

    def test_missing_isolation_refuses_before_dataset_or_reservation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "hypothesis.json").write_text(json.dumps(CONFIG))
            with patch.object(research, "ROOT", root), \
                 patch.object(research, "source_version", return_value=("rev", "hash", CONFIG)), \
                 patch.object(research, "history", return_value=[]), \
                 patch.object(research, "synthetic_rows") as generation:
                with self.assertRaisesRegex(ValueError, "no verified"):
                    research.run()
                generation.assert_not_called()
                self.assertEqual(sorted(path.name for path in root.iterdir()), ["hypothesis.json"])


class ReconciliationTests(unittest.TestCase):
    def test_two_fills_missing_event_and_one_microdollar_mismatch(self):
        bars, orders = fixture()
        scored = bars[2:] + [{"bar": 4, "open_cents": 9900, "close_cents": 9900}]
        fills, marks = ledger(scored, orders, CONFIG)
        # Use historical schema to verify no record migration is required.
        legacy = [{"bar": mark["bar"], "equity_micro": mark["equity_micro"]} for mark in marks]
        expected = expect_events({"orders": orders, "config": CONFIG},
                                 {"fills": fills, "equity": legacy})
        self.assertEqual(expected["equity"], marks)
        self.assertEqual(len(expected["events"]), 4)
        self.assertFalse(mismatch(compare(expected, deepcopy(expected))))
        missing = deepcopy(expected)
        missing["events"].pop(1)
        self.assertTrue(mismatch(compare(expected, missing)))
        altered = deepcopy(expected)
        altered["fills"][0]["fee_micro"] += 1
        self.assertTrue(mismatch(compare(expected, altered)))
        altered = deepcopy(expected)
        altered["equity"][-1]["cash_micro"] += 1
        self.assertTrue(mismatch(compare(expected, altered)))


if __name__ == "__main__":
    unittest.main()
