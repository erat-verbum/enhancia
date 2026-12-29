"""Opt-in end-to-end tests against a real Jellyfin 12.4 Docker server.

Run after building the plugin:

    cd jellyfin-plugin && ./build.sh
    ENHANCIA_JELLYFIN_E2E=1 ../.venv/bin/pytest tests/test_jellyfin_live.py

The suite starts a disposable Jellyfin container with three generated MKV movies, installs the
built Enhancia plugin, completes the startup wizard, creates an API key and a Movies library, and
then exercises enhancia-server and the plugin against the real Jellyfin REST API.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import pytest

from enhancia_server.workerspec import WORKER_IDS

from .conftest import Harness
from .media_utils import make_tiny_mkv
from .test_queues_preemption import active_job_for_item

pytestmark = pytest.mark.skipif(
    os.environ.get("ENHANCIA_JELLYFIN_E2E") != "1",
    reason="set ENHANCIA_JELLYFIN_E2E=1 to run against a real Dockerized Jellyfin server",
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SOURCE = REPO_ROOT / "jellyfin-plugin"
PLUGIN_DIST = PLUGIN_SOURCE / "dist" / "Enhancia"
JELLYFIN_IMAGE = os.environ.get("ENHANCIA_JELLYFIN_E2E_IMAGE", "jellyfin/jellyfin:12.4")
BOOTSTRAP_USER = "enhancia-admin"
BOOTSTRAP_PASSWORD = "enhancia-test-password"
SOURCE_PICK_MOVIE = "Source Pick Movie (2020)"
SOURCE_PICK_ALT = "Source Pick Movie (2020) - Alternate.mkv"
SHOW_NAME = "Queue Show"
SHOW_EPISODE_FILES = {
    "Queue Show S01E01.mkv": 1.0,
    "Queue Show S01E02.mkv": 2.0,
}
AUDIT_RENAME_MOVIE = "Audit Rename Movie (2021)"
AUDIT_FAILURE_MOVIE = "Audit Failure Movie (2022)"
AUDIT_CRASH_MOVE_MOVIE = "Audit Crash Move Movie (2018)"
AUDIT_CRASH_COMMIT_MOVIE = "Audit Crash Commit Movie (2017)"
QUOTA_MOVIE = "Quota Movie (2025)"
QUOTA_CONTAINER_DIR = f"/media/Movies/Quota/{QUOTA_MOVIE}"
MOVIES = [
    ("Test Movie (2024)", "mkv", 2.0, "Test Movie (2024).mkv"),
    ("Plugin Check (2025)", "mkv", 1.0, "Plugin Check (2025).mkv"),
    ("Preview Movie (2022)", "mkv", 2.0, "Preview Movie (2022).mkv"),
    ("Other Movie (2023)", "mp4", 1.0, "Other Movie (2023).mp4"),
    ("Wrong Name Movie (2021)", "mkv", 1.0, "A1_00.mkv"),
    (SOURCE_PICK_MOVIE, "mkv", 2.0, "Source Pick Movie (2020).mkv"),
    ("Rollback Movie (2019)", "mkv", 1.0, "Rollback Movie (2019).mkv"),
    (AUDIT_RENAME_MOVIE, "mkv", 1.0, f"{AUDIT_RENAME_MOVIE}.mkv"),
    (AUDIT_FAILURE_MOVIE, "mkv", 1.0, f"{AUDIT_FAILURE_MOVIE}.mkv"),
    (AUDIT_CRASH_MOVE_MOVIE, "mkv", 1.0, f"{AUDIT_CRASH_MOVE_MOVIE}.mkv"),
    (AUDIT_CRASH_COMMIT_MOVIE, "mkv", 1.0, f"{AUDIT_CRASH_COMMIT_MOVIE}.mkv"),
]


class QueueStub:
    """Tiny HTTP server that records proxied enhancia queue requests from the plugin."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.error_status: int | None = None
        self.error_body: dict[str, Any] | None = None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                outer.requests.append({"method": "GET", "path": self.path, "body": None})
                if outer.error_status is not None:
                    self._send(
                        outer.error_status,
                        outer.error_body or {"detail": "stub error"},
                    )
                    return
                item_id = self.path.rstrip("/").rsplit("/", 1)[-1]
                self._send(
                    200,
                    {
                        "item": {
                            "id": item_id,
                            "type": "Movie",
                            "label": "Stub Movie",
                            "mkv": True,
                            "queueable": True,
                            "reason": None,
                            "target_count": 1,
                            "skipped_count": 0,
                            "available_count": 1,
                        },
                        "pipelines": [],
                        "active_jobs": [],
                        "last_job": None,
                    },
                )

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length).decode()
                outer.requests.append(
                    {
                        "method": "POST",
                        "path": self.path,
                        "body": body,
                        "content_type": self.headers.get("Content-Type"),
                    }
                )
                if outer.error_status is not None:
                    self._send(
                        outer.error_status,
                        outer.error_body or {"detail": "stub error"},
                    )
                    return
                if self.path.endswith("/cancel"):
                    self._send(200, {"id": "item_stub", "status": "cancelled"})
                    return
                if self.path.endswith("/pause"):
                    self._send(200, {"id": "item_stub", "status": "paused"})
                    return
                if self.path.endswith("/resume"):
                    self._send(200, {"id": "item_stub", "status": "running"})
                    return
                self._send(
                    201,
                    {"added": 1, "item_ids": ["item_stub"], "skipped_active": 0},
                )

        self.server = ThreadingHTTPServer(("0.0.0.0", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@dataclass
class LiveJellyfin:
    url: str
    api_key: str
    user_id: str
    library_id: str
    media_root: Path
    media_files: dict[str, Path]
    item_ids: dict[str, str]
    show_id: str
    episode_ids: dict[str, str]
    container: str
    config_dir: Path

    def movie_dir(self, name: str) -> Path:
        return self.movie_file(name).parent

    def movie_file(self, name: str) -> Path:
        return self.media_files[name]

    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f'MediaBrowser Token="{self.api_key}"'}

    def media_source_paths(self, item_id: str) -> list[str]:
        response = httpx.get(
            f"{self.url}/Items/{item_id}",
            params={"userId": self.user_id, "Fields": "Path,MediaSources"},
            headers=self.auth_headers(),
            timeout=10.0,
        )
        if response.status_code != 200:
            return []
        body = response.json()
        sources = body.get("MediaSources") if isinstance(body, dict) else None
        if not isinstance(sources, list):
            return []
        return [
            str(source["Path"])
            for source in sources
            if isinstance(source, dict) and isinstance(source.get("Path"), str)
        ]

    def upload(
        self,
        item_id: str,
        filename: str,
        upload_id: str,
        content: bytes,
        *,
        original_filename: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        params = {"filename": filename, "uploadId": upload_id}
        if original_filename is not None:
            params["originalFilename"] = original_filename
        return httpx.post(
            f"{self.url}/Enhancia/Upload/{item_id}",
            params=params,
            headers={
                **(headers if headers is not None else self.auth_headers()),
                "Content-Type": "application/octet-stream",
            },
            content=content,
            timeout=30.0,
        )

    def item(self, item_id: str, fields: str = "Path,MediaSources") -> httpx.Response:
        return httpx.get(
            f"{self.url}/Items/{item_id}",
            params={"userId": self.user_id, "Fields": fields},
            headers=self.auth_headers(),
            timeout=10.0,
        )

    def user_item(self, item_id: str) -> httpx.Response:
        return httpx.get(
            f"{self.url}/Users/{self.user_id}/Items/{item_id}",
            headers=self.auth_headers(),
            timeout=10.0,
        )

    def update_item(self, item_id: str, payload: dict[str, Any]) -> httpx.Response:
        return httpx.post(
            f"{self.url}/Items/{item_id}",
            json=payload,
            headers=self.auth_headers(),
            timeout=10.0,
        )

    def mark_played(self, item_id: str) -> httpx.Response:
        return httpx.post(
            f"{self.url}/Users/{self.user_id}/PlayedItems/{item_id}",
            headers=self.auth_headers(),
            timeout=10.0,
        )


def _container_files(container: str, directory: str) -> list[str]:
    result = _run_docker(
        "exec",
        container,
        "sh",
        "-c",
        f"ls -1A {shlex.quote(directory)}",
    )
    return sorted(line for line in result.stdout.splitlines() if line)


def _container_sha256(container: str, path: str) -> str:
    result = _run_docker("exec", container, "sha256sum", path)
    return result.stdout.split()[0]


def _aborted_upload(
    url: str,
    item_id: str,
    filename: str,
    upload_id: str,
    api_key: str,
    *,
    declared_length: int,
    partial_body: bytes,
    original_filename: str | None = None,
) -> None:
    parsed = urlsplit(url)
    assert parsed.hostname is not None and parsed.port is not None
    params: dict[str, str] = {"filename": filename, "uploadId": upload_id}
    if original_filename is not None:
        params["originalFilename"] = original_filename
    request = (
        f"POST /Enhancia/Upload/{item_id}?{urlencode(params)} HTTP/1.1\r\n"
        f"Host: {parsed.hostname}:{parsed.port}\r\n"
        f'Authorization: MediaBrowser Token="{api_key}"\r\n'
        "Content-Type: application/octet-stream\r\n"
        f"Content-Length: {declared_length}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode() + partial_body
    with socket.create_connection((parsed.hostname, parsed.port), timeout=10.0) as sock:
        sock.sendall(request)
        sock.shutdown(socket.SHUT_WR)
        try:
            sock.recv(4096)
        except OSError:
            pass


def _start_partial_upload(
    url: str,
    item_id: str,
    filename: str,
    upload_id: str,
    api_key: str,
    *,
    declared_length: int,
    partial_body: bytes,
    original_filename: str | None = None,
) -> socket.socket:
    parsed = urlsplit(url)
    assert parsed.hostname is not None and parsed.port is not None
    params: dict[str, str] = {"filename": filename, "uploadId": upload_id}
    if original_filename is not None:
        params["originalFilename"] = original_filename
    request = (
        f"POST /Enhancia/Upload/{item_id}?{urlencode(params)} HTTP/1.1\r\n"
        f"Host: {parsed.hostname}:{parsed.port}\r\n"
        f'Authorization: MediaBrowser Token="{api_key}"\r\n'
        "Content-Type: application/octet-stream\r\n"
        f"Content-Length: {declared_length}\r\n"
        "Connection: close\r\n"
        "\r\n"
    ).encode() + partial_body
    sock = socket.create_connection((parsed.hostname, parsed.port), timeout=30.0)
    sock.sendall(request)
    return sock


def _run_docker(*args: str, check: bool = True, timeout: float = 300.0) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"docker {' '.join(args)} failed ({result.returncode}):\n"
            f"{result.stdout}\n{result.stderr}"
        )
    return result


def _ensure_plugin_built() -> None:
    dotnet = os.environ.get("DOTNET") or shutil.which("dotnet")
    if dotnet:
        env = {**os.environ, "DOTNET": dotnet}
        result = subprocess.run(
            ["bash", "build.sh"],
            cwd=PLUGIN_SOURCE,
            env=env,
            capture_output=True,
            text=True,
            timeout=240.0,
            check=False,
        )
        if result.returncode != 0:
            pytest.fail(f"Plugin build failed:\n{result.stdout}\n{result.stderr}")
    if not (PLUGIN_DIST / "Enhancia.Plugin.dll").is_file() or not (
        PLUGIN_DIST / "meta.json"
    ).is_file():
        pytest.fail(
            "Jellyfin plugin is not built. Run `cd jellyfin-plugin && ./build.sh` "
            "(or set DOTNET=/path/to/dotnet) before running live Jellyfin tests."
        )


def _ensure_image() -> None:
    if shutil.which("docker") is None:
        pytest.fail("Docker is required to run the live Jellyfin tests.")
    inspect = _run_docker("image", "inspect", JELLYFIN_IMAGE, check=False, timeout=30.0)
    if inspect.returncode == 0:
        return
    pull = _run_docker("pull", JELLYFIN_IMAGE, check=False, timeout=600.0)
    if pull.returncode != 0:
        pytest.fail(f"Could not pull {JELLYFIN_IMAGE}:\n{pull.stdout}\n{pull.stderr}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_http(
    client: httpx.Client,
    method: str,
    path: str,
    *,
    timeout: float = 60.0,
    ok_statuses: tuple[int, ...] = (200,),
    **kwargs: Any,
) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last_error: str | None = None
    while time.monotonic() < deadline:
        try:
            response = client.request(method, path, **kwargs)
            if response.status_code in ok_statuses:
                return response
            last_error = f"{method} {path} -> {response.status_code} {response.text[:300]}"
        except httpx.HTTPError as exc:
            last_error = f"{method} {path} -> {exc}"
        time.sleep(0.25)
    raise RuntimeError(f"timed out waiting for {method} {path}: {last_error}")


def _wait_item_names(
    client: httpx.Client,
    headers: dict[str, str],
    expected: list[str],
    timeout: float = 30.0,
) -> dict[str, dict[str, Any]]:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        response = client.get(
            "/Items",
            params={
                "Recursive": "true",
                "IncludeItemTypes": "Movie",
                "Fields": "Path,MediaSources",
                "EnableTotalRecordCount": "true",
            },
            headers=headers,
        )
        if response.status_code == 200:
            data = response.json()
            rows = data.get("Items") if isinstance(data, dict) else None
            if isinstance(rows, list):
                by_name = {
                    str(row.get("Name")): row
                    for row in rows
                    if isinstance(row, dict) and isinstance(row.get("Name"), str)
                }
                last = sorted(by_name)
                if all(name in by_name for name in expected):
                    return by_name
        time.sleep(0.25)
    raise RuntimeError(f"Jellyfin library scan did not expose {expected}; saw {last}")


def _media_sources_ready(
    *,
    path: Any,
    sources: Any,
) -> bool:
    if not isinstance(path, str) or not path:
        return False
    if not isinstance(sources, list):
        return False
    return any(
        isinstance(source, dict)
        and isinstance(source.get("Path"), str)
        and bool(source.get("Path"))
        for source in sources
    )


def _wait_media_ready(
    client: httpx.Client,
    headers: dict[str, str],
    user_id: str,
    movies: dict[str, str],
    episodes: dict[str, str],
    show_id: str,
    timeout: float = 60.0,
) -> None:
    del show_id  # episodes are addressed directly by id for reliable media info
    items = [(f"movie {name}", item_id) for name, item_id in movies.items()] + [
        (f"episode {filename}", item_id) for filename, item_id in episodes.items()
    ]
    deadline = time.monotonic() + timeout
    pending: list[str] = []
    while time.monotonic() < deadline:
        pending = []
        for label, item_id in items:
            response = client.get(
                f"/Items/{item_id}",
                params={"userId": user_id, "Fields": "Path,MediaSources"},
                headers=headers,
            )
            body = response.json() if response.status_code == 200 else {}
            if not isinstance(body, dict) or not _media_sources_ready(
                path=body.get("Path"),
                sources=body.get("MediaSources"),
            ):
                pending.append(label)
        if not pending:
            return
        time.sleep(0.25)
    raise RuntimeError(
        f"Jellyfin media info was not ready before timeout: {pending}"
    )


def _bootstrap_jellyfin(client: httpx.Client) -> tuple[str, str]:
    _wait_http(client, "GET", "/System/Info/Public", timeout=90.0)
    _wait_http(client, "GET", "/Startup/User", timeout=60.0)
    config = client.post(
        "/Startup/Configuration",
        json={
            "ServerName": "Enhancia Live E2E",
            "UICulture": "en-US",
            "MetadataCountryCode": "US",
            "PreferredMetadataLanguage": "en",
        },
    )
    assert config.status_code == 204, config.text
    user = client.post(
        "/Startup/User",
        json={"Name": BOOTSTRAP_USER, "Password": BOOTSTRAP_PASSWORD},
    )
    assert user.status_code == 204, user.text
    complete = client.post("/Startup/Complete")
    assert complete.status_code == 204, complete.text

    auth = client.post(
        "/Users/AuthenticateByName",
        json={"Username": BOOTSTRAP_USER, "Pw": BOOTSTRAP_PASSWORD},
        headers={
            "Authorization": (
                'MediaBrowser Client="EnhanciaE2E", Device="pytest", '
                'DeviceId="enhancia-e2e", Version="1.0"'
            )
        },
    )
    assert auth.status_code == 200, auth.text
    auth_body = auth.json()
    admin_token = str(auth_body["AccessToken"])
    user_id = str(auth_body["User"]["Id"])
    admin_headers = {"Authorization": f'MediaBrowser Token="{admin_token}"'}

    created_key = client.post("/Auth/Keys", params={"app": "EnhanciaE2E"}, headers=admin_headers)
    assert created_key.status_code == 204, created_key.text
    keys_response = client.get("/Auth/Keys", headers=admin_headers)
    assert keys_response.status_code == 200, keys_response.text
    keys_body = keys_response.json()
    keys = keys_body.get("Items") if isinstance(keys_body, dict) else keys_body
    if not isinstance(keys, list):
        raise TypeError(f"unexpected /Auth/Keys response: {keys_body}")
    matching = [
        key
        for key in keys
        if isinstance(key, dict)
        and key.get("AppName") == "EnhanciaE2E"
        and isinstance(key.get("AccessToken"), str)
    ]
    if not matching:
        raise RuntimeError(f"no EnhanciaE2E API key returned: {keys_body}")
    api_key = str(matching[-1]["AccessToken"])
    headers = {"Authorization": f'MediaBrowser Token="{api_key}"'}

    # Jellyfin's default 60 s library-monitor debounce is too slow for an e2e assertion; shortening
    # it lets the test verify that the plugin's ReportFileSystemChanged call triggers a refresh.
    config_response = client.get("/System/Configuration", headers=headers)
    assert config_response.status_code == 200, config_response.text
    server_config = config_response.json()
    assert isinstance(server_config, dict)
    server_config["LibraryMonitorDelay"] = 1
    updated = client.post(
        "/System/Configuration", json=server_config, headers=headers
    )
    assert updated.status_code == 204, updated.text
    return api_key, user_id


@pytest.fixture(scope="session")
def live_jellyfin(tmp_path_factory: pytest.TempPathFactory):
    _ensure_image()
    _ensure_plugin_built()

    root = tmp_path_factory.mktemp("jellyfin-live")
    config_dir = root / "config"
    cache_dir = root / "cache"
    media_root = root / "media"
    movies_root = media_root / "Movies"
    shows_root = media_root / "Shows"
    plugins_dir = config_dir / "plugins"
    cache_dir.mkdir(parents=True)
    plugins_dir.mkdir(parents=True)
    media_files: dict[str, Path] = {}
    for name, extension, duration, actual_filename in MOVIES:
        path = movies_root / name / actual_filename
        make_tiny_mkv(path, duration=duration)
        media_files[name] = path
        if name == SOURCE_PICK_MOVIE:
            make_tiny_mkv(
                path.with_name(SOURCE_PICK_ALT),
                duration=1.0,
                source="smptebars",
            )
    audit_dir = movies_root / AUDIT_RENAME_MOVIE
    (audit_dir / f"{AUDIT_RENAME_MOVIE}.en.srt").write_text(
        "1\n00:00:00,000 --> 00:00:01,000\nAudit subtitle\n",
        encoding="utf-8",
    )
    (audit_dir / f"{AUDIT_RENAME_MOVIE}.nfo").write_text(
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>"
        "<movie><title>Audit NFO Title</title>"
        "<plot>Audit NFO plot</plot></movie>\n",
        encoding="utf-8",
    )
    episode_files: dict[str, Path] = {}
    for filename, duration in SHOW_EPISODE_FILES.items():
        episode_path = shows_root / SHOW_NAME / "Season 01" / filename
        make_tiny_mkv(episode_path, duration=duration)
        episode_files[filename] = episode_path
    shutil.copytree(PLUGIN_DIST, plugins_dir / "Enhancia")

    container = f"enhancia-jellyfin-e2e-{uuid.uuid4().hex[:8]}"
    port = _free_port()
    run_args = [
        "run",
        "-d",
        "--name",
        container,
        "-p",
        f"127.0.0.1:{port}:8096",
        "--add-host",
        "host.docker.internal:host-gateway",
        "-e",
        "ENHANCIA_TEST_CRASH=after-moves:audit-crash-move,after-commit:audit-crash-commit",
        "-v",
        f"{config_dir}:/config",
        "-v",
        f"{cache_dir}:/cache",
        "-v",
        f"{media_root}:/media",
    ]
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        run_args += ["--user", f"{os.getuid()}:{os.getgid()}"]
    run_args.append(JELLYFIN_IMAGE)
    _run_docker(*run_args)

    def cleanup() -> None:
        _run_docker("rm", "-f", container, check=False, timeout=60.0)
        shutil.rmtree(root, ignore_errors=True)

    url = f"http://127.0.0.1:{port}"
    try:
        with httpx.Client(base_url=url, timeout=30.0) as client:
            api_key, user_id = _bootstrap_jellyfin(client)
            headers = {"Authorization": f'MediaBrowser Token="{api_key}"'}
            add_library = client.post(
                "/Library/VirtualFolders",
                params={
                    "name": "Movies",
                    "collectionType": "movies",
                    "refreshLibrary": "true",
                },
                headers=headers,
                json={
                    "LibraryOptions": {
                        "Enabled": True,
                        "EnableInternetProviders": False,
                        "SaveLocalMetadata": False,
                        "EnableRealtimeMonitor": True,
                        "PathInfos": [{"Path": "/media/Movies"}],
                    }
                },
            )
            assert add_library.status_code == 204, add_library.text
            add_shows = client.post(
                "/Library/VirtualFolders",
                params={
                    "name": "Shows",
                    "collectionType": "tvshows",
                    "refreshLibrary": "true",
                },
                headers=headers,
                json={
                    "LibraryOptions": {
                        "Enabled": True,
                        "EnableInternetProviders": False,
                        "SaveLocalMetadata": False,
                        "EnableRealtimeMonitor": True,
                        "PathInfos": [{"Path": "/media/Shows"}],
                    }
                },
            )
            assert add_shows.status_code == 204, add_shows.text
            refresh = client.post("/Library/Refresh", headers=headers)
            assert refresh.status_code == 204, refresh.text
            by_name = _wait_item_names(
                client,
                headers,
                [name for name, _, _, _ in MOVIES],
                timeout=40.0,
            )
            show_id = ""
            episode_ids: dict[str, str] = {}
            show_deadline = time.monotonic() + 40.0
            next_refresh = time.monotonic() + 8.0
            while time.monotonic() < show_deadline:
                if time.monotonic() >= next_refresh:
                    client.post("/Library/Refresh", headers=headers)
                    next_refresh = time.monotonic() + 8.0
                response = client.get(
                    "/Items",
                    params={
                        "Recursive": "true",
                        "IncludeItemTypes": "Series,Episode",
                        "Fields": "Path",
                        "EnableTotalRecordCount": "true",
                    },
                    headers=headers,
                )
                if response.status_code == 200:
                    data = response.json()
                    rows = data.get("Items") if isinstance(data, dict) else None
                    if isinstance(rows, list):
                        series = next(
                            (
                                row
                                for row in rows
                                if isinstance(row, dict)
                                and row.get("Type") == "Series"
                                and str(row.get("Name")) == SHOW_NAME
                            ),
                            None,
                        )
                        if series and isinstance(series.get("Id"), str):
                            found = {
                                path.name: str(row["Id"])
                                for row in rows
                                if isinstance(row, dict)
                                and row.get("Type") == "Episode"
                                and isinstance(row.get("Id"), str)
                                and isinstance(row.get("Path"), str)
                                for path in [Path(str(row["Path"]))]
                                if path.name in SHOW_EPISODE_FILES
                            }
                            if all(name in found for name in SHOW_EPISODE_FILES):
                                show_id = str(series["Id"])
                                episode_ids = found
                                break
                time.sleep(0.25)
            if not show_id or len(episode_ids) != len(SHOW_EPISODE_FILES):
                raise RuntimeError(
                    f"TV show fixture did not appear in Jellyfin: show={show_id!r}, episodes={episode_ids!r}"
                )
            folders = client.get("/Library/VirtualFolders", headers=headers)
            assert folders.status_code == 200, folders.text
            library = next(
                (
                    entry
                    for entry in folders.json()
                    if isinstance(entry, dict) and entry.get("Name") == "Movies"
                ),
                None,
            )
            if library is None or not isinstance(library.get("ItemId"), str):
                raise RuntimeError(f"Movies library not found: {folders.text}")
            item_ids = {
                name: str(by_name[name]["Id"]) for name, _, _, _ in MOVIES
            }
            _wait_media_ready(
                client,
                headers,
                user_id,
                item_ids,
                episode_ids,
                show_id,
            )
            live = LiveJellyfin(
                url=url,
                api_key=api_key,
                user_id=user_id,
                library_id=str(library["ItemId"]),
                media_root=media_root,
                media_files=media_files,
                item_ids=item_ids,
                show_id=show_id,
                episode_ids=episode_ids,
                container=container,
                config_dir=config_dir,
            )
    except BaseException as exc:
        logs = _run_docker("logs", container, check=False, timeout=30.0)
        cleanup()
        raise AssertionError(
            "Could not bootstrap live Jellyfin container: "
            f"{type(exc).__name__}: {exc}\n{logs.stdout}\n{logs.stderr}"
        ) from exc

    try:
        yield live
    finally:
        cleanup()


async def configure_jellyfin(env: Harness, live: LiveJellyfin) -> None:
    await env.update_settings(jellyfin={"url": live.url, "api_key": live.api_key})


def _wait_restarted_jellyfin(live: LiveJellyfin) -> None:
    headers = live.auth_headers()
    with httpx.Client(base_url=live.url, timeout=30.0) as client:
        _wait_http(client, "GET", "/System/Info/Public", timeout=90.0)
        _wait_http(client, "GET", "/System/Info", headers=headers, timeout=90.0)


def _wait_renamed_item(
    live: LiveJellyfin,
    name: str,
    enhanced_name: str,
    original_name: str,
) -> dict[str, Any]:
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        response = httpx.get(
            f"{live.url}/Items",
            params={
                "Recursive": "true",
                "IncludeItemTypes": "Movie",
                "Fields": "Path,MediaSources",
                "EnableTotalRecordCount": "true",
            },
            headers=live.auth_headers(),
            timeout=10.0,
        )
        if response.status_code == 200:
            rows = response.json().get("Items")
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict) or row.get("Name") != name:
                        continue
                    paths = [
                        str(source.get("Path") or "")
                        for source in (row.get("MediaSources") or [])
                        if isinstance(source, dict)
                    ]
                    if any(path.endswith(enhanced_name) for path in paths) and any(
                        path.endswith(original_name) for path in paths
                    ):
                        return row
        time.sleep(0.25)
    raise AssertionError(
        f"renamed item {name!r} with {enhanced_name!r} and {original_name!r} not found"
    )


def wait_for_media_source(
    live: LiveJellyfin, item_id: str, suffix: str, *, timeout: float = 20.0
) -> list[str]:
    deadline = time.monotonic() + timeout
    last: list[str] = []
    while time.monotonic() < deadline:
        last = live.media_source_paths(item_id)
        if any(path.endswith(suffix) for path in last):
            return last
        time.sleep(0.25)
    raise AssertionError(
        f"Jellyfin did not scan {suffix!r} for item {item_id}; media sources: {last}"
    )


async def test_live_jellyfin_queue_ui_assets_and_proxy(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    base = live_jellyfin.url
    headers = live_jellyfin.auth_headers()
    async with httpx.AsyncClient(base_url=base, timeout=15.0) as client:
        index = await client.get("/web/index.html")
        assert index.status_code == 200, index.text
        assert "../Enhancia/Web/enhancia.js" not in index.text
        web_root = await client.get("/web", follow_redirects=True)
        assert web_root.status_code == 200, web_root.text
        assert "../Enhancia/Web/enhancia.js" not in web_root.text
        script = await client.get("/Enhancia/Web/enhancia.js")
        assert script.status_code == 200, script.text
        assert "javascript" in script.headers.get("content-type", "").lower()
        assert "enhancia-panel" in script.text

        pages = await client.get("/web/ConfigurationPages", headers=headers)
        assert pages.status_code == 200, pages.text
        assert any(
            isinstance(page, dict) and page.get("Name") == "Enhancia"
            for page in pages.json()
        )
        config_page = await client.get(
            "/web/ConfigurationPage",
            params={"name": "Enhancia"},
            headers=headers,
        )
        assert config_page.status_code == 200, config_page.text
        assert "Enhancia server URL" in config_page.text

        await configure_jellyfin(env, live_jellyfin)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        item_id = live_jellyfin.item_ids["Test Movie (2024)"]
        context = await env.client.get(f"/api/jellyfin/queue/{item_id}")
        assert context.status_code == 200, context.text
        context_body = context.json()
        assert context_body["item"]["type"] == "Movie"
        assert context_body["item"]["queueable"] is True
        assert context_body["item"]["target_count"] == 1
        pipeline_entry = next(
            entry for entry in context_body["pipelines"] if entry["id"] == pipeline["id"]
        )
        assert pipeline_entry["stages"] == ["RealViformer"]
        assert context_body["active_jobs"] == []

        plugin_id = "7c4f3e0a-2b8d-4d6c-9c69-1e8a5d2f6b41"
        plugin_list = await client.get("/Plugins", headers=headers)
        assert plugin_list.status_code == 200, plugin_list.text
        enhancia_info = next(
            entry
            for entry in plugin_list.json()
            if str(entry.get("Id", "")).replace("-", "") == plugin_id.replace("-", "")
        )
        assert enhancia_info["HasImage"] is True, enhancia_info
        plugin_image = await client.get(
            f"/Plugins/{plugin_id}/1.2.0.0/Image", headers=headers
        )
        assert plugin_image.status_code == 200, plugin_image.text
        assert "image/png" in plugin_image.headers.get("content-type", "")
        assert plugin_image.content.startswith(b"\x89PNG\r\n\x1a\n")
        existing = await client.get(
            f"/Plugins/{plugin_id}/Configuration", headers=headers
        )
        assert existing.status_code == 200, existing.text
        original_config = existing.json()
        stub = QueueStub()
        try:
            config = dict(original_config) if isinstance(original_config, dict) else {}
            config["EnhanciaUrl"] = f"http://host.docker.internal:{stub.port}"
            update = await client.post(
                f"/Plugins/{plugin_id}/Configuration",
                json=config,
                headers=headers,
            )
            assert update.status_code == 204, update.text
            injected_index = await client.get("/web/index.html")
            assert injected_index.status_code == 200, injected_index.text
            assert "../Enhancia/Web/enhancia.js" in injected_index.text
            injected_web_root = await client.get("/web", follow_redirects=True)
            assert injected_web_root.status_code == 200, injected_web_root.text
            assert "../Enhancia/Web/enhancia.js" in injected_web_root.text

            proxied_get = await client.get(
                f"/Enhancia/Queue/{item_id}", headers=headers
            )
            assert proxied_get.status_code == 200, proxied_get.text
            assert proxied_get.json()["item"]["id"] == item_id
            get_requests = [entry for entry in stub.requests if entry["method"] == "GET"]
            assert get_requests and get_requests[-1]["path"] == (
                f"/api/jellyfin/queue/{item_id}"
            )

            proxied_post = await client.post(
                f"/Enhancia/Queue/{item_id}",
                headers=headers,
                json={"pipeline_id": pipeline["id"], "queue": "priority"},
            )
            assert proxied_post.status_code == 201, proxied_post.text
            assert proxied_post.json()["added"] == 1
            post_requests = [entry for entry in stub.requests if entry["method"] == "POST"]
            assert post_requests and post_requests[-1]["path"] == (
                f"/api/jellyfin/queue/{item_id}"
            )
            assert json.loads(post_requests[-1]["body"]) == {
                "pipeline_id": pipeline["id"],
                "queue": "priority",
            }
            assert "application/json" in (post_requests[-1]["content_type"] or "")

            proxied_cancel = await client.post(
                "/Enhancia/Queue/Jobs/item_123/cancel", headers=headers
            )
            assert proxied_cancel.status_code == 200, proxied_cancel.text
            cancel_requests = [
                entry
                for entry in stub.requests
                if entry["method"] == "POST"
                and entry["path"] == "/api/items/item_123/cancel"
            ]
            assert cancel_requests
            invalid_cancel = await client.post(
                "/Enhancia/Queue/Jobs/bad.id/cancel", headers=headers
            )
            assert invalid_cancel.status_code == 400, invalid_cancel.text

            proxied_pause = await client.post(
                "/Enhancia/Queue/Jobs/item_123/pause", headers=headers
            )
            assert proxied_pause.status_code == 200, proxied_pause.text
            assert proxied_pause.json()["status"] == "paused"
            pause_requests = [
                entry
                for entry in stub.requests
                if entry["method"] == "POST"
                and entry["path"] == "/api/items/item_123/pause"
            ]
            assert pause_requests
            proxied_resume = await client.post(
                "/Enhancia/Queue/Jobs/item_123/resume", headers=headers
            )
            assert proxied_resume.status_code == 200, proxied_resume.text
            assert proxied_resume.json()["status"] == "running"
            resume_requests = [
                entry
                for entry in stub.requests
                if entry["method"] == "POST"
                and entry["path"] == "/api/items/item_123/resume"
            ]
            assert resume_requests
            invalid_pause = await client.post(
                "/Enhancia/Queue/Jobs/bad.id/pause", headers=headers
            )
            assert invalid_pause.status_code == 400, invalid_pause.text

            non_object = await client.post(
                f"/Enhancia/Queue/{item_id}",
                headers=headers,
                json=["not", "an", "object"],
            )
            assert non_object.status_code == 400, non_object.text
            assert "JSON object" in non_object.text

            stub.error_status = 422
            stub.error_body = {"detail": "stub rejected enqueue"}
            upstream_error = await client.post(
                f"/Enhancia/Queue/{item_id}",
                headers=headers,
                json={"pipeline_id": pipeline["id"], "queue": "normal"},
            )
            assert upstream_error.status_code == 422, upstream_error.text
            assert "stub rejected enqueue" in upstream_error.text
            stub.error_status = None
            stub.error_body = None

            unauthenticated = await client.get(f"/Enhancia/Queue/{item_id}")
            assert unauthenticated.status_code in (401, 403)

            config["EnhanciaUrl"] = "ftp://host.docker.internal:8090"
            invalid_url_config = await client.post(
                f"/Plugins/{plugin_id}/Configuration",
                json=config,
                headers=headers,
            )
            assert invalid_url_config.status_code == 204, invalid_url_config.text
            invalid_url = await client.get(
                f"/Enhancia/Queue/{item_id}", headers=headers
            )
            assert invalid_url.status_code == 503, invalid_url.text
            assert "invalid" in invalid_url.text.lower()

            config["EnhanciaUrl"] = (
                f"http://host.docker.internal:{_free_port()}"
            )
            unreachable_config = await client.post(
                f"/Plugins/{plugin_id}/Configuration",
                json=config,
                headers=headers,
            )
            assert unreachable_config.status_code == 204, unreachable_config.text
            unreachable = await client.get(
                f"/Enhancia/Queue/{item_id}", headers=headers
            )
            assert unreachable.status_code == 502, unreachable.text
            assert "could not reach" in unreachable.text.lower()

            config["EnhanciaUrl"] = f"http://host.docker.internal:{stub.port}"
            restored_config = await client.post(
                f"/Plugins/{plugin_id}/Configuration",
                json=config,
                headers=headers,
            )
            assert restored_config.status_code == 204, restored_config.text

            config["EnhanciaUrl"] = ""
            cleared = await client.post(
                f"/Plugins/{plugin_id}/Configuration",
                json=config,
                headers=headers,
            )
            assert cleared.status_code == 204, cleared.text
            missing_config = await client.get(
                f"/Enhancia/Queue/{item_id}", headers=headers
            )
            assert missing_config.status_code == 503
            assert "not configured" in missing_config.text.lower()
            cleared_index = await client.get("/web/index.html")
            assert cleared_index.status_code == 200, cleared_index.text
            assert "../Enhancia/Web/enhancia.js" not in cleared_index.text
            cleared_web_root = await client.get("/web", follow_redirects=True)
            assert cleared_web_root.status_code == 200, cleared_web_root.text
            assert "../Enhancia/Web/enhancia.js" not in cleared_web_root.text
        finally:
            stub.close()
            if isinstance(original_config, dict):
                await client.post(
                    f"/Plugins/{plugin_id}/Configuration",
                    json=original_config,
                    headers=headers,
                )


async def test_live_jellyfin_queue_ui_browser(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    node = shutil.which("node")
    playwright_module = REPO_ROOT / "frontend/node_modules/playwright/index.mjs"
    chromium = os.environ.get("PLAYWRIGHT_CHROMIUM_PATH", "/usr/bin/chromium")
    if node is None or not playwright_module.is_file() or not Path(chromium).is_file():
        pytest.skip(
            "live browser test requires Node, frontend npm dependencies and Chromium"
        )

    server_dir = env.root / "plugin-ui-server"
    library = server_dir / "library"
    state_dir = server_dir / "state"
    library.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    port = _free_port()
    log_handle = (server_dir / "server.log").open("w")
    server_env = {
        **os.environ,
        "ENHANCIA_LIBRARY": str(library),
        "ENHANCIA_STATE": str(state_dir),
        "ENHANCIA_HOST": "0.0.0.0",
        "ENHANCIA_PORT": str(port),
    }
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "enhancia_server",
        cwd=REPO_ROOT,
        env=server_env,
        stdout=log_handle,
        stderr=asyncio.subprocess.STDOUT,
    )
    plugin_id = "7c4f3e0a-2b8d-4d6c-9c69-1e8a5d2f6b41"
    jf_headers = live_jellyfin.auth_headers()
    original_config: dict[str, Any] | None = None
    try:
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=5.0
        ) as server:
            deadline = time.monotonic() + 20.0
            state_response: httpx.Response | None = None
            while time.monotonic() < deadline:
                if process.returncode is not None:
                    log_handle.flush()
                    pytest.fail(
                        "enhancia-server exited during browser UI test:\n"
                        + (server_dir / "server.log").read_text()[-3000:]
                    )
                try:
                    state_response = await server.get("/api/state")
                    if state_response.status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.1)
            assert state_response is not None and state_response.status_code == 200

            settings = state_response.json()["settings"]
            settings["jellyfin"] = {
                "url": live_jellyfin.url,
                "api_key": live_jellyfin.api_key,
            }
            # Keep the queued job inside enhancia-server instead of talking to local worker containers.
            settings["workers"] = {
                worker_id: "http://127.0.0.1:1" for worker_id in WORKER_IDS
            }
            updated = await server.put("/api/settings", json=settings)
            assert updated.status_code == 200, updated.text
            created = await server.post(
                "/api/pipelines",
                json={
                    "technical_name": "Upscale",
                    "display_name": "Upscale Display",
                    "stages": [{"worker": "realviformer", "options": {}}],
                },
            )
            assert created.status_code == 201, created.text
            pipeline = created.json()
            item_id = live_jellyfin.item_ids[SOURCE_PICK_MOVIE]

            async with httpx.AsyncClient(
                base_url=live_jellyfin.url, timeout=15.0
            ) as jellyfin:
                item_response = await jellyfin.get(
                    f"/Items/{item_id}",
                    params={"userId": live_jellyfin.user_id, "Fields": "Path,MediaSources"},
                    headers=jf_headers,
                )
                assert item_response.status_code == 200, item_response.text
                media_sources = item_response.json().get("MediaSources") or []
                alternate_source = next(
                    source
                    for source in media_sources
                    if isinstance(source, dict)
                    and str(source.get("Path") or "").endswith(f"/{SOURCE_PICK_ALT}")
                )
                alternate_source_id = str(alternate_source["Id"])
                existing = await jellyfin.get(
                    f"/Plugins/{plugin_id}/Configuration", headers=jf_headers
                )
                assert existing.status_code == 200, existing.text
                original_config = existing.json()
                config = (
                    dict(original_config) if isinstance(original_config, dict) else {}
                )
                config["EnhanciaUrl"] = f"http://host.docker.internal:{port}"
                configured = await jellyfin.post(
                    f"/Plugins/{plugin_id}/Configuration",
                    json=config,
                    headers=jf_headers,
                )
                assert configured.status_code == 204, configured.text

                browser_config = {
                    "jellyfinUrl": live_jellyfin.url,
                    "username": BOOTSTRAP_USER,
                    "password": BOOTSTRAP_PASSWORD,
                    "itemId": item_id,
                    "sourceId": alternate_source_id,
                    "pipelineId": pipeline["id"],
                    "queue": "priority",
                    "series": {
                        "itemId": live_jellyfin.show_id,
                        "episodeCount": len(live_jellyfin.episode_ids),
                    },
                }
                browser_env = {
                    **os.environ,
                    "ENHANCIA_LIVE_UI_CONFIG": json.dumps(browser_config),
                    "PLAYWRIGHT_CHROMIUM_PATH": chromium,
                }
                result = await asyncio.to_thread(
                    subprocess.run,
                    [node, str(REPO_ROOT / "tests/jellyfin_live_browser.mjs")],
                    cwd=REPO_ROOT,
                    env=browser_env,
                    capture_output=True,
                    text=True,
                    timeout=180.0,
                    check=False,
                )
                assert result.returncode == 0, (
                    "Jellyfin browser UI flow failed:\n"
                    f"{result.stdout}\n{result.stderr}"
                )

            loop = asyncio.get_running_loop()
            item_deadline = loop.time() + 10.0
            matches: list[dict[str, Any]] = []
            series_jobs: list[dict[str, Any]] = []
            episode_ids = set(live_jellyfin.episode_ids.values())
            while loop.time() < item_deadline:
                latest = await server.get("/api/state")
                assert latest.status_code == 200, latest.text
                items = latest.json()["items"]
                matches = [
                    item for item in items if item.get("jellyfin_item_id") == item_id
                ]
                series_jobs = [
                    item
                    for item in items
                    if item.get("jellyfin_item_id") in episode_ids
                ]
                if matches and len(series_jobs) == len(episode_ids):
                    break
                await asyncio.sleep(0.1)
            assert matches, "Browser queue action did not create an enhancia-server job"
            queued = matches[-1]
            assert queued["queue"] == "priority"
            assert queued["pipeline_snapshot"]["technical_name"] == "Upscale"
            assert queued["pipeline_snapshot"]["display_name"] == "Upscale Display"
            assert queued["jellyfin_item_id"] == item_id
            assert queued["source_relpath"] == f"jellyfin/{SOURCE_PICK_ALT}"
            assert queued["status"] == "cancelled"
            assert len(series_jobs) == len(episode_ids), series_jobs
            assert {job["jellyfin_item_id"] for job in series_jobs} == episode_ids
            assert all(job["status"] == "cancelled" for job in series_jobs), series_jobs
    finally:
        if original_config is not None:
            try:
                async with httpx.AsyncClient(
                    base_url=live_jellyfin.url, timeout=10.0
                ) as jellyfin:
                    await jellyfin.post(
                        f"/Plugins/{plugin_id}/Configuration",
                        json=original_config,
                        headers=jf_headers,
                    )
            except httpx.HTTPError:
                pass
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()
        log_handle.close()


