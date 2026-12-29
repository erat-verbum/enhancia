"""Threaded fake Jellyfin REST API + enhancia upload plugin for tests."""
from __future__ import annotations

import json
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit


class FakeJellyfin:
    def __init__(
        self,
        media_root: Path,
        *,
        api_key: str = "test-key",
        plugin: bool = True,
        server_name: str = "Fake Jellyfin",
        version: str = "12.4.0",
    ) -> None:
        self.media_root = Path(media_root)
        self.media_root.mkdir(parents=True, exist_ok=True)
        self.api_key = api_key
        self.plugin = plugin
        self.server_name = server_name
        self.version = version
        self.lock = threading.Lock()
        self.libraries: list[dict[str, Any]] = []
        self.items: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []
        self.uploads: list[dict[str, Any]] = []
        self.library_updates: list[str] = []
        self.fail_next_upload_status: int | None = None
        self.fail_next_upload_detail = "simulated upload failure"
        self.fail_next_download_status: int | None = None
        self.fail_after_store_once = False
        self.upload_gate: threading.Event | None = None
        self.upload_entered = threading.Event()
        self.download_gate: threading.Event | None = None
        self.download_entered = threading.Event()
        self.download_ranges: list[str | None] = []
        self.downloads: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def _send_json(self, code: int, body: Any) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _send_bytes(self, code: int, data: bytes, headers: dict[str, str] | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", "video/x-matroska")
                self.send_header("Content-Length", str(len(data)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _authorized(self) -> bool:
                header = self.headers.get("Authorization") or ""
                match = re.search(r'Token="([^"]*)"', header)
                return (
                    header.startswith("MediaBrowser ")
                    and match is not None
                    and match.group(1) == outer.api_key
                )

            def _require_auth(self) -> bool:
                if self._authorized():
                    return True
                self._send_json(401, {"detail": "Unauthorized"})
                return False

            def _read_body(self) -> bytes:
                length_header = self.headers.get("Content-Length")
                if length_header is not None:
                    length = int(length_header)
                    return self.rfile.read(length) if length > 0 else b""
                # Chunked transfer encoding fallback.
                chunks: list[bytes] = []
                while True:
                    line = self.rfile.readline().strip()
                    if not line:
                        break
                    size = int(line.split(b";", 1)[0], 16)
                    if size == 0:
                        self.rfile.readline()
                        break
                    chunks.append(self.rfile.read(size))
                    self.rfile.read(2)
                return b"".join(chunks)

            def _parts(self) -> tuple[list[str], dict[str, list[str]]]:
                parsed = urlsplit(self.path)
                parts = [part for part in parsed.path.split("/") if part]
                return parts, parse_qs(parsed.query)

            def do_GET(self) -> None:
                parts, query = self._parts()
                with outer.lock:
                    outer.requests.append(("GET", self.path))
                if not self._require_auth():
                    return
                if parts == ["System", "Info"]:
                    self._send_json(
                        200, {"ServerName": outer.server_name, "Version": outer.version}
                    )
                    return
                if parts == ["Library", "VirtualFolders"]:
                    with outer.lock:
                        libraries = [dict(lib) for lib in outer.libraries]
                    self._send_json(200, libraries)
                    return
                if parts == ["Users"]:
                    self._send_json(
                        200,
                        [{"Name": "admin", "Id": "99999999999999999999999999999999"}],
                    )
                    return
                if parts == ["Enhancia", "Ping"]:
                    if outer.plugin:
                        self._send_json(
                            200,
                            {
                                "status": "ok",
                                "version": "1.2.0.0",
                                "features": ["rename-original", "queue-ui"],
                            },
                        )
                    else:
                        self._send_json(404, {"detail": "Not Found"})
                    return
                if parts == ["Items"]:
                    parent = (query.get("ParentId") or [""])[0]
                    search = (query.get("SearchTerm") or [""])[0].strip().lower()
                    include_types = {
                        value.strip()
                        for value in (query.get("IncludeItemTypes") or [""])[0].split(",")
                        if value.strip()
                    }
                    try:
                        start = max(0, int((query.get("StartIndex") or ["0"])[0]))
                        limit = max(1, int((query.get("Limit") or ["50"])[0]))
                    except ValueError:
                        self._send_json(400, {"detail": "bad pagination"})
                        return
                    sort_by = (query.get("SortBy") or ["SortName"])[0]
                    sort_order = (query.get("SortOrder") or ["Ascending"])[0].strip().lower()
                    include_total = (
                        (query.get("EnableTotalRecordCount") or ["true"])[0].strip().lower()
                        != "false"
                    )
                    with outer.lock:
                        rows = [dict(item) for item in outer.items.values()]
                    if parent:
                        rows = [
                            row
                            for row in rows
                            if row.get("_library") == parent
                            or row.get("ParentId") == parent
                            or row.get("SeriesId") == parent
                        ]
                    if include_types:
                        rows = [
                            row
                            for row in rows
                            if str(row.get("Type") or "") in include_types
                        ]
                    if search:
                        rows = [
                            row
                            for row in rows
                            if search
                            in " ".join(
                                str(row.get(key) or "")
                                for key in ("Name", "SeriesName")
                            ).lower()
                        ]
                    sort_fields = [
                        field.strip() for field in sort_by.split(",") if field.strip()
                    ]
                    for field in reversed(sort_fields):
                        rows.sort(
                            key=lambda row, field=field: outer._sort_key(row, field),
                            reverse=sort_order == "descending",
                        )
                    total = len(rows)
                    page = rows[start : start + limit]
                    public = [outer._public_item(row) for row in page]
                    self._send_json(
                        200,
                        {
                            "Items": public,
                            "TotalRecordCount": total if include_total else 0,
                        },
                    )
                    return
                if len(parts) == 2 and parts[0] == "Items":
                    if not (query.get("userId") or [""])[0]:
                        self._send_json(400, {"detail": "userId is required"})
                        return
                    item_id = parts[1]
                    with outer.lock:
                        item = outer.items.get(item_id)
                    if item is None:
                        self._send_json(404, {"detail": "Item not found"})
                        return
                    self._send_json(200, outer._public_item(item))
                    return
                if len(parts) == 3 and parts[0] == "Items" and parts[2] == "Download":
                    item_id = parts[1]
                    with outer.lock:
                        outer.download_ranges.append(self.headers.get("Range"))
                        outer.downloads.append(item_id)
                    if outer.fail_next_download_status is not None:
                        status = outer.fail_next_download_status
                        outer.fail_next_download_status = None
                        self._send_json(status, {"detail": "simulated download failure"})
                        return
                    media_path = outer._download_path(item_id)
                    if media_path is None:
                        self._send_json(404, {"detail": "Item not found"})
                        return
                    if outer.download_gate is not None:
                        outer.download_entered.set()
                        outer.download_gate.wait(10)
                    path = Path(media_path)
                    if not path.is_file():
                        self._send_json(404, {"detail": "Media file not found"})
                        return
                    data = path.read_bytes()
                    range_header = self.headers.get("Range")
                    if range_header:
                        match = re.fullmatch(r"bytes=(\d+)-", range_header.strip())
                        if match:
                            start = int(match.group(1))
                            if start >= len(data):
                                self._send_bytes(
                                    416,
                                    b"",
                                    {"Content-Range": f"bytes */{len(data)}"},
                                )
                                return
                            chunk = data[start:]
                            self._send_bytes(
                                206,
                                chunk,
                                {"Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"},
                            )
                            return
                    self._send_bytes(200, data)
                    return
                self._send_json(404, {"detail": "Not Found"})

            def do_POST(self) -> None:
                parts, query = self._parts()
                with outer.lock:
                    outer.requests.append(("POST", self.path))
                if not self._require_auth():
                    self._read_body()
                    return
                if len(parts) == 3 and parts[0] == "Enhancia" and parts[1] == "Upload":
                    if not outer.plugin:
                        self._read_body()
                        self._send_json(404, {"detail": "Not Found"})
                        return
                    item_id = parts[2]
                    if outer.upload_gate is not None:
                        outer.upload_entered.set()
                        outer.upload_gate.wait(10)
                    filename = (query.get("filename") or [""])[0]
                    upload_id = (query.get("uploadId") or [""])[0]
                    original_filename = (query.get("originalFilename") or [""])[0] or None
                    data = self._read_body()
                    if outer.fail_next_upload_status is not None:
                        status = outer.fail_next_upload_status
                        outer.fail_next_upload_status = None
                        self._send_json(status, {"detail": outer.fail_next_upload_detail})
                        return
                    if (
                        not outer._valid_filename(filename)
                        or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", upload_id)
                        or (
                            original_filename is not None
                            and (
                                not outer._valid_filename(original_filename)
                                or original_filename == filename
                            )
                        )
                    ):
                        self._send_json(
                            400,
                            {
                                "error": "filename, optional originalFilename must be plain MKV filenames and uploadId is required"
                            },
                        )
                        return
                    if not data:
                        self._send_json(400, {"error": "uploaded file is empty"})
                        return
                    with outer.lock:
                        item = outer.items.get(item_id)
                    marker: Path | None = None
                    if item is not None and isinstance(item.get("Path"), str):
                        candidate_dir = Path(str(item["Path"])).parent
                        if candidate_dir.is_dir():
                            candidate_marker = (
                                candidate_dir / f".enhancia-upload-{upload_id}.json"
                            )
                            if candidate_marker.is_file():
                                marker = candidate_marker
                    if marker is None:
                        # A migrated item id may no longer exist; locate the marker by upload id.
                        for candidate in outer.media_root.rglob(
                            f".enhancia-upload-{upload_id}.json"
                        ):
                            marker = candidate
                            break
                    if marker is not None and marker.is_file():
                        directory = marker.parent
                        try:
                            marker_data = json.loads(marker.read_text())
                            existing = marker_data.get("path")
                            existing_original = marker_data.get("originalPath")
                        except (OSError, ValueError):
                            marker_data = {}
                            existing = None
                            existing_original = None
                        valid_replay = isinstance(existing, str) and Path(existing).is_file()
                        if original_filename is not None:
                            requested = marker_data.get("requestedOriginalFilename")
                            valid_replay = (
                                valid_replay
                                and isinstance(existing_original, str)
                                and Path(existing_original).is_file()
                                and (
                                    (
                                        isinstance(requested, str)
                                        and requested == original_filename
                                    )
                                    or (
                                        requested is None
                                        and marker_data.get("originalFilename")
                                        == Path(existing_original).name
                                    )
                                )
                            )
                        elif isinstance(existing_original, str):
                            valid_replay = False
                        if valid_replay:
                            with outer.lock:
                                outer.library_updates.append(existing)
                                if isinstance(existing_original, str):
                                    outer.library_updates.append(existing_original)
                            marker_item_id = marker_data.get("itemId")
                            response_body = {
                                "path": existing,
                                "filename": Path(existing).name,
                                "directory": str(directory),
                            }
                            if isinstance(marker_item_id, str) and marker_item_id:
                                response_body["itemId"] = marker_item_id
                            elif item is not None:
                                response_body["itemId"] = item_id
                            if isinstance(existing_original, str):
                                response_body["originalPath"] = existing_original
                                response_body["originalFilename"] = Path(existing_original).name
                                response_body["renamed"] = True
                            self._send_json(200, response_body)
                            return
                        marker.unlink(missing_ok=True)
                    if item is None or not isinstance(item.get("Path"), str):
                        self._send_json(404, {"error": "Jellyfin item was not found"})
                        return
                    if item.get("Type") not in (
                        "Movie",
                        "Episode",
                        "Video",
                        "MusicVideo",
                        "HomeVideo",
                    ):
                        self._send_json(400, {"error": "Jellyfin item is not a video"})
                        return
                    source_path = Path(str(item["Path"]))
                    if not source_path.is_absolute() or not source_path.is_file():
                        self._send_json(404, {"error": "Jellyfin item file was not found"})
                        return
                    if source_path.suffix.lower() != ".mkv":
                        self._send_json(400, {"error": "Jellyfin item must be an MKV file"})
                        return
                    directory = source_path.parent
                    if not directory.is_dir():
                        self._send_json(404, {"error": "Jellyfin item folder was not found"})
                        return
                    marker = directory / f".enhancia-upload-{upload_id}.json"

                    def unique_path(desired_name: str, ignore: Path | None = None) -> Path:
                        number = 1
                        while True:
                            candidate = directory / (
                                desired_name
                                if number == 1
                                else f"{desired_name[:-4]} {number}.mkv"
                            )
                            if not candidate.exists() or (
                                ignore is not None and candidate == ignore
                            ):
                                return candidate
                            number += 1

                    temp = directory / f".enhancia-test-{upload_id}-{len(outer.uploads)}.tmp"
                    temp.write_bytes(data)
                    if original_filename is not None:
                        enhanced_target = unique_path(filename, ignore=source_path)
                        if original_filename.lower() == source_path.name.lower():
                            original_target = source_path
                        else:
                            original_target = unique_path(
                                original_filename, ignore=source_path
                            )
                        source_path.replace(original_target)
                        temp.replace(enhanced_target)
                        target = enhanced_target
                        if enhanced_target != source_path:
                            migrated_id = outer._migrate_item(
                                item_id, target, original_target, len(data)
                            )
                        else:
                            migrated_id = item_id
                            with outer.lock:
                                item["Path"] = str(target)
                                item["MediaSources"] = [
                                    {
                                        "Id": item_id,
                                        "Path": str(target),
                                        "Size": len(data),
                                    },
                                    {
                                        "Path": str(original_target),
                                        "Size": original_target.stat().st_size,
                                    },
                                ]
                        marker_payload = {
                            "path": str(target),
                            "filename": target.name,
                            "originalPath": str(original_target),
                            "originalFilename": original_target.name,
                            "requestedOriginalFilename": original_filename,
                            "itemId": migrated_id,
                        }
                        marker.write_text(json.dumps(marker_payload))
                        with outer.lock:
                            outer.uploads.append(
                                {
                                    "item_id": item_id,
                                    "migrated_item_id": migrated_id,
                                    "filename": filename,
                                    "original_filename": original_filename,
                                    "upload_id": upload_id,
                                    "path": str(target),
                                    "original_path": str(original_target),
                                    "bytes": len(data),
                                }
                            )
                            outer.library_updates.append(str(target))
                            outer.library_updates.append(str(original_target))
                    else:
                        target = unique_path(filename)
                        temp.replace(target)
                        migrated_id = item_id
                        marker.write_text(
                            json.dumps(
                                {
                                    "path": str(target),
                                    "filename": target.name,
                                    "itemId": item_id,
                                }
                            )
                        )
                        with outer.lock:
                            outer.uploads.append(
                                {
                                    "item_id": item_id,
                                    "filename": filename,
                                    "original_filename": None,
                                    "upload_id": upload_id,
                                    "path": str(target),
                                    "original_path": None,
                                    "bytes": len(data),
                                }
                            )
                            outer.library_updates.append(str(target))
                    if outer.fail_after_store_once:
                        outer.fail_after_store_once = False
                        self._send_json(503, {"detail": "connection lost after storing"})
                        return
                    response_body = {
                        "path": str(target),
                        "filename": target.name,
                        "directory": str(directory),
                        "itemId": migrated_id,
                    }
                    if original_filename is not None:
                        response_body["originalPath"] = str(original_target)
                        response_body["originalFilename"] = original_target.name
                        response_body["renamed"] = True
                    self._send_json(201, response_body)
                    return
                self._read_body()
                self._send_json(404, {"detail": "Not Found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}"

    def _migrate_item(
        self, old_item_id: str, new_path: Path, original_path: Path, size: int
    ) -> str:
        with self.lock:
            old = self.items.pop(old_item_id, None)
            if old is None:
                return old_item_id
            new_id = uuid.uuid4().hex
            while new_id in self.items or new_id == old_item_id:
                new_id = uuid.uuid4().hex
            alternate_id = uuid.uuid4().hex
            item = dict(old)
            item["Id"] = new_id
            item["Path"] = str(new_path)
            item["MediaSources"] = [
                {"Id": new_id, "Path": str(new_path), "Size": size},
                {
                    "Id": alternate_id,
                    "Path": str(original_path),
                    "Size": original_path.stat().st_size
                    if original_path.is_file()
                    else 0,
                },
            ]
            self.items[new_id] = item
            return new_id

    def _download_path(self, item_id: str) -> str | None:
        with self.lock:
            direct = self.items.get(item_id)
            if direct and isinstance(direct.get("Path"), str):
                direct_path = Path(str(direct["Path"]))
                if direct_path.is_file():
                    return str(direct_path)
            for item in self.items.values():
                sources = item.get("MediaSources")
                if not isinstance(sources, list):
                    continue
                for source in sources:
                    if (
                        isinstance(source, dict)
                        and str(source.get("Id") or "") == item_id
                        and isinstance(source.get("Path"), str)
                    ):
                        candidate = Path(str(source["Path"]))
                        if candidate.is_file():
                            return str(candidate)
        return None

    @staticmethod
    def _valid_filename(filename: str) -> bool:
        return (
            bool(filename)
            and filename == filename.strip()
            and filename.lower().endswith(".mkv")
            and len(filename.encode("utf-8")) <= 220
            and filename not in (".", "..")
            and not filename.startswith(".")
            and not any(ch in filename for ch in "/\\\0<>:\"|?*")
            and not any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in filename)
        )

    def add_library(
        self,
        library_id: str,
        name: str = "Movies",
        collection_type: str = "movies",
    ) -> str:
        with self.lock:
            self.libraries.append(
                {
                    "Name": name,
                    "ItemId": library_id,
                    "CollectionType": collection_type,
                    "Locations": [str(self.media_root)],
                }
            )
        return library_id

    def add_item(
        self,
        item_id: str,
        path: Path | str,
        *,
        name: str | None = None,
        library_id: str | None = None,
        item_type: str = "Movie",
        **extra: Any,
    ) -> dict[str, Any]:
        path_str = str(path)
        file_path = Path(path_str)
        if name is None:
            name = file_path.stem
        if library_id is None and self.libraries:
            library_id = self.libraries[0]["ItemId"]
        item = {
            "Id": item_id,
            "Name": name,
            "Type": item_type,
            "Path": path_str,
            "Container": file_path.suffix.lstrip(".").lower(),
            "MediaSources": [
                {
                    "Path": path_str,
                    "Size": file_path.stat().st_size if file_path.is_file() else 0,
                }
            ],
            "_library": library_id,
            **extra,
        }
        with self.lock:
            self.items[item_id] = item
        return item

    @staticmethod
    def _sort_key(row: dict[str, Any], field: str) -> Any:
        if field in ("SortName", "Name"):
            return str(row.get("SortName") or row.get("Name") or "").lower()
        if field == "ProductionYear":
            year = row.get("ProductionYear")
            if isinstance(year, (int, float)):
                return (1, int(year))
            return (0, 0)
        if field in ("IndexNumber", "ParentIndexNumber"):
            value = row.get(field)
            return value if isinstance(value, (int, float)) else 0
        value = row.get(field)
        if isinstance(value, (int, float)):
            return value
        return str(value or "").lower()

    def _public_item(self, item: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in item.items() if key != "_library"}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
