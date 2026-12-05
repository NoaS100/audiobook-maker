"""
The book queue: a list of jobs saved to queue.json, and a background worker that
builds them one after another.

The queue knows nothing about windows or web pages. Whoever uses it (the tkinter
window today, the web server later) passes an on_event function and gets told what
happened. on_event is called from the worker thread, so it must be quick and
thread-safe (e.g. put the event on a queue.Queue).

Events (dicts, always with a "type"):
    {"type": "changed"}                                  the list or a job changed: re-read jobs()
    {"type": "progress", "id", "progress", "step"}       a running job moved forward
    {"type": "log", "message"}                           a line for the log
    {"type": "done", "id", "output"}                     a job finished, output = path of the M4B
    {"type": "failed", "id", "error"}                    a job failed
    {"type": "idle"}                                     nothing left to do (or paused)
    {"type": "tools_missing", "missing": [...]}          yt-dlp/ffmpeg not found; the queue pauses
"""
import json
import threading
import uuid
from pathlib import Path

from .builder import job_parts

WAITING, RUNNING, DONE, FAILED = "waiting", "running", "done", "failed"

# Fields that describe the run, not the book. Cleared when a job is queued again.
RUN_FIELDS = ("progress", "step", "error", "output")


class JobQueue:
    def __init__(self, path, run_job, on_event=None, check_tools=None):
        """
        path         where the queue is saved (queue.json)
        run_job      function(job, log, progress) -> output path. Raises on failure.
        on_event     function(event_dict), called from the worker thread
        check_tools  function() -> list of missing program names (checked before each job)
        """
        self.path = Path(path)
        self.run_job = run_job
        self.on_event = on_event or (lambda event: None)
        self.check_tools = check_tools or (lambda: [])
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._jobs = []
        self._paused = False
        self._running_id = None
        self._stopping = False
        self._thread = None
        self._load()

    # ------------------------------------------------------------------ reading

    def jobs(self):
        """A copy of all jobs, in order. Safe to use from any thread."""
        with self._lock:
            return [dict(j) for j in self._jobs]

    def get(self, job_id):
        with self._lock:
            j = self._find(job_id)
            return dict(j) if j else None

    @property
    def paused(self):
        return self._paused

    @property
    def running_id(self):
        return self._running_id

    def waiting_count(self):
        with self._lock:
            return sum(j["status"] == WAITING for j in self._jobs)

    # ------------------------------------------------------------------ changing

    def add(self, job):
        """Add a book to the end of the queue. Returns the new job's id."""
        job = {k: v for k, v in job.items() if k not in RUN_FIELDS}
        job.update(id=uuid.uuid4().hex[:8], status=WAITING)
        with self._lock:
            self._jobs.append(job)
        self._changed()
        self._wake.set()
        return job["id"]

    def remove(self, job_id):
        """Remove a job. Raises ValueError if it is running right now. Returns the removed job."""
        with self._lock:
            j = self._find(job_id)
            if j is None:
                raise KeyError(job_id)
            if job_id == self._running_id:
                raise ValueError("This book is being processed right now.")
            self._jobs.remove(j)
        self._changed()
        return j

    def move(self, job_id, delta):
        """Move a job up (delta=-1) or down (delta=+1)."""
        with self._lock:
            j = self._find(job_id)
            if j is None:
                raise KeyError(job_id)
            i = self._jobs.index(j)
            k = i + delta
            if not 0 <= k < len(self._jobs):
                return
            self._jobs[i], self._jobs[k] = self._jobs[k], self._jobs[i]
        self._changed()

    def retry_failed(self):
        with self._lock:
            for j in self._jobs:
                if j["status"] == FAILED:
                    self._reset(j)
        self._changed()
        self._wake.set()

    def clear_finished(self):
        with self._lock:
            self._jobs = [j for j in self._jobs if j["status"] != DONE]
        self._changed()

    def pause(self):
        """The running job finishes; the next one does not start."""
        self._paused = True
        self._emit({"type": "changed"})
        if not self._running_id:
            self._emit({"type": "idle"})

    def resume(self):
        self._paused = False
        self._emit({"type": "changed"})
        self._wake.set()

    # ------------------------------------------------------------------ worker

    def start(self):
        """Start the background worker (once)."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._work, name="job-queue", daemon=True)
            self._thread.start()

    def stop(self, timeout=5):
        """Stop the worker after the current job (used by tests and on shutdown)."""
        self._stopping = True
        self._wake.set()
        if self._thread:
            self._thread.join(timeout)
            self._thread = None

    def _claim_next(self):
        """Find the first waiting job and mark it running, in one step under the lock,
        so it cannot be removed in between."""
        with self._lock:
            for j in self._jobs:
                if j["status"] == WAITING:
                    self._running_id = j["id"]
                    j.update(status=RUNNING, progress=0.0, step="Starting")
                    return j
        return None

    def _work(self):
        while not self._stopping:
            if self._paused or not self.waiting_count():
                self._emit({"type": "idle"})
                self._wake.wait()
                self._wake.clear()
                continue

            missing = self.check_tools()
            if missing:
                self._paused = True
                self._emit({"type": "tools_missing", "missing": missing})
                continue

            job = self._claim_next()
            if job is None:
                continue
            jid = job["id"]
            with self._lock:
                snapshot = dict(job)
            self._changed()
            self._log("=" * 50)
            self._log(f"Starting: {job['title']}")

            def progress(fraction, step, jid=jid):
                with self._lock:
                    j = self._find(jid)
                    if j:
                        j.update(progress=fraction, step=step)
                self._emit({"type": "progress", "id": jid, "progress": fraction, "step": step})

            try:
                output = self.run_job(snapshot, self._log, progress)
            except Exception as e:  # any failure of one book must not stop the queue
                with self._lock:
                    job.update(status=FAILED, error=str(e), progress=None)
                self._log(f"✖ Failed: {job['title']}\n{e}")
                self._emit({"type": "failed", "id": jid, "error": str(e)})
            else:
                with self._lock:
                    job.update(status=DONE, output=str(output), progress=1.0, step="Done")
                self._log(f"✔ Created: {output}")
                self._emit({"type": "done", "id": jid, "output": str(output)})
            finally:
                self._running_id = None
                self._changed()

    # ------------------------------------------------------------------ helpers

    def _find(self, job_id):
        for j in self._jobs:
            if j["id"] == job_id:
                return j
        return None

    @staticmethod
    def _reset(job):
        job["status"] = WAITING
        for f in RUN_FIELDS:
            job.pop(f, None)

    def _emit(self, event):
        try:
            self.on_event(event)
        except Exception:
            pass  # a broken listener must not kill the worker

    def _log(self, message):
        self._emit({"type": "log", "message": message})

    def _changed(self):
        self.save()
        self._emit({"type": "changed"})

    def save(self):
        with self._lock:
            data = [dict(j) for j in self._jobs]
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)  # write-then-rename: a crash never leaves a half-written queue

    def _load(self):
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for j in data:
            j["status"] = normalize_status(j.get("status"))
            if j["status"] == RUNNING:  # the app was closed mid-job: start it again
                self._reset(j)
            j["parts"] = job_parts(j)
            j.pop("url", None)
            j.pop("chapters_text", None)
            j.setdefault("id", uuid.uuid4().hex[:8])
            self._jobs.append(j)


def normalize_status(status):
    """Read statuses written by older versions ("Waiting", "Running 1/4 45%", "Done", "Failed")."""
    s = (status or WAITING).split()[0].lower()
    return s if s in (WAITING, RUNNING, DONE, FAILED) else WAITING
