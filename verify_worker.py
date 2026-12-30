"""Synthetic acceptance for the same worker backend used by research.py."""
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Lock
from time import monotonic

from worker_backend import BOUNDARY_PROBE

TIMEOUT_PROBE = BOUNDARY_PROBE.replace(
    'print(json.dumps(',
    'import subprocess\nchild = subprocess.Popen([sys.executable, "-I", "-B", "-c", '
    '"import time; time.sleep(30)"], start_new_session=True)\n'
    'assert os.getsid(child.pid) == child.pid\n'
    'print(json.dumps(',
) + "\nimport time\ntime.sleep(30)\n"


def verify(backend):
    from research import freeze

    events = []
    lock = Lock()
    started = monotonic()

    def trace(worker):
        def event(action, name):
            with lock:
                events.append({"worker": worker, "action": action, "container": name,
                               "elapsed_seconds": round(monotonic() - started, 6)})
        return event

    config = {"windows": [1, 3], "train_bars": 8, "validation_bars": 6, "embargo_bars": 1,
              "initial_cash": 10000, "quantity": 50, "commission_bps": 4, "slippage_bps": 3}
    bars = [{"bar": bar, "open_cents": 10000, "close_cents": 10000} for bar in range(14)]
    with tempfile.TemporaryDirectory(prefix="quant-worker-acceptance-") as directory:
        sentinel = Path(directory) / "holdout.txt"
        sentinel.write_text("synthetic holdout sentinel")
        payload = {"protected": str(sentinel)}
        results = backend.batch([
            (BOUNDARY_PROBE + "\nimport time\ntime.sleep(4)", payload, 12, trace(1)),
            (TIMEOUT_PROBE, payload, 2, trace(2), 137),
            (BOUNDARY_PROBE, payload, 5, trace(3)),
        ])
        if not all(result["host_file_denied"] and result["read_only_root"] and result["non_root"]
                   and len(result["network_denials"]) == 4 for result in results):
            raise RuntimeError("a worker did not pass the boundary checks")
        if backend.containers():
            raise RuntimeError("worker containers remain after acceptance")
    selection = freeze(config, bars, backend)
    active = set()
    peak = 0
    moments = {}
    for row in events:
        worker, action = row["worker"], row["action"]
        moments[worker, action] = row["elapsed_seconds"]
        if action == "slot_acquired":
            active.add(worker)
            peak = max(peak, len(active))
        elif action == "removed":
            active.remove(worker)
    if (peak != 2 or active or backend.containers()
            or moments[3, "start_requested"] <= moments[2, "removed"]
            or max(moments[1, "start_requested"], moments[2, "start_requested"])
            >= min(moments[1, "exited"], moments[2, "timed_out"])):
        raise RuntimeError("worker concurrency, watchdog or cleanup verification failed")
    return {"status": "passed", "backend": backend.identity(), "peak_workers": peak,
            "timeout_seconds": 2, "remaining_containers": [], "separate_session_child": True,
            "worker_checks": results, "events": events, "synthetic_holdout_removed": not sentinel.exists(),
            "verified_source_sha256": {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in [backend.root / "research.py", backend.root / "worker_backend.py",
                             backend.root / "verify_worker.py", backend.root / "candidate.py",
                             backend.root / "model.py"]},
            "selected_window": selection["window"], "research_attempts_created": 0}
