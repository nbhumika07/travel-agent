"""Background jobs for agent runs (planning, revisions, the assistant).

* A request that starts work gets a job id at once; the work runs in a small pool of
  worker threads (two at a time), so extra requests wait in the "queued" state instead of
  overloading the external APIs.
* Every event (agent status, trace step, result, error) is kept in order with an
  increasing id, in memory for live streaming and in SQLite for recovery: a browser that
  reconnects (EventSource sends Last-Event-ID) or polls (/api/jobs/<id>?after=N) gets
  exactly what it missed, even after the server restarted.
* A job can be cancelled; the agents stop at their next step.
* Jobs still running when the server stops are marked failed at the next start, with an
  error event, and can be retried from what was originally asked (stored with the job).

Statuses: queued, running, revising, waiting_input, completed, failed, cancelled.

Why not Celery or RQ: they need a separate broker (Redis) and worker process, which is a
lot to install for a student project that runs on one laptop. This keeps the useful
properties (bounded concurrency, persistent status, recovery, cancellation) with SQLite.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from utils.errors import AppError, ToolError
from utils.trace import Trace

logger = logging.getLogger("yatra.jobs")
KEEP_FINISHED_SECONDS = 60 * 60
TERMINAL = ("completed", "failed", "cancelled", "waiting_input")
MAX_WORKERS = 2


class JobCancelled(Exception):
    """Raised inside the agents when the traveller cancelled the job."""


class Job:
    def __init__(self, kind: str, store=None, job_id: str | None = None):
        self.id = job_id or uuid.uuid4().hex[:16]
        self.kind = kind
        self.status = "queued"
        self.created = time.time()
        self.finished: float | None = None
        self.events: list[dict] = []
        self.result: dict | None = None
        self.error: dict | None = None
        self.cancel_requested = False
        self._store = store
        self._cond = threading.Condition()

    def _set_status(self, status: str) -> None:
        self.status = status
        if self._store:
            self._store.update_job(self.id, status=status)

    def push(self, event: dict) -> None:
        with self._cond:
            event = {"id": len(self.events) + 1, **event}
            self.events.append(event)
            if event["type"] == "agent" and self.status in ("running", "revising"):
                status = "revising" if event.get("state") == "revising" else "running"
                if status != self.status:
                    self._set_status(status)
            self._cond.notify_all()
        if self._store:
            try:
                self._store.add_job_event(self.id, event["id"], event)
            except Exception:  # a failed write must not stop the agents
                logger.exception("could not store event %s of job %s", event["id"], self.id)

    def finish(self, *, result: dict | None = None, error: dict | None = None, cancelled: bool = False) -> None:
        with self._cond:
            self.result, self.error = result, error
            if cancelled:
                status = "cancelled"
            elif error is not None:
                status = "failed"
            elif result and result.get("needsInput") and not result.get("tripId"):
                status = "waiting_input"
            else:
                status = "completed"
            self.status = status
            self.finished = time.time()
        if self._store:
            self._store.update_job(self.id, status=status, result=result, error=error)
        if error is None and not cancelled:
            self.push({"type": "result", **(result or {})})
        else:
            self.push({"type": "error", **(error or {})})

    def events_after(self, after: int, wait: float = 0) -> list[dict]:
        """Events with id > after; waits up to `wait` seconds for new ones."""
        with self._cond:
            if wait and len(self.events) <= after and self.status not in TERMINAL:
                self._cond.wait(timeout=wait)
            return self.events[after:]

    def summary(self) -> dict:
        return {"id": self.id, "kind": self.kind, "status": self.status, "eventCount": len(self.events),
                "result": self.result, "error": self.error, "cancelRequested": self.cancel_requested}

    @classmethod
    def from_record(cls, record: dict) -> "Job":
        """A finished (or interrupted) job read back from the database."""
        job = cls(record["kind"], job_id=record["id"])
        job.status = record["status"]
        job.events = record["events"]
        job.result = record["result"]
        job.error = record["error"]
        job.cancel_requested = bool(record["cancel_requested"])
        job.finished = time.time()
        return job


class JobRunner:
    def __init__(self, store=None, synchronous: bool = False, max_workers: int = MAX_WORKERS, external=False):
        self.external = external
        self.store = store
        self.synchronous = synchronous  # tests: run the work before returning
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._pool = None if synchronous or external else ThreadPoolExecutor(max_workers=max_workers,
                                                                 thread_name_prefix="yatra-job")
        if store is not None and not external:
            interrupted = store.interrupt_unfinished_jobs()
            if interrupted:
                logger.warning("%d job(s) were interrupted by the last shutdown", interrupted)

    def start(self, kind: str, work: Callable[[Trace], dict], *, trip_id: str | None = None,
              payload: dict | None = None) -> Job:
        job = Job(kind, self.store)
        if self.store:
            self.store.create_job(job.id, kind, trip_id, payload or {})
        if self.external:
            return job
        with self._lock:
            self._prune()
            self._jobs[job.id] = job
        if self.synchronous:
            self._run(job, work)
        else:
            self._pool.submit(self._run, job, work)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None and self.store is not None:
            record = self.store.get_job(job_id)
            if record:
                job = Job.from_record(record)
        return job

    def payload(self, job_id: str) -> dict | None:
        record = self.store.get_job(job_id) if self.store else None
        return {"kind": record["kind"], "tripId": record["trip_id"], **(record["payload"] or {})} if record else None

    def cancel(self, job_id: str) -> Job | None:
        job = self.get(job_id)
        if job is None or job.status in TERMINAL:
            return job
        if self.external:
            job._store = self.store
        job.cancel_requested = True
        if self.store:
            self.store.update_job(job.id, cancel_requested=True)
        if job.status == "queued":
            job.finish(error={"code": "CANCELLED", "message": "Cancelled before it started."}, cancelled=True)
        return job

    @staticmethod
    def _run(job: Job, work: Callable[[Trace], dict]) -> None:
        if job.cancel_requested:
            return
        job._set_status("running")
        job.push({"type": "status", "status": "running"})

        def stop() -> None:
            if job.cancel_requested or (getattr(job,"external",False) and job._store.cancellation_requested(job.id)):
                raise JobCancelled()

        trace = Trace(job.push, check_cancel=stop)
        try:
            job.finish(result=work(trace))
        except JobCancelled:
            job.finish(error={"code": "CANCELLED", "message": "Cancelled. Nothing was saved."}, cancelled=True)
        except AppError as exc:
            job.finish(error={"code": exc.code, "message": exc.message})
        except ToolError as exc:
            logger.warning("job %s: data source failed: %s", job.id, exc)  # details stay in the log
            job.finish(error={"code": "SOURCE_UNAVAILABLE",
                              "message": "One of the travel data services isn't responding right now. "
                                         "Please try again in a minute."})
        except Exception:
            logger.exception("job %s failed", job.id)
            job.finish(error={"code": "INTERNAL",
                              "message": "Something went wrong while the agents were working. Please try again."})

    def _prune(self) -> None:
        cutoff = time.time() - KEEP_FINISHED_SECONDS
        for job_id in [j.id for j in self._jobs.values() if j.finished and j.finished < cutoff]:
            del self._jobs[job_id]
