"""Run one preregistered synthetic experiment, subject to a verified sandbox."""
import time
CLI_STARTED = time.monotonic()

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from itertools import islice
import json
import math
import os
from pathlib import Path
import platform
import re
import resource
import signal
import subprocess
import sys

from model import (canonical, evaluate, fingerprint, integer, orders_for, synthetic_rows,
                   validate_bars, validate_costs)
from supervisor import supervise
from worker_backend import DockerBackend, MAX_WORKERS

ROOT = Path(__file__).resolve().parent
MAX_ATTEMPTS = 3
WALL_SECONDS = 300
BASELINE_FILE = "baseline.json"
GIT = ["git", "--no-optional-locks", "-C", str(ROOT)]
INPUTS = ("research.py", "model.py", "candidate.py", "supervisor.py", "hypothesis.json",
          "worker_backend.py", "worker-seccomp.json", BASELINE_FILE)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


@contextmanager
def repository_lock(git_dir):
    if not git_dir.is_dir() or git_dir.is_symlink():
        raise ValueError("research must run in the original primary checkout")
    fd = os.open(git_dir / "research.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("another controller holds the repository research lock") from exc
        yield lock.fileno()


def source_version():
    changed = subprocess.check_output(GIT + ["status", "--porcelain", "--", *INPUTS], timeout=5)
    if changed:
        raise ValueError("commit implementation and hypothesis before running")
    revision = subprocess.check_output(GIT + ["rev-parse", "HEAD"], timeout=5).decode().strip()
    source = {}
    for name in INPUTS:
        committed = subprocess.check_output(GIT + ["show", f"{revision}:{name}"], timeout=5)
        if (ROOT / name).read_bytes() != committed:
            raise ValueError(f"{name} differs from committed bytes at {revision}")
        source[name] = committed.decode("utf-8")
    return revision, fingerprint(source), json.loads(source["hypothesis.json"])


def validate_config(config):
    if config["data_version"] != "synthetic-ar-integer-v1":
        raise ValueError("unsupported generator version")
    for key, expected in (("train_bars", 360), ("validation_bars", 180), ("test_bars", 180)):
        integer(key, config[key], expected, expected)
    integer("seed", config["seed"], 0, 2**64 - 1)
    # This protocol learns a descriptive feature threshold. Forward labels are unsupported.
    integer("label_horizon_bars", config["label_horizon_bars"], 0, 0)
    integer("embargo_bars", config["embargo_bars"], 1, 30)
    if config["windows"] != [1, 3] or any(type(window) is not int for window in config["windows"]):
        raise ValueError("expected two preregistered integer windows")
    validate_costs(config)
    integer("min_test_fills", config["min_test_fills"], 1, config["test_bars"] - config["embargo_bars"])
    cutoff = config["min_test_return"]
    if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or not 0 <= cutoff <= 1:
        raise ValueError("min_test_return must be finite and in [0, 1]")


def dataset_key(config):
    # Fixed split lengths give this generator one data stream per version and seed.
    return fingerprint({key: config[key] for key in ("data_version", "seed")})


def history(git_dir, revision="HEAD"):
    """Count the historical attempt using the committed public summary."""
    saved = subprocess.check_output(GIT + ["show", f"{revision}:{BASELINE_FILE}"], timeout=5)
    baseline = json.loads(saved)
    if (not isinstance(baseline, dict)
            or set(baseline) != {"fingerprint", "dataset_key", "status"}
            or baseline["status"] != "completed"
            or any(not isinstance(baseline[key], str) or not re.fullmatch(r"[0-9a-f]{64}", baseline[key])
                   for key in ("fingerprint", "dataset_key"))):
        raise ValueError("invalid committed baseline summary")
    prior = [baseline]
    registry = git_dir / "research-attempts"
    if not registry.exists():
        return prior
    if registry.is_symlink() or not registry.is_dir():
        raise ValueError("invalid repository attempt registry")
    for directory in registry.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("invalid attempt reservation")
        claim = json.loads((directory / "claim.json").read_text())
        record_path = ROOT / "runs" / directory.name / "record.json"
        if record_path.is_file():
            record = json.loads(record_path.read_text())
            if any(record[key] != claim[key] for key in ("fingerprint", "dataset_key")):
                raise ValueError("attempt registry and run record disagree")
            prior.append(record)
        else:
            prior.append(claim)
    return prior


def reserve(prior, identity, key):
    if any(record["fingerprint"] == identity for record in prior):
        raise ValueError("duplicate experiment fingerprint; existing record retained")
    if any(record["dataset_key"] == key for record in prior):
        raise ValueError("this dataset has already been reserved; use an untouched holdout")
    if len(prior) >= MAX_ATTEMPTS:
        raise ValueError("attempt budget exhausted")
    if any(record["status"] != "completed" for record in prior):
        raise ValueError("prior attempt was interrupted, failed, or rejected; stop for review")


def require_isolated_backend():
    if os.environ.get("QUANT_RESEARCH_DOCKER") != "1":
        raise ValueError("blocked: no verified Docker worker selected; set QUANT_RESEARCH_DOCKER=1")
    try:
        backend = DockerBackend(ROOT, deadline=CLI_STARTED + WALL_SECONDS)
        backend.probe(ROOT / "hypothesis.json")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ValueError(f"blocked: no verified Docker worker: {exc}") from exc
    return backend


def prefix_check(bars, start, stop, window, threshold, quantity, orders):
    for index in range(start, stop):
        prefix = bars[:index] + [{"bar": bars[index]["bar"]}]
        possible = orders_for(prefix, start, index + 1, window, threshold, quantity)
        expected = [order for order in orders if order["bar"] <= bars[index]["bar"]]
        if possible != expected:
            raise ValueError(f"look-ahead detected at bar {index}")


def freeze(config, development, evaluate_candidates):
    expected = config["train_bars"] + config["validation_bars"]
    if len(development) != expected:
        raise ValueError("selection requires exactly the development segment")
    validate_bars(development, 0)
    if not 1 <= len(config["windows"]) <= MAX_WORKERS:
        raise ValueError("candidate count exceeds task budget")
    inputs = {key: config[key] for key in ("windows", "train_bars", "validation_bars",
                                           "embargo_bars", "initial_cash", "quantity",
                                           "commission_bps", "slippage_bps")}
    results = evaluate_candidates(inputs, development)
    if sorted(result["window"] for result in results) != config["windows"]:
        raise ValueError("candidate results do not match preregistered windows")
    for result in results:
        threshold = result["threshold"]
        score = result["validation"]["net_return"]
        if (type(threshold) not in (int, float) or not math.isfinite(threshold) or threshold < 0
                or type(score) not in (int, float) or not math.isfinite(score)):
            raise ValueError("invalid candidate threshold or validation score")
    winner = max(results, key=lambda row: (row["validation"]["net_return"], -row["window"]))
    return {"candidates": results, "ranking": "validation net return, ties shorter window",
            "window": winner["window"], "threshold": winner["threshold"], "frozen_at": now(),
            "development_sha256": fingerprint(development), "holdout_first_bar": expected,
            "holdout_scored_from": expected + config["embargo_bars"]}


def execute(config, rows, output, record, evaluate_candidates):
    boundary = config["train_bars"] + config["validation_bars"]
    development = list(islice(rows, boundary))
    for window in config["windows"]:
        (output / f"candidate-{window}.md").write_text(
            f"# 动量窗口 {window}\n\n"
            "只用开发段输入。训练段估计阈值，验证段跳过 embargo 后按净收益评分。"
            "只返回本窗口的训练、验证指标和运行资源。禁止重新搜索参数、读取其他数据或联网。\n")
    selection = freeze(config, development, evaluate_candidates)
    write(output / "selection.json", selection)
    record.update({"selection_sha256": fingerprint(selection), "selection": selection,
                   "holdout_release_started_at": now()})
    write(output / "record.json", record)

    # Request the first held-out bar only after the frozen selection and release record exist.
    holdout = list(islice(rows, config["test_bars"] + 1))
    if len(holdout) != config["test_bars"]:
        raise ValueError("unexpected holdout length")
    validate_bars(holdout, boundary)
    bars = development + holdout
    record["data_sha256"] = fingerprint(bars)
    (output / "dataset.json").write_bytes(canonical(bars))
    start = selection["holdout_scored_from"]
    window, threshold = selection["window"], selection["threshold"]
    result, orders, fills, equity = evaluate(bars, start, len(bars), window, threshold, config)
    prefix_check(bars, start, len(bars), window, threshold, config["quantity"], orders)
    checks = {"min_fills": result["fills"] >= config["min_test_fills"],
              "beat_flat_after_costs": result["net_return"] > config["min_test_return"],
              "positive_both_halves": all(pnl > 0 for pnl in result["half_pnl_micro"])}
    write(output / "replay-input.json", {"data_sha256": record["data_sha256"],
          "bars": bars[start:], "orders": orders, "config": config})
    write(output / "reference.json", {"fills": fills, "equity": equity})
    record.update({"holdout": result, "holdout_checks": checks, "look_ahead_prefix_check": "passed",
                   "test_flat_net_return": 0, "status": "completed" if all(checks.values()) else "rejected",
                   "failure_reason": None if all(checks.values()) else "predeclared holdout criteria unmet",
                   "next_step": "review holdout and independent engine evidence"})
    return 0 if all(checks.values()) else 1


def controller(lock_fd):
    try:
        lock_path = ROOT / ".git" / "research.lock"
        if not os.path.samestat(os.fstat(lock_fd), os.stat(lock_path, follow_symlinks=False)):
            raise ValueError("controller did not inherit the repository research lock")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return run()
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as exc:
        print(f"STOP: {exc}", file=sys.stderr)
        return 2


def run():
    started = time.monotonic()
    revision, code_hash, config = source_version()
    validate_config(config)
    key = dataset_key(config)
    identity = fingerprint({"config": config, "dataset_key": key, "code_sha256": code_hash})
    git_dir = ROOT / ".git"
    reserve(history(git_dir, revision), identity, key)
    backend = require_isolated_backend()

    # Verify readiness before consuming a reservation.
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    claim_dir = git_dir / "research-attempts"
    claim_dir.mkdir(mode=0o700, exist_ok=True)
    claim = claim_dir / identity
    claim.mkdir(mode=0o700)
    record = {"started": now(), "status": "running", "fingerprint": identity, "dataset_key": key,
              "data_sha256": None, "code_sha256": code_hash, "git_commit": revision,
              "config_sha256": fingerprint(config), "config": config,
              "python": platform.python_version(), "platform": platform.platform(),
              "worker_backend": backend.identity(),
              "budget": {"total_attempts": MAX_ATTEMPTS, "parallel_workers": MAX_WORKERS,
                         "seconds_per_attempt": WALL_SECONDS},
              "cross_validation": {"status": "blocked_pending_independent_engine",
                                   "details": "see README.md"}}
    write(claim / "claim.json", record)
    output = runs / identity
    output.mkdir(mode=0o700)
    write(output / "record.json", record)
    try:
        code = execute(config, synthetic_rows(config), output, record, backend)
    except Exception as exc:
        record.update({"status": "failed", "failure_reason": f"{type(exc).__name__}: {exc}",
                       "next_step": "stop and inspect the reservation before any new protocol"})
        code = 1
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    record.update({"finished": now(), "wall_s": time.monotonic() - started,
                   "controller_cpu_s": own.ru_utime + own.ru_stime,
                   "children_cpu_s": children.ru_utime + children.ru_stime,
                   "controller_max_rss_raw": own.ru_maxrss, "children_max_rss_raw": children.ru_maxrss,
                   "rss_unit": "bytes" if sys.platform == "darwin" else "KiB on Linux"})
    write(output / "record.json", record)
    print(json.dumps({"status": record["status"], "fingerprint": identity}))
    return code


def interrupted(signum, frame):
    raise KeyboardInterrupt


def main():
    if sys.argv[1:] == ["--help"]:
        print(__doc__ + "\nSeed and protocol are read from the committed hypothesis.json."
              "\nSet QUANT_RESEARCH_DOCKER=1 for the verified local Docker worker."
              "\n--verify-isolation runs only synthetic acceptance tasks without research reservations.")
        return 0
    if sys.argv[1:] == ["--verify-isolation"]:
        from verify_worker import verify

        try:
            with repository_lock(ROOT / ".git"):
                print(json.dumps(verify(require_isolated_backend()), indent=2))
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"STOP: {exc}", file=sys.stderr)
            return 2
        return 0
    if sys.argv[1:]:
        print("STOP: parameters must be preregistered in hypothesis.json", file=sys.stderr)
        return 2
    try:
        signal.signal(signal.SIGTERM, interrupted)
        with repository_lock(ROOT / ".git") as lock_fd:
            # Share the locked file description so a surviving controller still excludes a retry.
            command = [sys.executable, "-E", "-s", "-B", "-c",
                       "import sys, research; raise SystemExit(research.controller(int(sys.argv[1])))",
                       str(lock_fd)]
            return supervise(command, CLI_STARTED + WALL_SECONDS, cwd=ROOT, pass_fds=(lock_fd,))
    except (KeyboardInterrupt, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"STOP: {exc or 'interrupted'}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
