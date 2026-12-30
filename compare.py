"""Compare a mature engine's normalized export against the local reference."""
import argparse
import hashlib
import json
from pathlib import Path


def expect_events(replay, reference):
    """Upgrade the expected schema in memory, including legacy archived references."""
    fills = reference["fills"]
    by_bar = {fill["bar"]: fill for fill in fills}
    events = []
    for number, order in enumerate(replay["orders"], 1):
        fill = by_bar[order["bar"]]
        events.extend([
            {"order": number, "status": "submitted", "bar": order["signal_bar"],
             "quantity": order["quantity"]},
            {"order": number, "status": "filled", **fill},
        ])
    events.sort(key=lambda event: (event["bar"], event["status"] != "filled", event["order"]))
    cash = replay["config"]["initial_cash"] * 1_000_000
    position = 0
    states = []
    for mark in reference["equity"]:
        fill = by_bar.get(mark["bar"])
        if fill:
            cash, position = fill["cash_micro"], fill["position"]
        if (mark.get("cash_micro", cash), mark.get("position", position)) != (cash, position):
            raise ValueError("reference close state disagrees with internal fills")
        states.append({**mark, "cash_micro": cash, "position": position})
    return {"events": events, "fills": fills, "equity": states}


def compare(reference, external):
    report = {}
    for series in ("events", "fills", "equity"):
        expected, actual = reference[series], external[series]
        if not isinstance(actual, list):
            raise ValueError(f"{series} must be an array")
        differences = []
        for index, (left, right) in enumerate(zip(expected, actual)):
            # JSON distinguishes integer units from floats and booleans.
            if json.dumps(left, sort_keys=True) != json.dumps(right, sort_keys=True):
                differences.append({"row": index, "reference": left, "external": right})
        report[series] = {"reference_rows": len(expected), "external_rows": len(actual),
                          "different_aligned_rows": len(differences),
                          "first_differences": differences[:5]}
    return report


def mismatch(report):
    return any(row["reference_rows"] != row["external_rows"] or row["different_aligned_rows"]
               for row in report.values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("external", type=Path)
    args = parser.parse_args()
    try:
        replay = (args.run / "replay-input.json").read_bytes()
        reference = json.loads((args.run / "reference.json").read_bytes())
        external = json.loads(args.external.read_bytes())
        if hashlib.sha256(replay).hexdigest() != external["input_file_sha256"]:
            raise ValueError("external export must identify the exact replay input file")
        if external["schema"] != "event-replay-v2":
            raise ValueError("expected event-replay-v2 export")
        for field in ("engine", "version", "adapter_revision", "command"):
            if not isinstance(external[field], str) or not external[field].strip():
                raise ValueError(f"missing provenance: {field}")
        report = compare(expect_events(json.loads(replay), reference), external)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(2, f"STOP: {exc}\n")
    print(json.dumps(report, indent=2))
    return int(mismatch(report))


if __name__ == "__main__":
    raise SystemExit(main())
