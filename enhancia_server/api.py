"""FastAPI application: GUI static hosting, JSON API, SSE and media proxy streaming."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import Body, FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__
from .config import Config
from .db import Database
from .engine import Engine
from .errors import ConflictError, DomainError, NotFoundError
from .jellyfin import JellyfinError, JellyfinService
from .media import MediaError, MediaTools
from .paths import (
    WORK_ROOT,
    browse_library,
    library_path,
    normalize_relpath,
    validate_mkv_filename,
)
from .proxies import ProxyService
from .runtime import HealthChecker, Runtime
from .settings import public_settings
from .state import build_state, jellyfin_queue_state
from .workers import WorkerClient


class PipelineCreate(BaseModel):
    technical_name: str
    display_name: str | None = None
    stages: list[dict[str, Any]]


class PipelineUpdate(BaseModel):
    technical_name: str | None = None
    display_name: str | None = None
    stages: list[dict[str, Any]] | None = None


class LibraryRenameRequest(BaseModel):
    path: str
    name: str


class ItemCreate(BaseModel):
    source: dict[str, Any]
    pipeline_id: str
    queue: Literal["normal", "priority"] = "normal"
    output_name: str | None = None
    source_name: str | None = None
    jellyfin_rename_original: bool = False


class ItemPatch(BaseModel):
    pipeline_id: str | None = None
    stages: list[dict[str, Any]] | None = None
    output_name: str | None = None
    jellyfin_rename_original: bool | None = None


class MoveRequest(BaseModel):
    queue: Literal["normal", "priority"]


class RerunRequest(BaseModel):
    queue: Literal["normal", "priority"] | None = None


class ReorderRequest(BaseModel):
    item_ids: list[str]


class PreviewSessionCreate(BaseModel):
    source_relpath: str | None = None
    source_url: str | None = None
    source_jellyfin_id: str | None = None
    source_id: str | None = None
    source_name: str | None = None
    timestamp: float = 0
    duration: float = 5
    candidates: list[dict[str, Any]]


class JellyfinTestRequest(BaseModel):
    url: str | None = None
    api_key: str | None = None


class JellyfinQueueRequest(BaseModel):
    pipeline_id: str
    queue: Literal["normal", "priority"] = "normal"
    source_id: str | None = None


class PreviewCandidateCreate(BaseModel):
    label: str
    pipeline_id: str | None = None
    stages: list[dict[str, Any]] | None = None


class ProxyRequest(BaseModel):
    left: str
    right: str
    timestamp: float = 0
    duration: float | None = None
    audio: Literal["left", "right", "none"] = "left"
    left_offset: float = 0
    right_offset: float = 0


class SourceProxyRequest(BaseModel):
    path: str
    timestamp: float = 0
    duration: float | None = None


def _range_response(path: Path, request: Request, *, head: bool = False) -> Response:
    size = path.stat().st_size
    start, end = 0, size - 1
    status = 200
    range_header = request.headers.get("range")
    if range_header:
        unit, sep, spec = range_header.partition("=")
        if sep and unit.strip().lower() == "bytes" and "," not in spec:
            match = re.fullmatch(r"\s*(\d*)-(\d*)\s*", spec)
            if match and (match.group(1) or match.group(2)):
                first, last = match.group(1), match.group(2)
                if (first and not first.isascii()) or (last and not last.isascii()):
                    match = None
            else:
                match = None
            if match:
                first, last = match.group(1), match.group(2)
                try:
                    if first == "":
                        if not last.isdigit() or int(last) <= 0:
                            raise ValueError
                        suffix = int(last)
                        start = max(0, size - suffix)
                        end = size - 1
                    else:
                        if not first.isdigit() or (last and not last.isdigit()):
                            raise ValueError
                        start = int(first)
                        end = int(last) if last else size - 1
                    if start < 0 or end < start or start >= size:
                        raise ValueError
                    end = min(end, size - 1)
                except ValueError:
                    return JSONResponse(
                        {"detail": "unsatisfiable range"},
                        status_code=416,
                        headers={"Content-Range": f"bytes */{size}"},
                    )  # type: ignore[return-value]
                status = 206
        # Unknown units, malformed specs or multiple ranges are ignored per RFC 9110.

    length = end - start + 1 if size > 0 else 0
    if size == 0:
        start = 0

    def iterator() -> Iterator[bytes]:
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(length),
        "Cache-Control": "public, max-age=3600",
    }
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if head:
        return Response(status_code=status, headers=headers, media_type="video/mp4")
    return StreamingResponse(
        iterator(), status_code=status, media_type="video/mp4", headers=headers
    )


async def _stream_upload(request: Request, library_dir: Path, filename: str) -> tuple[str, Path]:
    filename = validate_mkv_filename(filename)
    staging_rel = f"{WORK_ROOT}/work/uploads/{uuid.uuid4().hex}/upload.mkv"
    staging_path = library_path(library_dir, staging_rel, allow_hidden=True)
    try:
        staging_path.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        with staging_path.open("wb") as handle:
            async for chunk in request.stream():
                if not chunk:
                    continue
                written += len(chunk)
                await asyncio.to_thread(handle.write, chunk)
        if written == 0:
            raise ValueError("uploaded file is empty")
    except BaseException:
        shutil.rmtree(staging_path.parent, ignore_errors=True)
        raise
    return staging_rel, staging_path


def create_app(
    config: Config | None = None,
    *,
    clock: Any = None,
    static_dir: Path | None = None,
) -> FastAPI:
    config = config or Config.from_env()
    config.ensure_dirs()
    db = Database(config.db_path)
    db.migrate()
    engine = Engine(db, config, clock=clock or time.time)
    http_client = httpx.AsyncClient(timeout=config.worker_timeout)
    worker_client = WorkerClient(http_client, config.worker_timeout)
    media = MediaTools(config)
    jellyfin = JellyfinService(engine.get_settings, clock=clock)
    runtime = Runtime(
        engine, worker_client, media, config.tick_interval, jellyfin=jellyfin
    )
    health = HealthChecker(engine, worker_client, config.health_interval)
    proxies = ProxyService(config, media)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runtime.start()
        await health.start()
        try:
            yield
        finally:
            await health.stop()
            await runtime.stop()
            await jellyfin.close()
            await http_client.aclose()
            db.close()

    app = FastAPI(title="enhancia-server", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.db = db
    app.state.engine = engine
    app.state.runtime = runtime
    app.state.health = health
    app.state.proxies = proxies
    app.state.jellyfin = jellyfin

    @app.exception_handler(DomainError)
    async def domain_error_handler(_request: Request, exc: DomainError) -> JSONResponse:
        status = 404 if isinstance(exc, NotFoundError) else 409 if isinstance(exc, ConflictError) else 400
        return JSONResponse({"detail": str(exc)}, status_code=status)

    @app.exception_handler(ValueError)
    async def value_error_handler(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(MediaError)
    async def media_error_handler(_request: Request, exc: MediaError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(JellyfinError)
    async def jellyfin_error_handler(_request: Request, exc: JellyfinError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status_code)

    # ------------------------------------------------------------------ state & events

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        return build_state(engine, health.health)

    @app.get("/api/events")
    async def events(request: Request) -> StreamingResponse:
        async def stream() -> AsyncIterator[str]:
            last_payload = ""
            ticks = 0
            while True:
                if await request.is_disconnected():
                    break
                state = build_state(engine, health.health)
                payload = json.dumps(state, separators=(",", ":"), allow_nan=False)
                if payload != last_payload:
                    last_payload = payload
                    yield f"event: state\ndata: {payload}\n\n"
                    ticks = 0
                else:
                    ticks += 1
                    if ticks >= 20:
                        ticks = 0
                        yield ": keep-alive\n\n"
                await asyncio.sleep(0.5)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/library")
    async def get_library(path: str = "") -> dict[str, Any]:
        return browse_library(config.library_dir, path)

    @app.patch("/api/library/file")
    async def rename_library_file(body: LibraryRenameRequest) -> dict[str, str]:
        return await runtime.call(engine.rename_library_file, body.path, body.name)

    @app.delete("/api/library/file", status_code=204)
    async def delete_library_file(path: str) -> None:
        await runtime.call(engine.delete_library_file, path)

    @app.post("/api/library/uploads", status_code=201)
    async def upload_library_file(
        request: Request, filename: str, source_name: str | None = None
    ) -> dict[str, str]:
        if source_name is not None:
            validate_mkv_filename(source_name.strip())
        staging_rel, staging_path = await _stream_upload(request, config.library_dir, filename)
        try:
            relpath = await runtime.call(
                engine.store_uploaded_file,
                staging_relpath=staging_rel,
                filename=filename,
                source_name=source_name,
            )
            return {"relpath": relpath}
        finally:
            shutil.rmtree(staging_path.parent, ignore_errors=True)

    # ------------------------------------------------------------------ pipelines

    @app.post("/api/pipelines", status_code=201)
    async def create_pipeline(body: PipelineCreate) -> dict[str, Any]:
        return await runtime.call(
            engine.create_pipeline, body.technical_name, body.stages, body.display_name
        )

    @app.put("/api/pipelines/{pipeline_id}")
    async def update_pipeline(pipeline_id: str, body: PipelineUpdate) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if "display_name" in body.model_fields_set:
            updates["display_name"] = body.display_name
        return await runtime.call(
            engine.update_pipeline,
            pipeline_id,
            technical_name=body.technical_name,
            stages=body.stages,
            **updates,
        )

    @app.delete("/api/pipelines/{pipeline_id}", status_code=204)
    async def delete_pipeline(pipeline_id: str) -> None:
        await runtime.call(engine.delete_pipeline, pipeline_id)

    # ------------------------------------------------------------------ items

    @app.post("/api/items", status_code=201)
    async def create_item(body: ItemCreate) -> dict[str, Any]:
        source = body.source
        if isinstance(source, dict) and source.get("type") == "jellyfin":
            resolved = await jellyfin.describe_item(
                source.get("item_id"), source_id=source.get("source_id")
            )
            source = {
                "type": "jellyfin",
                "item_id": resolved["id"],
                "source_id": resolved["source_id"],
                "filename": resolved["filename"],
                "canonical_stem": resolved["canonical_stem"],
                "fingerprint": resolved.get("fingerprint"),
            }
        return await runtime.call(
            engine.add_item,
            source=source,
            pipeline_id=body.pipeline_id,
            queue=body.queue,
            output_name=body.output_name,
            source_name=body.source_name,
            jellyfin_rename_original=body.jellyfin_rename_original,
        )

    @app.post("/api/items/upload", status_code=201)
    async def upload_item(
        request: Request,
        filename: str,
        pipeline_id: str,
        queue: Literal["normal", "priority"] = "normal",
        output_name: str | None = None,
        source_name: str | None = None,
    ) -> dict[str, Any]:
        if source_name is not None:
            validate_mkv_filename(source_name.strip())
        staging_rel, staging_path = await _stream_upload(request, config.library_dir, filename)
        try:
            return await runtime.call(
                engine.add_uploaded_item,
                staging_relpath=staging_rel,
                filename=filename,
                pipeline_id=pipeline_id,
                queue=queue,
                output_name=output_name,
                source_name=source_name,
            )
        finally:
            shutil.rmtree(staging_path.parent, ignore_errors=True)

    @app.patch("/api/items/{item_id}")
    async def patch_item(item_id: str, body: ItemPatch) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if "jellyfin_rename_original" in body.model_fields_set:
            updates["jellyfin_rename_original"] = body.jellyfin_rename_original
        return await runtime.call(
            engine.edit_item,
            item_id,
            pipeline_id=body.pipeline_id,
            stages=body.stages,
            output_name=body.output_name,
            **updates,
        )

    @app.delete("/api/items/{item_id}", status_code=204)
    async def delete_item(item_id: str) -> None:
        await runtime.call(engine.delete_item, item_id)

    @app.post("/api/items/{item_id}/pause")
    async def pause_item(item_id: str) -> dict[str, Any]:
        return await runtime.call(engine.pause_item, item_id)

    @app.post("/api/items/{item_id}/resume")
    async def resume_item(item_id: str) -> dict[str, Any]:
        return await runtime.call(engine.resume_item, item_id)

    @app.post("/api/items/{item_id}/cancel")
    async def cancel_item(item_id: str) -> dict[str, Any]:
        return await runtime.call(engine.cancel_item, item_id)

    @app.post("/api/items/{item_id}/move")
    async def move_item(item_id: str, body: MoveRequest) -> dict[str, Any]:
        return await runtime.call(engine.move_item, item_id, body.queue)

    @app.post("/api/items/{item_id}/jellyfin-retry")
    async def retry_jellyfin_delivery(item_id: str) -> dict[str, Any]:
        return await runtime.call(engine.retry_jellyfin_delivery, item_id)

    @app.post("/api/items/{item_id}/rerun", status_code=201)
    async def rerun_item(item_id: str, body: RerunRequest | None = None) -> dict[str, Any]:
        queue = body.queue if body is not None else None
        return await runtime.call(engine.rerun_item, item_id, queue)

    @app.post("/api/queues/{queue}/reorder")
    async def reorder_queue(queue: str, body: ReorderRequest) -> list[dict[str, Any]]:
        return await runtime.call(engine.reorder_queue, queue, body.item_ids)

    # ------------------------------------------------------------------ settings

    @app.put("/api/settings")
    async def put_settings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:  # noqa: B008
        saved = await runtime.call(engine.update_settings, body)
        return public_settings(saved)

    # ------------------------------------------------------------------ jellyfin

    @app.get("/api/jellyfin/libraries")
    async def jellyfin_libraries(refresh: bool = False) -> list[dict[str, Any]]:
        return await jellyfin.list_libraries(refresh=refresh)

    @app.get("/api/jellyfin/items")
    async def jellyfin_items(
        library_id: str,
        search: str = "",
        start: int = 0,
        limit: int = 50,
        item_type: str = "all",
        sort: str = "name",
        with_total: bool = True,
        refresh: bool = False,
    ) -> dict[str, Any]:
        return await jellyfin.list_items(
            library_id,
            search=search,
            start=start,
            limit=limit,
            item_type=item_type,
            sort=sort,
            with_total=with_total,
            refresh=refresh,
        )

    @app.get("/api/jellyfin/items/{item_id}")
    async def jellyfin_item(item_id: str) -> dict[str, Any]:
        return (await jellyfin.describe_item(item_id))["summary"]

    @app.post("/api/jellyfin/test")
    async def jellyfin_test(body: JellyfinTestRequest | None = None) -> dict[str, Any]:
        return await jellyfin.test_connection(
            url=body.url if body else None,
            api_key=body.api_key if body else None,
        )

    async def queue_payload(item_id: str) -> dict[str, Any]:
        resolved = await jellyfin.queue_target(item_id)
        target_ids = [target["id"] for target in resolved["targets"]]
        queue_state = jellyfin_queue_state(engine, target_ids)
        active_ids = set(queue_state.pop("active_target_ids"))
        item = resolved["item"]
        item["available_count"] = len(
            [target for target in resolved["targets"] if target["id"] not in active_ids]
        )
        return {"item": item, **queue_state}

    @app.get("/api/jellyfin/queue/{item_id}")
    async def jellyfin_queue_context(item_id: str) -> dict[str, Any]:
        return await queue_payload(item_id)

    @app.post("/api/jellyfin/queue/{item_id}", status_code=201)
    async def jellyfin_queue_enqueue(
        item_id: str, body: JellyfinQueueRequest
    ) -> dict[str, Any]:
        resolved = await jellyfin.queue_target(item_id)
        item = resolved["item"]
        targets = resolved["targets"]
        if not item["queueable"] or not targets:
            raise ValueError(item["reason"] or "this Jellyfin item cannot be queued")
        selected_source: dict[str, Any] | None = None
        if body.source_id is not None:
            if item["type"] not in (
                "Movie",
                "Episode",
                "Video",
                "MusicVideo",
                "HomeVideo",
            ):
                raise ValueError(
                    "source_id can only be selected for a single movie or episode"
                )
            selected_source = await jellyfin.describe_item(
                item_id, source_id=body.source_id
            )
        return await runtime.call(
            engine.enqueue_jellyfin_targets,
            pipeline_id=body.pipeline_id,
            targets=targets,
            queue=body.queue,
            selected_source=selected_source,
        )

    # ------------------------------------------------------------------ previews

    @app.post("/api/previews/sessions", status_code=201)
    async def create_preview_session(body: PreviewSessionCreate) -> dict[str, Any]:
        source_jellyfin_id = body.source_jellyfin_id
        source_jellyfin_source_id = None
        source_jellyfin_filename = None
        source_jellyfin_fingerprint = None
        if isinstance(source_jellyfin_id, str) and source_jellyfin_id.strip():
            if body.source_relpath or body.source_url:
                raise ValueError("provide only one preview source")
            resolved = await jellyfin.describe_item(
                source_jellyfin_id, source_id=body.source_id
            )
            source_jellyfin_id = resolved["id"]
            source_jellyfin_source_id = resolved["source_id"]
            source_jellyfin_filename = resolved["filename"]
            source_jellyfin_fingerprint = resolved.get("fingerprint")
        elif body.source_id is not None:
            raise ValueError("source_id is only supported with source_jellyfin_id")
        else:
            source_jellyfin_id = None
        return await runtime.call(
            engine.create_preview_session,
            source_relpath=body.source_relpath,
            source_url=body.source_url,
            source_jellyfin_id=source_jellyfin_id,
            source_jellyfin_source_id=source_jellyfin_source_id,
            source_jellyfin_filename=source_jellyfin_filename,
            source_jellyfin_fingerprint=source_jellyfin_fingerprint,
            source_name=body.source_name,
            timestamp=body.timestamp,
            duration=body.duration,
            candidates=body.candidates,
        )

    @app.post("/api/previews/sessions/{session_id}/candidates", status_code=201)
    async def add_preview_candidate(
        session_id: str, body: PreviewCandidateCreate
    ) -> dict[str, Any]:
        return await runtime.call(engine.add_preview_candidate, session_id, body.model_dump())

    @app.delete("/api/previews/sessions/{session_id}", status_code=204)
    async def delete_preview_session(session_id: str) -> None:
        await runtime.call(engine.delete_preview_session, session_id)

    @app.post("/api/proxies")
    async def create_proxy(body: ProxyRequest) -> dict[str, Any]:
        left_rel = normalize_relpath(body.left)
        right_rel = normalize_relpath(body.right)
        left = library_path(config.library_dir, left_rel)
        right = library_path(config.library_dir, right_rel)
        if not left.is_file() or not right.is_file():
            raise ValueError("both compare files must exist in the library")
        duration = body.duration if body.duration is not None else config.proxy_cache_seconds
        return await proxies.get_proxy(
            left,
            right,
            timestamp=body.timestamp,
            duration=duration,
            audio=body.audio,
            left_offset=body.left_offset,
            right_offset=body.right_offset,
        )

    @app.post("/api/source-proxy")
    async def create_source_proxy(body: SourceProxyRequest) -> dict[str, Any]:
        source_rel = normalize_relpath(body.path)
        source = library_path(config.library_dir, source_rel)
        if not source.is_file():
            raise ValueError("source file was not found in the library")
        duration = body.duration if body.duration is not None else config.proxy_cache_seconds
        return await proxies.get_source_proxy(
            source,
            timestamp=body.timestamp,
            duration=duration,
        )

    @app.api_route("/api/proxies/{proxy_id}", methods=["GET", "HEAD"])
    async def get_proxy_file(proxy_id: str, request: Request) -> Response:
        try:
            path = proxies.path_for(proxy_id)
        except FileNotFoundError as exc:
            raise NotFoundError("proxy not found") from exc
        return _range_response(path, request, head=request.method == "HEAD")

    # ------------------------------------------------------------------ frontend

    if static_dir is None:
        static_dir = Path(__file__).parent / "static"
    if (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(static_dir), html=True), name="frontend")
    else:

        @app.get("/")
        async def root() -> dict[str, str]:
            return {"service": "enhancia-server", "docs": "/docs"}

    return app
