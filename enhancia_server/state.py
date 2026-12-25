"""JSON state snapshot used by the REST API and SSE stream."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .engine import BUSY_STAGE_STATES, TERMINAL_ITEM_STATES, Engine
from .paths import library_path
from .workerspec import WORKER_IDS, WORKER_SPECS


def _iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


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
                "window_restricted": bool(spec.get("window_restricted", False)),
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
            "preempting" if current_status == "suspending" else "waiting for higher-priority work"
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
            wait_reason = "inter-stage cooldown"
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
    can_delete = (
        item["kind"] == "full"
        and status in TERMINAL_ITEM_STATES
        and not any(stage["status"] in BUSY_STAGE_STATES for stage in stages_state)
    )
    can_rerun = item["kind"] == "full" and status in TERMINAL_ITEM_STATES

    eta = current_state.get("eta_seconds") if status == "running" else None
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


def build_state(engine: Engine, health: dict[str, bool] | None = None) -> dict[str, Any]:
    now = engine.now()
    settings = engine.get_settings()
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
        "settings": settings,
        "pipelines": pipelines,
        "items": items,
        "preview_sessions": sessions,
        "workers": workers,
        "worker_health": {worker_id: bool(health.get(worker_id, False)) for worker_id in WORKER_IDS},
    }