async def test_live_jellyfin_reuses_source_and_selects_media_version(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    pipeline = await env.create_pipeline(
        "Source Prep", [{"worker": "realviformer", "options": {}}]
    )
    item_id = live_jellyfin.item_ids[SOURCE_PICK_MOVIE]
    primary = live_jellyfin.movie_file(SOURCE_PICK_MOVIE)
    alternate = primary.with_name(SOURCE_PICK_ALT)
    primary_bytes = primary.read_bytes()
    alternate_bytes = alternate.read_bytes()
    assert primary_bytes != alternate_bytes

    context = await env.client.get(f"/api/jellyfin/queue/{item_id}")
    assert context.status_code == 200, context.text
    sources = context.json()["item"]["sources"]
    assert len(sources) == 2, sources
    primary_source = next(source for source in sources if source["default"])
    alternate_source = next(source for source in sources if not source["default"])
    assert primary_source["filename"] == primary.name
    assert alternate_source["filename"] == SOURCE_PICK_ALT
    assert primary_source["mkv"] is True
    assert alternate_source["mkv"] is True

    first = await env.client.post(
        f"/api/jellyfin/queue/{item_id}",
        json={"pipeline_id": pipeline["id"], "queue": "normal"},
    )
    assert first.status_code == 201, first.text
    first_id = first.json()["item_ids"][0]
    await env.wait_item(
        first_id,
        lambda item: item["status"] in ("queued", "running"),
        timeout=20.0,
    )
    downloaded = env.library / "jellyfin" / primary.name
    assert downloaded.read_bytes() == primary_bytes
    first_queued = await env.item(first_id)
    assert first_queued["source_relpath"] == f"jellyfin/{primary.name}"
    cancelled = await env.client.post(f"/api/items/{first_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    await env.wait_status(first_id, "cancelled", timeout=20.0)

    # Re-queueing the same Jellyfin source reuses the cached library file.
    second = await env.client.post(
        f"/api/jellyfin/queue/{item_id}",
        json={"pipeline_id": pipeline["id"], "queue": "normal"},
    )
    assert second.status_code == 201, second.text
    assert second.json()["added"] == 1
    second_id = second.json()["item_ids"][0]
    second_created = await env.item(second_id)
    assert second_created["status"] in ("downloading", "queued", "running")
    await env.wait_item(
        second_id,
        lambda item: item["status"] in ("queued", "running"),
        timeout=20.0,
    )
    second_queued = await env.item(second_id)
    assert second_queued["source_relpath"] == f"jellyfin/{primary.name}"
    assert sorted(path.name for path in (env.library / "jellyfin").iterdir()) == [
        primary.name
    ]
    await env.client.post(f"/api/items/{second_id}/cancel")
    await env.wait_status(second_id, "cancelled", timeout=20.0)

    # Selecting the alternate Jellyfin media source downloads that file instead.
    selected = await env.client.post(
        f"/api/jellyfin/queue/{item_id}",
        json={
            "pipeline_id": pipeline["id"],
            "queue": "normal",
            "source_id": alternate_source["id"],
        },
    )
    assert selected.status_code == 201, selected.text
    selected_id = selected.json()["item_ids"][0]
    await env.wait_item(
        selected_id,
        lambda item: item["status"] in ("queued", "running"),
        timeout=20.0,
    )
    selected_item = await env.item(selected_id)
    assert selected_item["jellyfin_item_id"] == item_id
    assert selected_item["source_relpath"] == f"jellyfin/{SOURCE_PICK_ALT}"
    assert (env.library / "jellyfin" / SOURCE_PICK_ALT).read_bytes() == alternate_bytes
    await env.client.post(f"/api/items/{selected_id}/cancel")
    await env.wait_status(selected_id, "cancelled", timeout=20.0)


async def test_live_jellyfin_queues_whole_series_and_single_episode(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    pipeline = await env.create_pipeline(
        "Episode Prep", [{"worker": "realviformer", "options": {}}]
    )
    episode_files = sorted(live_jellyfin.episode_ids)

    series_context = await env.client.get(
        f"/api/jellyfin/queue/{live_jellyfin.show_id}"
    )
    assert series_context.status_code == 200, series_context.text
    series_item = series_context.json()["item"]
    assert series_item["type"] == "Series"
    assert series_item["queueable"] is True
    assert series_item["target_count"] == len(episode_files)
    assert series_item["skipped_count"] == 0

    single_id = live_jellyfin.episode_ids[episode_files[0]]
    episode_context = await env.client.get(f"/api/jellyfin/queue/{single_id}")
    assert episode_context.status_code == 200, episode_context.text
    episode_item = episode_context.json()["item"]
    assert episode_item["type"] == "Episode"
    assert episode_item["queueable"] is True
    assert episode_item["target_count"] == 1

    episode_created = await env.client.post(
        f"/api/jellyfin/queue/{single_id}",
        json={"pipeline_id": pipeline["id"], "queue": "normal"},
    )
    assert episode_created.status_code == 201, episode_created.text
    assert episode_created.json()["added"] == 1
    single_job_id = episode_created.json()["item_ids"][0]
    await env.wait_item(
        single_job_id,
        lambda item: item["status"] in ("queued", "running"),
        timeout=20.0,
    )
    single_job = await env.item(single_job_id)
    assert single_job["jellyfin_item_id"] == single_id
    assert single_job["source_relpath"] == f"jellyfin/{episode_files[0]}"
    await env.client.post(f"/api/items/{single_job_id}/cancel")
    await env.wait_status(single_job_id, "cancelled", timeout=20.0)

    series_created = await env.client.post(
        f"/api/jellyfin/queue/{live_jellyfin.show_id}",
        json={"pipeline_id": pipeline["id"], "queue": "normal"},
    )
    assert series_created.status_code == 201, series_created.text
    assert series_created.json()["added"] == len(episode_files)
    series_job_ids = series_created.json()["item_ids"]
    for job_id in series_job_ids:
        await env.wait_item(
            job_id,
            lambda item: item["status"] in ("queued", "running"),
            timeout=20.0,
        )
    state = await env.get_state()
    series_jobs = [
        item for item in state["items"] if item["id"] in set(series_job_ids)
    ]
    assert {item["jellyfin_item_id"] for item in series_jobs} == set(
        live_jellyfin.episode_ids.values()
    )
    assert {
        item["source_relpath"].rsplit("/", 1)[-1] for item in series_jobs
    } == set(episode_files)
    for job_id in series_job_ids:
        cancelled = await env.client.post(f"/api/items/{job_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        await env.wait_status(job_id, "cancelled", timeout=20.0)
    queued_context = await env.client.get(
        f"/api/jellyfin/queue/{live_jellyfin.show_id}"
    )
    assert queued_context.status_code == 200, queued_context.text
    assert queued_context.json()["active_jobs"] == []


async def test_live_jellyfin_settings_browse_deliver_and_collision(env: Harness, live_jellyfin: LiveJellyfin) -> None:
    await configure_jellyfin(env, live_jellyfin)
    item_id = live_jellyfin.item_ids["Test Movie (2024)"]
    original = live_jellyfin.movie_file("Test Movie (2024)")
    original_bytes = original.read_bytes()
    movie_dir = live_jellyfin.movie_dir("Test Movie (2024)")

    tested = await env.client.post("/api/jellyfin/test")
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["version"].startswith("12.4")
    assert body["plugin_ready"] is True
    assert body["plugin_version"] == "1.2.0.0"
    assert body["library_count"] >= 1

    libraries = await env.client.get("/api/jellyfin/libraries")
    assert libraries.status_code == 200, libraries.text
    assert any(
        entry["id"] == live_jellyfin.library_id and entry["name"] == "Movies"
        for entry in libraries.json()
    )

    listing = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": live_jellyfin.library_id, "search": "Test Movie"},
    )
    assert listing.status_code == 200, listing.text
    listed = next(
        entry for entry in listing.json()["items"] if entry["id"] == item_id
    )
    assert listed["mkv"] is True
    assert listed["filename"] == "Test Movie (2024).mkv"

    detail = await env.client.get(f"/api/jellyfin/items/{item_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["filename"] == "Test Movie (2024).mkv"

    wrong_key = await env.client.post(
        "/api/jellyfin/test", json={"url": live_jellyfin.url, "api_key": "wrong-key"}
    )
    assert wrong_key.status_code == 502
    assert "rejected" in wrong_key.json()["detail"].lower()

    other_items = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": live_jellyfin.library_id, "search": "Other Movie"},
    )
    assert other_items.status_code == 200, other_items.text
    other = next(
        entry
        for entry in other_items.json()["items"]
        if entry["id"] == live_jellyfin.item_ids["Other Movie (2023)"]
    )
    assert other["mkv"] is False
    assert other["filename"] == "Other Movie (2023).mp4"
    other_detail = await env.client.get(
        f"/api/jellyfin/items/{live_jellyfin.item_ids['Other Movie (2023)']}"
    )
    assert other_detail.status_code == 400
    assert "MKV" in other_detail.json()["detail"]

    pipeline = await env.create_pipeline(
        "Upscale", [{"worker": "realviformer", "options": {}}]
    )
    other_item = await env.client.post(
        "/api/items",
        json={
            "source": {
                "type": "jellyfin",
                "item_id": live_jellyfin.item_ids["Other Movie (2023)"],
            },
            "pipeline_id": pipeline["id"],
        },
    )
    assert other_item.status_code == 400
    assert "MKV" in other_item.json()["detail"]
    created = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "jellyfin", "item_id": item_id},
            "pipeline_id": pipeline["id"],
        },
    )
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["status"] == "downloading"
    assert item["source_relpath"] == "jellyfin/Test Movie (2024).mkv"
    assert item["jellyfin_delivery_state"] == "scheduled"

    queued = await env.wait_item(
        item["id"], lambda entry: entry["status"] in ("queued", "running"), timeout=20.0
    )
    assert (env.library / "jellyfin" / "Test Movie (2024).mkv").read_bytes() == original_bytes
    job = await active_job_for_item(env, "realviformer", queued)
    env.workers["realviformer"].complete_job(job)
    delivered = await env.wait_item(
        item["id"],
        lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        timeout=30.0,
    )
    delivered_host = movie_dir / "Test Movie (2024) - Enhanced (Upscale).mkv"
    assert delivered_host.is_file()
    assert delivered_host.read_bytes() == (
        env.library / delivered["output_relpath"]
    ).read_bytes()
    assert original.read_bytes() == original_bytes
    assert delivered["jellyfin_delivery_path"].endswith(
        "/Test Movie (2024) - Enhanced (Upscale).mkv"
    )
    marker = movie_dir / f".enhancia-upload-{item['id']}.json"
    assert marker.is_file()
    marker_data = json.loads(marker.read_text())
    assert marker_data["path"].endswith("/Test Movie (2024) - Enhanced (Upscale).mkv")

    paths = await asyncio.to_thread(
        wait_for_media_source,
        live_jellyfin,
        item_id,
        "/Test Movie (2024) - Enhanced (Upscale).mkv",
        timeout=25.0,
    )
    assert any(path.endswith("/Test Movie (2024).mkv") for path in paths)

    rerun = await env.client.post(
        f"/api/items/{item['id']}/rerun", json={"queue": "normal"}
    )
    assert rerun.status_code == 201, rerun.text
    second = rerun.json()
    queued_second = await env.wait_item(
        second["id"], lambda entry: entry["status"] in ("queued", "running"), timeout=20.0
    )
    job2 = await active_job_for_item(env, "realviformer", queued_second)
    env.workers["realviformer"].complete_job(job2)
    delivered_second = await env.wait_item(
        second["id"],
        lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        timeout=30.0,
    )
    collision = movie_dir / "Test Movie (2024) - Enhanced (Upscale) 2.mkv"
    assert collision.is_file()
    assert delivered_second["jellyfin_delivery_path"].endswith(
        "/Test Movie (2024) - Enhanced (Upscale) 2.mkv"
    )
    assert original.read_bytes() == original_bytes


