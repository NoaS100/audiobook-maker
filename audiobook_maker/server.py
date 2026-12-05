"""
The web API: the same book queue as the window, but reachable over HTTP, so a web page
(the React frontend, later) can use it.

Run it:
    python -m audiobook_maker.server
Then open http://127.0.0.1:8000/docs to see every endpoint and try it from the browser.

Endpoints (all JSON):
    GET    /api/jobs                   the queue: {"jobs": [...], "paused", "running_id"}
    POST   /api/jobs                   add a book             -> 201 {"id"}
    GET    /api/jobs/{id}              one book               -> 404 if not found
    DELETE /api/jobs/{id}              remove a book          -> 204, 404, or 409 while it runs
    POST   /api/jobs/{id}/move         {"delta": -1 or 1}     move up or down
    POST   /api/queue/pause            finish the current book, then stop
    POST   /api/queue/resume
    POST   /api/queue/retry-failed
    POST   /api/queue/clear-finished

Use either the window or the server, not both at the same time: they share queue.json
and each one would build the books on its own.
"""
import json
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, field_validator

from .builder import check_parts, make_audiobook
from .jobqueue import JobQueue
from .process import check_tools
from .youtube import COOKIES

HERE = Path(__file__).resolve().parent.parent
QUEUE_FILE = HERE / "queue.json"
SETTINGS_FILE = HERE / "settings.json"


# ---------------------------------------------------------------------- request bodies
# Pydantic models describe the JSON we expect. FastAPI checks every request against
# them: missing fields, wrong types and failed validators become a 422 response
# automatically, before our code runs. Fields with a value are optional.

class Part(BaseModel):
    url: str
    chapters_text: str = ""


class NewJob(BaseModel):
    title: str
    author: str = ""
    comment: str = ""
    genre: str = "Audiobook"
    cover: str = ""
    out_dir: str = str(Path.home() / "Downloads")
    bitrate: str = "128k"
    parts: list[Part]
    square_cover: bool = False
    keep_source: bool = False
    fast_build: bool = True

    @field_validator("title")
    @classmethod
    def title_not_empty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Book title is required.")
        return value


class Move(BaseModel):
    delta: int


# ---------------------------------------------------------------------- the app

def create_app(job_queue):
    """
    Build the FastAPI app around a JobQueue. The queue is passed in (instead of created
    here) so tests can give it a queue with a fake run_job and a temporary file.
    """

    @asynccontextmanager
    async def lifespan(app):
        job_queue.start()          # runs when the server starts
        yield
        job_queue.stop()           # runs when the server shuts down (Ctrl+C)

    app = FastAPI(title="Audiobook Maker", lifespan=lifespan)

    def queue_state():
        return {"jobs": job_queue.jobs(), "paused": job_queue.paused,
                "running_id": job_queue.running_id}

    def get_or_404(job_id):
        job = job_queue.get(job_id)
        if job is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such book in the queue.")
        return job

    # --- jobs ---------------------------------------------------------------

    @app.get("/api/jobs")
    def list_jobs():
        return queue_state()

    @app.post("/api/jobs", status_code=status.HTTP_201_CREATED)
    def add_job(new_job: NewJob):
        job = new_job.model_dump()          # Pydantic object -> plain dict, like the window builds
        errors = check_parts(job["parts"])
        if errors:
            raise HTTPException(422, errors)
        return {"id": job_queue.add(job)}

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        return get_or_404(job_id)

    @app.delete("/api/jobs/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_job(job_id: str):
        try:
            job_queue.remove(job_id)
        except KeyError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such book in the queue.")
        except ValueError as e:             # the book is being built right now
            raise HTTPException(status.HTTP_409_CONFLICT, str(e))

    @app.post("/api/jobs/{job_id}/move")
    def move_job(job_id: str, move: Move):
        try:
            job_queue.move(job_id, move.delta)
        except KeyError:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such book in the queue.")
        return queue_state()

    # --- the whole queue ----------------------------------------------------

    @app.post("/api/queue/pause")
    def pause():
        job_queue.pause()
        return queue_state()

    @app.post("/api/queue/resume")
    def resume():
        job_queue.resume()
        return queue_state()

    @app.post("/api/queue/retry-failed")
    def retry_failed():
        job_queue.retry_failed()
        return queue_state()

    @app.post("/api/queue/clear-finished")
    def clear_finished():
        job_queue.clear_finished()
        return queue_state()

    return app


def print_event(event):
    """Show the queue's log lines and failures in the terminal the server runs in."""
    if event["type"] == "log":
        print(event["message"], flush=True)
    elif event["type"] == "failed":
        print(f"FAILED: {event['error']}", flush=True)


def main(host="127.0.0.1", port=8000):
    import uvicorn

    # Use the YouTube login chosen in the window, so downloads work the same way.
    if SETTINGS_FILE.exists():
        settings = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        COOKIES.update(browser=settings.get("cookies_browser", ""), file=settings.get("cookies_file", ""))

    job_queue = JobQueue(QUEUE_FILE, run_job=make_audiobook, check_tools=check_tools,
                         on_event=print_event)
    # 127.0.0.1 = only this computer can connect. Nobody else on the network can.
    uvicorn.run(create_app(job_queue), host=host, port=port)


if __name__ == "__main__":
    main()
