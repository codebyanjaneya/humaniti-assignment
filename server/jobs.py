"""Bounded background review jobs (in memory). Recordings are deleted as soon as transcription ends,
on success or failure. Transcripts and reports live in memory only, and expire after a TTL."""
from __future__ import annotations

import logging
import os
import shutil
import threading
import traceback
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

log = logging.getLogger("review")
ACTIVE = ("queued", "transcribing", "assessing")


class Busy(Exception):
    pass


class Job:
    def __init__(self, job_id: str, workdir: Path, recording: Path, transcriber: str = "whisper"):
        self.id, self.workdir, self.recording, self.transcriber = job_id, workdir, recording, transcriber
        self.state = "queued"
        self.created = self.updated = time.time()
        self.stage_started: dict[str, float] = {}
        self.stage_seconds: dict[str, float] = {}
        self.report: dict | None = None
        self.error: dict | None = None
        self.transcript: dict | None = None     # kept in memory only so scoring can be retried without re-upload

    def public(self) -> dict:
        now = time.time()
        d = {"id": self.id, "state": self.state, "elapsed_s": round((self.updated if self.state not in ACTIVE else now) - self.created, 1),
             "stage_seconds": {k: round(v, 1) for k, v in self.stage_seconds.items()},
             "transcriber": self.transcriber}
        if self.transcript is not None:
            d["transcription"] = {k: self.transcript.get(k) for k in ("provider", "model", "device")}
            d["transcription"]["provider"] = d["transcription"]["provider"] or "local"
        if self.state in ACTIVE and self.state in self.stage_started:
            d["stage_seconds"][self.state] = round(now - self.stage_started[self.state], 1)
        if self.state == "done":
            d["report"] = self.report
        if self.state == "error":
            d["error"] = self.error
            d["can_retry"] = bool(self.error and self.error.get("retryable") and self.transcript is not None)
        return d


class JobManager:
    def __init__(self, transcribe_fn: Callable[[Path, str], dict], evaluate_fn: Callable[[dict], dict],
                 upload_root: Path, workers: int = 1, max_waiting: int = 2, ttl_s: float = 1800.0):
        self._transcribe, self._evaluate = transcribe_fn, evaluate_fn
        self.root = upload_root
        self.root.mkdir(parents=True, exist_ok=True)
        for stale in self.root.iterdir():          # leftovers from a crashed process
            shutil.rmtree(stale, ignore_errors=True)
        self.capacity = workers + max_waiting
        self.ttl = ttl_s
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="review")
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    # -- lifecycle ---------------------------------------------------------------
    def new_workdir(self) -> tuple[str, Path]:
        job_id = uuid.uuid4().hex
        d = self.root / job_id
        d.mkdir()
        return job_id, d

    def submit(self, job_id: str, workdir: Path, recording: Path, transcriber: str = "whisper") -> Job:
        with self._lock:
            self._purge()
            if sum(1 for j in self._jobs.values() if j.state in ACTIVE) >= self.capacity:
                shutil.rmtree(workdir, ignore_errors=True)
                raise Busy()
            job = Job(job_id, workdir, recording, transcriber)
            self._jobs[job_id] = job
        self._pool.submit(self._run, job)
        return job

    def retry(self, job_id: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.state != "error" or not job.public().get("can_retry"):
                return None
            if sum(1 for j in self._jobs.values() if j.state in ACTIVE) >= self.capacity:
                raise Busy()
            job.state, job.error, job.updated = "queued", None, time.time()
        self._pool.submit(self._run, job)
        return job

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            self._purge()
            return self._jobs.get(job_id)

    def _purge(self) -> None:
        cutoff = time.time() - self.ttl
        for jid in [k for k, j in self._jobs.items() if j.state not in ACTIVE and j.updated < cutoff]:
            del self._jobs[jid]

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        shutil.rmtree(self.root, ignore_errors=True)

    # -- worker --------------------------------------------------------------------
    def _set(self, job: Job, state: str) -> None:
        with self._lock:
            if job.state in job.stage_started and job.state in ACTIVE:
                job.stage_seconds[job.state] = time.time() - job.stage_started[job.state]
            job.state, job.updated = state, time.time()
            if state in ACTIVE:
                job.stage_started[state] = time.time()

    def _fail(self, job: Job, err: dict) -> None:
        with self._lock:
            if job.state in job.stage_started and job.state in ACTIVE:
                job.stage_seconds[job.state] = time.time() - job.stage_started[job.state]
            job.error, job.state, job.updated = err, "error", time.time()

    def _run(self, job: Job) -> None:
        from transcribe import TranscriptionError   # imported lazily: app/ is put on sys.path by server.main
        from evaluate import ReviewError
        try:
            if job.transcript is None:
                self._set(job, "transcribing")
                try:
                    job.transcript = self._transcribe(job.recording, job.transcriber)
                except TranscriptionError as e:
                    kind = "service" if e.retryable or e.code.startswith("transcriber_") else "input"
                    return self._fail(job, {**e.to_dict()["error"], "kind": kind})
                finally:
                    shutil.rmtree(job.workdir, ignore_errors=True)    # recording deleted, success or failure
            self._set(job, "assessing")
            try:
                report = self._evaluate(job.transcript)
            except ReviewError as e:
                kind = "input" if e.code in ("insufficient_transcript",) else "scoring"
                return self._fail(job, {**e.to_dict()["error"], "kind": kind})
            with self._lock:
                job.stage_seconds["assessing"] = time.time() - job.stage_started["assessing"]
                job.report, job.state, job.updated = report, "done", time.time()
        except Exception as e:  # unexpected: never expose details or content to the user
            # Log the exception CLASS and where it happened, never its message (which could contain content).
            where = " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno}" for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
            log.error("review job failed: %s at %s", type(e).__name__, where)
            self._fail(job, {"code": "internal_error", "kind": "server", "retryable": False,
                             "message": f"Something went wrong on the server ({type(e).__name__}). Please try again later."})
        finally:
            shutil.rmtree(job.workdir, ignore_errors=True)