async def test_live_jellyfin_plugin_validation_idempotency_and_concurrency(
    live_jellyfin: LiveJellyfin,
) -> None:
    name = "Plugin Check (2025)"
    item_id = live_jellyfin.item_ids[name]
    movie_dir = live_jellyfin.movie_dir(name)
    payload = b"live-plugin-payload-" * 100_000

    async def upload(item: str, filename: str, upload_id: str, content: bytes) -> httpx.Response:
        return await asyncio.to_thread(
            live_jellyfin.upload, item, filename, upload_id, content
        )

    async with httpx.AsyncClient(base_url=live_jellyfin.url, timeout=30.0) as client:
        ping = await client.get(
            "/Enhancia/Ping", headers=live_jellyfin.auth_headers()
        )
        assert ping.status_code == 200, ping.text
        assert ping.json()["status"] == "ok"
        assert ping.json()["version"] == "1.2.0.0"
        assert "rename-original" in ping.json()["features"]
        assert "queue-ui" in ping.json()["features"]
        wrong_auth = await client.get(
            "/Enhancia/Ping",
            headers={"Authorization": 'MediaBrowser Token="wrong-key"'},
        )
        assert wrong_auth.status_code == 401

    unauthorized_upload = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        f"{name} - Unauthorized.mkv",
        "unauthorized-upload",
        b"unauthorized",
        headers={},
    )
    assert unauthorized_upload.status_code in (401, 403), unauthorized_upload.text
    wrong_token_upload = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        f"{name} - Wrong Token.mkv",
        "wrong-token-upload",
        b"wrong-token",
        headers={"Authorization": 'MediaBrowser Token="wrong-key"'},
    )
    assert wrong_token_upload.status_code == 401, wrong_token_upload.text
    assert not (movie_dir / f"{name} - Unauthorized.mkv").exists()
    assert not (movie_dir / f"{name} - Wrong Token.mkv").exists()
    missing_item = await upload(
        "f0000000000000000000000000000001",
        "Missing Item.mkv",
        "missing-item",
        b"missing-item",
    )
    assert missing_item.status_code == 404, missing_item.text
    assert "not found" in missing_item.text.lower()

    bad_name = await upload(item_id, "Bad: Name.mkv", "bad-name", payload)
    assert bad_name.status_code == 400, bad_name.text
    bad_original = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        "Valid Rename.mkv",
        "bad-original",
        payload,
        original_filename="Bad: Name.mkv",
    )
    assert bad_original.status_code == 400, bad_original.text
    same_original = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        "Same Name.mkv",
        "same-original",
        payload,
        original_filename="Same Name.mkv",
    )
    assert same_original.status_code == 400, same_original.text
    empty = await upload(item_id, "Empty.mkv", "empty", b"")
    assert empty.status_code == 400, empty.text
    missing_id = await upload(item_id, "Missing.mkv", "", payload)
    assert missing_id.status_code == 400, missing_id.text
    not_video = await upload(
        live_jellyfin.library_id, "Folder.mkv", "folder", payload
    )
    assert not_video.status_code == 400, not_video.text
    non_mkv = await upload(
        live_jellyfin.item_ids["Other Movie (2023)"],
        "Other Movie (2023) - Upscale.mkv",
        "non-mkv",
        b"not-mkv-item",
    )
    assert non_mkv.status_code == 400, non_mkv.text
    assert "MKV" in non_mkv.text

    for upload_id, payload_text in (("bad-array", "[]"), ("bad-path-type", '{"path": 123}')):
        marker = movie_dir / f".enhancia-upload-{upload_id}.json"
        marker.write_text(payload_text)
        response = await upload(
            item_id, f"{name} - Marker {upload_id}.mkv", upload_id, b"marker-test"
        )
        assert response.status_code == 201, response.text
        recovered = json.loads(marker.read_text())
        assert recovered["path"].endswith(f"/{name} - Marker {upload_id}.mkv")

    concurrent_filename = f"{name} - Concurrent.mkv"
    concurrent_upload = "concurrent-upload"
    token = live_jellyfin.api_key

    async with httpx.AsyncClient(base_url=live_jellyfin.url, timeout=30.0) as client:
        headers = {
            "Authorization": f'MediaBrowser Token="{token}"',
            "Content-Type": "application/octet-stream",
        }
        first, second = await asyncio.gather(
            client.post(
                f"/Enhancia/Upload/{item_id}",
                params={"filename": concurrent_filename, "uploadId": concurrent_upload},
                headers=headers,
                content=payload,
            ),
            client.post(
                f"/Enhancia/Upload/{item_id}",
                params={"filename": concurrent_filename, "uploadId": concurrent_upload},
                headers=headers,
                content=payload,
            ),
        )
    statuses = sorted([first.status_code, second.status_code])
    assert statuses in ([200, 200], [200, 201]), (first.text, second.text)
    assert first.json()["path"] == second.json()["path"]
    concurrent_files = list(movie_dir.glob(f"{name} - Concurrent*.mkv"))
    assert [path.name for path in concurrent_files] == [concurrent_filename]
    assert concurrent_files[0].read_bytes() == payload

    retry = await upload(
        item_id, concurrent_filename, concurrent_upload, payload
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["path"] == first.json()["path"]

    collision = await upload(
        item_id, concurrent_filename, "collision-upload", payload
    )
    assert collision.status_code == 201, collision.text
    assert collision.json()["filename"] == f"{name} - Concurrent 2.mkv"
    assert (movie_dir / f"{name} - Concurrent 2.mkv").is_file()

    long_name = "L" * 216 + ".mkv"
    first_long = await upload(item_id, long_name, "long-one", b"long-one")
    assert first_long.status_code == 201, first_long.text
    assert first_long.json()["filename"] == long_name
    second_long = await upload(item_id, long_name, "long-two", b"long-two")
    assert second_long.status_code == 201, second_long.text
    second_name = second_long.json()["filename"]
    assert second_name.endswith(" 2.mkv")
    assert len(second_name.encode("utf-8")) <= 220
    assert (movie_dir / second_name).is_file()

    movie_dir.chmod(0o555)
    try:
        denied = await upload(
            item_id, f"{name} - Denied.mkv", "denied-upload", b"denied"
        )
        assert denied.status_code == 403, denied.text
        assert "cannot write" in denied.text.lower()
    finally:
        movie_dir.chmod(0o755)

    rollback_name = "Rollback Movie (2019)"
    rollback_item_id = live_jellyfin.item_ids[rollback_name]
    rollback_file = live_jellyfin.movie_file(rollback_name)
    rollback_dir = rollback_file.parent
    rollback_bytes = rollback_file.read_bytes()
    blocker = rollback_dir / ".enhancia-upload-rollback.json"
    blocker.mkdir()
    try:
        failed_rollback = await asyncio.to_thread(
            live_jellyfin.upload,
            rollback_item_id,
            f"{rollback_name}.mkv",
            "rollback",
            b"rollback-enhanced-bytes",
            original_filename=f"{rollback_name} - Original.mkv",
        )
        assert failed_rollback.status_code == 500, failed_rollback.text
    finally:
        blocker.rmdir()
    assert rollback_file.is_file()
    assert rollback_file.read_bytes() == rollback_bytes
    assert not (rollback_dir / f"{rollback_name} - Original.mkv").exists()
    assert sorted(
        path.name
        for path in rollback_dir.iterdir()
        if path.name.startswith(".enhancia-upload-") or path.name.endswith(".tmp")
    ) == []
    rollback_item = await asyncio.to_thread(live_jellyfin.item, rollback_item_id)
    assert rollback_item.status_code == 200, rollback_item.text
    assert str(rollback_item.json().get("Path") or "").endswith(
        f"/{rollback_name}.mkv"
    )


async def test_live_jellyfin_range_download_resumes_and_resets_partial_files(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    name = "Test Movie (2024)"
    item_id = live_jellyfin.item_ids[name]
    original = live_jellyfin.movie_file(name).read_bytes()

    partial = env.root / "partial-download.mkv"
    partial.write_bytes(original[: len(original) // 2])
    progress: list[float] = []
    await env.app.state.jellyfin.download_item(item_id, partial, progress.append)
    assert partial.read_bytes() == original
    assert progress[-1] == 100.0

    oversize = env.root / "oversize-download.mkv"
    oversize.write_bytes(original + b"stale-tail")
    reset_progress: list[float] = []
    await env.app.state.jellyfin.download_item(item_id, oversize, reset_progress.append)
    assert oversize.read_bytes() == original
    assert reset_progress[-1] == 100.0


async def test_live_jellyfin_preview_downloads_but_never_delivers(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    name = "Preview Movie (2022)"
    item_id = live_jellyfin.item_ids[name]
    original = live_jellyfin.movie_file(name)
    original_bytes = original.read_bytes()
    movie_dir = live_jellyfin.movie_dir(name)

    pipeline = await env.create_pipeline(
        "Preview", [{"worker": "realviformer", "options": {}}]
    )
    created = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_jellyfin_id": item_id,
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert created.status_code == 201, created.text
    session = created.json()
    assert session["source_relpath"] == "jellyfin/Preview Movie (2022).mkv"
    assert session["source_jellyfin_id"] == item_id
    state = await env.wait_for(
        lambda current: any(
            entry["id"] == session["id"]
            and entry["clip_status"] in ("ready", "failed")
            for entry in current["preview_sessions"]
        ),
        timeout=25.0,
        message="Jellyfin preview clip ready or failed",
    )
    saved_session = next(
        entry for entry in state["preview_sessions"] if entry["id"] == session["id"]
    )
    assert saved_session["clip_status"] == "ready", saved_session
    assert (env.library / "jellyfin" / "Preview Movie (2022).mkv").read_bytes() == original_bytes
    assert original.read_bytes() == original_bytes
    item = next(entry for entry in state["items"] if entry["session_id"] == session["id"])
    job = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].complete_job(job)
    await env.wait_item(item["id"], lambda entry: entry["status"] == "completed", timeout=20.0)
    await asyncio.sleep(0.2)

    assert sorted(path.name for path in movie_dir.iterdir()) == [f"{name}.mkv"]
    assert original.read_bytes() == original_bytes


async def test_live_jellyfin_rename_original_preserves_metadata_and_versions(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    name = "Wrong Name Movie (2021)"
    item_id = live_jellyfin.item_ids[name]
    original = live_jellyfin.movie_file(name)
    original_bytes = original.read_bytes()
    movie_dir = live_jellyfin.movie_dir(name)

    detail = await env.client.get(f"/api/jellyfin/items/{item_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["filename"] == "A1_00.mkv"
    assert detail.json()["canonical_stem"] == name

    updated = await asyncio.to_thread(
        live_jellyfin.update_item,
        item_id,
        {
            "Name": "Preserved Movie",
            "Overview": "Preserved custom overview",
            "ProductionYear": 2021,
            "ProviderIds": {"Imdb": "tt1234567"},
        },
    )
    assert updated.status_code in (200, 204), updated.text
    played = await asyncio.to_thread(live_jellyfin.mark_played, item_id)
    assert played.status_code in (200, 204), played.text

    pipeline = await env.create_pipeline(
        "Upscale", [{"worker": "realviformer", "options": {}}]
    )
    created = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "jellyfin", "item_id": item_id},
            "pipeline_id": pipeline["id"],
            "jellyfin_rename_original": True,
        },
    )
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["jellyfin_original_filename"] == f"{name} - Original.mkv"
    queued = await env.wait_item(
        item["id"], lambda entry: entry["status"] in ("queued", "running"), timeout=20.0
    )
    job = await active_job_for_item(env, "realviformer", queued)
    env.workers["realviformer"].complete_job(job)
    delivered = await env.wait_item(
        item["id"],
        lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        timeout=30.0,
    )
    enhanced = movie_dir / f"{name} - Enhanced (Upscale).mkv"
    renamed_original = movie_dir / f"{name} - Original.mkv"
    assert enhanced.is_file()
    assert renamed_original.is_file()
    assert not original.exists()
    assert renamed_original.read_bytes() == original_bytes
    assert enhanced.read_bytes() == (
        env.library / delivered["output_relpath"]
    ).read_bytes()
    assert delivered["jellyfin_delivery_path"].endswith(
        f"/{name} - Enhanced (Upscale).mkv"
    )
    assert delivered["jellyfin_original_path"].endswith(f"/{name} - Original.mkv")
    new_item_id = delivered["jellyfin_item_id"]
    assert new_item_id != item_id

    preserved = await asyncio.to_thread(
        live_jellyfin.item,
        new_item_id,
        "Path,MediaSources,Overview,ProviderIds,ProductionYear",
    )
    assert preserved.status_code == 200, preserved.text
    metadata = preserved.json()
    assert metadata["Overview"] == "Preserved custom overview"
    assert metadata["ProviderIds"]["Imdb"] == "tt1234567"
    assert metadata["ProductionYear"] == 2021
    paths = await asyncio.to_thread(
        wait_for_media_source,
        live_jellyfin,
        new_item_id,
        f"/{name} - Original.mkv",
        timeout=25.0,
    )
    assert any(path.endswith(f"/{name} - Enhanced (Upscale).mkv") for path in paths)
    assert any(path.endswith(f"/{name} - Original.mkv") for path in paths)
    user_item = await asyncio.to_thread(live_jellyfin.user_item, new_item_id)
    assert user_item.status_code == 200, user_item.text
    assert user_item.json().get("UserData", {}).get("Played") is True

    rerun = await env.client.post(f"/api/items/{item['id']}/rerun")
    assert rerun.status_code == 201, rerun.text
    rerun_id = rerun.json()["id"]
    queued2 = await env.wait_item(
        rerun_id, lambda entry: entry["status"] in ("queued", "running"), timeout=20.0
    )
    job2 = await active_job_for_item(env, "realviformer", queued2)
    env.workers["realviformer"].complete_job(job2)
    delivered2 = await env.wait_item(
        rerun_id,
        lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        timeout=30.0,
    )
    assert delivered2["jellyfin_delivery_path"].endswith(
        "/A1_00 - Enhanced (Upscale).mkv"
    )
    assert (movie_dir / "A1_00 - Enhanced (Upscale).mkv").is_file()
    assert delivered2["jellyfin_original_path"] is None
    assert renamed_original.read_bytes() == original_bytes
    assert not (movie_dir / f"{name} - Original 2.mkv").exists()


def _external_subtitles(item: dict[str, Any]) -> list[dict[str, Any]]:
    streams = item.get("MediaStreams")
    if not isinstance(streams, list):
        return []
    return [
        stream
        for stream in streams
        if isinstance(stream, dict)
        and stream.get("Type") == "Subtitle"
        and (
            stream.get("IsExternal") is True
            or str(stream.get("Path") or "").lower().endswith(".srt")
        )
    ]


def _wait_container_files(
    container: str, directory: str, expected: list[str], timeout: float = 5.0
) -> list[str]:
    deadline = time.monotonic() + timeout
    last: list[str] = []
    while time.monotonic() < deadline:
        last = _container_files(container, directory)
        if last == sorted(expected):
            return last
        time.sleep(0.05)
    return last


async def test_live_jellyfin_browse_filters_sorts_and_totals(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    libraries = await env.client.get("/api/jellyfin/libraries", params={"refresh": "true"})
    assert libraries.status_code == 200, libraries.text
    by_name = {entry["name"]: entry["id"] for entry in libraries.json()}
    assert "Movies" in by_name and "Shows" in by_name
    movies_library = by_name["Movies"]
    shows_library = by_name["Shows"]

    all_movies = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": movies_library, "limit": 1},
    )
    assert all_movies.status_code == 200, all_movies.text
    all_total = all_movies.json()["total"]
    assert all_total >= len(MOVIES), all_movies.json()

    movies_only = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": movies_library, "item_type": "movies", "limit": 1},
    )
    assert movies_only.status_code == 200, movies_only.text
    assert movies_only.json()["total"] == all_total

    no_episodes = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": movies_library, "item_type": "episodes", "limit": 1},
    )
    assert no_episodes.status_code == 200, no_episodes.text
    assert no_episodes.json()["total"] == 0

    episodes = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": shows_library, "item_type": "episodes", "limit": 10},
    )
    assert episodes.status_code == 200, episodes.text
    assert episodes.json()["total"] == len(SHOW_EPISODE_FILES)
    assert len(episodes.json()["items"]) == len(SHOW_EPISODE_FILES)

    by_year = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": movies_library, "sort": "year", "limit": 3},
    )
    assert by_year.status_code == 200, by_year.text
    assert "Plugin Check" in by_year.json()["items"][0]["name"], by_year.json()

    recent = await env.client.get(
        "/api/jellyfin/items",
        params={"library_id": movies_library, "sort": "recent", "limit": 3},
    )
    assert recent.status_code == 200, recent.text
    assert len(recent.json()["items"]) == 3

    later_page = await env.client.get(
        "/api/jellyfin/items",
        params={
            "library_id": movies_library,
            "start": 1,
            "limit": 2,
            "with_total": "false",
        },
    )
    assert later_page.status_code == 200, later_page.text
    body = later_page.json()
    assert body["total"] is None
    assert len(body["items"]) == 2


