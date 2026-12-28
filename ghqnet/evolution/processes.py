"""Interruptible worker pools shared by match and author subprocesses."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED, CancelledError
from itertools import islice
import os
import signal
import subprocess
import tempfile
import time


def parallel(jobs, worker, limit, stop, on_idle=None):
    # Submit replacements only after the caller has handled the previous results.
    # In particular, a failed turn must not immediately launch another paid call.
    pending = iter(jobs)
    with ThreadPoolExecutor(max_workers=limit) as pool:
        futures = set()
        try:
            while True:
                futures.update(pool.submit(worker, job) for job in islice(pending, limit - len(futures)))
                if not futures:
                    return
                done, futures = wait(futures, timeout=30 if on_idle else None, return_when=FIRST_COMPLETED)
                if not done and on_idle:
                    on_idle()
                for job in done:
                    yield job.result()
        except BaseException:
            stop.set()
            for job in futures:
                job.cancel()
            raise


def run(command, *, data, timeout, stop, **kwargs):
    """Keep long Codex/Docker processes cancellable even when running off the main thread."""
    if stop.is_set():
        raise CancelledError
    deadline = time.monotonic() + timeout
    # A large policy can exceed the stdin pipe buffer before the CLI starts reading.
    # A file keeps the entire prompt available across communicate() timeouts.
    with tempfile.TemporaryFile() as stdin:
        stdin.write(data)
        stdin.seek(0)
        with subprocess.Popen(command, stdin=stdin, start_new_session=True, **kwargs) as proc:
            try:
                while True:
                    if stop.is_set():
                        raise CancelledError
                    try:
                        out, err = proc.communicate(timeout=0.5)
                        return subprocess.CompletedProcess(command, proc.returncode, out, err)
                    except subprocess.TimeoutExpired:
                        if time.monotonic() >= deadline:
                            raise subprocess.TimeoutExpired(command, timeout) from None
            finally:
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
