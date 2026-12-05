"""
Tests for the book queue. run_job is a fake function, so no YouTube or ffmpeg is needed.
"""
import json
import threading
import time

import pytest

from audiobook_maker.jobqueue import DONE, FAILED, RUNNING, WAITING, JobQueue


def wait_until(condition, timeout=3.0):
    """The worker runs in another thread: wait (up to timeout) until condition() is true."""
    end = time.time() + timeout
    while time.time() < end:
        if condition():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting")


def book(title):
    return {"title": title, "author": "A", "parts": [{"url": "u", "chapters_text": "0:00 A\n1:00 B"}]}


class FakeRunner:
    """Pretends to build a book. Books whose title starts with 'bad' fail.
    If hold=True, each book waits until release() is called (to test 'while running')."""

    def __init__(self, hold=False):
        self.ran = []
        self.hold = hold
        self.started = threading.Event()
        self._go = threading.Event()

    def release(self):
        self._go.set()

    def __call__(self, job, log, progress):
        self.ran.append(job["title"])
        self.started.set()
        progress(0.5, "Step 1/4: downloading audio")
        log(f"working on {job['title']}")
        if self.hold:
            self._go.wait(3)
            self._go.clear()
        if job["title"].startswith("bad"):
            raise RuntimeError("YouTube said no")
        return f"/out/{job['title']}.m4b"


@pytest.fixture
def make_queue(tmp_path):
    """Create queues saved in a temporary folder; stop their workers after the test."""
    queues = []

    def make(runner=None, events=None, **kwargs):
        q = JobQueue(tmp_path / "queue.json", runner or FakeRunner(),
                     on_event=(events.append if events is not None else None), **kwargs)
        queues.append(q)
        return q

    yield make
    for q in queues:
        q.stop()


def statuses(q):
    return [(j["title"], j["status"]) for j in q.jobs()]


# ---------------------------------------------------------------------------

def test_jobs_run_in_order_and_finish(make_queue):
    runner = FakeRunner()
    q = make_queue(runner)
    q.add(book("one"))
    q.add(book("two"))
    q.start()
    wait_until(lambda: all(j["status"] == DONE for j in q.jobs()))
    assert runner.ran == ["one", "two"]
    assert q.jobs()[0]["output"] == "/out/one.m4b"


def test_a_failed_book_does_not_stop_the_queue(make_queue):
    q = make_queue()
    q.add(book("bad book"))
    q.add(book("good book"))
    q.start()
    wait_until(lambda: q.jobs()[1]["status"] == DONE)
    failed = q.jobs()[0]
    assert failed["status"] == FAILED
    assert "YouTube said no" in failed["error"]


def test_events_are_sent(make_queue):
    events = []
    q = make_queue(events=events)
    jid = q.add(book("one"))
    q.start()
    wait_until(lambda: any(e["type"] == "done" for e in events))
    types = [e["type"] for e in events]
    assert "changed" in types and "log" in types
    assert {"type": "progress", "id": jid, "progress": 0.5,
            "step": "Step 1/4: downloading audio"} in events
    assert {"type": "done", "id": jid, "output": "/out/one.m4b"} in events


def test_queue_is_saved_and_loaded_again(make_queue, tmp_path):
    q = make_queue()
    q.add(book("one"))
    q.add(book("two"))
    again = make_queue()  # a new queue object reading the same file = reopening the app
    assert statuses(again) == [("one", WAITING), ("two", WAITING)]


def test_old_queue_file_format_is_read(make_queue, tmp_path):
    # written by the first versions: display text as status, one link per book
    (tmp_path / "queue.json").write_text(json.dumps([
        {"id": "a", "title": "old done", "status": "Done", "url": "x", "chapters_text": "0:00 A"},
        {"id": "b", "title": "was running", "status": "Running 1/4 45%", "url": "y", "chapters_text": ""},
        {"id": "c", "title": "old failed", "status": "Failed", "parts": [{"url": "z", "chapters_text": ""}]},
    ]), encoding="utf-8")
    q = make_queue()
    assert statuses(q) == [("old done", DONE), ("was running", WAITING), ("old failed", FAILED)]
    assert q.jobs()[0]["parts"] == [{"url": "x", "chapters_text": "0:00 A"}]


def test_pause_lets_the_current_book_finish_then_stops(make_queue):
    runner = FakeRunner(hold=True)
    q = make_queue(runner)
    q.add(book("one"))
    q.add(book("two"))
    q.start()
    runner.started.wait(3)
    q.pause()
    runner.release()
    wait_until(lambda: q.jobs()[0]["status"] == DONE)
    time.sleep(0.1)
    assert q.jobs()[1]["status"] == WAITING  # did not start while paused
    q.resume()
    runner.release()
    wait_until(lambda: q.jobs()[1]["status"] == DONE)


def test_cannot_remove_the_running_book(make_queue):
    runner = FakeRunner(hold=True)
    q = make_queue(runner)
    jid = q.add(book("one"))
    q.start()
    runner.started.wait(3)
    assert q.get(jid)["status"] == RUNNING
    with pytest.raises(ValueError):
        q.remove(jid)
    runner.release()


def test_move_retry_and_clear(make_queue):
    q = make_queue()
    a = q.add(book("bad a"))
    q.add(book("b"))
    q.move(a, +1)
    assert [j["title"] for j in q.jobs()] == ["b", "bad a"]
    q.move(a, +1)  # already last: nothing happens
    q.start()
    wait_until(lambda: [j["status"] for j in q.jobs()] == [DONE, FAILED])
    q.clear_finished()
    assert [j["title"] for j in q.jobs()] == ["bad a"]
    q.retry_failed()
    wait_until(lambda: q.jobs()[0]["status"] == FAILED and q.jobs()[0].get("error"))


def test_missing_tools_pause_the_queue(make_queue):
    events = []
    runner = FakeRunner()
    q = make_queue(runner, events=events, check_tools=lambda: ["ffmpeg"])
    q.add(book("one"))
    q.start()
    wait_until(lambda: any(e["type"] == "tools_missing" for e in events))
    assert q.paused
    assert runner.ran == []