async def test_live_jellyfin_aborted_upload_disk_full_and_concurrency(
    live_jellyfin: LiveJellyfin,
) -> None:
    movie_dir = live_jellyfin.movie_dir(AUDIT_FAILURE_MOVIE)
    container_dir = f"/media/Movies/{AUDIT_FAILURE_MOVIE}"
    original = live_jellyfin.movie_file(AUDIT_FAILURE_MOVIE)
    original_bytes = original.read_bytes()
    original_name = original.name
    item_id = live_jellyfin.item_ids[AUDIT_FAILURE_MOVIE]
    assert sorted(path.name for path in movie_dir.iterdir()) == [original_name]
    assert _container_files(live_jellyfin.container, container_dir) == [original_name]

    partial = b"partial-upload-" * 1000
    _aborted_upload(
        live_jellyfin.url,
        item_id,
        f"{AUDIT_FAILURE_MOVIE} - Aborted.mkv",
        "audit-aborted",
        live_jellyfin.api_key,
        declared_length=len(partial) + 500_000,
        partial_body=partial,
    )
    _aborted_upload(
        live_jellyfin.url,
        item_id,
        f"{AUDIT_FAILURE_MOVIE} - Enhanced (Upscale).mkv",
        "audit-aborted-rename",
        live_jellyfin.api_key,
        declared_length=len(partial) + 500_000,
        partial_body=partial,
        original_filename=f"{AUDIT_FAILURE_MOVIE} - Original.mkv",
    )
    assert _wait_container_files(
        live_jellyfin.container, container_dir, [original_name]
    ) == [original_name]
    assert original.read_bytes() == original_bytes

    payload_a = b"concurrent-a-" * 1000
    payload_b = b"concurrent-b-" * 2000
    results = await asyncio.gather(
        asyncio.to_thread(
            live_jellyfin.upload,
            item_id,
            f"{AUDIT_FAILURE_MOVIE} - Concurrent A.mkv",
            "audit-concurrent-a",
            payload_a,
        ),
        asyncio.to_thread(
            live_jellyfin.upload,
            item_id,
            f"{AUDIT_FAILURE_MOVIE} - Concurrent B.mkv",
            "audit-concurrent-b",
            payload_b,
        ),
    )
    assert [response.status_code for response in results] == [201, 201], [
        response.text for response in results
    ]
    assert (movie_dir / f"{AUDIT_FAILURE_MOVIE} - Concurrent A.mkv").read_bytes() == payload_a
    assert (movie_dir / f"{AUDIT_FAILURE_MOVIE} - Concurrent B.mkv").read_bytes() == payload_b
    assert original.read_bytes() == original_bytes



