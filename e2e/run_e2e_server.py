"""Small end-to-end server harness for Playwright smoke tests.

Runs the real enhancia-server with three auto-completing fake workers and a tiny generated library.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from enhancia_server.api import create_app
from enhancia_server.config import Config
from enhancia_server.workerspec import WORKER_IDS
from tests.fake_jellyfin import FakeJellyfin

E2E_JELLYFIN_LIBRARY_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
E2E_JELLYFIN_ITEM_ID = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
E2E_JELLYFIN_LARGE_LIBRARY_ID = "cccccccccccccccccccccccccccccccc"

class AutoWorker:
    """Fake worker that copies input to output after a short delay."""

    def __init__(self, library: Path, delay: float):
        self.library = library
        self.delay = delay
        self.lock = threading.Lock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.active_id: str | None = None
        self.counter = 0
        self.timers: dict[str, threading.Timer] = {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: Any = None) -> None:
                raw = b"" if body is None else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    if raw:
                        self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _body(self) -> Any:
                length = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(length)) if length > 0 else None

            def do_GET(self) -> None:
                parts = [p for p in self.path.split("?", 1)[0].split("/") if p]
                with outer.lock:
                    if parts == ["health"]:
                        self._send(200, {"status": "ok"})
                    elif parts == ["jobs"]:
                        self._send(200, [outer.public(j) for j in outer.jobs.values()])
                    elif len(parts) == 2 and parts[0] == "jobs" and parts[1] in outer.jobs:
                        self._send(200, outer.public(outer.jobs[parts[1]]))
                    else:
                        self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                parts = [p for p in self.path.split("?", 1)[0].split("/") if p]
                body = self._body()
                with outer.lock:
                    if parts == ["jobs"]:
                        if outer.active_id is not None:
                            self._send(409, {"error": "worker slot busy"})
                            return
                        if not isinstance(body, dict):
                            self._send(400, {"error": "invalid payload"})
                            return
                        outer.counter += 1
                        job_id = f"job_{outer.counter}"
                        job = {
                            "id": job_id,
                            "parameters": body,
                            "state": "running",
                            "progress": {"percent": 0, "eta_seconds": 1},
                            "error": None,
                        }
                        outer.jobs[job_id] = job
                        outer.active_id = job_id
                        outer.schedule_completion(job_id)
                        self._send(201, outer.public(job))
                        return
                    if len(parts) == 3 and parts[0] == "jobs":
                        job_id, action = parts[1], parts[2]
                        job = outer.jobs.get(job_id)
                        if job is None:
                            self._send(404, {"error": "not found"})
                            return
                        if action == "suspend":
                            if job["state"] != "running":
                                self._send(409, {"error": "not running"})
                            else:
                                old_timer = outer.timers.pop(job_id, None)
                                if old_timer:
                                    old_timer.cancel()
                                job["state"] = "suspended"
                                if outer.active_id == job_id:
                                    outer.active_id = None
                                self._send(200, outer.public(job))
                        elif action == "resume":
                            if job["state"] != "suspended" or outer.active_id is not None:
                                self._send(409, {"error": "cannot resume"})
                            else:
                                job["state"] = "running"
                                outer.active_id = job_id
                                outer.schedule_completion(job_id)
                                self._send(200, outer.public(job))
                        elif action == "cancel":
                            old_timer = outer.timers.pop(job_id, None)
                            if old_timer:
                                old_timer.cancel()
                            if job["state"] in ("completed", "failed", "cancelled"):
                                self._send(409, {"error": "finished"})
                            else:
                                job["state"] = "cancelled"
                                if outer.active_id == job_id:
                                    outer.active_id = None
                                self._send(200, outer.public(job))
                        else:
                            self._send(404, {"error": "not found"})
                        return
                    self._send(404, {"error": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    @staticmethod
    def public(job: dict[str, Any]) -> dict[str, Any]:
        return {k: job[k] for k in ("id", "parameters", "state", "progress", "error")}

    def schedule_completion(self, job_id: str) -> None:
        timer = threading.Timer(self.delay, self.complete, args=(job_id,))
        timer.daemon = True
        self.timers[job_id] = timer
        timer.start()

    def complete(self, job_id: str) -> None:
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None or job["state"] != "running":
                return
            params = job["parameters"]
            input_rel = params["input"].removeprefix("/input/")
            output_rel = params["output"].removeprefix("/output/")
            source = self.library / input_rel
            dest = self.library / output_rel
            if not source.is_file():
                job["state"] = "failed"
                job["error"] = "input file not found"
            elif not dest.parent.is_dir():
                job["state"] = "failed"
                job["error"] = "output directory does not exist"
            elif dest.exists() or dest.is_symlink():
                job["state"] = "failed"
                job["error"] = "output already exists"
            else:
                shutil.copyfile(source, dest)
                job["state"] = "completed"
                job["progress"] = {"percent": 100, "eta_seconds": None}
            if self.active_id == job_id:
                self.active_id = None


def make_fake_ytdlp(path: Path, seed: Path) -> None:
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import os, shutil, sys\n"
        "args = sys.argv[1:]\n"
        "out = args[args.index('-o') + 1]\n"
        "part = out + '.part'\n"
        "print('ENHANCIA_PROGRESS= 50.0%', flush=True)\n"
        f"shutil.copyfile({str(seed)!r}, part)\n"
        "os.replace(part, out)\n"
    )
    path.chmod(0o755)


def make_sample(path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=10:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        check=True,
    )


def main() -> None:
    root = Path(os.environ.get("E2E_ROOT", "/tmp/opencode/enhancia-e2e-root"))
    port = int(os.environ.get("E2E_PORT", "8091"))
    shutil.rmtree(root, ignore_errors=True)
    library = root / "library"
    state = root / "state"
    library.mkdir(parents=True)
    make_sample(library / "sample.mkv")
    (library / "second.mkv").write_bytes((library / "sample.mkv").read_bytes())

    jellyfin_media = root / "jellyfin-media"
    movie_dir = jellyfin_media / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    movie_file = movie_dir / "Movie (2021).mkv"
    shutil.copyfile(library / "sample.mkv", movie_file)
    fake_jellyfin = FakeJellyfin(jellyfin_media, api_key="e2e-jellyfin-key")
    fake_jellyfin.add_library(E2E_JELLYFIN_LIBRARY_ID, "Movies")
    fake_jellyfin.add_item(
        E2E_JELLYFIN_ITEM_ID,
        movie_file,
        name="Movie",
        ProductionYear=2021,
    )
    fake_jellyfin.add_library(
        E2E_JELLYFIN_LARGE_LIBRARY_ID,
        "Zzz Large Library",
        collection_type="mixed",
    )
    for index in range(600):
        if index % 6 == 0:
            item_type = "Episode"
            extra = {
                "SeriesName": "Bulk Show",
                "ParentIndexNumber": 1,
                "IndexNumber": index // 6 + 1,
            }
        elif index % 6 == 1:
            item_type = "Video"
            extra = {}
        else:
            item_type = "Movie"
            extra = {"ProductionYear": 2000 + index % 25}
        fake_jellyfin.add_item(
            f"{index + 1000:032x}",
            jellyfin_media / "Large" / f"Mixed {index:03d}.mkv",
            name=f"Mixed {index:03d}",
            library_id=E2E_JELLYFIN_LARGE_LIBRARY_ID,
            item_type=item_type,
            DateCreated=(
                f"2024-{1 + index % 12:02d}-{1 + index % 28:02d}T00:00:00Z"
            ),
            **extra,
        )

    fake_ytdlp = root / "fake_ytdlp.py"
    make_fake_ytdlp(fake_ytdlp, library / "sample.mkv")

    delay = float(os.environ.get("E2E_JOB_MS", "900")) / 1000
    workers = {wid: AutoWorker(library, delay) for wid in WORKER_IDS}
    config = Config(
        library_dir=library,
        state_dir=state,
        yt_dlp=str(fake_ytdlp),
        tick_interval=0.05,
    )
    app = create_app(config, static_dir=Path(__file__).resolve().parent.parent / "enhancia_server" / "static")
    engine = app.state.engine
    settings = engine.get_settings()
    settings["workers"] = {wid: workers[wid].url for wid in WORKER_IDS}
    settings["inter_stage_delay_seconds"] = 0
    settings["jellyfin"] = {
        "url": fake_jellyfin.url,
        "api_key": "e2e-jellyfin-key",
    }
    engine.update_settings(settings)
    engine.create_pipeline("Upscale", [{"worker": "realviformer", "options": {}}])
    engine.create_pipeline(
        "Convert and Upscale",
        [
            {"worker": "subtitleconverter", "options": {}},
            {"worker": "flashvsrplus", "options": {"mode": "4x"}},
        ],
    )
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        fake_jellyfin.stop()
        for worker in workers.values():
            worker.server.shutdown()
            worker.server.server_close()


if __name__ == "__main__":
    main()
