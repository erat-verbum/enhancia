"""Threaded fake enhancia worker HTTP server for tests."""
from __future__ import annotations

import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from enhancia_server.workerspec import validate_options


class FakeWorker:
    def __init__(self, worker: str | None = None, library: Path | None = None) -> None:
        self.worker = worker
        self.library = library
        self.lock = threading.Lock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.order: list[str] = []
        self.active_id: str | None = None
        self.counter = 0
        self.requests: list[tuple[str, str]] = []
        self.fail_next_submit_500 = False
        self.complete_on_suspend_once = False
        self.fail_next_suspend_after_apply = False
        self.list_jobs_failures = 0
        self.malformed_get_job_once = False
        self.malformed_submit_once = False
        self.submit_status_once: int | None = None
        self.suspend_immediate = False
        self.submit_gate: threading.Event | None = None
        self.cancel_gate: threading.Event | None = None
        self.resume_status_override: int | None = None
        self.suspend_status_override: int | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: dict[str, Any] | list[Any] | None = None) -> None:
                raw = b"" if body is None else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if raw:
                    try:
                        self.wfile.write(raw)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def _body(self) -> dict[str, Any] | None:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return None
                return json.loads(self.rfile.read(length))

            def _parts(self) -> list[str]:
                return [part for part in self.path.split("?", 1)[0].split("/") if part]

            def do_GET(self) -> None:
                outer.requests.append(("GET", self.path))
                parts = self._parts()
                with outer.lock:
                    if parts == ["health"]:
                        self._send(200, {"status": "ok"})
                    elif parts == ["jobs"]:
                        if outer.list_jobs_failures > 0:
                            outer.list_jobs_failures -= 1
                            self._send(500, {"error": "temporary list failure"})
                        else:
                            self._send(200, [outer.jobs[j] for j in outer.order])
                    elif len(parts) == 2 and parts[0] == "jobs":
                        job = outer.jobs.get(parts[1])
                        if job:
                            if outer.malformed_get_job_once:
                                outer.malformed_get_job_once = False
                                self._send(200, [])
                            else:
                                self._send(200, job)
                        else:
                            self._send(404, {"error": "not found"})
                    else:
                        self._send(404, {"error": "not found"})

            def do_POST(self) -> None:
                outer.requests.append(("POST", self.path))
                parts = self._parts()
                body = self._body()
                submit_gate = None
                cancel_gate = None
                with outer.lock:
                    if parts == ["jobs"] and outer.submit_gate is not None:
                        submit_gate = outer.submit_gate
                        outer.submit_gate = None
                    elif len(parts) == 3 and parts[2] == "cancel" and outer.cancel_gate is not None:
                        cancel_gate = outer.cancel_gate
                        outer.cancel_gate = None
                if submit_gate is not None:
                    submit_gate.wait(10)
                    self._send(409, {"error": "worker slot busy"})
                    return
                if cancel_gate is not None:
                    cancel_gate.wait(10)
                with outer.lock:
                    if parts == ["jobs"]:
                        if outer.submit_status_once is not None:
                            code = outer.submit_status_once
                            outer.submit_status_once = None
                            self._send(code, {"error": "temporary retry later"})
                            return
                        if outer.active_id is not None:
                            self._send(409, {"error": "worker slot busy"})
                            return
                        if not isinstance(body, dict) or not body.get("input") or not body.get("output"):
                            self._send(400, {"error": "invalid job payload"})
                            return
                        if outer.worker is not None:
                            try:
                                validate_options(outer.worker, body.get("options", {}))
                            except ValueError as exc:
                                self._send(400, {"error": str(exc)})
                                return
                        if outer.library is not None:
                            input_path = str(body["input"])
                            output_path = str(body["output"])
                            if not input_path.startswith("/input/") or not output_path.startswith("/output/"):
                                self._send(400, {"error": "invalid input/output mount path"})
                                return
                            source = outer.library / input_path[len("/input/"):]
                            destination = outer.library / output_path[len("/output/"):]
                            if not source.is_file():
                                self._send(400, {"error": "input file not found"})
                                return
                            if not destination.parent.is_dir():
                                self._send(400, {"error": "output directory does not exist"})
                                return
                            if destination.exists() or destination.is_symlink():
                                self._send(400, {"error": "output already exists"})
                                return
                        outer.counter += 1
                        job_id = f"job_{outer.counter}"
                        record = {
                            "id": job_id,
                            "parameters": body,
                            "state": "running",
                            "progress": {"percent": 0, "eta_seconds": 10},
                            "error": None,
                            "suspend_requested": False,
                        }
                        outer.jobs[job_id] = record
                        outer.order.append(job_id)
                        outer.active_id = job_id
                        if outer.malformed_submit_once:
                            outer.malformed_submit_once = False
                            self._send(201, {"ok": True})
                            return
                        if outer.fail_next_submit_500:
                            outer.fail_next_submit_500 = False
                            self._send(500, {"error": "connection lost after accepting job"})
                            return
                        self._send(201, outer.public(record))
                        return
                    if len(parts) == 3 and parts[0] == "jobs":
                        job_id, action = parts[1], parts[2]
                        job = outer.jobs.get(job_id)
                        if job is None:
                            self._send(404, {"error": "not found"})
                            return
                        if action == "suspend":
                            if outer.suspend_status_override is not None:
                                code = outer.suspend_status_override
                                self._send(code, {"error": "not found" if code in (404, 405, 501) else "error"})
                            elif outer.suspend_immediate and job["state"] == "running":
                                job["state"] = "suspended"
                                job["suspend_requested"] = False
                                if outer.active_id == job_id:
                                    outer.active_id = None
                                self._send(200, outer.public(job))
                            elif outer.complete_on_suspend_once and job["state"] == "running":
                                outer.complete_on_suspend_once = False
                                job["state"] = "completed"
                                job["progress"] = {"percent": 100, "eta_seconds": None}
                                if outer.active_id == job_id:
                                    outer.active_id = None
                                self._send(409, {"error": "job is not running"})
                            elif outer.fail_next_suspend_after_apply and job["state"] == "running":
                                outer.fail_next_suspend_after_apply = False
                                job["state"] = "suspended"
                                if outer.active_id == job_id:
                                    outer.active_id = None
                                self._send(500, {"error": "connection lost after suspend"})
                            elif job["state"] != "running":
                                self._send(409, {"error": "job is not running"})
                            else:
                                job["suspend_requested"] = True
                                self._send(200, outer.public(job))
                        elif action == "resume":
                            if outer.resume_status_override is not None:
                                code = outer.resume_status_override
                                self._send(code, {"error": "not found" if code in (404, 405, 501) else "error"})
                            elif job["state"] != "suspended":
                                self._send(409, {"error": "job is not suspended"})
                            elif outer.active_id is not None:
                                self._send(409, {"error": "worker slot busy"})
                            else:
                                job["state"] = "running"
                                outer.active_id = job_id
                                self._send(200, outer.public(job))
                        elif action == "cancel":
                            if job["state"] in ("completed", "failed", "cancelled"):
                                self._send(409, {"error": "job is finished"})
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
    def public(record: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": record["id"],
            "parameters": record["parameters"],
            "state": record["state"],
            "progress": record["progress"],
            "error": record["error"],
        }

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # ------------------------------------------------------------------ test controls

    def active_job_id(self) -> str | None:
        with self.lock:
            return self.active_id

    def job_by_id(self, job_id: str) -> dict[str, Any]:
        with self.lock:
            return self.public(self.jobs[job_id])

    def confirm_suspend(self, job_id: str) -> None:
        with self.lock:
            job = self.jobs[job_id]
            assert job["state"] == "running"
            job["state"] = "suspended"
            job["suspend_requested"] = False
            if self.active_id == job_id:
                self.active_id = None

    def set_progress(self, job_id: str, percent: float, eta: int | None = 5) -> None:
        with self.lock:
            self.jobs[job_id]["progress"] = {"percent": percent, "eta_seconds": eta}

    def complete_job(self, job_id: str, percent: float = 100) -> None:
        with self.lock:
            job = self.jobs[job_id]
            assert job["state"] != "suspended"
            if self.library is not None:
                params = job["parameters"]
                source = self.library / str(params["input"]).removeprefix("/input/")
                destination = self.library / str(params["output"]).removeprefix("/output/")
                assert source.is_file(), f"fake worker input missing: {source}"
                assert destination.parent.is_dir(), f"fake worker output parent missing: {destination.parent}"
                shutil.copyfile(source, destination)
            job["state"] = "completed"
            job["progress"] = {"percent": percent, "eta_seconds": None}
            if self.active_id == job_id:
                self.active_id = None

    def fail_job(self, job_id: str, error: str = "boom") -> None:
        with self.lock:
            job = self.jobs[job_id]
            job["state"] = "failed"
            job["error"] = error
            if self.active_id == job_id:
                self.active_id = None

    def delete_job(self, job_id: str) -> None:
        with self.lock:
            self.jobs.pop(job_id, None)
            self.order = [j for j in self.order if j != job_id]