async def test_live_jellyfin_rename_preserves_sidecars_metadata_users_and_image(
    env: Harness, live_jellyfin: LiveJellyfin, tmp_path: Path
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    name = AUDIT_RENAME_MOVIE
    item_id = live_jellyfin.item_ids[name]
    movie_dir = live_jellyfin.movie_dir(name)
    original = live_jellyfin.movie_file(name)
    original_bytes = original.read_bytes()
    headers = live_jellyfin.auth_headers()

    with httpx.Client(base_url=live_jellyfin.url, timeout=15.0) as client:
        detail_before = client.get(
            f"/Items/{item_id}",
            params={
                "userId": live_jellyfin.user_id,
                "Fields": "Path,MediaSources,MediaStreams,Overview,ProviderIds,ProductionYear",
            },
            headers=headers,
        )
        assert detail_before.status_code == 200, detail_before.text
        before_body = detail_before.json()
        deadline = time.monotonic() + 45.0
        while not _external_subtitles(before_body) and time.monotonic() < deadline:
            time.sleep(0.25)
            refreshed = client.get(
                f"/Items/{item_id}",
                params={
                    "userId": live_jellyfin.user_id,
                    "Fields": "Path,MediaSources,MediaStreams,Overview,ProviderIds,ProductionYear",
                },
                headers=headers,
            )
            if refreshed.status_code == 200:
                before_body = refreshed.json()
        assert _external_subtitles(before_body), before_body

        poster = tmp_path / "poster.png"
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
                "color=c=red:s=64x48:d=1",
                "-frames:v",
                "1",
                str(poster),
            ],
            check=True,
        )
        png = poster.read_bytes()
        admin_auth = client.post(
            "/Users/AuthenticateByName",
            json={"Username": BOOTSTRAP_USER, "Pw": BOOTSTRAP_PASSWORD},
            headers={
                "Authorization": (
                    'MediaBrowser Client="EnhanciaAudit", Device="pytest", '
                    'DeviceId="enhancia-audit", Version="1.0"'
                )
            },
        )
        assert admin_auth.status_code == 200, admin_auth.text
        admin_token = str(admin_auth.json()["AccessToken"])
        image_headers = {"Authorization": f'MediaBrowser Token="{admin_token}"'}
        uploaded_image = client.post(
            f"/Items/{item_id}/Images/Primary",
            headers={**image_headers, "Content-Type": "image/png"},
            content=base64.b64encode(png),
        )
        assert uploaded_image.status_code in (200, 204), (
            uploaded_image.status_code,
            uploaded_image.text,
        )
        image_before = client.get(
            f"/Items/{item_id}/Images/Primary", headers=image_headers
        )
        assert image_before.status_code == 200, image_before.text
        assert len(image_before.content) > 0

        second_user = client.post(
            "/Users/New", headers=headers, json={"Name": "audit-second-user"}
        )
        assert second_user.status_code == 200, second_user.text
        second_user_id = str(second_user.json()["Id"])
        assert second_user_id != live_jellyfin.user_id

        expected_user_data: dict[str, dict[str, Any]] = {}
        for uid, ticks in (
            (live_jellyfin.user_id, 12_345_678),
            (second_user_id, 87_654_321),
        ):
            played = client.post(
                f"/Users/{uid}/PlayedItems/{item_id}", headers=headers
            )
            assert played.status_code in (200, 204), played.text
            favorite = client.post(
                f"/Users/{uid}/FavoriteItems/{item_id}", headers=headers
            )
            assert favorite.status_code in (200, 204), favorite.text
            current = client.get(f"/Users/{uid}/Items/{item_id}", headers=headers)
            assert current.status_code == 200, current.text
            current_data = current.json().get("UserData") or {}
            updated = client.post(
                f"/Users/{uid}/Items/{item_id}/UserData",
                headers=headers,
                json={
                    "PlaybackPositionTicks": ticks,
                    "Played": True,
                    "IsFavorite": True,
                    "PlayCount": current_data.get("PlayCount", 1),
                    "LastPlayedDate": current_data.get("LastPlayedDate"),
                },
            )
            assert updated.status_code in (200, 204), updated.text
            stored = client.get(f"/Users/{uid}/Items/{item_id}", headers=headers)
            assert stored.status_code == 200, stored.text
            expected_user_data[uid] = stored.json().get("UserData") or {}
            assert expected_user_data[uid].get("Played") is True
            assert expected_user_data[uid].get("IsFavorite") is True
            assert int(expected_user_data[uid].get("PlaybackPositionTicks") or 0) == ticks

        final_before = client.get(
            f"/Items/{item_id}",
            params={
                "userId": live_jellyfin.user_id,
                "Fields": "Path,MediaSources,MediaStreams,Overview,ProviderIds,ProductionYear",
            },
            headers=headers,
        )
        assert final_before.status_code == 200, final_before.text
        before_body = final_before.json()
        assert before_body.get("Overview") == "Audit NFO plot"
        assert _external_subtitles(before_body), before_body.get("MediaStreams")

    pipeline = await env.create_pipeline(
        "Upscale", [{"worker": "realviformer", "options": {}}]
    )
    created = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "jellyfin", "item_id": item_id},
            "pipeline_id": pipeline["id"],
            "jellyfin_rename_original": True,
        },
    )
    assert created.status_code == 201, created.text
    item = created.json()
    queued = await env.wait_item(
        item["id"], lambda entry: entry["status"] in ("queued", "running"), timeout=20.0
    )
    job = await active_job_for_item(env, "realviformer", queued)
    env.workers["realviformer"].complete_job(job)
    delivered = await env.wait_item(
        item["id"],
        lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        timeout=30.0,
    )

    enhanced = movie_dir / f"{name} - Enhanced (Upscale).mkv"
    renamed_original = movie_dir / f"{name} - Original.mkv"
    assert enhanced.is_file()
    assert renamed_original.is_file()
    assert not original.exists()
    assert renamed_original.read_bytes() == original_bytes
    assert enhanced.read_bytes() == (
        env.library / delivered["output_relpath"]
    ).read_bytes()
    renamed_subtitle = movie_dir / f"{name} - Original.en.srt"
    renamed_nfo = movie_dir / f"{name} - Original.nfo"
    assert renamed_subtitle.is_file()
    assert renamed_nfo.is_file()
    assert not (movie_dir / f"{name}.en.srt").exists()
    assert not (movie_dir / f"{name}.nfo").exists()
    assert delivered["jellyfin_original_path"].endswith(f"/{renamed_original.name}")
    new_item_id = delivered["jellyfin_item_id"]
    assert new_item_id != item_id

    with httpx.Client(base_url=live_jellyfin.url, timeout=15.0) as client:
        detail_deadline = time.monotonic() + 25.0
        after_body: dict[str, Any] = {}
        while time.monotonic() < detail_deadline:
            detail_after = client.get(
                f"/Items/{new_item_id}",
                params={
                    "userId": live_jellyfin.user_id,
                    "Fields": "Path,MediaSources,MediaStreams,Overview,ProviderIds,ProductionYear",
                },
                headers=headers,
            )
            if detail_after.status_code == 200:
                after_body = detail_after.json()
                paths = [
                    str(source.get("Path") or "")
                    for source in (after_body.get("MediaSources") or [])
                    if isinstance(source, dict)
                ]
                if any(path.endswith(enhanced.name) for path in paths) and any(
                    path.endswith(renamed_original.name) for path in paths
                ):
                    break
            time.sleep(0.25)
        assert after_body, "renamed Jellyfin item did not become available"
        assert after_body.get("Name") == before_body.get("Name")
        assert after_body.get("Overview") == before_body.get("Overview")
        assert after_body.get("ProviderIds") == before_body.get("ProviderIds")
        assert after_body.get("ProductionYear") == before_body.get("ProductionYear")
        original_source_id = next(
            str(source.get("Id"))
            for source in (after_body.get("MediaSources") or [])
            if isinstance(source, dict)
            and str(source.get("Path") or "").endswith(renamed_original.name)
        )
        playback = client.post(
            f"/Items/{new_item_id}/PlaybackInfo",
            params={"userId": live_jellyfin.user_id},
            headers=headers,
            json={"MediaSourceId": original_source_id},
        )
        assert playback.status_code == 200, playback.text
        playback_sources = playback.json().get("MediaSources") or []
        original_playback = next(
            (
                source
                for source in playback_sources
                if isinstance(source, dict)
                and str(source.get("Path") or "").endswith(renamed_original.name)
            ),
            None,
        )
        assert original_playback is not None, playback_sources
        assert _external_subtitles(original_playback), original_playback
        image_after = client.get(
            f"/Items/{new_item_id}/Images/Primary", headers=image_headers
        )
        assert image_after.status_code == 200, image_after.text
        assert len(image_after.content) > 0
        for uid, expected in expected_user_data.items():
            after_user = client.get(f"/Users/{uid}/Items/{new_item_id}", headers=headers)
            assert after_user.status_code == 200, after_user.text
            actual = after_user.json().get("UserData") or {}
            assert actual.get("Played") == expected.get("Played"), (uid, actual, expected)
            assert actual.get("IsFavorite") == expected.get("IsFavorite"), (
                uid,
                actual,
                expected,
            )
            assert int(actual.get("PlaybackPositionTicks") or 0) == int(
                expected.get("PlaybackPositionTicks") or 0
            ), (uid, actual, expected)

    replay = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        enhanced.name,
        item["id"],
        b"should-not-replace",
        original_filename=renamed_original.name,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["itemId"] == new_item_id
    assert Path(replay.json()["path"]).name == enhanced.name
    assert enhanced.read_bytes() != b"should-not-replace"
    assert renamed_original.read_bytes() == original_bytes

    _run_docker("restart", live_jellyfin.container)
    with httpx.Client(base_url=live_jellyfin.url, timeout=30.0) as restarted:
        _wait_http(restarted, "GET", "/System/Info/Public", timeout=90.0)
        _wait_http(
            restarted,
            "GET",
            "/System/Info",
            headers=headers,
            timeout=90.0,
        )
        refresh: httpx.Response | None = None
        refresh_deadline = time.monotonic() + 30.0
        while time.monotonic() < refresh_deadline:
            try:
                refresh = restarted.post("/Library/Refresh", headers=headers)
                if refresh.status_code in (200, 204):
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        assert refresh is not None and refresh.status_code in (200, 204), (
            refresh.text if refresh is not None else "no refresh response"
        )
        restart_deadline = time.monotonic() + 30.0
        persisted: dict[str, Any] = {}
        while time.monotonic() < restart_deadline:
            item_response = restarted.get(
                f"/Items/{new_item_id}",
                params={"userId": live_jellyfin.user_id, "Fields": "MediaSources"},
                headers=headers,
            )
            if item_response.status_code == 200:
                body = item_response.json()
                paths = [
                    str(source.get("Path") or "")
                    for source in (body.get("MediaSources") or [])
                    if isinstance(source, dict)
                ]
                if any(path.endswith(enhanced.name) for path in paths) and any(
                    path.endswith(renamed_original.name) for path in paths
                ):
                    persisted = body
                    break
            time.sleep(0.25)
        assert persisted, "renamed item did not persist across Jellyfin restart/rescan"


