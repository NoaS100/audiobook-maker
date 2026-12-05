"""
Tests for the web API. TestClient sends HTTP requests straight to the app, in the same
process, so no real server or browser is needed.

The queue's worker is not started here (TestClient is used without "with"), so jobs
stay "waiting" and the tests can look at the queue without anything being built.
"""
import pytest
from fastapi.testclient import TestClient

from audiobook_maker.jobqueue import JobQueue
from audiobook_maker.server import create_app


def book(title="Dune", **extra):
    return {"title": title, "author": "Frank Herbert", "out_dir": "/books",
            "parts": [{"url": "https://youtu.be/x", "chapters_text": "0:00 Opening\n1:00 Chapter 1"}],
            **extra}


@pytest.fixture
def jq(tmp_path):
    return JobQueue(tmp_path / "queue.json", run_job=lambda job, log, progress: "/out.m4b")


@pytest.fixture
def client(jq):
    return TestClient(create_app(jq))


def test_empty_queue(client):
    r = client.get("/api/jobs")
    assert r.status_code == 200
    assert r.json() == {"jobs": [], "paused": False, "running_id": None}


def test_add_job_then_list_it(client):
    r = client.post("/api/jobs", json=book())
    assert r.status_code == 201
    job_id = r.json()["id"]

    jobs = client.get("/api/jobs").json()["jobs"]
    assert [j["id"] for j in jobs] == [job_id]
    assert jobs[0]["title"] == "Dune"
    assert jobs[0]["status"] == "waiting"
    assert jobs[0]["genre"] == "Audiobook"     # default filled in by the server
    assert jobs[0]["fast_build"] is True


def test_get_one_job(client):
    job_id = client.post("/api/jobs", json=book()).json()["id"]
    assert client.get(f"/api/jobs/{job_id}").json()["title"] == "Dune"
    assert client.get("/api/jobs/nope").status_code == 404


def test_missing_title_is_rejected(client):
    r = client.post("/api/jobs", json=book(title="   "))
    assert r.status_code == 422


def test_bad_timestamps_are_rejected_with_a_readable_message(client):
    bad = book(parts=[{"url": "https://youtu.be/x", "chapters_text": "1:00 B\n0:30 A"}])
    r = client.post("/api/jobs", json=bad)
    assert r.status_code == 422
    assert r.json()["detail"]                   # list of messages for the user
    assert client.get("/api/jobs").json()["jobs"] == []


def test_delete_job(client):
    job_id = client.post("/api/jobs", json=book()).json()["id"]
    assert client.delete(f"/api/jobs/{job_id}").status_code == 204
    assert client.get("/api/jobs").json()["jobs"] == []
    assert client.delete(f"/api/jobs/{job_id}").status_code == 404


def test_cannot_delete_running_job(client, jq):
    job_id = client.post("/api/jobs", json=book()).json()["id"]
    jq._claim_next()                            # pretend the worker picked it up
    assert client.delete(f"/api/jobs/{job_id}").status_code == 409


def test_move_job(client):
    a = client.post("/api/jobs", json=book("A")).json()["id"]
    b = client.post("/api/jobs", json=book("B")).json()["id"]
    assert client.post(f"/api/jobs/{b}/move", json={"delta": -1}).status_code == 200
    assert [j["id"] for j in client.get("/api/jobs").json()["jobs"]] == [b, a]


def test_pause_and_resume(client):
    assert client.post("/api/queue/pause").json()["paused"] is True
    assert client.get("/api/jobs").json()["paused"] is True
    assert client.post("/api/queue/resume").json()["paused"] is False


def test_retry_failed_and_clear_finished(client, jq):
    a = client.post("/api/jobs", json=book("A")).json()["id"]
    b = client.post("/api/jobs", json=book("B")).json()["id"]
    with jq._lock:                              # pretend A failed and B finished
        jq._find(a)["status"] = "failed"
        jq._find(b)["status"] = "done"

    client.post("/api/queue/retry-failed")
    assert client.get(f"/api/jobs/{a}").json()["status"] == "waiting"

    client.post("/api/queue/clear-finished")
    assert [j["id"] for j in client.get("/api/jobs").json()["jobs"]] == [a]
