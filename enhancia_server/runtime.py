"""Async runtime around the engine: actor loop, action execution and worker health."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .actions import Action, ActionResult
from .engine import Engine
from .jellyfin import (
    JellyfinError,
    JellyfinRejected,
    JellyfinService,
    JellyfinUnreachable,
)
from .media import MediaError, MediaTools
from .workers import (
    WorkerCapabilityMissing,
    WorkerClient,
    WorkerRejected,
    WorkerUnreachable,
)
from .workerspec import WORKER_IDS

log = logging.getLogger("enhancia.runtime")
CONTROL_ACTION_KINDS = {"suspend", "resume", "cancel"}


class Runtime:
    """Single actor loop. Commands and action results are applied serially."""

    def __init__(
        self,
        engine: Engine,
        workers: WorkerClient,
        media: MediaTools,
        tick_interval: float = 0.25,
        jellyfin: JellyfinService | None = None,
    ):
        self.engine = engine
        self.workers = workers
        self.media = media
        self.jellyfin = jellyfin
        self.tick_interval = tick_interval
        self._queue: asyncio.Queue[tuple[Any, ...]] = asyncio.Queue()
        self._inflight: dict[tuple[Any, ...], asyncio.Task[None]] = {}
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="enhancia-scheduler")
        await asyncio.sleep(0)

    async def stop(self) -> None:
        if self._task is None:
            return
        self._queue.put_nowait(("stop",))
        await self._task
        self._task = None
        tasks = list(self._inflight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._inflight.clear()

    async def call(self, method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        await self._queue.put(("command", method, args, kwargs, future))
        return await future

    async def _run(self) -> None:
        while True:
            try:
                message = await asyncio.wait_for(self._queue.get(), timeout=self.tick_interval)
            except TimeoutError:
                message = None
            if message is not None:
                if message[0] == "stop":
                    break
                try:
                    self._process_message(message)
                except Exception:  # keep the scheduler alive on unexpected errors
                    log.exception("error processing scheduler message")
            try:
                actions = self.engine.tick()
            except Exception:
                log.exception("scheduler tick failed")
                actions = []
            for action in actions:
                self._launch(action)

    def _process_message(self, message: tuple[Any, ...]) -> None:
        kind = message[0]
        if kind == "command":
            _, method, args, kwargs, future = message
            try:
                value = method(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if not future.done():
                    future.set_exception(exc)
            else:
                if not future.done():
                    future.set_result(value)
        elif kind == "result":
            _, action, result = message
            if self._inflight.get(action.key) is not None:
                self._inflight.pop(action.key, None)
            try:
                self.engine.handle_result(action, result)
            except Exception:
                log.exception("error handling action result")
        elif kind == "download_progress":
            _, item_id, percent = message
            try:
                self.engine.handle_download_progress(item_id, percent)
            except Exception:
                log.exception("error updating download progress")
        elif kind == "preview_download_progress":
            _, session_id, percent = message
            try:
                self.engine.handle_preview_download_progress(session_id, percent)
            except Exception:
                log.exception("error updating preview download progress")
        elif kind == "jellyfin_upload_progress":
            _, item_id, percent = message
            try:
                self.engine.handle_jellyfin_upload_progress(item_id, percent)
            except Exception:
                log.exception("error updating Jellyfin upload progress")

    def _launch(self, action: Action) -> None:
        if action.kind in ("stop_download", "stop_preview_download"):
            if action.kind == "stop_download":
                key = ("start_download", action.payload.get("item_id"))
            else:
                key = ("start_preview_download", action.payload.get("session_id"))
            task = self._inflight.get(key)
            if task is not None:
                task.cancel()
            return
        if action.kind in CONTROL_ACTION_KINDS:
            # A newer control attempt supersedes an older (possibly stalled) request.
            prefix = action.key[:3]
            for key, existing in list(self._inflight.items()):
                if key != action.key and len(key) >= 3 and key[:3] == prefix:
                    self._inflight.pop(key, None)
                    existing.cancel()
        if action.key in self._inflight:
            return
        task = asyncio.create_task(self._runner(action))
        self._inflight[action.key] = task

        def remove_cancelled(done: asyncio.Task[None], key: tuple[Any, ...] = action.key) -> None:
            # A task cancelled before its coroutine starts never reaches _runner's result queue.
            if done.cancelled() and self._inflight.get(key) is done:
                self._inflight.pop(key, None)

        task.add_done_callback(remove_cancelled)

    async def _runner(self, action: Action) -> None:
        try:
            value = await self._execute(action)
            result = ActionResult(ok=True, value=value)
        except WorkerUnreachable as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="unreachable")
        except WorkerCapabilityMissing as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="capability")
        except WorkerRejected as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="rejected")
        except JellyfinUnreachable as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="unreachable")
        except JellyfinRejected as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="rejected")
        except JellyfinError as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="other")
        except asyncio.CancelledError:
            result = ActionResult(ok=False, error="cancelled", error_kind="cancelled")
        except MediaError as exc:
            result = ActionResult(ok=False, error=str(exc), error_kind="media")
        except Exception as exc:  # defensive: never lose an action result
            log.exception("unexpected error executing action %s", action.kind)
            result = ActionResult(ok=False, error=str(exc), error_kind="other")
        await self._queue.put(("result", action, result))

    async def _execute(self, action: Action) -> Any:
        payload = action.payload
        kind = action.kind
        if kind == "dispatch":
            return await self.workers.submit(payload["base_url"], payload["payload"])
        if kind == "poll":
            return await self.workers.get_job(payload["base_url"], payload["worker_job_id"])
        if kind == "suspend":
            return await self.workers.suspend_job(payload["base_url"], payload["worker_job_id"])
        if kind == "resume":
            return await self.workers.resume_job(payload["base_url"], payload["worker_job_id"])
        if kind == "cancel":
            return await self.workers.cancel_job(payload["base_url"], payload["worker_job_id"])
        if kind == "reconcile":
            base_url = payload["base_url"]
            job_id = payload.get("job_id")
            if job_id:
                return await self.workers.get_job(base_url, job_id), base_url
            wanted = payload["payload"]
            fallback = payload.get("fallback_base_url")
            try:
                jobs = await self.workers.list_jobs(base_url)
            except WorkerUnreachable as exc:
                if fallback and fallback != base_url and exc.fallback_allowed:
                    jobs = await self.workers.list_jobs(fallback)
                    base_url = fallback
                else:
                    raise
            excluded = set(payload.get("exclude_job_ids") or [])
            matches: list[tuple[int, dict[str, Any]]] = []
            for index, record in enumerate(jobs):
                if not isinstance(record, dict):
                    continue
                job_id_value = record.get("id")
                if not isinstance(job_id_value, str) or job_id_value in excluded:
                    continue
                params = record.get("parameters")
                if not isinstance(params, dict):
                    continue
                if (
                    params.get("input") == wanted["input"]
                    and params.get("output") == wanted["output"]
                    and params.get("options") == wanted["options"]
                ):
                    matches.append((index, record))
            if not matches:
                return None, base_url
            nonterminal = [
                pair
                for pair in matches
                if str(pair[1].get("state") or "")
                in ("queued", "running", "paused", "suspended")
            ]
            pool = nonterminal or matches
            _, best = max(
                pool,
                key=lambda pair: (str(pair[1].get("created_at") or ""), pair[0]),
            )
            return best, base_url
        if kind == "extract_clip":
            await self.media.extract_clip(
                Path(payload["source"]),
                Path(payload["dest"]),
                float(payload["timestamp"]),
                float(payload["duration"]),
            )
            return True
        if kind == "start_download":
            item_id = payload["item_id"]

            def progress(percent: float) -> None:
                self._queue.put_nowait(("download_progress", item_id, percent))

            if payload.get("jellyfin_item_id"):
                if self.jellyfin is None:
                    raise RuntimeError("Jellyfin service is not configured")
                download_id = (
                    payload.get("jellyfin_source_id")
                    or payload["jellyfin_item_id"]
                )
                await self.jellyfin.download_item(
                    download_id, Path(payload["dest"]), progress
                )
            else:
                await self.media.download(payload["url"], Path(payload["dest"]), progress)
            return True
        if kind == "start_preview_download":
            session_id = payload["session_id"]

            def preview_progress(percent: float) -> None:
                self._queue.put_nowait(("preview_download_progress", session_id, percent))

            if payload.get("jellyfin_item_id"):
                if self.jellyfin is None:
                    raise RuntimeError("Jellyfin service is not configured")
                download_id = (
                    payload.get("jellyfin_source_id")
                    or payload["jellyfin_item_id"]
                )
                await self.jellyfin.download_item(
                    download_id, Path(payload["dest"]), preview_progress
                )
            else:
                await self.media.download(
                    payload["url"], Path(payload["dest"]), preview_progress
                )
            return True
        if kind == "jellyfin_upload":
            if self.jellyfin is None:
                raise RuntimeError("Jellyfin service is not configured")
            item_id = payload["item_id"]

            def upload_progress(percent: float) -> None:
                self._queue.put_nowait(("jellyfin_upload_progress", item_id, percent))

            return await self.jellyfin.upload_output(
                base_url=payload["base_url"],
                api_key=payload["api_key"],
                item_id=payload["jellyfin_item_id"],
                filename=payload["filename"],
                upload_id=payload["upload_id"],
                output_path=Path(payload["output_path"]),
                progress=upload_progress,
                original_filename=payload.get("original_filename"),
            )
        raise RuntimeError(f"unknown action kind: {kind}")


class HealthChecker:
    """Periodically pings each configured worker /health."""

    def __init__(self, engine: Engine, workers: WorkerClient, interval: float = 2.0):
        self.engine = engine
        self.workers = workers
        self.interval = interval
        self.health: dict[str, bool] = {worker_id: False for worker_id in WORKER_IDS}
        self._task: asyncio.Task[None] | None = None

    async def check_once(self) -> None:
        settings = self.engine.get_settings()
        urls = settings["workers"]

        async def check(worker_id: str) -> bool:
            try:
                return await self.workers.health(urls[worker_id])
            except Exception:  # noqa: BLE001
                return False

        results = await asyncio.gather(*(check(worker_id) for worker_id in WORKER_IDS))
        self.health = dict(zip(WORKER_IDS, results))

    async def _loop(self) -> None:
        while True:
            try:
                await self.check_once()
            except Exception:
                log.exception("worker health check failed")
            await asyncio.sleep(self.interval)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="enhancia-health")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