async def test_live_jellyfin_rename_episode_preserves_series(
    env: Harness, live_jellyfin: LiveJellyfin
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    filename = "Queue Show S01E02.mkv"
    item_id = live_jellyfin.episode_ids[filename]
    episode_file = (
        live_jellyfin.media_root / "Shows" / "Queue Show" / "Season 01" / filename
    )
    sibling = episode_file.with_name("Queue Show S01E01.mkv")
    original_bytes = episode_file.read_bytes()
    sibling_bytes = sibling.read_bytes()
    headers = live_jellyfin.auth_headers()

    before = await asyncio.to_thread(
        httpx.get,
        f"{live_jellyfin.url}/Items/{item_id}",
        params={
            "userId": live_jellyfin.user_id,
            "Fields": "Path,MediaSources",
        },
        headers=headers,
        timeout=10.0,
    )
    assert before.status_code == 200, before.text

    pipeline = await env.create_pipeline(
        "Upscale", [{"worker": "realviformer", "options": {}}]
    )
    created = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "jellyfin", "item_id": item_id},
            "pipeline_id": pipeline["id"],
            "jellyfin_rename_original": True,
        },
    )
    assert created.status_code == 201, created.text
    item = created.json()
    queued = await env.wait_item(
        item["id"], lambda entry: entry["status"] in ("queued", "running"), timeout=20.0
    )
    job = await active_job_for_item(env, "realviformer", queued)
    env.workers["realviformer"].complete_job(job)
    delivered = await env.wait_item(
        item["id"],
        lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        timeout=30.0,
    )

    enhanced = episode_file.with_name("Queue Show S01E02 - Enhanced (Upscale).mkv")
    renamed_original = episode_file.with_name("Queue Show S01E02 - Original.mkv")
    assert enhanced.is_file()
    assert renamed_original.is_file()
    assert not episode_file.exists()
    assert renamed_original.read_bytes() == original_bytes
    assert sibling.read_bytes() == sibling_bytes
    new_item_id = delivered["jellyfin_item_id"]
    assert new_item_id != item_id

    deadline = time.monotonic() + 25.0
    renamed_row: dict[str, Any] = {}
    episode_rows: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        listing = httpx.get(
            f"{live_jellyfin.url}/Items",
            params={
                "Recursive": "true",
                "IncludeItemTypes": "Episode",
                "Fields": (
                    "Path,MediaSources,SeriesName,ParentIndexNumber,IndexNumber"
                ),
                "EnableTotalRecordCount": "true",
            },
            headers=headers,
            timeout=10.0,
        )
        if listing.status_code == 200:
            rows = listing.json().get("Items")
            if isinstance(rows, list):
                episode_rows = [row for row in rows if isinstance(row, dict)]
                renamed_row = next(
                    (row for row in episode_rows if row.get("Id") == new_item_id),
                    {},
                )
                if renamed_row:
                    break
        time.sleep(0.25)
    assert renamed_row, f"renamed episode missing from series: {episode_rows}"
    assert renamed_row.get("SeriesName") == "Queue Show", renamed_row
    assert renamed_row.get("IndexNumber") == 2, renamed_row
    assert renamed_row.get("ParentIndexNumber") == 1, renamed_row
    assert len(episode_rows) == len(SHOW_EPISODE_FILES), episode_rows




