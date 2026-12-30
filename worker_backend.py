"""Local offline candidate execution with a pinned image and container watchdog."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from threading import Event
import time
from uuid import uuid4

IMAGE = "docker.io/library/python@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d"
DOCKER_DESKTOP = Path("/Applications/Docker.app/Contents/Resources/bin/docker")
LABEL = "org.quant-research.worker"
MAX_WORKERS = 2
DOCKER_TIMEOUT = 5
WORKER_SECONDS = 60

CANDIDATE = """
import json
import sys
import types

payload = json.load(sys.stdin)
for name in ("model", "candidate"):
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(compile(payload["source"][name], f"<{name}>", "exec"), module.__dict__)
print(json.dumps(sys.modules["candidate"].score(
    payload["development"], payload["config"], payload["window"]), allow_nan=False))
"""

BOUNDARY_PROBE = """
import errno
import json
import os
from pathlib import Path
import socket
import sys

assert os.getuid() == 65534
status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
assert status["NoNewPrivs"].strip() == "1" and status["Seccomp"].strip() == "2"
assert int(status["CapEff"].strip(), 16) == 0
for fd in (0, 1, 2):
    assert not os.readlink(f"/proc/self/fd/{fd}").startswith("socket:")
assert not Path("/var/run/docker.sock").exists()
try:
    Path("/isolation-write-test").write_text("test")
except OSError as exc:
    assert exc.errno == errno.EROFS, exc
else:
    raise AssertionError("root filesystem is writable")
assert Path("/etc/hostname").read_text().strip()
protected = json.load(sys.stdin)["protected"]
try:
    Path(protected).read_bytes()
except (FileNotFoundError, PermissionError):
    pass
else:
    raise AssertionError("protected host file was readable")
denials = {}
for label, family, kind in (
    ("DNS UDP", socket.AF_INET, socket.SOCK_DGRAM),
    ("IPv4 TCP including loopback", socket.AF_INET, socket.SOCK_STREAM),
    ("IPv6 TCP including loopback", socket.AF_INET6, socket.SOCK_STREAM),
    ("Unix sockets", socket.AF_UNIX, socket.SOCK_STREAM),
):
    try:
        with socket.socket(family, kind):
            raise AssertionError(f"socket creation unexpectedly permitted: {label}")
    except OSError as exc:
        assert exc.errno in (errno.EPERM, errno.EACCES), (label, exc)
        denials[label] = exc.errno
print(json.dumps({"host_file_denied": True, "network_denials": denials,
                  "read_only_root": True, "non_root": True}), flush=True)
"""


class DockerBackend:
    def __init__(self, root, deadline=None, image_ref=IMAGE):
        self.root = root
        self.deadline = deadline
        socket = (Path.home() / ".docker/run/docker.sock" if DOCKER_DESKTOP.is_file()
                  else Path("/var/run/docker.sock"))
        docker = str(DOCKER_DESKTOP) if DOCKER_DESKTOP.is_file() else shutil.which("docker")
        if not docker or not socket.exists() or not stat.S_ISSOCK(socket.stat().st_mode):
            raise ValueError("no verified local Docker socket")
        self.cli = [docker, "--host", f"unix://{socket}"]
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("DOCKER_")}
        self.repository = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()
        self.profile = root / "worker-seccomp.json"
        self.source = {name: (root / f"{name}.py").read_text() for name in ("model", "candidate")}
        self.image_ref = image_ref
        self.image = self.docker("image", "inspect", "--format", "{{.Id}}", image_ref).stdout.strip()
        if not self.image.startswith("sha256:"):
            raise ValueError("offline Docker image is unavailable")
        if self.containers():
            raise ValueError("worker containers from a previous controller still exist")

    def docker(self, *args, timeout=DOCKER_TIMEOUT, **kwargs):
        return subprocess.run([*self.cli, *args], capture_output=True, text=True,
                              env=self.env, timeout=timeout, check=True, **kwargs)

    def containers(self, name=None):
        filters = ["--filter", f"label={LABEL}={self.repository}"]
        if name is not None:
            filters.extend(("--filter", f"name=^/{name}$"))
        return self.docker("ps", "-aq", *filters).stdout.split()

    def remaining(self, seconds):
        if self.deadline is None:
            return seconds
        # Leave time for host-side removal before the outer supervisor deadline.
        remaining = min(seconds, self.deadline - time.monotonic() - 2 * DOCKER_TIMEOUT)
        if remaining <= 0:
            raise TimeoutError("controller deadline reached before starting isolated work")
        return remaining

    def task(self, program, payload, seconds=WORKER_SECONDS, event=lambda *args: None,
             expected_status=0):
        name = f"quant-worker-{uuid4().hex}"
        event("slot_acquired", name)
        try:
            duration = self.remaining(seconds)
            self.docker("create", "--name", name, "--label", f"{LABEL}={self.repository}",
                        "--rm", "-i", "--pull", "never", "--network", "none", "--read-only",
                        "--user", "65534:65534", "--cap-drop", "ALL", "--pids-limit", "32",
                        "--memory", "128m", "--cpus", "1", "--security-opt", "no-new-privileges",
                        "--security-opt", f"seccomp={self.profile}", "--log-driver", "local",
                        "--log-opt", "max-size=1m", "--log-opt", "max-file=1",
                        "--log-opt", "compress=false",
                        self.image, "/usr/bin/timeout", "--foreground", "--signal=KILL",
                        f"{duration:.3f}", "python", "-I", "-B", "-c", program)
            self.remaining(duration)
            event("start_requested", name)
            try:
                result = self.docker("start", "-ai", name, input=json.dumps(payload),
                                     timeout=duration + 2 * DOCKER_TIMEOUT)
            except subprocess.CalledProcessError as exc:
                if exc.returncode != expected_status:
                    raise ValueError(f"isolated worker exited {exc.returncode}: {exc.stderr.strip()}") from exc
                result = exc
            if result.returncode != expected_status:
                raise ValueError(f"isolated worker unexpectedly exited {result.returncode}")
            event("timed_out" if expected_status else "exited", name)
            return json.loads(result.stdout)
        finally:
            remaining = self.containers(name)
            if remaining:
                try:
                    self.docker("rm", "-f", *remaining)
                except subprocess.CalledProcessError:
                    if self.containers(name):
                        raise
            if self.containers(name):
                raise RuntimeError(f"cannot confirm cleanup of {name}")
            event("removed", name)

    def probe(self, protected):
        result = self.task(BOUNDARY_PROBE, {"protected": str(protected)}, seconds=5)
        if result.get("host_file_denied") is not True or len(result.get("network_denials", {})) != 4:
            raise ValueError("worker boundary probe did not pass")
        return result

    def batch(self, tasks):
        stopped = Event()

        def run(task):
            if stopped.is_set():
                raise RuntimeError("worker batch stopped after a previous failure")
            try:
                return self.task(*task)
            except Exception:
                stopped.set()
                raise

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            pending = [executor.submit(run, task) for task in tasks]
            return [task.result() for task in pending]

    def __call__(self, config, development):
        if not 1 <= len(config["windows"]) <= MAX_WORKERS:
            raise ValueError("invalid candidate count")
        return self.batch((CANDIDATE, {"source": self.source, "development": development,
                                      "config": config, "window": window})
                          for window in config["windows"])

    def identity(self):
        return {"image": self.image_ref, "local_image": self.image,
                "seccomp_sha256": hashlib.sha256(self.profile.read_bytes()).hexdigest()}
