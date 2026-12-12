"""The process's one model worker: every forward pass of a served model (stock bge-m3, the world encoder, bge-small)
runs on one thread, a served question's work before any background preparation's.

Two threads in torch at once each take the whole intra-op pool: on a 4-vCPU instance a background table preparation's
encoding beside a question's ran eight threads on four cores, and the world encoder read 390 texts in 104 s where it
reads 375 in 13.4 s alone (the hospital workbook, 2026-12-05). A lock around the forward pass serialized them, but in
arrival order: a question's six texts waited 49.6 s behind an upload's encoding (2026-12-04). Here each job is a call a
caller cut to one batch's size or so; the worker takes the waiting job of the highest priority, oldest first, so a
question's job waits for at most the batch running when it arrives.

Priority is the caller's context (``background``): a served request's own work is QUESTION; a preparation that runs
in the background after a sync, or beside a question's first steps, is BACKGROUND. A job runs in a copy of its
caller's context, so the spans and counts it records reach the caller's [timing] line. A job submitted from the worker
itself runs at once (a model call inside another).
"""
from __future__ import annotations

import contextvars
import heapq
import itertools
import os
import threading
from contextlib import contextmanager
from pathlib import Path

QUESTION, BACKGROUND = 0, 1
_PRIORITY: contextvars.ContextVar[int] = contextvars.ContextVar("model_priority", default=QUESTION)


@contextmanager
def background():
    """Run the block's model work at BACKGROUND priority."""
    token = _PRIORITY.set(BACKGROUND)
    try:
        yield
    finally:
        _PRIORITY.reset(token)


def priority() -> int:
    """The priority the caller's model work runs at."""
    return _PRIORITY.get()


def cpu_threads(cgroup: Path = Path("/sys/fs/cgroup")) -> int:
    """The threads the process's model work runs on: PREREASONER_THREADS when set, else its cgroup's CPU quota where
    one is set (a container's --cpus), else the CPU count. The quota is cgroup v2's cpu.max or cgroup v1's
    cpu.cfs_quota_us over cpu.cfs_period_us. On Cloud Run the deploy states the instance's vCPUs (infra/main.tf
    local.engine_sizes): its second generation has v1 only, whose quota understates them (417100 over 100000 on 4 vCPU,
    645200 on 8, where 8 threads encode 689 tokens a second and 6 encode 556), and shows more CPUs than them
    (os.cpu_count() 9 on 8 vCPU, 5 or 6 on 4) (2026-12-12)."""
    stated = os.environ.get("PREREASONER_THREADS")
    if stated:
        return max(1, int(stated))
    for read in (lambda: (cgroup / "cpu.max").read_text(encoding="utf-8").split()[:2],
                 lambda: [(cgroup / "cpu" / name).read_text(encoding="utf-8").strip()
                          for name in ("cpu.cfs_quota_us", "cpu.cfs_period_us")]):
        try:
            quota, period = read()
            if quota not in ("max", "-1") and int(period) > 0:
                return max(1, int(quota) // int(period))
        except (OSError, ValueError):
            continue
    return max(1, os.cpu_count() or 1)


class Job:
    """One call on the worker: its result, or the error it raised, once done."""

    __slots__ = ("fn", "context", "priority", "done", "result", "error")

    def __init__(self, fn, context, at: int):
        self.fn, self.context, self.priority = fn, context, at
        self.done = threading.Event()
        self.result = None
        self.error: BaseException | None = None

    def wait(self):
        self.done.wait()
        if self.error is not None:
            raise self.error
        return self.result


class ModelWorker:
    """One thread, a heap of waiting jobs by (priority, arrival)."""

    def __init__(self):
        self._heap: list[tuple[int, int, Job]] = []
        self._order = itertools.count()
        self._ready = threading.Condition()
        self._thread: threading.Thread | None = None

    def submit(self, fn, at: int | None = None) -> Job:
        """Queue ``fn()`` at ``at`` (default: the caller's priority) and return its job."""
        job = Job(fn, contextvars.copy_context(), priority() if at is None else at)
        if threading.current_thread() is self._thread:
            self._execute(job)
            return job
        with self._ready:
            heapq.heappush(self._heap, (job.priority, next(self._order), job))
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="model-worker", daemon=True)
                self._thread.start()
            self._ready.notify()
        return job

    def raise_to(self, job: Job, at: int) -> None:
        """Run a waiting job at ``at`` if that is sooner than its own (a question waiting on texts a background job
        is to encode); a job already running or done is left as it is."""
        with self._ready:
            if at < job.priority and not job.done.is_set():
                job.priority = at
                heapq.heappush(self._heap, (at, next(self._order), job))
                self._ready.notify()

    def run(self, fn, at: int | None = None):
        """``fn()`` on the worker, waited for."""
        return self.submit(fn, at).wait()

    def _execute(self, job: Job) -> None:
        try:
            job.result = job.context.run(job.fn)
        except BaseException as error:              # noqa: BLE001 - handed to the waiting caller
            job.error = error
        finally:
            job.done.set()

    def _loop(self) -> None:
        # torch's thread count is the process's, set by its entry point (engine/server.py main: the instance's quota;
        # an evaluator: its --threads); the worker never changes it. It did on 2026-12-11, and the keep gate's three
        # set processes each took the build machine's 32 CPUs: ten times slower.
        while True:
            with self._ready:
                while True:
                    while self._heap and (self._heap[0][2].done.is_set() or self._heap[0][2].priority != self._heap[0][0]):
                        heapq.heappop(self._heap)     # a job run already, or queued again at a sooner priority
                    if self._heap:
                        job = heapq.heappop(self._heap)[2]
                        job.priority = -1             # running: no later entry of it is taken
                        break
                    self._ready.wait()
            self._execute(job)


_WORKER = ModelWorker()


def worker() -> ModelWorker:
    """The process's one model worker."""
    return _WORKER


__all__ = ["BACKGROUND", "QUESTION", "Job", "ModelWorker", "background", "cpu_threads", "priority", "worker"]