async def test_live_jellyfin_restart_mid_upload_cleans_stale_temp(
    live_jellyfin: LiveJellyfin,
) -> None:
    movie_dir = live_jellyfin.movie_dir(AUDIT_FAILURE_MOVIE)
    container_dir = f"/media/Movies/{AUDIT_FAILURE_MOVIE}"
    original = live_jellyfin.movie_file(AUDIT_FAILURE_MOVIE)
    original_bytes = original.read_bytes()
    item_id = live_jellyfin.item_ids[AUDIT_FAILURE_MOVIE]
    headers = live_jellyfin.auth_headers()
    partial = b"crash-partial-" * 10_000
    sock = _start_partial_upload(
        live_jellyfin.url,
        item_id,
        f"{AUDIT_FAILURE_MOVIE} - Crash.mkv",
        "audit-crash",
        live_jellyfin.api_key,
        declared_length=len(partial) + 5_000_000,
        partial_body=partial,
    )
    try:
        time.sleep(0.5)
        _run_docker("restart", live_jellyfin.container)
        with httpx.Client(base_url=live_jellyfin.url, timeout=30.0) as client:
            _wait_http(client, "GET", "/System/Info/Public", timeout=90.0)
            _wait_http(client, "GET", "/System/Info", headers=headers, timeout=90.0)
    finally:
        sock.close()

    assert original.read_bytes() == original_bytes
    files = _container_files(live_jellyfin.container, container_dir)
    assert f"{AUDIT_FAILURE_MOVIE} - Crash.mkv" not in files
    assert ".enhancia-upload-audit-crash.json" not in files

    retry_payload = b"crash-retry-payload-" * 1000
    retry = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        f"{AUDIT_FAILURE_MOVIE} - Crash Retry.mkv",
        "audit-crash",
        retry_payload,
    )
    assert retry.status_code == 201, retry.text
    assert (
        movie_dir / f"{AUDIT_FAILURE_MOVIE} - Crash Retry.mkv"
    ).read_bytes() == retry_payload
    assert original.read_bytes() == original_bytes
    files_after = _container_files(live_jellyfin.container, container_dir)
    assert not any(
        name.startswith(".enhancia-upload-audit-crash-") and name.endswith(".tmp")
        for name in files_after
    )


