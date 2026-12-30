"""Wall-clock supervision for trusted, non-escaping process groups."""
import errno
import os
import signal
import subprocess
import time

CLEANUP_SECONDS = 0.5


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except OSError as exc:
        if exc.errno != errno.ESRCH:
            raise


def supervise(command, deadline, **options):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("wall-clock budget expired before controller startup")
    child = subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL, **options)
    try:
        code = child.wait(timeout=max(0, deadline - time.monotonic()))
        if time.monotonic() >= deadline:
            raise TimeoutError("wall-clock budget expired")
        return code
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError("wall-clock budget expired; terminated controller process group") from exc
    finally:
        # Even a controller that already exited may have left members in its group.
        kill_group(child.pid)
        try:
            child.wait(timeout=CLEANUP_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("cannot confirm controller termination in cleanup grace") from exc
