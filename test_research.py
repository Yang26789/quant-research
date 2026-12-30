import json
from pathlib import Path
import tempfile
import unittest

from model import fingerprint, ledger, orders_for, synthetic
from research import prefix_check, reserve, write

CONFIG = json.loads(Path(__file__).with_name("hypothesis.json").read_text())


class ModelTests(unittest.TestCase):
    def test_dataset_reproducible_and_ordered(self):
        bars = synthetic(CONFIG)
        self.assertEqual([bar["bar"] for bar in bars], list(range(720)))
        self.assertEqual(fingerprint(bars), fingerprint(synthetic(CONFIG)))
        self.assertNotEqual(fingerprint(bars), fingerprint(synthetic({**CONFIG, "seed": 1})))
        self.assertTrue(all(min(bar["open_cents"], bar["close_cents"]) > 0 for bar in bars))

    def test_previous_close_only(self):
        bars = [{"bar": i, "open_cents": 10000, "close_cents": close}
                for i, close in enumerate([10000, 10200, 9900, 13000])]
        orders = orders_for(bars, 2, 4, 1, 10, 50)
        self.assertEqual(orders, [{"bar": 2, "signal_bar": 1, "quantity": 50},
                                  {"bar": 3, "signal_bar": 2, "quantity": -50}])
        prefix_check(bars, 2, 4, 1, 10, 50, orders)
        with self.assertRaisesRegex(ValueError, "look-ahead"):
            prefix_check(bars, 2, 4, 1, 10, 50, [])

    def test_golden_round_trip(self):
        bars = [{"bar": i, "open_cents": 10000, "close_cents": 10000} for i in (1, 2)]
        orders = [{"bar": 1, "signal_bar": 0, "quantity": 50},
                  {"bar": 2, "signal_bar": 1, "quantity": -50}]
        fills, equity = ledger(bars, orders, CONFIG)
        self.assertEqual([row["fill_price_micro"] for row in fills], [100030000, 99970000])
        self.assertEqual([row["fee_micro"] for row in fills], [2000600, 1999400])
        self.assertEqual([row["equity_micro"] for row in equity], [9996499400, 9993000000])
        self.assertEqual(fills[-1]["position"], 0)

    def test_bad_timing_refused(self):
        bars = [{"bar": 1, "open_cents": 10000, "close_cents": 10000}]
        with self.assertRaisesRegex(ValueError, "timing"):
            ledger(bars, [{"bar": 1, "signal_bar": 1, "quantity": 50}], CONFIG)


class BudgetTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runs = Path(temp.name)

    def record(self, index, status="completed"):
        directory = self.runs / str(index)
        directory.mkdir()
        write(directory / "record.json", {"fingerprint": f"id-{index}",
                                         "dataset_key": f"data-{index}", "status": status})

    def records(self):
        return [json.loads(path.read_text()) for path in self.runs.glob("*/record.json")]

    def test_duplicate_and_holdout_guard(self):
        self.record(1)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            reserve(self.records(), "id-1", "data-2")
        with self.assertRaisesRegex(ValueError, "already been reserved"):
            reserve(self.records(), "id-2", "data-1")

    def test_budget_counts_attempts(self):
        for index in range(3):
            self.record(index)
        with self.assertRaisesRegex(ValueError, "budget exhausted"):
            reserve(self.records(), "new-id", "new-data")

    def test_failed_attempt_stops_queue(self):
        self.record(1, status="failed")
        with self.assertRaisesRegex(ValueError, "stop for review"):
            reserve(self.records(), "new-id", "new-data")


if __name__ == "__main__":
    unittest.main()