async def test_live_jellyfin_disk_full_upload_leaves_original_untouched(
    tmp_path: Path,
) -> None:
    _ensure_image()
    _ensure_plugin_built()
    root = tmp_path / "quota-jellyfin"
    config_dir = root / "config"
    cache_dir = root / "cache"
    media_root = root / "media"
    plugins_dir = config_dir / "plugins"
    cache_dir.mkdir(parents=True)
    plugins_dir.mkdir(parents=True)
    (media_root / "Movies").mkdir(parents=True)
    shutil.copytree(PLUGIN_DIST, plugins_dir / "Enhancia")
    seed = root / "quota-seed.mkv"
    make_tiny_mkv(seed, duration=1.0)
    container = f"enhancia-jellyfin-quota-{uuid.uuid4().hex[:8]}"
    port = _free_port()
    run_args = [
        "run",
        "-d",
        "--name",
        container,
        "-p",
        f"127.0.0.1:{port}:8096",
        "-v",
        f"{config_dir}:/config",
        "-v",
        f"{cache_dir}:/cache",
        "-v",
        f"{media_root}:/media",
        "--tmpfs",
        "/media/Movies/Quota:rw,size=128k,mode=1777",
    ]
    if hasattr(os, "getuid") and hasattr(os, "getgid"):
        run_args += ["--user", f"{os.getuid()}:{os.getgid()}"]
    run_args.append(JELLYFIN_IMAGE)
    _run_docker(*run_args)
    url = f"http://127.0.0.1:{port}"
    try:
        _run_docker("exec", "-u", "0", container, "mkdir", "-p", QUOTA_CONTAINER_DIR)
        _run_docker("cp", str(seed), f"{container}:/tmp/quota-seed.mkv")
        _run_docker(
            "exec",
            "-u",
            "0",
            container,
            "cp",
            "/tmp/quota-seed.mkv",
            f"{QUOTA_CONTAINER_DIR}/{QUOTA_MOVIE}.mkv",
        )
        _run_docker("exec", "-u", "0", container, "rm", "/tmp/quota-seed.mkv")
        _run_docker(
            "exec", "-u", "0", container, "chmod", "-R", "a+rwX", "/media/Movies/Quota"
        )
        with httpx.Client(base_url=url, timeout=30.0) as client:
            api_key, _user_id = _bootstrap_jellyfin(client)
            headers = {"Authorization": f'MediaBrowser Token="{api_key}"'}
            add_library = client.post(
                "/Library/VirtualFolders",
                params={"name": "Movies", "collectionType": "movies"},
                headers=headers,
                json={
                    "LibraryOptions": {
                        "Enabled": True,
                        "EnableInternetProviders": False,
                        "SaveLocalMetadata": False,
                        "EnableRealtimeMonitor": True,
                        "PathInfos": [{"Path": "/media/Movies"}],
                    }
                },
            )
            assert add_library.status_code == 204, add_library.text
            refresh = client.post("/Library/Refresh", headers=headers)
            assert refresh.status_code == 204, refresh.text
            by_name = _wait_item_names(
                client, headers, [QUOTA_MOVIE], timeout=40.0
            )
            item_id = str(by_name[QUOTA_MOVIE]["Id"])

        original_path = f"{QUOTA_CONTAINER_DIR}/{QUOTA_MOVIE}.mkv"
        original_sha = _container_sha256(container, original_path)
        assert _container_files(container, QUOTA_CONTAINER_DIR) == [
            f"{QUOTA_MOVIE}.mkv"
        ]
        oversized = b"space-check-" * 80_000
        normal = httpx.post(
            f"{url}/Enhancia/Upload/{item_id}",
            params={
                "filename": f"{QUOTA_MOVIE} - Enhanced (Upscale).mkv",
                "uploadId": "quota-full",
            },
            headers={**headers, "Content-Type": "application/octet-stream"},
            content=oversized,
            timeout=30.0,
        )
        assert normal.status_code in (500, 507), normal.text
        assert "write" in normal.text.lower() or "space" in normal.text.lower()
        assert _wait_container_files(
            container, QUOTA_CONTAINER_DIR, [f"{QUOTA_MOVIE}.mkv"]
        ) == [f"{QUOTA_MOVIE}.mkv"]
        assert _container_sha256(container, original_path) == original_sha

        rename = httpx.post(
            f"{url}/Enhancia/Upload/{item_id}",
            params={
                "filename": f"{QUOTA_MOVIE}.mkv",
                "uploadId": "quota-full-rename",
                "originalFilename": f"{QUOTA_MOVIE} - Original.mkv",
            },
            headers={**headers, "Content-Type": "application/octet-stream"},
            content=oversized,
            timeout=30.0,
        )
        assert rename.status_code in (500, 507), rename.text
        assert _wait_container_files(
            container, QUOTA_CONTAINER_DIR, [f"{QUOTA_MOVIE}.mkv"]
        ) == [f"{QUOTA_MOVIE}.mkv"]
        assert _container_sha256(container, original_path) == original_sha
    finally:
        _run_docker("rm", "-f", container, check=False, timeout=60.0)
        shutil.rmtree(root, ignore_errors=True)


async def test_live_jellyfin_rename_recovers_crashes_via_journal(
    live_jellyfin: LiveJellyfin,
) -> None:
    pending_dir = live_jellyfin.config_dir / "data" / "enhancia" / "pending"

    async def crash_upload(
        item_id: str,
        filename: str,
        upload_id: str,
        content: bytes,
        original_filename: str,
    ) -> None:
        try:
            response = await asyncio.to_thread(
                live_jellyfin.upload,
                item_id,
                filename,
                upload_id,
                content,
                original_filename=original_filename,
            )
        except httpx.HTTPError:
            return
        raise AssertionError(
            f"expected plugin process to crash for {upload_id}: "
            f"{response.status_code} {response.text}"
        )

    # Crash after the filesystem moves, before Jellyfin item migration.
    name = AUDIT_CRASH_MOVE_MOVIE
    item_id = live_jellyfin.item_ids[name]
    movie_dir = live_jellyfin.movie_dir(name)
    original = live_jellyfin.movie_file(name)
    original_bytes = original.read_bytes()
    enhanced = movie_dir / f"{name} - Enhanced (Crash Move).mkv"
    renamed_original = movie_dir / f"{name} - Original.mkv"
    enhanced_bytes = b"crash-move-enhanced-" * 1000
    upload_id = "audit-crash-move"
    await crash_upload(
        item_id,
        enhanced.name,
        upload_id,
        enhanced_bytes,
        renamed_original.name,
    )
    assert (pending_dir / f"{upload_id}.json").is_file()
    _run_docker("restart", live_jellyfin.container)
    _wait_restarted_jellyfin(live_jellyfin)
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if (
            enhanced.is_file()
            and renamed_original.is_file()
            and not original.exists()
            and not (pending_dir / f"{upload_id}.json").exists()
        ):
            break
        await asyncio.sleep(0.25)
    assert enhanced.read_bytes() == enhanced_bytes
    assert renamed_original.read_bytes() == original_bytes
    assert not original.exists()
    assert not (pending_dir / f"{upload_id}.json").exists()
    moved_item = _wait_renamed_item(
        live_jellyfin,
        name,
        enhanced.name,
        renamed_original.name,
    )
    moved_item_id = str(moved_item["Id"])
    assert moved_item_id != item_id
    assert live_jellyfin.item(item_id).status_code == 404
    replay = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        enhanced.name,
        upload_id,
        b"should-not-overwrite",
        original_filename=renamed_original.name,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["itemId"] == moved_item_id
    assert enhanced.read_bytes() == enhanced_bytes

    # Crash after the marker/index commit but before deleting the old Jellyfin item.
    name = AUDIT_CRASH_COMMIT_MOVIE
    item_id = live_jellyfin.item_ids[name]
    movie_dir = live_jellyfin.movie_dir(name)
    original = live_jellyfin.movie_file(name)
    original_bytes = original.read_bytes()
    enhanced = movie_dir / f"{name} - Enhanced (Crash Commit).mkv"
    renamed_original = movie_dir / f"{name} - Original.mkv"
    enhanced_bytes = b"crash-commit-enhanced-" * 1000
    upload_id = "audit-crash-commit"
    await crash_upload(
        item_id,
        enhanced.name,
        upload_id,
        enhanced_bytes,
        renamed_original.name,
    )
    assert (pending_dir / f"{upload_id}.json").is_file()
    assert (movie_dir / f".enhancia-upload-{upload_id}.json").is_file()
    _run_docker("restart", live_jellyfin.container)
    _wait_restarted_jellyfin(live_jellyfin)
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if (
            enhanced.is_file()
            and renamed_original.is_file()
            and not original.exists()
            and not (pending_dir / f"{upload_id}.json").exists()
            and live_jellyfin.item(item_id).status_code == 404
        ):
            break
        await asyncio.sleep(0.25)
    assert enhanced.read_bytes() == enhanced_bytes
    assert renamed_original.read_bytes() == original_bytes
    assert not original.exists()
    assert not (pending_dir / f"{upload_id}.json").exists()
    assert live_jellyfin.item(item_id).status_code == 404
    committed_item = _wait_renamed_item(
        live_jellyfin,
        name,
        enhanced.name,
        renamed_original.name,
    )
    committed_item_id = str(committed_item["Id"])
    assert committed_item_id != item_id
    replay = await asyncio.to_thread(
        live_jellyfin.upload,
        item_id,
        enhanced.name,
        upload_id,
        b"should-not-overwrite",
        original_filename=renamed_original.name,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["itemId"] == committed_item_id
    assert enhanced.read_bytes() == enhanced_bytes
    marker = json.loads((movie_dir / f".enhancia-upload-{upload_id}.json").read_text())
    assert marker["itemId"] == committed_item_id.replace("-", "")


async def test_live_jellyfin_source_cache_behavior_after_file_replacement(
    env: Harness, live_jellyfin: LiveJellyfin, tmp_path: Path
) -> None:
    await configure_jellyfin(env, live_jellyfin)
    item_id = live_jellyfin.item_ids[AUDIT_FAILURE_MOVIE]
    original = live_jellyfin.movie_file(AUDIT_FAILURE_MOVIE)
    old_bytes = original.read_bytes()
    pipeline = await env.create_pipeline(
        "Cache Probe", [{"worker": "realviformer", "options": {}}]
    )
    first = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "jellyfin", "item_id": item_id},
            "pipeline_id": pipeline["id"],
            "queue": "normal",
        },
    )
    assert first.status_code == 201, first.text
    first_item = first.json()
    await env.wait_item(
        first_item["id"],
        lambda entry: entry["status"] in ("queued", "running"),
        timeout=20.0,
    )
    cached = env.library / first_item["source_relpath"]
    assert cached.read_bytes() == old_bytes
    await env.client.post(f"/api/items/{first_item['id']}/cancel")
    await env.wait_status(first_item["id"], "cancelled", timeout=20.0)

    replacement = tmp_path / "replacement.mkv"
    make_tiny_mkv(replacement, duration=2.5, source="smptebars")
    new_bytes = replacement.read_bytes()
    assert new_bytes != old_bytes
    os.replace(replacement, original)
    headers = live_jellyfin.auth_headers()
    with httpx.Client(base_url=live_jellyfin.url, timeout=10.0) as client:
        client.post("/Library/Refresh", headers=headers)
        deadline = time.monotonic() + 25.0
        new_size = len(new_bytes)
        while time.monotonic() < deadline:
            detail = client.get(
                f"/Items/{item_id}",
                params={"userId": live_jellyfin.user_id, "Fields": "MediaSources"},
                headers=headers,
            )
            if detail.status_code == 200:
                sources = detail.json().get("MediaSources") or []
                if any(
                    isinstance(source, dict) and source.get("Size") == new_size
                    for source in sources
                ):
                    break
            time.sleep(0.25)
        else:
            raise AssertionError(
                f"Jellyfin did not observe replaced media size {new_size}: {detail.text}"
            )

    second = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "jellyfin", "item_id": item_id},
            "pipeline_id": pipeline["id"],
            "queue": "normal",
        },
    )
    assert second.status_code == 201, second.text
    second_item = second.json()
    assert second_item["source_relpath"] != first_item["source_relpath"]
    assert second_item["status"] == "downloading"
    await env.wait_item(
        second_item["id"],
        lambda entry: entry["status"] in ("queued", "running"),
        timeout=20.0,
    )
    refreshed = env.library / second_item["source_relpath"]
    assert refreshed.read_bytes() == new_bytes
    assert cached.read_bytes() == old_bytes
    await env.client.post(f"/api/items/{second_item['id']}/cancel")
    await env.wait_status(second_item["id"], "cancelled", timeout=20.0)
