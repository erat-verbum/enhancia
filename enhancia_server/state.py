"""JSON state snapshot used by the REST API and SSE stream."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from .engine import (
    ACTIVE_DELIVERY_STATES,
    BUSY_STAGE_STATES,
    TERMINAL_ITEM_STATES,
    Engine,
    item_original_filename,
)
from .paths import library_path
from .settings import public_settings
from .workerspec import WORKER_IDS, WORKER_SPECS


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat().replace("+00:00", "Z")


def serialize_item(item: dict[str, Any], *, now: float) -> dict[str, Any]:
    stages_spec = item["pipeline_snapshot"]["stages"]
    stages_state = item["stages_state"]
    stage_count = max(1, len(stages_state))
    current_index = min(item["stage_index"], len(stages_state) - 1)

    completed_units = 0.0
    stages_out: list[dict[str, Any]] = []
    for index, state in enumerate(stages_state):
        spec = stages_spec[index] if index < len(stages_spec) else {}
        status = state["status"]
        percent = 100.0 if status == "completed" else float(state.get("percent") or 0.0)
        completed_units += percent
        stages_out.append(
            {
                "index": index,
                "worker": spec.get("worker"),
                "status": status,
                "percent": round(percent, 1),
                "eta_seconds": state.get("eta_seconds"),
                "error": state.get("error"),
                "worker_job_id": state.get("worker_job_id"),
                "worker_offline": bool(state.get("worker_offline")),
                "started_at": _iso(state.get("started_at")),
                "finished_at": _iso(state.get("finished_at")),
            }
        )
    status = item["status"]
    if status == "completed":
        overall_percent = 100.0
    elif status == "downloading":
        overall_percent = round(max(0.0, min(100.0, float(item["download_progress"]))), 1)
    else:
        overall_percent = round(max(0.0, min(100.0, completed_units / stage_count)), 1)

    current_state = stages_state[current_index] if stages_state else {}
    current_status = current_state.get("status", "")
    wait_reason: str | None = None
    if status == "downloading":
        if item["download_state"] == "paused":
            wait_reason = "download paused"
        else:
            wait_reason = "downloading"
    elif status == "queued":
        wait_reason = "queued"
    elif status == "waiting_schedule":
        wait_reason = (
            "pausing for time window" if current_status == "suspending" else "outside time window"
        )
    elif status == "paused":
        wait_reason = "paused"
    elif status == "preempted":
        wait_reason = (
            "preempting" if current_status == "suspending" else "waiting for higher-priority jobs"
        )
    elif status == "running":
        if current_status == "suspending":
            wait_reason = "preempting"
        elif current_state.get("worker_offline"):
            wait_reason = "worker offline, retrying"
        elif current_status == "reconciling":
            wait_reason = "reconciling worker job"
        elif current_status == "resuming":
            wait_reason = "resuming"
        elif item.get("ready_at") is not None and float(item["ready_at"]) > now and current_status == "pending":
            wait_reason = "inter-stage delay"
        elif current_status == "pending" and float(current_state.get("retry_at") or 0.0) > now:
            wait_reason = "worker offline, retrying"

    editable = (
        item["kind"] == "full"
        and status in ("queued", "downloading", "waiting_schedule")
        and item["stage_index"] == 0
        and all(stage["status"] == "pending" for stage in stages_state)
    )
    can_pause = (
        item["kind"] == "full"
        and (
            status in ("running", "waiting_schedule", "preempted")
            or (status == "downloading" and item["download_state"] == "pending")
        )
    )
    can_resume = item["kind"] == "full" and (
        status == "paused"
        or (status == "downloading" and item["download_state"] == "paused")
    )
    can_cancel = status not in TERMINAL_ITEM_STATES
    delivery_state = item.get("jellyfin_delivery_state") or "none"
    can_delete = (
        item["kind"] == "full"
        and status in TERMINAL_ITEM_STATES
        and not any(stage["status"] in BUSY_STAGE_STATES for stage in stages_state)
        and delivery_state not in ACTIVE_DELIVERY_STATES
    )
    can_rerun = item["kind"] == "full" and status in TERMINAL_ITEM_STATES
    can_retry_jellyfin = (
        item["kind"] == "full"
        and status == "completed"
        and bool(item.get("jellyfin_item_id"))
        and delivery_state in ("failed", "pending")
    )

    eta = current_state.get("eta_seconds") if status == "running" else None
    rename_original = bool(item.get("jellyfin_rename_original"))
    original_filename = item_original_filename(item)
    return {
        "id": item["id"],
        "kind": item["kind"],
        "session_id": item["session_id"],
        "label": item["label"],
        "source_relpath": item["source_relpath"],
        "source_url": item["source_url"],
        "queue": item["queue"],
        "position": item["position"],
        "pipeline_slug": item["pipeline_slug"],
        "pipeline_snapshot": item["pipeline_snapshot"],
        "output_relpath": item["output_relpath"],
        "status": status,
        "stage_index": item["stage_index"],
        "stages": stages_out,
        "percent": overall_percent,
        "eta_seconds": eta,
        "wait_reason": wait_reason,
        "error": item["error"],
        "download_state": item["download_state"],
        "download_progress": item["download_progress"],
        "download_error": item["download_error"],
        "jellyfin_item_id": item.get("jellyfin_item_id"),
        "jellyfin_rename_original": rename_original,
        "jellyfin_original_filename": original_filename,
        "jellyfin_original_path": item.get("jellyfin_original_path"),
        "jellyfin_delivery_state": delivery_state,
        "jellyfin_delivery_progress": round(
            max(0.0, min(100.0, float(item.get("jellyfin_delivery_progress") or 0.0))), 1
        ),
        "jellyfin_delivery_error": item.get("jellyfin_delivery_error"),
        "jellyfin_delivery_path": item.get("jellyfin_delivery_path"),
        "can_retry_jellyfin": can_retry_jellyfin,
        "created_at": _iso(item["created_at"]),
        "started_at": _iso(item["started_at"]),
        "finished_at": _iso(item["finished_at"]),
        "updated_at": _iso(item["updated_at"]),
        "can_edit": editable,
        "can_pause": can_pause,
        "can_resume": can_resume,
        "can_cancel": can_cancel,
        "can_delete": can_delete,
        "can_rerun": can_rerun,
    }


def job_in_progress(item: dict[str, Any]) -> bool:
    if item["status"] not in TERMINAL_ITEM_STATES:
        return True
    return (
        item["status"] == "completed"
        and (item.get("jellyfin_delivery_state") or "none") in ACTIVE_DELIVERY_STATES
    )


def _worker_label(worker: str | None) -> str:
    spec = WORKER_SPECS.get(worker or "")
    return spec.label if spec else (worker or "Stage")


def _elapsed_progress_eta(stage: dict[str, Any], now: float) -> float | None:
    percent = float(stage.get("percent") or 0.0)
    if percent <= 0:
        return None
    started = stage.get("started_at")
    if not isinstance(started, (int, float)) or now <= started:
        return None
    return max(0.0, (now - float(started)) * (100.0 - percent) / percent)


def _stage_summary(
    raw_stage: dict[str, Any], serialized_stage: dict[str, Any], now: float
) -> dict[str, Any]:
    status = serialized_stage.get("status")
    percent = float(serialized_stage.get("percent") or 0.0)
    eta = serialized_stage.get("eta_seconds")
    eta_seconds: int | None = None
    if status == "running":
        if isinstance(eta, (int, float)) and not isinstance(eta, bool):
            eta_seconds = max(0, round(eta))
        else:
            fallback_eta = _elapsed_progress_eta(raw_stage, now)
            if fallback_eta is not None:
                eta_seconds = max(0, round(fallback_eta))
    worker = serialized_stage.get("worker")
    return {
        "index": serialized_stage.get("index"),
        "worker": worker,
        "label": _worker_label(worker),
        "status": status,
        "percent": round(percent, 1),
        "eta_seconds": eta_seconds,
        "error": serialized_stage.get("error"),
        "worker_offline": bool(serialized_stage.get("worker_offline")),
        "started_at": serialized_stage.get("started_at"),
        "finished_at": serialized_stage.get("finished_at"),
    }



def _historical_stage_averages(all_items: list[dict[str, Any]]) -> dict[str, float]:
    totals: dict[str, list[float]] = {}
    for item in all_items:
        if item.get("kind") != "full" or item.get("status") != "completed":
            continue
        specs = (item.get("pipeline_snapshot") or {}).get("stages") or []
        for index, stage in enumerate(item.get("stages_state") or []):
            if stage.get("status") != "completed":
                continue
            active = stage.get("active_seconds")
            if isinstance(active, (int, float)) and not isinstance(active, bool):
                duration = max(0.0, float(active))
            else:
                started = stage.get("started_at")
                finished = stage.get("finished_at")
                if not isinstance(started, (int, float)) or not isinstance(finished, (int, float)):
                    continue
                if finished < started:
                    continue
                duration = float(finished) - float(started)
            spec = specs[index] if index < len(specs) else {}
            worker = spec.get("worker") if isinstance(spec, dict) else None
            if not isinstance(worker, str) or not worker:
                continue
            totals.setdefault(worker, []).append(duration)
    return {
        worker: sum(values) / len(values)
        for worker, values in totals.items()
        if values
    }


def _overall_eta_seconds(
    raw_item: dict[str, Any],
    serialized: dict[str, Any],
    *,
    now: float,
    inter_stage_delay: float,
    historical: dict[str, float],
) -> int | None:
    if serialized.get("status") != "running":
        return None
    raw_stages = raw_item.get("stages_state") or []
    specs = (raw_item.get("pipeline_snapshot") or {}).get("stages") or []
    if not raw_stages:
        return None
    index = min(int(raw_item.get("stage_index") or 0), len(raw_stages) - 1)
    current_stage = raw_stages[index]
    current_status = current_stage.get("status")
    current_spec = specs[index] if index < len(specs) else {}
    current_worker = current_spec.get("worker") if isinstance(current_spec, dict) else None
    total = 0.0

    if current_status == "pending" and raw_item.get("ready_at") is not None:
        total += max(0.0, float(raw_item["ready_at"]) - now)
        total += historical.get(current_worker, 0.0)
    elif current_status in ("running", "submitting", "resuming", "suspending", "reconciling"):
        stage_out = serialized.get("stages") or []
        current_summary = stage_out[index] if index < len(stage_out) else {}
        eta = current_summary.get("eta_seconds")
        if not (
            isinstance(eta, (int, float))
            and not isinstance(eta, bool)
        ):
            eta = _elapsed_progress_eta(current_stage, now)
        if eta is None:
            average = historical.get(current_worker)
            if average is not None:
                started = current_stage.get("started_at")
                elapsed = (
                    max(0.0, now - float(started))
                    if isinstance(started, (int, float))
                    else 0.0
                )
                eta = max(0.0, average - elapsed)
        if eta is None:
            return None
        total += max(0.0, float(eta))
    else:
        average = historical.get(current_worker)
        if average is None:
            return None
        total += average

    for future_index in range(index + 1, len(raw_stages)):
        future_stage = raw_stages[future_index]
        if future_stage.get("status") in ("completed", "failed", "cancelled", "skipped"):
            continue
        future_spec = specs[future_index] if future_index < len(specs) else {}
        future_worker = future_spec.get("worker") if isinstance(future_spec, dict) else None
        total += historical.get(future_worker, 0.0)
    total += max(0, len(raw_stages) - 1 - index) * max(0.0, inter_stage_delay)
    return max(0, round(total))


def _queue_job_summary(
    raw_item: dict[str, Any],
    serialized: dict[str, Any],
    *,
    now: float,
    inter_stage_delay: float,
    historical: dict[str, float],
) -> dict[str, Any]:
    snapshot = raw_item.get("pipeline_snapshot") or {}
    pipeline_name = (
        snapshot.get("display_name")
        or snapshot.get("technical_name")
        or snapshot.get("slug")
        or "pipeline"
    )
    stages = serialized.get("stages") or []
    raw_stages = raw_item.get("stages_state") or []
    stage_out = [
        _stage_summary(raw_stages[index] if index < len(raw_stages) else {}, stage, now)
        for index, stage in enumerate(stages)
    ]
    stage_index = serialized.get("stage_index", 0)
    current_stage = stages[stage_index] if 0 <= stage_index < len(stages) else {}
    eta_seconds = _overall_eta_seconds(
        raw_item,
        serialized,
        now=now,
        inter_stage_delay=inter_stage_delay,
        historical=historical,
    )
    return {
        "id": serialized["id"],
        "label": serialized["label"],
        "status": serialized["status"],
        "queue": serialized["queue"],
        "percent": serialized["percent"],
        "stage_index": stage_index + 1,
        "stage_count": len(stages),
        "stage_status": current_stage.get("status"),
        "stages": stage_out,
        "eta_seconds": eta_seconds,
        "eta_at": _iso(now + eta_seconds) if eta_seconds is not None else None,
        "wait_reason": serialized.get("wait_reason"),
        "error": serialized.get("error"),
        "pipeline_name": pipeline_name,
        "jellyfin_item_id": serialized.get("jellyfin_item_id"),
        "jellyfin_delivery_state": serialized.get("jellyfin_delivery_state"),
        "jellyfin_delivery_progress": serialized.get("jellyfin_delivery_progress"),
        "jellyfin_delivery_error": serialized.get("jellyfin_delivery_error"),
        "can_pause": bool(serialized.get("can_pause")),
        "can_resume": bool(serialized.get("can_resume")),
        "can_cancel": bool(serialized.get("can_cancel")),
        "created_at": serialized.get("created_at"),
        "started_at": serialized.get("started_at"),
        "finished_at": serialized.get("finished_at"),
    }


def jellyfin_queue_state(
    engine: Engine, target_ids: list[str]
) -> dict[str, Any]:
    """Read-only queue status for Jellyfin item ids available to the plugin UI."""
    now = engine.now()
    wanted = set(target_ids)
    all_items = engine.read_items()
    raw_items = [
        item
        for item in all_items
        if item["kind"] == "full" and item.get("jellyfin_item_id") in wanted
    ]
    serialized = {
        item["id"]: serialize_item(item, now=now) for item in raw_items
    }
    active_items = [item for item in raw_items if job_in_progress(item)]
    active_items.sort(key=lambda item: (item["created_at"], item["id"]), reverse=True)
    latest = max(raw_items, key=lambda item: (item["created_at"], item["id"]), default=None)
    historical = _historical_stage_averages(all_items)
    inter_stage_delay = float(
        engine.get_settings().get("inter_stage_delay_seconds", 0.0)
    )
    pipelines = [
        {
            "id": pipeline["id"],
            "technical_name": pipeline.get("technical_name") or pipeline.get("name") or "pipeline",
            "display_name": pipeline.get("display_name"),
            "slug": pipeline.get("slug"),
            "stages": [
                _worker_label(stage.get("worker"))
                for stage in (pipeline.get("stages") or [])
                if isinstance(stage, dict)
            ],
        }
        for pipeline in engine.list_pipelines()
    ]
    active_targets = sorted(
        {
            item["jellyfin_item_id"]
            for item in active_items
            if item.get("jellyfin_item_id")
        }
    )
    return {
        "pipelines": pipelines,
        "active_jobs": [
            _queue_job_summary(
                item,
                serialized[item["id"]],
                now=now,
                inter_stage_delay=inter_stage_delay,
                historical=historical,
            )
            for item in active_items
        ],
        "last_job": (
            _queue_job_summary(
                latest,
                serialized[latest["id"]],
                now=now,
                inter_stage_delay=inter_stage_delay,
                historical=historical,
            )
            if latest
            else None
        ),
        "active_target_ids": active_targets,
    }


def build_state(engine: Engine, health: dict[str, bool] | None = None) -> dict[str, Any]:
    now = engine.now()
    settings = engine.get_settings()
    jellyfin_settings = settings.get("jellyfin")
    if not isinstance(jellyfin_settings, dict):
        jellyfin_settings = {}
    jellyfin_url = str(jellyfin_settings.get("url") or "")
    jellyfin_key = str(jellyfin_settings.get("api_key") or "")
    public = public_settings(settings)
    health = health or {}
    pipelines = [
        {**pipeline, "created_at": _iso(pipeline["created_at"]), "updated_at": _iso(pipeline["updated_at"])}
        for pipeline in engine.list_pipelines()
    ]
    raw_items = engine.read_items()
    items = [serialize_item(item, now=now) for item in raw_items]
    for raw_item, serialized in zip(raw_items, items):
        if serialized["can_rerun"]:
            try:
                serialized["can_rerun"] = library_path(
                    engine.config.library_dir, raw_item["source_relpath"]
                ).is_file()
            except ValueError:
                serialized["can_rerun"] = False
    sessions = []
    for row in engine.read_preview_sessions():
        session = dict(row)
        session["created_at"] = _iso(session["created_at"])
        session["candidates"] = [
            dict(candidate)
            for candidate in engine.db.fetchall(
                "SELECT id, label, slug, item_id FROM preview_candidates WHERE session_id = ? "
                "ORDER BY rowid",
                (session["id"],),
            )
        ]
        sessions.append(session)
    workers = []
    for worker_id in WORKER_IDS:
        spec = WORKER_SPECS[worker_id]
        workers.append(
            {
                "id": worker_id,
                "label": spec.label,
                "url": settings["workers"].get(worker_id, spec.default_url),
                "schema": spec.to_public(),
            }
        )
    return {
        "settings": public,
        "jellyfin": {
            "configured": bool(jellyfin_url and jellyfin_key),
            "api_key_set": bool(jellyfin_key),
        },
        "pipelines": pipelines,
        "items": items,
        "preview_sessions": sessions,
        "workers": workers,
        "worker_health": {worker_id: bool(health.get(worker_id, False)) for worker_id in WORKER_IDS},
    }
