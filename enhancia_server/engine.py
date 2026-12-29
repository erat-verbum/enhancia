"""The scheduler state machine. All state mutations happen through this class."""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .actions import Action, ActionResult
from .config import Config
from .db import Database
from .errors import ConflictError, NotFoundError
from .jellyfin import validate_item_id
from .paths import (
    MAX_JELLYFIN_FILENAME_BYTES,
    MAX_MKV_FILENAME_BYTES,
    WORK_ROOT,
    is_mkv_name,
    library_path,
    normalize_relpath,
    slugify,
    source_slug_from_url,
    validate_mkv_filename,
)
from .settings import default_settings, normalize_settings
from .timewindows import Schedule, parse_schedule, schedule_allows
from .workers import record_error, record_progress, record_state
from .workerspec import (
    validate_stage,
    validate_stages,
)

TERMINAL_ITEM_STATES = {"completed", "failed", "cancelled"}
ACTIVE_DELIVERY_STATES = {"scheduled", "pending", "uploading"}
EXECUTING_STAGE_STATES = {
    "submitting",
    "reconciling",
    "running",
    "suspending",
    "resuming",
    "cancelling",
}
BUSY_STAGE_STATES = EXECUTING_STAGE_STATES
CONTROL_ACTION_KINDS = {"suspend", "resume", "cancel"}
CONTROL_RETRY_INTERVAL = 5.0
PREVIEW_DEFAULT_DURATION = 5.0
PREVIEW_MAX_DURATION = 30.0
MAX_BACKOFF = 30.0
RETRY_BASE = 0.5
RECONCILE_EMPTY_ATTEMPTS = 5


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _new_stage_states(count: int) -> list[dict[str, Any]]:
    return [
        {
            "status": "pending",
            "worker_job_id": None,
            "percent": 0.0,
            "eta_seconds": None,
            "error": None,
            "started_at": None,
            "finished_at": None,
            "retry_at": 0.0,
            "retry_count": 0,
            "worker_offline": False,
            "base_url": None,
            "block_slot": False,
            "reconcile_attempts": 0,
            "control_attempt": 0,
            "active_seconds": 0.0,
            "active_started_at": None,
        }
        for _ in range(count)
    ]


def _backoff(retry_count: int) -> float:
    return min(MAX_BACKOFF, RETRY_BASE * (2 ** min(retry_count, 6)))


DELIVERY_FILENAME_LIMIT = 200
_DELIVERY_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f-\x9f]+')


def _delivery_part(value: str, fallback: str) -> str:
    cleaned = _DELIVERY_INVALID_CHARS.sub(" ", value)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback


def _truncate_utf8(value: str, limit: int) -> str:
    if len(value.encode("utf-8")) <= limit:
        return value
    kept: list[str] = []
    used = 0
    for char in value:
        size = len(char.encode("utf-8"))
        if used + size > limit:
            break
        kept.append(char)
        used += size
    return "".join(kept).rstrip(" .") or "x"


def _fit_mkv_filename(
    filename: str, number: int = 1, *, limit: int = MAX_MKV_FILENAME_BYTES
) -> str:
    """Build a collision-suffixed MKV filename within the UTF-8 byte limit."""
    stem = filename[:-4] if filename.lower().endswith(".mkv") else filename
    tail = ".mkv" if number <= 1 else f" ({number}).mkv"
    budget = limit - len(tail.encode("utf-8"))
    if len(stem.encode("utf-8")) > budget:
        stem = _truncate_utf8(stem, max(1, budget))
    stem = stem.rstrip(" .") or "source"
    return validate_mkv_filename(f"{stem}{tail}")


def _enhanced_filename(source_stem: str, technical_name: str, *, sanitize_source: bool) -> str:
    stem = _delivery_part(source_stem, "source") if sanitize_source else source_stem
    stem = stem.strip(" .") or "source"
    label = _delivery_part(technical_name, "pipeline")
    budget = DELIVERY_FILENAME_LIMIT - len(" - Enhanced ().mkv")
    stem_bytes = len(stem.encode("utf-8"))
    label_bytes = len(label.encode("utf-8"))
    if stem_bytes + label_bytes > budget:
        label_budget = min(label_bytes, max(1, budget // 2))
        stem_budget = budget - label_budget
        if stem_bytes > stem_budget:
            stem = _truncate_utf8(stem, stem_budget).strip(" .") or "source"
            stem_bytes = len(stem.encode("utf-8"))
            label_budget = budget - stem_bytes
        else:
            label_budget = budget - stem_bytes
        label = _truncate_utf8(label, label_budget)
    return validate_mkv_filename(f"{stem} - Enhanced ({label}).mkv")


def engine_output_filename(source_name: str, technical_name: str) -> str:
    """Build the default full-run output filename in the shared library."""
    source_name = validate_mkv_filename(
        source_name, max_bytes=MAX_JELLYFIN_FILENAME_BYTES
    )
    return _enhanced_filename(PurePosixPath(source_name).stem or "source", technical_name, sanitize_source=False)


def jellyfin_delivery_filename(source_name: str, technical_name: str) -> str:
    """Build the Jellyfin multi-version filename beside the original source."""
    source_name = validate_mkv_filename(
        source_name, max_bytes=MAX_JELLYFIN_FILENAME_BYTES
    )
    return _enhanced_filename(PurePosixPath(source_name).stem or "source", technical_name, sanitize_source=True)


def jellyfin_original_filename(source_name: str) -> str:
    """Build the renamed original Jellyfin filename beside the enhanced version."""
    source_name = validate_mkv_filename(
        source_name, max_bytes=MAX_JELLYFIN_FILENAME_BYTES
    )
    stem = _delivery_part(PurePosixPath(source_name).stem, "source")
    suffix = " - Original.mkv"
    budget = DELIVERY_FILENAME_LIMIT - len(suffix)
    if len(stem.encode("utf-8")) > budget:
        stem = _truncate_utf8(stem, budget).strip(" .") or "source"
    return validate_mkv_filename(f"{stem}{suffix}")


def item_original_filename(item: dict[str, Any]) -> str | None:
    if not item.get("jellyfin_rename_original") or not item.get("jellyfin_item_id"):
        return None
    canonical = item.get("jellyfin_canonical_stem") or item.get("jellyfin_source_name") or ""
    if not isinstance(canonical, str) or not canonical:
        return None
    if canonical.lower().endswith(".mkv"):
        canonical = canonical[:-4]
    try:
        return jellyfin_original_filename(canonical + ".mkv")
    except ValueError:
        return None


def _safe_canonical_source_name(stem: str) -> str:
    clean = _delivery_part(stem, "source")
    budget = DELIVERY_FILENAME_LIMIT - len(".mkv")
    if len(clean.encode("utf-8")) > budget:
        clean = _truncate_utf8(clean, budget).strip(" .") or "source"
    try:
        return validate_mkv_filename(clean + ".mkv")
    except ValueError:
        return "source.mkv"


@dataclass
class Engine:
    db: Database
    config: Config
    clock: Callable[[], float] = time.time

    def __post_init__(self) -> None:
        self._queued_actions: list[Action] = []
        with self.db.transaction():
            row = self.db.fetchone("SELECT value FROM settings WHERE key = 'app'")
            if row is None:
                self.db.execute(
                    "INSERT INTO settings(key, value) VALUES ('app', ?)",
                    (json.dumps(default_settings()),),
                )
        self._migrate_unified_outputs()
        self._recover()

    # ------------------------------------------------------------------ clock / settings

    def now(self) -> float:
        return float(self.clock())

    def get_settings(self) -> dict[str, Any]:
        row = self.db.fetchone("SELECT value FROM settings WHERE key = 'app'")
        stored = json.loads(row["value"]) if row else {}
        merged = default_settings()
        merged.update({key: value for key, value in stored.items() if key in merged})
        merged["workers"] = {**default_settings()["workers"], **stored.get("workers", {})}
        stored_jellyfin = stored.get("jellyfin")
        if isinstance(stored_jellyfin, dict):
            merged["jellyfin"] = {**default_settings()["jellyfin"], **stored_jellyfin}
        return merged

    def update_settings(self, raw: dict[str, Any]) -> dict[str, Any]:
        raw_jellyfin = raw.get("jellyfin") if isinstance(raw, dict) else None
        clear_key = isinstance(raw_jellyfin, dict) and raw_jellyfin.get("clear_api_key") is True
        settings = normalize_settings(raw)
        if clear_key:
            settings["jellyfin"]["api_key"] = ""
        elif not settings["jellyfin"]["api_key"]:
            current = self.get_settings().get("jellyfin", {})
            if isinstance(current, dict) and current.get("api_key"):
                settings["jellyfin"]["api_key"] = current["api_key"]
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO settings(key, value) VALUES ('app', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (json.dumps(settings),),
            )
        return settings

    # ------------------------------------------------------------------ recovery

    def _migrate_unified_outputs(self) -> None:
        """Move legacy <pipeline-slug>/outputs/* files into outputs/<pipeline-slug>/."""
        pattern = re.compile(r"^([^/]+)/outputs/.+$")
        root = self.config.library_dir.resolve()
        old_paths: set[str] = set()
        rows = self.db.fetchall("SELECT id, source_relpath, output_relpath FROM items")
        preview_rows = self.db.fetchall("SELECT id, source_relpath FROM preview_sessions")
        for row in rows:
            for column in ("source_relpath", "output_relpath"):
                value = row[column]
                if isinstance(value, str) and pattern.match(value):
                    old_paths.add(value)
        for row in preview_rows:
            value = row["source_relpath"]
            if isinstance(value, str) and pattern.match(value):
                old_paths.add(value)
        if root.is_dir() and not root.is_symlink():
            reserved_top = {
                "outputs",
                "previews",
                "uploads",
                "downloads",
                "jellyfin",
                WORK_ROOT,
            }
            for top in root.iterdir():
                if (
                    top.name in reserved_top
                    or top.name.startswith(".")
                    or top.is_symlink()
                    or not top.is_dir()
                ):
                    continue
                legacy_dir = top / "outputs"
                if legacy_dir.is_symlink() or not legacy_dir.is_dir():
                    continue
                try:
                    library_path(self.config.library_dir, f"{top.name}/outputs")
                except ValueError:
                    continue
                for child in legacy_dir.iterdir():
                    if child.name.startswith(".") or child.is_symlink():
                        continue
                    if child.is_file():
                        old_paths.add(f"{top.name}/outputs/{child.name}")
        if not old_paths:
            return
        reserved: set[str] = set()
        for row in rows:
            value = row["output_relpath"]
            if isinstance(value, str) and not pattern.match(value):
                reserved.add(value)
        mapping: dict[str, str] = {}
        old_dirs: set[str] = set()
        for old_rel in sorted(old_paths):
            match = pattern.match(old_rel)
            if match is None:
                continue
            try:
                old_path = library_path(self.config.library_dir, old_rel)
            except ValueError:
                continue
            if old_path.is_dir():
                continue
            slug = match.group(1)
            name = PurePosixPath(old_rel).name
            number = 1
            while True:
                if name.lower().endswith(".mkv"):
                    new_name = _fit_mkv_filename(name, number)
                elif number == 1:
                    new_name = name
                else:
                    path = PurePosixPath(name)
                    new_name = f"{path.stem} ({number}){path.suffix}"
                new_rel = f"outputs/{slug}/{new_name}"
                if new_rel not in reserved and not (root / new_rel).exists():
                    break
                number += 1
            if old_path.is_file() and not old_path.is_symlink():
                target = library_path(self.config.library_dir, new_rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    # Rename works on same-filesystem moves even when the source
                    # file is owned by another user (unlike hard-linking it).
                    os.rename(old_path, target)
                except OSError:
                    continue
            mapping[old_rel] = new_rel
            reserved.add(new_rel)
            old_dirs.add(str(PurePosixPath(old_rel).parent))
        if not mapping:
            return
        with self.db.transaction():
            for old_rel, new_rel in mapping.items():
                label = PurePosixPath(new_rel).name
                self.db.execute(
                    "UPDATE items SET output_relpath = ? WHERE output_relpath = ?",
                    (new_rel, old_rel),
                )
                self.db.execute(
                    "UPDATE items SET source_relpath = ?, label = ? WHERE source_relpath = ?",
                    (new_rel, label, old_rel),
                )
                self.db.execute(
                    "UPDATE preview_sessions SET source_relpath = ? WHERE source_relpath = ?",
                    (new_rel, old_rel),
                )
                old_path = PurePosixPath(old_rel)
                old_sidecar = root / old_path.parent / f"{old_path.stem}_srts"
                new_sidecar = root / PurePosixPath(new_rel).parent / f"{old_path.stem}_srts"
                if (
                    old_sidecar.is_dir()
                    and not old_sidecar.is_symlink()
                    and not new_sidecar.exists()
                ):
                    try:
                        old_sidecar.rename(new_sidecar)
                    except OSError:
                        pass
        for old_dir in sorted(old_dirs, key=lambda value: value.count("/"), reverse=True):
            for candidate in (root / old_dir, (root / old_dir).parent):
                try:
                    if (
                        candidate.is_dir()
                        and not candidate.is_symlink()
                        and not any(candidate.iterdir())
                    ):
                        candidate.rmdir()
                except OSError:
                    pass

    def _recover(self) -> None:
        now = self.now()
        with self.db.transaction():
            for session in self.db.fetchall(
                "SELECT * FROM preview_sessions "
                "WHERE clip_status IN ('preparing', 'downloading')"
            ):
                if session["clip_status"] == "downloading" and self._recover_completed_preview_download(
                    session, now
                ):
                    continue
                status = "pending" if session["clip_status"] == "preparing" else "download_pending"
                self.db.execute(
                    "UPDATE preview_sessions SET clip_status = ?, clip_error = NULL WHERE id = ?",
                    (status, session["id"]),
                )
            for row in self.db.fetchall("SELECT * FROM items"):
                item = self._row_to_item(row)
                changed = False
                if self._recover_completed_download(item, now):
                    changed = True
                for stage in item["stages_state"]:
                    stage.setdefault("base_url", None)
                    stage.setdefault("reconcile_attempts", 0)
                    stage.setdefault("control_attempt", 0)
                    stage.setdefault("active_seconds", None)
                    stage.setdefault("active_started_at", None)
                    stage.setdefault(
                        "block_slot",
                        stage["status"]
                        in ("submitting", "running", "suspending", "resuming", "reconciling", "cancelling"),
                    )
                    if stage["status"] in (
                        "submitting",
                        "suspending",
                        "resuming",
                        "cancelling",
                    ):
                        # The worker may already have processed the transition before the crash.
                        # Verify the actual job state before retrying any transition.
                        stage["status"] = "reconciling"
                        stage["retry_at"] = 0.0
                        stage["worker_offline"] = False
                        changed = True
                    elif stage["status"] == "reconciling":
                        stage["retry_at"] = 0.0
                        stage["worker_offline"] = False
                        changed = True
                    if (
                        stage.get("active_started_at") is not None
                        and stage["status"] in EXECUTING_STAGE_STATES
                    ):
                        stage["active_started_at"] = now
                if item.get("jellyfin_delivery_state") == "uploading":
                    # The upload may have finished before the crash; the plugin upload id makes
                    # retrying safe and avoids duplicate Jellyfin versions.
                    item["jellyfin_delivery_state"] = "pending"
                    item["jellyfin_delivery_progress"] = 0.0
                    item["jellyfin_delivery_error"] = None
                    item["jellyfin_delivery_retry_at"] = 0.0
                    changed = True
                if changed:
                    item["updated_at"] = now
                    self._save_item(item)
            self._cleanup_orphan_work()

    def _recover_completed_preview_download(self, session: Any, now: float) -> bool:
        session = dict(session)
        try:
            staging_rel = self.preview_download_staging_rel(session["id"])
            staging = self._safe_work_path(staging_rel)
            if staging is None or staging.exists() or staging.is_symlink():
                return False
            dest_rel = session["source_relpath"]
            dest = library_path(self.config.library_dir, dest_rel)
            if dest.is_symlink() or not dest.is_file():
                return False
        except ValueError:
            return False
        self.db.execute(
            "UPDATE preview_sessions SET clip_status = 'pending', clip_error = NULL, "
            "download_progress = 100 WHERE id = ?",
            (session["id"],),
        )
        source_id = session.get("source_jellyfin_source_id") or session.get("source_jellyfin_id")
        jellyfin_item_id = session.get("source_jellyfin_id")
        if isinstance(jellyfin_item_id, str) and jellyfin_item_id and isinstance(source_id, str) and source_id:
            self._remember_jellyfin_source(
                jellyfin_item_id,
                source_id,
                dest_rel,
                now=now,
                fingerprint=session.get("source_jellyfin_fingerprint"),
            )
        self._remove_tree(
            f"{WORK_ROOT}/work/sessions/{session['id']}", allow_hidden=True
        )
        return True

    def _recover_completed_download(self, item: dict[str, Any], now: float) -> bool:
        if item.get("status") != "downloading" or item.get("download_state") not in (
            "pending",
            "paused",
        ):
            return False
        try:
            staging = self._safe_work_path(
                self.download_staging_rel(item["id"], item["source_relpath"])
            )
            if staging is None or staging.exists() or staging.is_symlink():
                return False
            dest_rel = item["source_relpath"]
            dest = library_path(self.config.library_dir, dest_rel)
            if dest.is_symlink() or not dest.is_file():
                return False
        except ValueError:
            return False
        item["status"] = "queued"
        item["download_state"] = "completed"
        item["download_progress"] = 100.0
        item["download_error"] = None
        item["error"] = None
        self._remove_tree(f"{WORK_ROOT}/work/downloads/{item['id']}", allow_hidden=True)
        if item.get("jellyfin_item_id"):
            source_id = item.get("jellyfin_source_id") or item["jellyfin_item_id"]
            self._remember_jellyfin_source(
                item["jellyfin_item_id"],
                source_id,
                dest_rel,
                now=now,
                fingerprint=item.get("jellyfin_source_fingerprint"),
            )
        return True

    def _cleanup_orphan_work(self) -> None:
        work = self._safe_work_path(f"{WORK_ROOT}/work")
        if work is None or work.is_symlink() or not work.is_dir():
            return
        for child in work.iterdir():
            if child.name in ("sessions", "downloads", "uploads"):
                continue
            if child.is_symlink():
                child.unlink(missing_ok=True)
                continue
            if not child.is_dir():
                continue
            row = self.db.fetchone("SELECT status FROM items WHERE id = ?", (child.name,))
            if row is None or row["status"] in TERMINAL_ITEM_STATES:
                shutil.rmtree(child, ignore_errors=True)
        sessions_dir = self._safe_work_path(f"{WORK_ROOT}/work/sessions")
        if sessions_dir is not None and sessions_dir.is_dir() and not sessions_dir.is_symlink():
            for child in sessions_dir.iterdir():
                if child.is_symlink():
                    child.unlink(missing_ok=True)
                    continue
                if not child.is_dir():
                    continue
                row = self.db.fetchone("SELECT 1 FROM preview_sessions WHERE id = ?", (child.name,))
                if row is None:
                    shutil.rmtree(child, ignore_errors=True)
        downloads_dir = self._safe_work_path(f"{WORK_ROOT}/work/downloads")
        if downloads_dir is not None and downloads_dir.is_dir() and not downloads_dir.is_symlink():
            for child in downloads_dir.iterdir():
                if child.is_symlink():
                    child.unlink(missing_ok=True)
                    continue
                if not child.is_dir():
                    continue
                row = self.db.fetchone(
                    "SELECT status, download_state FROM items WHERE id = ?", (child.name,)
                )
                active_download = row is not None and row["status"] == "downloading" and row[
                    "download_state"
                ] in ("pending", "paused")
                if not active_download:
                    shutil.rmtree(child, ignore_errors=True)
        uploads_dir = self._safe_work_path(f"{WORK_ROOT}/work/uploads")
        if uploads_dir is not None and uploads_dir.is_dir() and not uploads_dir.is_symlink():
            shutil.rmtree(uploads_dir, ignore_errors=True)

    # ------------------------------------------------------------------ row helpers

    def _row_to_item(self, row: Any) -> dict[str, Any]:
        item = dict(row)
        item["jellyfin_rename_original"] = bool(item.get("jellyfin_rename_original"))
        snapshot = json.loads(item["pipeline_snapshot"])
        if not isinstance(snapshot, dict):
            snapshot = {}
        if "display_name" not in snapshot:
            snapshot["display_name"] = (
                snapshot.get("name") if snapshot.get("pipeline_id") is None else None
            )
        if not snapshot.get("technical_name"):
            if snapshot.get("pipeline_id") is None:
                snapshot["technical_name"] = "custom"
            else:
                snapshot["technical_name"] = (
                    snapshot.get("name") or snapshot.get("slug") or "pipeline"
                )
        snapshot.pop("name", None)
        snapshot["stages"] = self._clean_stage_specs(snapshot.get("stages", []))
        item["pipeline_snapshot"] = snapshot
        item["stages_state"] = json.loads(item["stages_state"])
        return item

    def _get_item(self, item_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone("SELECT * FROM items WHERE id = ?", (item_id,))
        return self._row_to_item(row) if row else None

    def _insert_item(self, item: dict[str, Any]) -> None:
        columns = [
            "id",
            "kind",
            "session_id",
            "label",
            "source_relpath",
            "source_url",
            "queue",
            "position",
            "pipeline_slug",
            "pipeline_snapshot",
            "output_relpath",
            "status",
            "stage_index",
            "stages_state",
            "ready_at",
            "error",
            "download_state",
            "download_progress",
            "download_error",
            "jellyfin_item_id",
            "jellyfin_source_id",
            "jellyfin_source_name",
            "jellyfin_source_fingerprint",
            "jellyfin_canonical_stem",
            "jellyfin_rename_original",
            "jellyfin_original_path",
            "jellyfin_delivery_state",
            "jellyfin_delivery_progress",
            "jellyfin_delivery_error",
            "jellyfin_delivery_path",
            "jellyfin_delivery_retry_at",
            "jellyfin_delivery_attempts",
            "created_at",
            "started_at",
            "finished_at",
            "updated_at",
        ]
        values = []
        for column in columns:
            value = item[column]
            if column == "pipeline_snapshot" or column == "stages_state":
                value = json.dumps(value)
            values.append(value)
        self.db.execute(
            f"INSERT INTO items({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            values,
        )

    def _save_item(self, item: dict[str, Any]) -> None:
        item["updated_at"] = self.now()
        self.db.execute(
            """
            UPDATE items SET
                label = ?, source_relpath = ?, source_url = ?, queue = ?, position = ?,
                pipeline_slug = ?, pipeline_snapshot = ?, output_relpath = ?, status = ?,
                stage_index = ?, stages_state = ?, ready_at = ?, error = ?,
                download_state = ?, download_progress = ?, download_error = ?,
                jellyfin_item_id = ?, jellyfin_source_id = ?, jellyfin_source_name = ?,
                jellyfin_source_fingerprint = ?,
                jellyfin_canonical_stem = ?, jellyfin_rename_original = ?,
                jellyfin_original_path = ?,
                jellyfin_delivery_state = ?,
                jellyfin_delivery_progress = ?, jellyfin_delivery_error = ?,
                jellyfin_delivery_path = ?, jellyfin_delivery_retry_at = ?,
                jellyfin_delivery_attempts = ?,
                started_at = ?, finished_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                item["label"],
                item["source_relpath"],
                item["source_url"],
                item["queue"],
                item["position"],
                item["pipeline_slug"],
                json.dumps(item["pipeline_snapshot"]),
                item["output_relpath"],
                item["status"],
                item["stage_index"],
                json.dumps(item["stages_state"]),
                item["ready_at"],
                item["error"],
                item["download_state"],
                item["download_progress"],
                item["download_error"],
                item.get("jellyfin_item_id"),
                item.get("jellyfin_source_id"),
                item.get("jellyfin_source_name"),
                item.get("jellyfin_source_fingerprint"),
                item.get("jellyfin_canonical_stem"),
                1 if item.get("jellyfin_rename_original") else 0,
                item.get("jellyfin_original_path"),
                item.get("jellyfin_delivery_state", "none"),
                item.get("jellyfin_delivery_progress", 0.0),
                item.get("jellyfin_delivery_error"),
                item.get("jellyfin_delivery_path"),
                item.get("jellyfin_delivery_retry_at"),
                item.get("jellyfin_delivery_attempts", 0),
                item["started_at"],
                item["finished_at"],
                item["updated_at"],
                item["id"],
            ),
        )

    @staticmethod
    def _clean_stage_specs(stages: Any) -> list[dict[str, Any]]:
        if not isinstance(stages, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for stage in stages:
            if isinstance(stage, dict):
                cleaned.append(
                    {
                        key: value
                        for key, value in stage.items()
                        if key != "window_restricted"
                    }
                )
        return cleaned

    def _pipeline_from_row(self, row: Any) -> dict[str, Any]:
        technical_name = row["technical_name"] or row["slug"]
        return {
            "id": row["id"],
            "slug": row["slug"],
            "technical_name": technical_name,
            "display_name": row["display_name"] if "display_name" in row.keys() else None,  # noqa: SIM118
            "stages": self._clean_stage_specs(json.loads(row["stages"])),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _require_pipeline(self, pipeline_id: str) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM pipelines WHERE id = ?", (pipeline_id,))
        if row is None:
            raise NotFoundError("pipeline not found")
        return self._pipeline_from_row(row)

    def _snapshot_from_pipeline(self, pipeline: dict[str, Any]) -> dict[str, Any]:
        return {
            "pipeline_id": pipeline["id"],
            "technical_name": pipeline["technical_name"],
            "display_name": pipeline.get("display_name"),
            "slug": pipeline["slug"],
            "stages": copy.deepcopy(pipeline["stages"]),
        }

    # ------------------------------------------------------------------ filesystem helpers

    @staticmethod
    def work_stage_rel(item_id: str, stage_index: int) -> str:
        return f"{WORK_ROOT}/work/{item_id}/stage-{stage_index}.mkv"

    @staticmethod
    def session_clip_rel(session_id: str) -> str:
        return f"{WORK_ROOT}/work/sessions/{session_id}/input.mkv"

    @staticmethod
    def preview_download_staging_rel(session_id: str) -> str:
        return f"{WORK_ROOT}/work/sessions/{session_id}/source.mkv"

    @staticmethod
    def download_staging_rel(item_id: str, source_relpath: str) -> str:
        return f"{WORK_ROOT}/work/downloads/{item_id}/{PurePosixPath(source_relpath).name}"

    def _safe_work_path(self, rel: str) -> Path | None:
        """Resolve an internal hidden path, rejecting symlink escapes from the library."""
        try:
            library_path(self.config.library_dir, rel, allow_hidden=True)
        except ValueError:
            return None
        return self.config.library_dir / rel

    def _ensure_output_parent(self, rel: str, *, allow_hidden: bool = False) -> None:
        target = library_path(self.config.library_dir, rel, allow_hidden=allow_hidden)
        target.parent.mkdir(parents=True, exist_ok=True)

    def _remove_tree(self, rel: str, *, allow_hidden: bool = False) -> None:
        if allow_hidden:
            target = self._safe_work_path(rel)
            if target is None:
                return
        else:
            try:
                library_path(self.config.library_dir, rel)
            except ValueError:
                return
            target = self.config.library_dir / rel
        if target.is_symlink():
            target.unlink(missing_ok=True)
        elif target.is_dir():
            shutil.rmtree(target, ignore_errors=True)

    def _cleanup_item_work(self, item_id: str) -> None:
        self._remove_tree(f"{WORK_ROOT}/work/{item_id}", allow_hidden=True)

    def _remove_partial_output(self, item: dict[str, Any]) -> None:
        rel = item.get("output_relpath")
        if not isinstance(rel, str) or not rel:
            return
        try:
            path = library_path(self.config.library_dir, rel)
        except ValueError:
            return
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        srt_dir = path.with_name(path.stem + "_srts")
        if srt_dir.is_dir() and not srt_dir.is_symlink():
            shutil.rmtree(srt_dir, ignore_errors=True)

    def _unique_relpath(self, candidate: str, *, exclude_item_id: str | None = None) -> str:
        path = PurePosixPath(candidate)
        parent = str(path.parent) if str(path.parent) != "." else ""
        stem = path.stem
        suffix = path.suffix or ".mkv"
        number = 1
        while True:
            name = _fit_mkv_filename(path.name, number) if suffix.lower() == ".mkv" else (
                f"{stem}{suffix}" if number == 1 else f"{stem} ({number}){suffix}"
            )
            rel = f"{parent}/{name}" if parent else name
            row = self.db.fetchone(
                "SELECT 1 FROM items WHERE output_relpath = ? AND id <> ?",
                (rel, exclude_item_id or ""),
            )
            if row is None and not library_path(self.config.library_dir, rel).exists():
                return rel
            number += 1

    def _ensure_free_relpath(self, rel: str, *, exclude_item_id: str | None = None) -> None:
        row = self.db.fetchone(
            "SELECT 1 FROM items WHERE output_relpath = ? AND id <> ?",
            (rel, exclude_item_id or ""),
        )
        if row is not None or library_path(self.config.library_dir, rel).exists():
            raise ConflictError(f"output path already in use: {rel}")

    @staticmethod
    def _validated_source_name(source_name: Any) -> str:
        if not isinstance(source_name, str):
            raise ValueError("source_name must be a string")  # noqa: TRY004
        return validate_mkv_filename(source_name.strip())

    @staticmethod
    def _validated_jellyfin_filename(value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("filename must be a string")  # noqa: TRY004
        return validate_mkv_filename(
            value.strip(), max_bytes=MAX_JELLYFIN_FILENAME_BYTES
        )

    @staticmethod
    def _stored_source_filename(filename: str) -> str:
        return _fit_mkv_filename(filename, 1)

    def _remember_jellyfin_source(
        self,
        jellyfin_item_id: str,
        source_id: str,
        relpath: str,
        *,
        now: float | None = None,
        fingerprint: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO jellyfin_source_cache"
            "(jellyfin_item_id, source_id, relpath, updated_at, fingerprint) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(jellyfin_item_id, source_id, relpath) "
            "DO UPDATE SET updated_at = excluded.updated_at, "
            "fingerprint = COALESCE(excluded.fingerprint, jellyfin_source_cache.fingerprint)",
            (
                jellyfin_item_id,
                source_id,
                relpath,
                self.now() if now is None else now,
                fingerprint,
            ),
        )

    @staticmethod
    def _fingerprint_size(fingerprint: str | None) -> int | None:
        if not isinstance(fingerprint, str) or not fingerprint:
            return None
        try:
            data = json.loads(fingerprint)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        size = data.get("size")
        if isinstance(size, int) and not isinstance(size, bool) and size >= 0:
            return size
        return None

    def _cached_jellyfin_source_is_current(
        self,
        path: Path,
        *,
        fingerprint: str | None,
        stored_fingerprint: str | None,
    ) -> bool:
        if fingerprint is None:
            return True
        if stored_fingerprint is not None:
            return stored_fingerprint == fingerprint
        remote_size = self._fingerprint_size(fingerprint)
        if remote_size is not None:
            try:
                return path.stat().st_size == remote_size
            except OSError:
                return False
        return True

    def _unique_source_filename(
        self,
        folder: str,
        filename: str,
        *,
        exclude_item_id: str | None = None,
        exclude_session_id: str | None = None,
    ) -> str:
        number = 1
        while True:
            name = _fit_mkv_filename(filename, number)
            rel = f"{folder}/{name}"
            row = self.db.fetchone(
                "SELECT 1 FROM items WHERE source_relpath = ? AND id <> ? "
                "AND status NOT IN ('cancelled', 'failed')",
                (rel, exclude_item_id or ""),
            )
            session_row = self.db.fetchone(
                "SELECT 1 FROM preview_sessions WHERE source_relpath = ? AND id <> ? "
                "AND clip_status <> 'failed'",
                (rel, exclude_session_id or ""),
            )
            if (
                row is None
                and session_row is None
                and not library_path(self.config.library_dir, rel).exists()
            ):
                return rel
            number += 1

    def _cached_jellyfin_source(
        self,
        jellyfin_item_id: str,
        jellyfin_source_id: str,
        *,
        preferred_name: str | None = None,
        require_name: bool = False,
        fingerprint: str | None = None,
    ) -> str | None:
        candidates: list[tuple[str, str | None]] = []
        cache_fingerprints: dict[str, str | None] = {}
        for row in self.db.fetchall(
            "SELECT relpath, fingerprint FROM jellyfin_source_cache "
            "WHERE jellyfin_item_id = ? AND source_id = ? "
            "ORDER BY updated_at DESC, rowid DESC",
            (jellyfin_item_id, jellyfin_source_id),
        ):
            rel = row["relpath"]
            if isinstance(rel, str):
                stored = row["fingerprint"] if isinstance(row["fingerprint"], str) else None
                candidates.append((rel, stored))
                cache_fingerprints.setdefault(rel, stored)
        for row in self.db.fetchall(
            "SELECT source_relpath FROM items WHERE jellyfin_item_id = ? "
            "AND COALESCE(jellyfin_source_id, jellyfin_item_id) = ? ORDER BY rowid DESC",
            (jellyfin_item_id, jellyfin_source_id),
        ):
            rel = row["source_relpath"]
            if isinstance(rel, str):
                candidates.append((rel, cache_fingerprints.get(rel)))
        for row in self.db.fetchall(
            "SELECT source_relpath FROM preview_sessions WHERE source_jellyfin_id = ? "
            "AND COALESCE(source_jellyfin_source_id, source_jellyfin_id) = ? "
            "ORDER BY rowid DESC",
            (jellyfin_item_id, jellyfin_source_id),
        ):
            rel = row["source_relpath"]
            if isinstance(rel, str):
                candidates.append((rel, cache_fingerprints.get(rel)))
        seen: set[str] = set()
        fallback: str | None = None
        for rel, stored_fingerprint in candidates:
            if rel in seen:
                continue
            seen.add(rel)
            try:
                clean = normalize_relpath(rel)
                path = library_path(self.config.library_dir, clean)
            except ValueError:
                continue
            if not clean.startswith("jellyfin/") or not is_mkv_name(clean):
                continue
            name = PurePosixPath(clean).name
            if require_name and name != preferred_name:
                continue
            if path.is_symlink() or not path.is_file():
                continue
            if not self._cached_jellyfin_source_is_current(
                path,
                fingerprint=fingerprint,
                stored_fingerprint=stored_fingerprint,
            ):
                continue
            if preferred_name and name == preferred_name:
                return clean
            if fallback is None:
                fallback = clean
        return fallback

    def _unique_download_filename(
        self,
        filename: str,
        *,
        exclude_item_id: str | None = None,
        exclude_session_id: str | None = None,
    ) -> str:
        return self._unique_source_filename(
            "downloads",
            filename,
            exclude_item_id=exclude_item_id,
            exclude_session_id=exclude_session_id,
        )

    def _unique_jellyfin_filename(
        self,
        filename: str,
        *,
        exclude_item_id: str | None = None,
        exclude_session_id: str | None = None,
    ) -> str:
        return self._unique_source_filename(
            "jellyfin",
            filename,
            exclude_item_id=exclude_item_id,
            exclude_session_id=exclude_session_id,
        )

    def _unique_download_relpath(
        self,
        slug: str,
        *,
        exclude_item_id: str | None = None,
        exclude_session_id: str | None = None,
    ) -> str:
        return self._unique_download_filename(
            f"{slug or 'download'}.mkv",
            exclude_item_id=exclude_item_id,
            exclude_session_id=exclude_session_id,
        )

    def _unique_upload_relpath(self, filename: str) -> str:
        number = 1
        while True:
            name = _fit_mkv_filename(filename, number)
            rel = f"uploads/{name}"
            row = self.db.fetchone(
                "SELECT 1 FROM items WHERE source_relpath = ?", (rel,)
            )
            if row is None and not library_path(self.config.library_dir, rel).exists():
                return rel
            number += 1

    @staticmethod
    def _default_output_relpath(
        pipeline_slug: str,
        source_relpath: str,
        output_name: str | None,
        technical_name: str,
    ) -> str:
        if output_name is not None:
            name = validate_mkv_filename(output_name.strip())
            return f"outputs/{pipeline_slug}/{name}"
        filename = engine_output_filename(
            PurePosixPath(source_relpath).name or "source.mkv", technical_name
        )
        return f"outputs/{pipeline_slug}/{filename}"

    # ------------------------------------------------------------------ pipelines

    def list_pipelines(self) -> list[dict[str, Any]]:
        return [
            self._pipeline_from_row(row)
            for row in self.db.fetchall("SELECT * FROM pipelines ORDER BY created_at, id")
        ]

    def _unique_pipeline_slug(self, name: str, exclude_id: str | None = None) -> str:
        base = slugify(name, fallback="pipeline")
        number = 1
        while True:
            slug = base if number == 1 else f"{base}-{number}"
            live = self.db.fetchone(
                "SELECT id FROM pipelines WHERE slug = ? AND id <> ?", (slug, exclude_id or "")
            )
            historical = self.db.fetchone(
                "SELECT 1 FROM items WHERE pipeline_slug = ? LIMIT 1", (slug,)
            )
            if live is None and historical is None:
                return slug
            number += 1

    @staticmethod
    def _validated_technical_name(value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("pipeline technical name is required")  # noqa: TRY004
        name = value.strip()
        if not name:
            raise ValueError("pipeline technical name is required")
        if len(name) > 100:
            raise ValueError("pipeline technical name is too long")
        if (
            name.startswith(".")
            or name.endswith(".")
            or "/" in name
            or "\\" in name
            or any(ch == "\x00" or ord(ch) < 32 or ord(ch) == 127 for ch in name)
        ):
            raise ValueError("pipeline technical name is invalid")
        return name

    @staticmethod
    def _validated_pipeline_display_name(value: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("pipeline display name must be a string")  # noqa: TRY004
        name = value.strip()
        if not name:
            return None
        if len(name) > 100:
            raise ValueError("pipeline display name is too long")
        if any(ch == "\x00" or ord(ch) < 32 or ord(ch) == 127 for ch in name):
            raise ValueError("pipeline display name is invalid")
        return name

    def _ensure_unique_technical_name(
        self, technical_name: str, exclude_id: str | None = None
    ) -> None:
        row = self.db.fetchone(
            "SELECT id FROM pipelines WHERE technical_name_folded = ? AND id <> ?",
            (technical_name.casefold(), exclude_id or ""),
        )
        if row is not None:
            raise ConflictError("pipeline technical name already exists")

    def create_pipeline(
        self, technical_name: Any, stages: Any, display_name: Any = None
    ) -> dict[str, Any]:
        technical = self._validated_technical_name(technical_name)
        display = self._validated_pipeline_display_name(display_name)
        validated = validate_stages(stages)
        now = self.now()
        with self.db.transaction():
            self._ensure_unique_technical_name(technical)
            pipeline_id = _new_id("pipe")
            slug = self._unique_pipeline_slug(technical)
            self.db.execute(
                "INSERT INTO pipelines(id, slug, technical_name, technical_name_folded, "
                "display_name, name, stages, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    pipeline_id,
                    slug,
                    technical,
                    technical.casefold(),
                    display,
                    display or technical,
                    json.dumps(validated),
                    now,
                    now,
                ),
            )
        return self._require_pipeline(pipeline_id)

    _UNSET = object()

    def update_pipeline(
        self,
        pipeline_id: str,
        technical_name: Any = None,
        stages: Any = None,
        display_name: Any = _UNSET,
    ) -> dict[str, Any]:
        with self.db.transaction():
            pipeline = self._require_pipeline(pipeline_id)
            new_technical = pipeline["technical_name"]
            new_display = pipeline.get("display_name")
            new_stages = pipeline["stages"]
            if technical_name is not None:
                new_technical = self._validated_technical_name(technical_name)
                if new_technical.casefold() != pipeline["technical_name"].casefold():
                    self._ensure_unique_technical_name(new_technical, exclude_id=pipeline_id)
            if display_name is not self._UNSET:
                new_display = self._validated_pipeline_display_name(display_name)
            if stages is not None:
                new_stages = validate_stages(stages)
            self.db.execute(
                "UPDATE pipelines SET technical_name = ?, technical_name_folded = ?, "
                "display_name = ?, name = ?, stages = ?, updated_at = ? WHERE id = ?",
                (
                    new_technical,
                    new_technical.casefold(),
                    new_display,
                    new_display or new_technical,
                    json.dumps(new_stages),
                    self.now(),
                    pipeline_id,
                ),
            )
        return self._require_pipeline(pipeline_id)

    def delete_pipeline(self, pipeline_id: str) -> None:
        with self.db.transaction():
            self._require_pipeline(pipeline_id)
            self.db.execute("DELETE FROM pipelines WHERE id = ?", (pipeline_id,))

    # ------------------------------------------------------------------ queue / item helpers

    def _tail_position(self, column: str = "queue", value: str = "normal", kind: str = "full") -> int:
        if kind == "preview":
            row = self.db.fetchone(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next FROM items WHERE kind = 'preview'"
            )
        else:
            row = self.db.fetchone(
                "SELECT COALESCE(MAX(position), -1) + 1 AS next FROM items "
                f"WHERE kind = 'full' AND {column} = ? AND status NOT IN ('completed', 'failed', 'cancelled')",
                (value,),
            )
        return int(row["next"])

    def _require_item(self, item_id: str) -> dict[str, Any]:
        item = self._get_item(item_id)
        if item is None:
            raise NotFoundError("item not found")
        return item

    # ------------------------------------------------------------------ add / edit / move items

    def _prepare_full_item(
        self,
        pipeline: dict[str, Any],
        *,
        source_relpath: str,
        source_url: str | None,
        queue: str,
        output_name: str | None,
        status: str,
        download_state: str,
        now: float,
        jellyfin_item_id: str | None = None,
        jellyfin_source_id: str | None = None,
        jellyfin_source_name: str | None = None,
        jellyfin_source_fingerprint: str | None = None,
        jellyfin_canonical_stem: str | None = None,
        jellyfin_rename_original: bool = False,
        jellyfin_original_path: str | None = None,
        jellyfin_delivery_state: str = "none",
    ) -> dict[str, Any]:
        snapshot = self._snapshot_from_pipeline(pipeline)
        candidate = self._default_output_relpath(
            pipeline["slug"], source_relpath, output_name, snapshot["technical_name"]
        )
        if output_name is not None:
            self._ensure_free_relpath(candidate)
            output_relpath = candidate
        else:
            output_relpath = self._unique_relpath(candidate)
        self._ensure_output_parent(output_relpath)
        item = {
            "id": _new_id("item"),
            "kind": "full",
            "session_id": None,
            "label": PurePosixPath(source_relpath).name,
            "source_relpath": source_relpath,
            "source_url": source_url,
            "queue": queue,
            "position": self._tail_position("queue", queue, "full"),
            "pipeline_slug": snapshot["slug"],
            "pipeline_snapshot": snapshot,
            "output_relpath": output_relpath,
            "status": status,
            "stage_index": 0,
            "stages_state": _new_stage_states(len(snapshot["stages"])),
            "ready_at": None,
            "error": None,
            "download_state": download_state,
            "download_progress": 0.0,
            "download_error": None,
            "jellyfin_item_id": jellyfin_item_id,
            "jellyfin_source_id": jellyfin_source_id,
            "jellyfin_source_name": jellyfin_source_name,
            "jellyfin_source_fingerprint": jellyfin_source_fingerprint,
            "jellyfin_canonical_stem": jellyfin_canonical_stem,
            "jellyfin_rename_original": jellyfin_rename_original,
            "jellyfin_original_path": jellyfin_original_path,
            "jellyfin_delivery_state": jellyfin_delivery_state,
            "jellyfin_delivery_progress": 0.0,
            "jellyfin_delivery_error": None,
            "jellyfin_delivery_path": None,
            "jellyfin_delivery_retry_at": None,
            "jellyfin_delivery_attempts": 0,
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "updated_at": now,
        }
        item["jellyfin_original_filename"] = item_original_filename(item)
        return item

    def add_item(
        self,
        *,
        source: dict[str, Any],
        pipeline_id: str,
        queue: str = "normal",
        output_name: str | None = None,
        source_name: str | None = None,
        jellyfin_rename_original: bool = False,
    ) -> dict[str, Any]:
        now = self.now()
        with self.db.transaction():
            return self._add_item_locked(
                source=source,
                pipeline_id=pipeline_id,
                queue=queue,
                output_name=output_name,
                source_name=source_name,
                jellyfin_rename_original=jellyfin_rename_original,
                now=now,
            )

    def _add_item_locked(
        self,
        *,
        source: Any,
        pipeline_id: str,
        queue: str,
        output_name: str | None,
        source_name: str | None,
        jellyfin_rename_original: bool,
        now: float,
    ) -> dict[str, Any]:
        if queue not in ("normal", "priority"):
            raise ValueError("queue must be normal or priority")
        if not isinstance(source, dict):
            raise ValueError("source must be an object")  # noqa: TRY004
        if not isinstance(jellyfin_rename_original, bool):
            raise ValueError("jellyfin_rename_original must be a boolean")  # noqa: TRY004
        pipeline = self._require_pipeline(pipeline_id)
        kind = source.get("type")
        source_url: str | None = None
        jellyfin_item_id: str | None = None
        jellyfin_source_id: str | None = None
        jellyfin_source_name: str | None = None
        jellyfin_source_fingerprint: str | None = None
        jellyfin_canonical_stem: str | None = None
        jellyfin_delivery_state = "none"
        if kind == "local":
            if source_name is not None:
                raise ValueError("source_name is only supported for URL and Jellyfin sources")
            rel = normalize_relpath(source.get("path", ""))
            if not is_mkv_name(rel):
                raise ValueError("source must be an MKV file")
            path = library_path(self.config.library_dir, rel)
            if not path.is_file():
                raise ValueError("source file was not found in the library")
            source_relpath = rel
            status = "queued"
            download_state = "none"
        elif kind == "url":
            url = source.get("url")
            if not isinstance(url, str) or not (
                url.startswith("http://") or url.startswith("https://")  # noqa: PIE810
            ):
                raise ValueError("url must start with http:// or https://")
            source_url = url.strip()
            if source_name is not None:
                source_relpath = self._unique_download_filename(
                    self._validated_source_name(source_name)
                )
            else:
                source_relpath = self._unique_download_relpath(
                    source_slug_from_url(source_url)
                )
            status = "downloading"
            download_state = "pending"
        elif kind == "jellyfin":
            jellyfin_item_id = validate_item_id(source.get("item_id"))
            raw_source_id = source.get("source_id")
            if isinstance(raw_source_id, str) and raw_source_id.strip():
                jellyfin_source_id = validate_item_id(raw_source_id)
            else:
                jellyfin_source_id = jellyfin_item_id
            jellyfin_source_name = self._validated_jellyfin_filename(
                source.get("filename")
            )
            raw_fingerprint = source.get("fingerprint")
            if isinstance(raw_fingerprint, str) and raw_fingerprint.strip():
                jellyfin_source_fingerprint = raw_fingerprint.strip()
            raw_canonical = source.get("canonical_stem")
            if isinstance(raw_canonical, str) and raw_canonical.strip():
                jellyfin_canonical_stem = raw_canonical.strip()
            else:
                jellyfin_canonical_stem = PurePosixPath(jellyfin_source_name).stem
            if source_name is not None:
                stored_name = self._validated_source_name(source_name)
            else:
                stored_name = self._stored_source_filename(jellyfin_source_name)
            cached = self._cached_jellyfin_source(
                jellyfin_item_id,
                jellyfin_source_id,
                preferred_name=stored_name,
                require_name=source_name is not None,
                fingerprint=jellyfin_source_fingerprint,
            )
            if cached is not None:
                source_relpath = cached
                status = "queued"
                download_state = "none"
                self._remember_jellyfin_source(
                    jellyfin_item_id,
                    jellyfin_source_id,
                    cached,
                    now=now,
                    fingerprint=jellyfin_source_fingerprint,
                )
            else:
                source_relpath = self._unique_jellyfin_filename(stored_name)
                status = "downloading"
                download_state = "pending"
            jellyfin_delivery_state = "scheduled"
        else:
            if jellyfin_rename_original:
                raise ValueError(
                    "jellyfin_rename_original is only supported for Jellyfin sources"
                )
            raise ValueError("source type must be local, url or jellyfin")
        if jellyfin_rename_original and kind != "jellyfin":
            raise ValueError(
                "jellyfin_rename_original is only supported for Jellyfin sources"
            )

        item = self._prepare_full_item(
            pipeline,
            source_relpath=source_relpath,
            source_url=source_url,
            queue=queue,
            output_name=output_name,
            status=status,
            download_state=download_state,
            now=now,
            jellyfin_item_id=jellyfin_item_id,
            jellyfin_source_id=jellyfin_source_id,
            jellyfin_source_name=jellyfin_source_name,
            jellyfin_source_fingerprint=jellyfin_source_fingerprint,
            jellyfin_canonical_stem=jellyfin_canonical_stem,
            jellyfin_rename_original=jellyfin_rename_original,
            jellyfin_delivery_state=jellyfin_delivery_state,
        )
        self._insert_item(item)
        return item

    def _active_jellyfin_target_ids(self, target_ids: list[str]) -> set[str]:
        if not target_ids:
            return set()
        placeholders = ", ".join("?" for _ in target_ids)
        rows = self.db.fetchall(
            f"SELECT DISTINCT jellyfin_item_id FROM items WHERE kind = 'full' "
            f"AND jellyfin_item_id IN ({placeholders}) AND ("
            "status NOT IN ('completed', 'failed', 'cancelled') OR "
            "(status = 'completed' AND jellyfin_delivery_state IN "
            "('scheduled', 'pending', 'uploading')))",
            tuple(target_ids),
        )
        return {
            row["jellyfin_item_id"]
            for row in rows
            if isinstance(row["jellyfin_item_id"], str)
        }

    def enqueue_jellyfin_targets(
        self,
        *,
        pipeline_id: str,
        targets: Any,
        queue: str = "normal",
        selected_source: Any = None,
    ) -> dict[str, Any]:
        if queue not in ("normal", "priority"):
            raise ValueError("queue must be normal or priority")
        if not isinstance(targets, list) or not targets:
            raise ValueError("targets must be a non-empty list")
        if selected_source is not None and not isinstance(selected_source, dict):
            raise ValueError("selected_source must be an object")
        target_ids: list[str] = []
        for target in targets:
            if not isinstance(target, dict):
                raise ValueError("targets must be objects")  # noqa: TRY004
            target_id = target.get("id")
            if not isinstance(target_id, str):
                raise ValueError("target id must be a string")  # noqa: TRY004
            target_ids.append(target_id)
        now = self.now()
        with self.db.transaction():
            active = self._active_jellyfin_target_ids(target_ids)
            pending = [
                target for target in targets if target["id"] not in active
            ]
            if not pending:
                if len(targets) == 1:
                    raise ConflictError(
                        "this Jellyfin item is already queued or being processed"
                    )
                raise ConflictError(
                    "all matching episodes are already queued or being processed"
                )
            created: list[dict[str, Any]] = []
            added: set[str] = set()
            for target in pending:
                target_id = target["id"]
                if target_id in added:
                    continue
                source_item: dict[str, Any] = {
                    "type": "jellyfin",
                    "item_id": target_id,
                    "filename": target.get("filename"),
                    "canonical_stem": target.get("canonical_stem"),
                    "fingerprint": target.get("fingerprint"),
                }
                if selected_source is not None:
                    source_item["source_id"] = selected_source.get("source_id")
                    source_item["filename"] = selected_source.get("filename")
                    source_item["canonical_stem"] = selected_source.get(
                        "canonical_stem"
                    )
                    source_item["fingerprint"] = selected_source.get("fingerprint")
                elif target.get("source_id"):
                    source_item["source_id"] = target["source_id"]
                created.append(
                    self._add_item_locked(
                        source=source_item,
                        pipeline_id=pipeline_id,
                        queue=queue,
                        output_name=None,
                        source_name=None,
                        jellyfin_rename_original=False,
                        now=now,
                    )
                )
                added.add(target_id)
                active.add(target_id)
        return {
            "added": len(created),
            "item_ids": [entry["id"] for entry in created],
            "skipped_active": len(targets) - len(created),
        }

    def _require_upload_staging(self, staging_relpath: str) -> Path:
        if not isinstance(staging_relpath, str) or not staging_relpath.startswith(
            f"{WORK_ROOT}/work/uploads/"
        ):
            raise ValueError("uploaded file is missing")
        staging = self._safe_work_path(staging_relpath)
        raw_staging = self.config.library_dir / staging_relpath
        if staging is None or raw_staging.is_symlink() or not staging.is_file():
            raise ValueError("uploaded file is missing")
        return staging

    def store_uploaded_file(
        self, *, staging_relpath: str, filename: str, source_name: str | None = None
    ) -> str:
        filename = validate_mkv_filename(filename)
        target_name = (
            self._validated_source_name(source_name) if source_name is not None else filename
        )
        staging = self._require_upload_staging(staging_relpath)
        while True:
            upload_rel = self._unique_upload_relpath(target_name)
            destination = library_path(self.config.library_dir, upload_rel)
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(staging, destination)
            except FileExistsError:
                continue
            break
        os.unlink(staging)
        return upload_rel

    def _managed_library_file(self, path_value: Any) -> tuple[str, Path]:
        rel = normalize_relpath(path_value or "")
        if not is_mkv_name(rel):
            raise ValueError("library file must be an MKV file")
        raw_path = self.config.library_dir / rel
        if raw_path.is_symlink():
            raise ValueError("symlinked library files cannot be managed")
        path = library_path(self.config.library_dir, rel)
        if not path.is_file():
            raise NotFoundError("library file not found")
        return rel, path

    def _library_file_in_use(self, rel: str) -> bool:
        item = self.db.fetchone(
            "SELECT 1 FROM items WHERE "
            "(status NOT IN ('completed', 'failed', 'cancelled') "
            "AND (source_relpath = ? OR output_relpath = ?)) "
            "OR (jellyfin_delivery_state IN ('scheduled', 'pending', 'uploading') "
            "AND output_relpath = ?) LIMIT 1",
            (rel, rel, rel),
        )
        if item is not None:
            return True
        session = self.db.fetchone(
            "SELECT 1 FROM preview_sessions WHERE source_relpath = ? AND clip_status IN "
            "('download_pending', 'downloading', 'pending', 'preparing') LIMIT 1",
            (rel,),
        )
        return session is not None

    def rename_library_file(self, path_value: Any, new_name: Any) -> dict[str, str]:
        old_rel, old_path = self._managed_library_file(path_value)
        clean_name = validate_mkv_filename(new_name)
        parent = str(PurePosixPath(old_rel).parent)
        new_rel = f"{parent}/{clean_name}" if parent != "." else clean_name
        if new_rel == old_rel:
            return {"relpath": old_rel}
        with self.db.transaction():
            if self._library_file_in_use(old_rel):
                raise ConflictError("file is in use by an active job")
            new_path = library_path(self.config.library_dir, new_rel)
            if new_path.exists() or new_path.is_symlink():
                raise ConflictError(f"a file already exists at {new_rel}")
            reserved_item = self.db.fetchone(
                "SELECT 1 FROM items WHERE source_relpath = ? OR output_relpath = ? LIMIT 1",
                (new_rel, new_rel),
            )
            reserved_session = self.db.fetchone(
                "SELECT 1 FROM preview_sessions WHERE source_relpath = ? LIMIT 1",
                (new_rel,),
            )
            if reserved_item is not None or reserved_session is not None:
                raise ConflictError(f"path is already reserved: {new_rel}")
            self.db.execute(
                "UPDATE items SET source_relpath = ?, label = ? WHERE source_relpath = ?",
                (new_rel, PurePosixPath(new_rel).name, old_rel),
            )
            self.db.execute(
                "UPDATE items SET output_relpath = ? WHERE output_relpath = ?",
                (new_rel, old_rel),
            )
            self.db.execute(
                "UPDATE preview_sessions SET source_relpath = ? WHERE source_relpath = ?",
                (new_rel, old_rel),
            )
            self.db.execute(
                "UPDATE OR REPLACE jellyfin_source_cache SET relpath = ? WHERE relpath = ?",
                (new_rel, old_rel),
            )
            try:
                os.link(old_path, new_path)
            except FileExistsError as exc:
                raise ConflictError(f"a file already exists at {new_rel}") from exc
            try:
                os.unlink(old_path)
            except Exception:
                new_path.unlink(missing_ok=True)
                raise
        return {"relpath": new_rel}

    def delete_library_file(self, path_value: Any) -> None:
        rel, path = self._managed_library_file(path_value)
        with self.db.transaction():
            if self._library_file_in_use(rel):
                raise ConflictError("file is in use by an active job")
            try:
                path.unlink()
            except FileNotFoundError as exc:
                raise NotFoundError("library file not found") from exc
            self.db.execute(
                "DELETE FROM jellyfin_source_cache WHERE relpath = ?", (rel,)
            )

    def add_uploaded_item(
        self,
        *,
        staging_relpath: str,
        filename: str,
        pipeline_id: str,
        queue: str = "normal",
        output_name: str | None = None,
        source_name: str | None = None,
    ) -> dict[str, Any]:
        if queue not in ("normal", "priority"):
            raise ValueError("queue must be normal or priority")
        filename = validate_mkv_filename(filename)
        target_name = (
            self._validated_source_name(source_name) if source_name is not None else filename
        )
        now = self.now()
        with self.db.transaction():
            pipeline = self._require_pipeline(pipeline_id)
            staging = self._require_upload_staging(staging_relpath)
            upload_rel = self._unique_upload_relpath(target_name)
            destination = library_path(self.config.library_dir, upload_rel)
            item = self._prepare_full_item(
                pipeline,
                source_relpath=upload_rel,
                source_url=None,
                queue=queue,
                output_name=output_name,
                status="queued",
                download_state="none",
                now=now,
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.link(staging, destination)
            os.unlink(staging)
            try:
                self._insert_item(item)
            except Exception:
                destination.unlink(missing_ok=True)
                raise
        return item

    def edit_item(
        self,
        item_id: str,
        *,
        pipeline_id: str | None = None,
        stages: Any = None,
        output_name: str | None = None,
        jellyfin_rename_original: bool | None = None,
    ) -> dict[str, Any]:
        if jellyfin_rename_original is not None and not isinstance(
            jellyfin_rename_original, bool
        ):
            raise ValueError("jellyfin_rename_original must be a boolean")
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["kind"] != "full":
                raise ConflictError("preview renders cannot be edited")
            editable = (
                item["status"] in ("queued", "downloading", "waiting_schedule")
                and item["stage_index"] == 0
                and all(stage["status"] == "pending" for stage in item["stages_state"])
            )
            if not editable:
                raise ConflictError("a job can only be edited before its first stage starts")
            if jellyfin_rename_original is not None:
                if not item.get("jellyfin_item_id"):
                    raise ValueError(
                        "jellyfin_rename_original is only supported for Jellyfin jobs"
                    )
                item["jellyfin_rename_original"] = jellyfin_rename_original

            snapshot = copy.deepcopy(item["pipeline_snapshot"])
            pipeline_changed = False
            if pipeline_id is not None:
                pipeline = self._require_pipeline(pipeline_id)
                snapshot = self._snapshot_from_pipeline(pipeline)
                pipeline_changed = True
            if stages is not None:
                snapshot["stages"] = validate_stages(stages)
            else:
                # Re-validate existing stages if nothing replaced them.
                snapshot["stages"] = [validate_stage(stage) for stage in snapshot["stages"]]

            if pipeline_changed and output_name is None:
                candidate = self._default_output_relpath(
                    snapshot["slug"],
                    item["source_relpath"],
                    None,
                    snapshot["technical_name"],
                )
                output_relpath = self._unique_relpath(candidate, exclude_item_id=item_id)
            elif output_name is not None:
                candidate = self._default_output_relpath(
                    item["pipeline_slug"] if not pipeline_changed else snapshot["slug"],
                    item["source_relpath"],
                    output_name,
                    snapshot["technical_name"],
                )
                self._ensure_free_relpath(candidate, exclude_item_id=item_id)
                output_relpath = candidate
            else:
                output_relpath = item["output_relpath"]

            item["pipeline_snapshot"] = snapshot
            item["pipeline_slug"] = snapshot["slug"]
            item["stages_state"] = _new_stage_states(len(snapshot["stages"]))
            item["output_relpath"] = output_relpath
            item["jellyfin_original_filename"] = item_original_filename(item)
            self._ensure_output_parent(output_relpath)
            self._save_item(item)
        return item

    def move_item(self, item_id: str, target_queue: str) -> dict[str, Any]:
        if target_queue not in ("normal", "priority"):
            raise ValueError("queue must be normal or priority")
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["kind"] != "full" or item["status"] not in ("queued", "waiting_schedule"):
                raise ConflictError("only queued or waiting full-run jobs can change queue")
            if item["queue"] == target_queue:
                return item
            item["queue"] = target_queue
            item["position"] = self._tail_position("queue", target_queue, "full")
            self._save_item(item)
        return item

    def reorder_queue(self, queue: str, item_ids: Any) -> list[dict[str, Any]]:
        if queue not in ("normal", "priority"):
            raise ValueError("queue must be normal or priority")
        if not isinstance(item_ids, list) or any(not isinstance(i, str) for i in item_ids):
            raise ValueError("item_ids must be a list of ids")
        if len(set(item_ids)) != len(item_ids):
            raise ValueError("item_ids contains duplicates")
        with self.db.transaction():
            rows = self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'full' AND queue = ? "
                "AND status NOT IN ('completed', 'failed', 'cancelled') ORDER BY position, id",
                (queue,),
            )
            items = [self._row_to_item(row) for row in rows]
            queued = [item for item in items if item["status"] in ("queued", "waiting_schedule")]
            queued_ids = {item["id"] for item in queued}
            if set(item_ids) != queued_ids:
                raise ConflictError(
                    "item_ids must list every queued or waiting item in this queue exactly once"
                )
            # Reuse only the slots occupied by queued items so active/downloading/fixed items
            # keep their exact relative positions.
            slots = sorted(item["position"] for item in queued)
            by_id = {item["id"]: item for item in queued}
            for position, queued_id in zip(slots, item_ids):
                item = by_id[queued_id]
                item["position"] = position
                self._save_item(item)
            return [by_id[i] for i in item_ids]

    # ------------------------------------------------------------------ pause / resume / cancel / delete / rerun

    def pause_item(self, item_id: str) -> dict[str, Any]:
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["kind"] != "full":
                raise ConflictError("preview renders cannot be paused")
            if item["status"] == "downloading":
                if item["download_state"] == "pending":
                    item["download_state"] = "paused"
                    self._save_item(item)
                    self._queued_actions.append(
                        Action("stop_download", ("stop_download", item_id), {"item_id": item_id})
                    )
                    return item
                raise ConflictError("download is not active")
            if item["status"] not in ("running", "waiting_schedule", "preempted"):
                raise ConflictError("only an active job can be paused")
            item["status"] = "paused"
            self._save_item(item)
        return item

    def resume_item(self, item_id: str) -> dict[str, Any]:
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["kind"] != "full":
                raise ConflictError("preview renders cannot be paused or resumed")
            if item["status"] == "downloading" and item["download_state"] == "paused":
                item["download_state"] = "pending"
                self._save_item(item)
                return item
            if item["status"] != "paused":
                raise ConflictError("job is not paused")
            item["status"] = "running"
            self._save_item(item)
        return item

    def cancel_item(self, item_id: str) -> dict[str, Any]:
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["status"] in TERMINAL_ITEM_STATES:
                raise ConflictError("job is already finished")
            now = self.now()
            item["status"] = "cancelled"
            item["finished_at"] = now
            item["error"] = None
            if item["download_state"] in ("pending", "paused"):
                item["download_state"] = "cancelled"
                self._queued_actions.append(
                    Action("stop_download", ("stop_download", item_id), {"item_id": item_id})
                )
                self._remove_tree(f"{WORK_ROOT}/work/downloads/{item_id}", allow_hidden=True)
            if item.get("jellyfin_delivery_state") == "scheduled":
                item["jellyfin_delivery_state"] = "none"

            stage = item["stages_state"][item["stage_index"]]
            if stage["status"] in ("running", "suspending", "resuming") and stage["worker_job_id"]:
                stage["status"] = "cancelling"
                stage["block_slot"] = True
                stage["retry_at"] = 0.0
                stage["retry_count"] = 0
            elif stage["status"] == "suspended" and stage["worker_job_id"]:
                stage["status"] = "cancelling"
                stage["block_slot"] = False
                stage["retry_at"] = 0.0
                stage["retry_count"] = 0
                # A suspended worker is not writing to the shared library, so its
                # intermediates and partial output can be removed immediately.
                self._cleanup_item_work(item_id)
                self._remove_partial_output(item)
            elif stage["status"] in ("submitting", "reconciling", "cancelling"):
                # The in-flight action result / verification decides whether a job still needs cancelling.
                stage["retry_at"] = 0.0
            else:
                stage["status"] = "cancelled"
                stage["finished_at"] = now
                stage["block_slot"] = False
                self._cleanup_item_work(item_id)
                self._remove_partial_output(item)
            self._save_item(item)
        return item

    def delete_item(self, item_id: str) -> None:
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["kind"] != "full":
                raise ConflictError("preview renders are deleted by deleting their preview session")
            if item["status"] not in TERMINAL_ITEM_STATES:
                raise ConflictError("only finished jobs can be deleted")
            if any(stage["status"] in BUSY_STAGE_STATES for stage in item["stages_state"]):
                raise ConflictError("worker cancellation is still pending")
            if item.get("jellyfin_delivery_state") in ACTIVE_DELIVERY_STATES:
                raise ConflictError("Jellyfin delivery is still in progress")
            self._cleanup_item_work(item_id)
            self.db.execute("DELETE FROM items WHERE id = ?", (item_id,))

    def rerun_item(self, item_id: str, queue: str | None = None) -> dict[str, Any]:
        if queue is not None and queue not in ("normal", "priority"):
            raise ValueError("queue must be normal or priority")
        now = self.now()
        with self.db.transaction():
            original = self._require_item(item_id)
            if original["kind"] != "full":
                raise ConflictError("only full-run jobs can be re-run")
            if original["status"] not in TERMINAL_ITEM_STATES:
                raise ConflictError("only finished jobs can be re-run")
            source = library_path(self.config.library_dir, original["source_relpath"])
            if not source.is_file():
                raise ConflictError("the original source file is no longer in the library")
            snapshot = copy.deepcopy(original["pipeline_snapshot"])
            candidate = self._default_output_relpath(
                snapshot["slug"],
                original["source_relpath"],
                None,
                snapshot["technical_name"],
            )
            output_relpath = self._unique_relpath(candidate)
            self._ensure_output_parent(output_relpath)
            target_queue = queue or original["queue"] or "normal"
            new_item = {
                "id": _new_id("item"),
                "kind": "full",
                "session_id": None,
                "label": original["label"],
                "source_relpath": original["source_relpath"],
                "source_url": None,
                "queue": target_queue,
                "position": self._tail_position("queue", target_queue, "full"),
                "pipeline_slug": snapshot["slug"],
                "pipeline_snapshot": snapshot,
                "output_relpath": output_relpath,
                "status": "queued",
                "stage_index": 0,
                "stages_state": _new_stage_states(len(snapshot["stages"])),
                "ready_at": None,
                "error": None,
                "download_state": "none",
                "download_progress": 0.0,
                "download_error": None,
                "jellyfin_item_id": original.get("jellyfin_item_id"),
                "jellyfin_source_id": original.get("jellyfin_source_id"),
                "jellyfin_source_name": original.get("jellyfin_source_name"),
                "jellyfin_source_fingerprint": original.get(
                    "jellyfin_source_fingerprint"
                ),
                "jellyfin_canonical_stem": original.get("jellyfin_canonical_stem"),
                "jellyfin_rename_original": bool(
                    original.get("jellyfin_rename_original")
                )
                and not original.get("jellyfin_original_path"),
                "jellyfin_original_path": None,
                "jellyfin_delivery_state": (
                    "scheduled" if original.get("jellyfin_item_id") else "none"
                ),
                "jellyfin_delivery_progress": 0.0,
                "jellyfin_delivery_error": None,
                "jellyfin_delivery_path": None,
                "jellyfin_delivery_retry_at": None,
                "jellyfin_delivery_attempts": 0,
                "created_at": now,
                "started_at": None,
                "finished_at": None,
                "updated_at": now,
            }
            new_item["jellyfin_original_filename"] = item_original_filename(new_item)
            self._insert_item(new_item)
        return new_item

    # ------------------------------------------------------------------ preview sessions

    def _candidate_snapshot(self, candidate: Any, default_label: str | None = None) -> tuple[str, dict[str, Any]]:
        if not isinstance(candidate, dict):
            raise ValueError("candidate must be an object")  # noqa: TRY004
        label = candidate.get("label", default_label)
        if not isinstance(label, str) or not label.strip():
            raise ValueError("candidate label is required")
        label = label.strip()
        pipeline_id = candidate.get("pipeline_id")
        if pipeline_id is not None and not isinstance(pipeline_id, str):
            raise ValueError("pipeline_id must be a string")
        stages_input = candidate.get("stages")
        if pipeline_id:
            pipeline = self._require_pipeline(pipeline_id)
            snapshot = self._snapshot_from_pipeline(pipeline)
            if stages_input is not None:
                snapshot["stages"] = validate_stages(stages_input)
        else:
            if stages_input is None:
                raise ValueError("candidate needs a pipeline_id or stages")
            snapshot = {
                "pipeline_id": None,
                "technical_name": "custom",
                "display_name": label,
                "slug": "custom",
                "stages": validate_stages(stages_input),
            }
        return label, snapshot

    def _create_preview_item(
        self,
        session_id: str,
        clip_relpath: str,
        source_stem: str,
        label: str,
        slug: str,
        snapshot: dict[str, Any],
        position: int,
        now: float,
    ) -> dict[str, Any]:
        item_id = _new_id("item")
        candidate = f"previews/{session_id}/{slug}/{source_stem}.mkv"
        output_relpath = self._unique_relpath(candidate)
        self._ensure_output_parent(output_relpath)
        item = {
            "id": item_id,
            "kind": "preview",
            "session_id": session_id,
            "label": label,
            "source_relpath": clip_relpath,
            "source_url": None,
            "queue": None,
            "position": position,
            "pipeline_slug": snapshot["slug"],
            "pipeline_snapshot": snapshot,
            "output_relpath": output_relpath,
            "status": "queued",
            "stage_index": 0,
            "stages_state": _new_stage_states(len(snapshot["stages"])),
            "ready_at": None,
            "error": None,
            "download_state": "none",
            "download_progress": 0.0,
            "download_error": None,
            "jellyfin_item_id": None,
            "jellyfin_source_id": None,
            "jellyfin_source_name": None,
            "jellyfin_source_fingerprint": None,
            "jellyfin_canonical_stem": None,
            "jellyfin_rename_original": False,
            "jellyfin_original_path": None,
            "jellyfin_delivery_state": "none",
            "jellyfin_delivery_progress": 0.0,
            "jellyfin_delivery_error": None,
            "jellyfin_delivery_path": None,
            "jellyfin_delivery_retry_at": None,
            "jellyfin_delivery_attempts": 0,
            "created_at": now,
            "started_at": None,
            "finished_at": None,
            "updated_at": now,
        }
        self._insert_item(item)
        return item

    def create_preview_session(
        self,
        *,
        source_relpath: Any = None,
        source_url: Any = None,
        source_jellyfin_id: Any = None,
        source_jellyfin_source_id: Any = None,
        source_jellyfin_filename: Any = None,
        source_jellyfin_fingerprint: Any = None,
        source_name: Any = None,
        timestamp: Any = 0,
        duration: Any = PREVIEW_DEFAULT_DURATION,
        candidates: Any,
    ) -> dict[str, Any]:
        stored_jellyfin_id: str | None = None
        stored_jellyfin_source_id: str | None = None
        stored_jellyfin_fingerprint: str | None = None
        jellyfin_cache_hit = False
        has_jellyfin = isinstance(source_jellyfin_id, str) and source_jellyfin_id.strip()
        if isinstance(source_url, str) and source_url.strip():
            if isinstance(source_relpath, str) and source_relpath.strip():
                raise ValueError("provide either source_relpath or source_url, not both")
            if has_jellyfin:
                raise ValueError("provide only one preview source")
            url = source_url.strip()
            if not (url.startswith("http://") or url.startswith("https://")):  # noqa: PIE810
                raise ValueError("url must start with http:// or https://")
            if source_name is not None:
                rel = self._unique_download_filename(
                    self._validated_source_name(source_name)
                )
            else:
                rel = self._unique_download_relpath(source_slug_from_url(url))
            initial_clip_status = "download_pending"
        elif has_jellyfin:
            if isinstance(source_relpath, str) and source_relpath.strip():
                raise ValueError("provide only one preview source")
            stored_jellyfin_id = validate_item_id(source_jellyfin_id)
            if (
                isinstance(source_jellyfin_source_id, str)
                and source_jellyfin_source_id.strip()
            ):
                stored_jellyfin_source_id = validate_item_id(source_jellyfin_source_id)
            else:
                stored_jellyfin_source_id = stored_jellyfin_id
            source_url = None
            jellyfin_filename = self._validated_jellyfin_filename(
                source_jellyfin_filename
            )
            if source_name is not None:
                stored_name = self._validated_source_name(source_name)
            else:
                stored_name = self._stored_source_filename(jellyfin_filename)
            if (
                isinstance(source_jellyfin_fingerprint, str)
                and source_jellyfin_fingerprint.strip()
            ):
                stored_jellyfin_fingerprint = source_jellyfin_fingerprint.strip()
            cached = self._cached_jellyfin_source(
                stored_jellyfin_id,
                stored_jellyfin_source_id,
                preferred_name=stored_name,
                require_name=source_name is not None,
                fingerprint=stored_jellyfin_fingerprint,
            )
            if cached is not None:
                rel = cached
                initial_clip_status = "pending"
                jellyfin_cache_hit = True
            else:
                rel = self._unique_jellyfin_filename(stored_name)
                initial_clip_status = "download_pending"
        else:
            if source_name is not None:
                raise ValueError("source_name is only supported with source_url or source_jellyfin_id")
            source_url = None
            rel = normalize_relpath(source_relpath or "")
            if not is_mkv_name(rel):
                raise ValueError("preview source must be an MKV file")
            source_path = library_path(self.config.library_dir, rel)
            if not source_path.is_file():
                raise ValueError("preview source file was not found")
            initial_clip_status = "pending"
        if isinstance(timestamp, bool) or isinstance(duration, bool):
            raise ValueError("timestamp and duration must be numbers")  # noqa: TRY004
        try:
            ts = float(timestamp)
            dur = float(duration)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("timestamp and duration must be numbers") from exc
        if not math.isfinite(ts) or ts < 0:
            raise ValueError("timestamp must be a finite number zero or positive")
        if not math.isfinite(dur) or dur <= 0 or dur > PREVIEW_MAX_DURATION:
            raise ValueError(f"duration must be greater than 0 and at most {PREVIEW_MAX_DURATION:g} seconds")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("at least one preview candidate is required")
        now = self.now()
        with self.db.transaction():
            session_id = _new_id("prev")
            clip_rel = self.session_clip_rel(session_id)
            source_stem = PurePosixPath(rel).stem or "source"
            position = self._tail_position(kind="preview")
            seen_slugs: set[str] = set()
            prepared = []
            for index, candidate in enumerate(candidates):
                label, snapshot = self._candidate_snapshot(candidate, default_label=f"Candidate {index + 1}")
                slug = slugify(label, fallback=f"candidate-{index + 1}")
                if slug in seen_slugs:
                    number = 2
                    while f"{slug}-{number}" in seen_slugs:
                        number += 1
                    slug = f"{slug}-{number}"
                seen_slugs.add(slug)
                item = self._create_preview_item(
                    session_id, clip_rel, source_stem, label, slug, snapshot, position + index, now
                )
                prepared.append((label, slug, item["id"]))
            if jellyfin_cache_hit and stored_jellyfin_id and stored_jellyfin_source_id:
                self._remember_jellyfin_source(
                    stored_jellyfin_id,
                    stored_jellyfin_source_id,
                    rel,
                    now=now,
                    fingerprint=stored_jellyfin_fingerprint,
                )
            self.db.execute(
                "INSERT INTO preview_sessions(id, source_relpath, source_url, "
                "source_jellyfin_id, source_jellyfin_source_id, "
                "source_jellyfin_fingerprint, timestamp, duration, "
                "clip_relpath, clip_status, clip_error, download_progress, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?)",
                (
                    session_id,
                    rel,
                    source_url,
                    stored_jellyfin_id,
                    stored_jellyfin_source_id,
                    stored_jellyfin_fingerprint,
                    ts,
                    dur,
                    clip_rel,
                    initial_clip_status,
                    now,
                ),
            )
            for label, slug, item_id in prepared:
                self.db.execute(
                    "INSERT INTO preview_candidates(id, session_id, label, slug, item_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (_new_id("cand"), session_id, label, slug, item_id),
                )
        return self.get_preview_session(session_id)

    def get_preview_session(self, session_id: str) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM preview_sessions WHERE id = ?", (session_id,))
        if row is None:
            raise NotFoundError("preview session not found")
        session = dict(row)
        session["candidates"] = [
            dict(c)
            for c in self.db.fetchall(
                "SELECT * FROM preview_candidates WHERE session_id = ? ORDER BY rowid", (session_id,)
            )
        ]
        return session

    def add_preview_candidate(self, session_id: str, candidate: Any) -> dict[str, Any]:
        now = self.now()
        with self.db.transaction():
            row = self.db.fetchone("SELECT * FROM preview_sessions WHERE id = ?", (session_id,))
            if row is None:
                raise NotFoundError("preview session not found")
            if row["clip_status"] == "failed":
                raise ConflictError("clip extraction failed for this session")
            label, snapshot = self._candidate_snapshot(candidate)
            existing = self.db.fetchall(
                "SELECT slug FROM preview_candidates WHERE session_id = ?", (session_id,)
            )
            used = {r["slug"] for r in existing}
            slug = slugify(label, fallback="candidate")
            if slug in used:
                number = 2
                while f"{slug}-{number}" in used:
                    number += 1
                slug = f"{slug}-{number}"
            source_stem = PurePosixPath(row["source_relpath"]).stem or "source"
            position = self._tail_position(kind="preview")
            item = self._create_preview_item(
                session_id,
                row["clip_relpath"],
                source_stem,
                label,
                slug,
                snapshot,
                position,
                now,
            )
            self.db.execute(
                "INSERT INTO preview_candidates(id, session_id, label, slug, item_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (_new_id("cand"), session_id, label, slug, item["id"]),
            )
        return item

    def delete_preview_session(self, session_id: str) -> None:
        with self.db.transaction():
            row = self.db.fetchone("SELECT * FROM preview_sessions WHERE id = ?", (session_id,))
            if row is None:
                raise NotFoundError("preview session not found")
            if row["clip_status"] == "preparing":
                raise ConflictError("clip extraction is still running")
            download_active = row["clip_status"] in ("download_pending", "downloading")
            items = [
                self._row_to_item(item_row)
                for item_row in self.db.fetchall(
                    "SELECT * FROM items WHERE session_id = ?", (session_id,)
                )
            ]
            for item in items:
                queued_unstarted = item["status"] == "queued" and all(
                    stage["status"] == "pending" for stage in item["stages_state"]
                )
                active = item["status"] not in TERMINAL_ITEM_STATES and not queued_unstarted
                stage_busy = any(
                    stage["status"] in BUSY_STAGE_STATES for stage in item["stages_state"]
                )
                if active or stage_busy:
                    raise ConflictError("cancel active preview renders before deleting the session")
            self.db.execute("DELETE FROM items WHERE session_id = ?", (session_id,))
            self.db.execute("DELETE FROM preview_candidates WHERE session_id = ?", (session_id,))
            self.db.execute("DELETE FROM preview_sessions WHERE id = ?", (session_id,))
            if download_active:
                self._queued_actions.append(
                    Action(
                        "stop_preview_download",
                        ("stop_preview_download", session_id),
                        {"session_id": session_id},
                    )
                )
        for item in items:
            self._cleanup_item_work(item["id"])
        self._remove_tree(f"previews/{session_id}")
        self._remove_tree(f"{WORK_ROOT}/work/sessions/{session_id}", allow_hidden=True)

    # ------------------------------------------------------------------ tuning helpers

    def _settings_and_schedule(self) -> tuple[dict[str, Any], Schedule]:
        settings = self.get_settings()
        return settings, parse_schedule(settings)

    def _stage_allowed(
        self,
        item: dict[str, Any],
        stage_index: int,
        now: float,
        settings: dict[str, Any],
        schedule: Schedule,
    ) -> bool:
        # Preview renders and the priority queue ignore time windows completely.
        # Every stage of a normal-queue full run follows the schedule.
        if item["kind"] == "preview" or item.get("queue") == "priority":
            return True
        return schedule_allows(datetime.fromtimestamp(now, tz=UTC), schedule)

    def _worker_base_url(self, settings: dict[str, Any], worker: str) -> str:
        return settings["workers"][worker]

    def _stage_base_url(
        self, item: dict[str, Any], stage_index: int, stage: dict[str, Any], settings: dict[str, Any]
    ) -> str:
        stored = stage.get("base_url")
        if stored:
            return str(stored)
        worker = item["pipeline_snapshot"]["stages"][stage_index]["worker"]
        return self._worker_base_url(settings, worker)

    def _stage_action(
        self,
        kind: str,
        item: dict[str, Any],
        stage_index: int,
        stage: dict[str, Any],
        settings: dict[str, Any],
        **extra: Any,
    ) -> Action:
        payload: dict[str, Any] = {
            "item_id": item["id"],
            "stage_index": stage_index,
            "base_url": self._stage_base_url(item, stage_index, stage, settings),
        }
        if stage.get("worker_job_id"):
            payload["worker_job_id"] = stage["worker_job_id"]
        if kind in CONTROL_ACTION_KINDS:
            attempt = int(stage.get("control_attempt") or 0)
            payload["attempt"] = attempt
            key = (kind, item["id"], stage_index, attempt)
        else:
            key = (kind, item["id"], stage_index)
        payload.update(extra)
        return Action(kind, key, payload)

    def _stage_payload(
        self, item: dict[str, Any], stage_index: int, settings: dict[str, Any]
    ) -> dict[str, Any]:
        stages = item["pipeline_snapshot"]["stages"]
        stage_spec = stages[stage_index]
        if stage_index == 0:
            input_rel = item["source_relpath"]
        else:
            input_rel = self.work_stage_rel(item["id"], stage_index - 1)
        if stage_index == len(stages) - 1:
            output_rel = item["output_relpath"]
        else:
            output_rel = self.work_stage_rel(item["id"], stage_index)
        return {
            "worker": stage_spec["worker"],
            "base_url": self._worker_base_url(settings, stage_spec["worker"]),
            "input": f"/input/{input_rel}",
            "output": f"/output/{output_rel}",
            "options": copy.deepcopy(stage_spec["options"]),
            "output_rel": output_rel,
        }

    # ------------------------------------------------------------------ stage completion / failure

    @staticmethod
    def _start_active_clock(stage: dict[str, Any], now: float) -> None:
        if stage.get("active_started_at") is None:
            stage["active_started_at"] = now

    @staticmethod
    def _stop_active_clock(stage: dict[str, Any], now: float) -> None:
        started = stage.get("active_started_at")
        if isinstance(started, (int, float)) and now >= float(started):
            stage["active_seconds"] = float(stage.get("active_seconds") or 0.0) + (
                now - float(started)
            )
        stage["active_started_at"] = None

    def _advance_stage(self, item: dict[str, Any], stage_index: int, settings: dict[str, Any]) -> None:
        now = self.now()
        item["stages_state"][stage_index]["block_slot"] = False
        if stage_index + 1 >= len(item["stages_state"]):
            item["status"] = "completed"
            item["finished_at"] = now
            item["error"] = None
            item["ready_at"] = None
            if item["kind"] == "full" and item.get("jellyfin_delivery_state") == "scheduled":
                item["jellyfin_delivery_state"] = "pending"
                item["jellyfin_delivery_progress"] = 0.0
                item["jellyfin_delivery_error"] = None
                item["jellyfin_delivery_retry_at"] = None
                item["jellyfin_delivery_attempts"] = 0
            self._cleanup_item_work(item["id"])
            return
        item["stage_index"] = stage_index + 1
        item["ready_at"] = now + float(settings.get("inter_stage_delay_seconds", 0.0))
        item["error"] = None

    def _fail_item(self, item: dict[str, Any], stage_index: int, error: str) -> None:
        if item["status"] == "cancelled":
            self._cancel_stage_cleanup(item, stage_index)
            return
        now = self.now()
        stage = item["stages_state"][stage_index]
        self._stop_active_clock(stage, now)
        stage["status"] = "failed"
        stage["error"] = error
        stage["finished_at"] = now
        stage["block_slot"] = False
        stage["worker_offline"] = False
        item["status"] = "failed"
        item["error"] = error
        item["finished_at"] = now
        item["ready_at"] = None
        if item.get("jellyfin_delivery_state") == "scheduled":
            item["jellyfin_delivery_state"] = "none"
        self._cleanup_item_work(item["id"])
        self._remove_partial_output(item)

    def _cancel_stage_cleanup(self, item: dict[str, Any], stage_index: int) -> None:
        now = self.now()
        stage = item["stages_state"][stage_index]
        self._stop_active_clock(stage, now)
        if stage["status"] != "cancelled":
            stage["status"] = "cancelled"
            stage["finished_at"] = now
        stage["block_slot"] = False
        stage["worker_offline"] = False
        self._cleanup_item_work(item["id"])
        self._remove_partial_output(item)

    def _apply_worker_record(
        self, item: dict[str, Any], stage_index: int, record: dict[str, Any], settings: dict[str, Any]
    ) -> None:
        stage = item["stages_state"][stage_index]
        state = record_state(record)
        percent, eta = record_progress(record)
        stage["percent"] = max(float(stage.get("percent") or 0.0), percent)
        stage["eta_seconds"] = eta

        if state == "completed":
            now = self.now()
            self._stop_active_clock(stage, now)
            stage["status"] = "completed"
            stage["percent"] = 100.0
            stage["eta_seconds"] = None
            stage["finished_at"] = now
            stage["error"] = None
            stage["worker_offline"] = False
            stage["block_slot"] = False
            self._advance_stage(item, stage_index, settings)
            return
        if state == "failed":
            self._fail_item(
                item,
                stage_index,
                record_error(record) or "worker job failed",
            )
            return
        if state == "cancelled":
            stage["block_slot"] = False
            if item["status"] == "cancelled":
                self._cancel_stage_cleanup(item, stage_index)
            else:
                self._fail_item(item, stage_index, "worker job was cancelled")
            return
        if state == "suspended":
            if stage["status"] == "resuming":
                polls = int(stage.get("resume_polls") or 0) + 1
                if polls < 25:
                    stage["resume_polls"] = polls
                    return
                # The resume did not take effect (worker restart or lost request); issue it again.
                stage["resume_polls"] = 0
                stage["status"] = "suspended"
                stage["worker_offline"] = False
                stage["retry_count"] = int(stage.get("retry_count") or 0) + 1
                stage["retry_at"] = self.now()
                stage["block_slot"] = False
                self._stop_active_clock(stage, self.now())
                return
            self._stop_active_clock(stage, self.now())
            stage["status"] = "suspended"
            stage["worker_offline"] = False
            stage["retry_count"] = 0
            stage["retry_at"] = 0.0
            stage["suspending_polls"] = 0
            stage["resume_polls"] = 0
            stage["block_slot"] = False
            if item["status"] == "running" and item["kind"] != "preview":
                item["status"] = "preempted"
            return

        if state not in ("queued", "running", "paused"):
            self._fail_item(item, stage_index, f"worker returned unknown job state: {state or 'missing'}")
            return
        now = self.now()
        self._start_active_clock(stage, now)
        was_suspending = stage["status"] == "suspending"
        stage["worker_offline"] = False
        stage["error"] = None
        stage["block_slot"] = True
        stage["reconcile_attempts"] = 0
        if was_suspending:
            polls = int(stage.get("suspending_polls") or 0) + 1
            if polls < 25:
                stage["suspending_polls"] = polls
                return
            # The worker accepted suspend but never left running; reissue it.
            stage["suspending_polls"] = 0
            stage["status"] = "running"
            stage["retry_count"] = 0
            stage["retry_at"] = 0.0
            return
        if stage["status"] in ("resuming", "suspended"):
            stage["status"] = "running"
            stage["resume_polls"] = 0
            stage["retry_count"] = 0
            stage["retry_at"] = 0.0
        else:
            stage["retry_count"] = 0
            stage["retry_at"] = 0.0

    # ------------------------------------------------------------------ results from external actions

    def handle_result(self, action: Action, result: ActionResult) -> None:
        now = self.now()
        payload = action.payload
        kind = action.kind
        with self.db.transaction():
            if kind == "dispatch":
                self._handle_dispatch_result(action, result, now)
            elif kind == "poll":
                self._handle_poll_result(action, result, now)
            elif kind == "suspend":
                self._handle_suspend_result(action, result, now)
            elif kind == "resume":
                self._handle_resume_result(action, result, now)
            elif kind == "cancel":
                self._handle_cancel_result(action, result, now)
            elif kind == "reconcile":
                self._handle_reconcile_result(action, result, now)
            elif kind == "extract_clip":
                self._handle_extract_result(payload.get("session_id"), result, now)
            elif kind == "start_download":
                self._handle_download_result(payload.get("item_id"), result, now)
            elif kind == "start_preview_download":
                self._handle_preview_download_result(payload.get("session_id"), result, now)
            elif kind == "jellyfin_upload":
                self._handle_jellyfin_upload_result(payload.get("item_id"), result, now)

    def _item_and_stage(
        self, item_id: Any, stage_index: Any
    ) -> tuple[dict[str, Any], int, dict[str, Any]] | None:
        if not isinstance(item_id, str) or not isinstance(stage_index, int):
            return None
        item = self._get_item(item_id)
        if item is None or not (0 <= stage_index < len(item["stages_state"])):
            return None
        return item, stage_index, item["stages_state"][stage_index]

    def _adopt_worker_job(
        self,
        item: dict[str, Any],
        stage_index: int,
        stage: dict[str, Any],
        record: Any,
        settings: dict[str, Any],
        *,
        base_url: Any = None,
        now: float,
    ) -> bool:
        job_id = record.get("id") if isinstance(record, dict) else None
        if not isinstance(job_id, str) or not job_id:
            # A 2xx without a usable job id is an ambiguous accepted submission; list jobs
            # instead of failing and orphaning a potentially running job.
            stage["status"] = "reconciling"
            stage["retry_at"] = now
            stage["retry_count"] = 0
            stage["reconcile_attempts"] = 0
            stage["worker_offline"] = False
            stage["error"] = "worker returned an invalid job record"
            return False
        stage["worker_job_id"] = job_id
        if isinstance(base_url, str) and base_url:
            stage["base_url"] = base_url
        stage["worker_offline"] = False
        stage["retry_count"] = 0
        stage["retry_at"] = 0.0
        stage["reconcile_attempts"] = 0
        stage["error"] = None
        if stage.get("started_at") is None:
            stage["started_at"] = now
        if item.get("started_at") is None:
            item["started_at"] = now
        if item["status"] == "cancelled":
            state = record_state(record)
            if state in ("cancelled", "completed", "failed"):
                stage["status"] = "cancelled"
                stage["finished_at"] = now
                stage["block_slot"] = False
                self._cleanup_item_work(item["id"])
                self._remove_partial_output(item)
            else:
                stage["status"] = "cancelling"
                stage["block_slot"] = state in ("running", "paused")
        else:
            stage["status"] = "running"
            stage["block_slot"] = True
            self._apply_worker_record(item, stage_index, record, settings)
        return True

    def _handle_dispatch_result(self, action: Action, result: ActionResult, now: float) -> None:
        found = self._item_and_stage(action.payload.get("item_id"), action.payload.get("stage_index"))
        if found is None:
            return
        item, stage_index, stage = found
        if stage["status"] != "submitting":
            return
        settings = self.get_settings()
        if result.ok:
            self._adopt_worker_job(
                item,
                stage_index,
                stage,
                result.value,
                settings,
                base_url=action.payload.get("base_url"),
                now=now,
            )
            self._save_item(item)
            return
        if result.error_kind == "rejected":
            self._fail_item(item, stage_index, result.error or "worker rejected the job")
        elif result.error_kind == "capability":
            self._fail_item(item, stage_index, result.error or "worker capability missing")
        else:
            # Unreachable/5xx/malformed response is an ambiguous submission: the worker may
            # already have created the job. Reconcile by listing matching jobs before retrying.
            stage["status"] = "reconciling"
            stage["retry_at"] = now
            stage["reconcile_attempts"] = 0
            stage["worker_offline"] = result.error_kind == "unreachable"
            stage["error"] = result.error
        self._save_item(item)

    def _handle_poll_result(self, action: Action, result: ActionResult, now: float) -> None:
        found = self._item_and_stage(action.payload.get("item_id"), action.payload.get("stage_index"))
        if found is None:
            return
        item, stage_index, stage = found
        if item["status"] in TERMINAL_ITEM_STATES or stage["status"] not in (
            "running",
            "suspending",
            "resuming",
        ):
            return
        settings = self.get_settings()
        if result.ok:
            record = result.value
            before = json.dumps(item, sort_keys=True, default=str)
            if record is None:
                self._fail_item(
                    item,
                    stage_index,
                    f"worker no longer has job {stage.get('worker_job_id')}",
                )
            else:
                self._apply_worker_record(item, stage_index, record, settings)
            if json.dumps(item, sort_keys=True, default=str) != before:
                self._save_item(item)
            return
        if result.error_kind == "unreachable":
            stage["worker_offline"] = True
            stage["retry_count"] = int(stage.get("retry_count") or 0) + 1
            stage["retry_at"] = now + min(3.0, _backoff(stage["retry_count"]))
        else:
            self._fail_item(item, stage_index, result.error or "worker polling failed")
        self._save_item(item)

    def _verify_stage(self, stage: dict[str, Any], now: float, *, delay: float = 0.0) -> None:
        stage["status"] = "reconciling"
        if delay > 0:
            stage["retry_count"] = int(stage.get("retry_count") or 0) + 1
            stage["retry_at"] = now + delay
        else:
            stage["retry_count"] = 0
            stage["retry_at"] = 0.0
        stage["worker_offline"] = delay > 0
        stage["error"] = None

    @staticmethod
    def _stale_control_result(action: Action, stage: dict[str, Any]) -> bool:
        attempt = action.payload.get("attempt")
        return attempt is not None and attempt != int(stage.get("control_attempt") or 0)

    def _handle_suspend_result(self, action: Action, result: ActionResult, now: float) -> None:
        found = self._item_and_stage(action.payload.get("item_id"), action.payload.get("stage_index"))
        if found is None:
            return
        item, stage_index, stage = found
        if self._stale_control_result(action, stage):
            return
        if stage["status"] not in ("suspending", "running"):
            return
        if result.ok:
            record = result.value
            if isinstance(record, dict) and record_state(record) in (
                "suspended",
                "completed",
                "failed",
                "cancelled",
            ):
                self._apply_worker_record(item, stage_index, record, self.get_settings())
                self._save_item(item)
            return
        if stage["status"] != "suspending":
            return
        if result.error_kind == "capability":
            stage["cancel_then_fail_error"] = result.error or "worker could not suspend job"
            stage["status"] = "cancelling"
            stage["block_slot"] = True
            stage["retry_at"] = 0.0
            stage["retry_count"] = 0
            stage["error"] = stage["cancel_then_fail_error"]
        elif result.error_kind == "unreachable":
            self._verify_stage(stage, now, delay=_backoff(int(stage.get("retry_count") or 0) + 1))
            stage["error"] = result.error
        else:
            # Conflict (job already suspended/completed) or an odd response: inspect the job.
            self._verify_stage(stage, now)
        self._save_item(item)

    def _handle_resume_result(self, action: Action, result: ActionResult, now: float) -> None:
        found = self._item_and_stage(action.payload.get("item_id"), action.payload.get("stage_index"))
        if found is None:
            return
        item, stage_index, stage = found
        if self._stale_control_result(action, stage):
            return
        if stage["status"] != "resuming":
            return
        if result.ok:
            record = result.value
            if isinstance(record, dict) and record_state(record) in (
                "running",
                "queued",
                "paused",
                "completed",
                "failed",
                "cancelled",
            ):
                self._apply_worker_record(item, stage_index, record, self.get_settings())
                self._save_item(item)
            return
        if result.error_kind == "capability":
            stage["cancel_then_fail_error"] = result.error or "worker could not resume job"
            stage["status"] = "cancelling"
            stage["block_slot"] = False
            stage["retry_at"] = 0.0
            stage["retry_count"] = 0
            stage["error"] = stage["cancel_then_fail_error"]
        elif result.error_kind == "unreachable":
            self._verify_stage(stage, now, delay=_backoff(int(stage.get("retry_count") or 0) + 1))
            stage["error"] = result.error
        else:
            # Conflict/odd response: inspect actual state, but do not tight-loop retries.
            previous = int(stage.get("retry_count") or 0) + 1
            self._verify_stage(stage, now, delay=_backoff(previous))
            stage["worker_offline"] = False
            stage["error"] = result.error
        self._save_item(item)

    def _handle_cancel_result(self, action: Action, result: ActionResult, now: float) -> None:
        found = self._item_and_stage(action.payload.get("item_id"), action.payload.get("stage_index"))
        if found is None:
            return
        item, stage_index, stage = found
        if self._stale_control_result(action, stage):
            return
        if stage["status"] != "cancelling":
            return
        if result.ok:
            record = result.value
            if isinstance(record, dict) and record_state(record) in (
                "cancelled",
                "completed",
                "failed",
            ):
                pending_error = stage.get("cancel_then_fail_error")
                if pending_error and item["status"] != "cancelled":
                    state = record_state(record)
                    if state == "completed":
                        self._apply_worker_record(item, stage_index, record, self.get_settings())
                    elif state == "failed":
                        self._fail_item(
                            item,
                            stage_index,
                            record_error(record) or str(pending_error),
                        )
                    else:
                        self._fail_item(item, stage_index, str(pending_error))
                else:
                    self._cancel_stage_cleanup(item, stage_index)
                self._save_item(item)
                return
            # Accepted but not yet terminal: verify before releasing the slot.
            self._verify_stage(stage, now)
            self._save_item(item)
            return
        if result.error_kind == "unreachable":
            stage["retry_count"] = int(stage.get("retry_count") or 0) + 1
            stage["retry_at"] = now + _backoff(stage["retry_count"])
            stage["worker_offline"] = True
            stage["error"] = result.error
        elif result.error_kind == "capability":
            pending_error = stage.get("cancel_then_fail_error")
            if pending_error and item["status"] != "cancelled":
                self._fail_item(item, stage_index, str(pending_error))
            else:
                self._stop_active_clock(stage, now)
                stage["status"] = "failed"
                stage["error"] = result.error or "worker could not cancel job"
                stage["finished_at"] = now
                stage["block_slot"] = False
                stage["worker_offline"] = False
                self._cleanup_item_work(item["id"])
                self._remove_partial_output(item)
                if item["status"] == "cancelled":
                    item["error"] = stage["error"]
        else:
            # Conflict/odd response: verify actual job state before releasing the slot.
            self._verify_stage(stage, now)
        self._save_item(item)

    def _handle_reconcile_result(self, action: Action, result: ActionResult, now: float) -> None:
        found = self._item_and_stage(action.payload.get("item_id"), action.payload.get("stage_index"))
        if found is None:
            return
        item, stage_index, stage = found
        if stage["status"] != "reconciling":
            return
        settings = self.get_settings()
        if result.ok:
            value = result.value
            if isinstance(value, tuple) and len(value) == 2:
                record, resolved_base = value
            else:
                record, resolved_base = value, action.payload.get("base_url")
            if record is None:
                if stage.get("worker_job_id"):
                    if item["status"] == "cancelled":
                        self._cancel_stage_cleanup(item, stage_index)
                    else:
                        self._fail_item(
                            item,
                            stage_index,
                            f"worker no longer has job {stage.get('worker_job_id')}",
                        )
                    self._save_item(item)
                    return
                attempts = int(stage.get("reconcile_attempts") or 0) + 1
                if attempts < RECONCILE_EMPTY_ATTEMPTS:
                    # Give an in-flight submission a short grace period before resubmitting.
                    stage["reconcile_attempts"] = attempts
                    stage["retry_at"] = now
                    stage["worker_offline"] = False
                    stage["error"] = None
                    self._save_item(item)
                    return
                if item["status"] == "cancelled":
                    self._cancel_stage_cleanup(item, stage_index)
                    self._save_item(item)
                    return
                stage["status"] = "pending"
                stage["worker_job_id"] = None
                stage["base_url"] = None
                stage["block_slot"] = False
                stage["retry_at"] = 0.0
                stage["retry_count"] = 0
                stage["reconcile_attempts"] = 0
                stage["worker_offline"] = False
                stage["error"] = None
                self._save_item(item)
                return
            if not isinstance(record, dict):
                stage["status"] = "reconciling"
                stage["retry_at"] = now
                stage["worker_offline"] = False
                stage["error"] = "worker returned an invalid job record"
                self._save_item(item)
                return
            if item["status"] == "cancelled" or stage.get("cancel_then_fail_error"):
                job_id = record.get("id")
                if not isinstance(job_id, str) or not job_id:
                    stage["status"] = "reconciling"
                    stage["retry_at"] = now
                    stage["worker_offline"] = False
                    stage["error"] = "worker returned an invalid job record"
                    self._save_item(item)
                    return
                stage["worker_job_id"] = job_id
                if not stage.get("base_url") and isinstance(resolved_base, str):
                    stage["base_url"] = resolved_base
                if stage.get("started_at") is None:
                    stage["started_at"] = now
                state = record_state(record)
                if state in ("cancelled", "completed", "failed"):
                    pending_error = stage.get("cancel_then_fail_error")
                    if pending_error and item["status"] != "cancelled":
                        if state == "completed":
                            self._apply_worker_record(item, stage_index, record, settings)
                        elif state == "failed":
                            self._fail_item(
                                item,
                                stage_index,
                                record_error(record) or str(pending_error),
                            )
                        else:
                            self._fail_item(item, stage_index, str(pending_error))
                    else:
                        self._cancel_stage_cleanup(item, stage_index)
                else:
                    stage["status"] = "cancelling"
                    stage["block_slot"] = state in ("running", "paused")
                    stage["retry_count"] = int(stage.get("retry_count") or 0) + 1
                    stage["retry_at"] = now + _backoff(stage["retry_count"])
                    stage["worker_offline"] = False
                    stage["error"] = stage.get("cancel_then_fail_error")
                self._save_item(item)
                return
            self._adopt_worker_job(
                item,
                stage_index,
                stage,
                record,
                settings,
                base_url=resolved_base,
                now=now,
            )
            self._save_item(item)
            return
        if result.error_kind == "unreachable":
            stage["retry_count"] = int(stage.get("retry_count") or 0) + 1
            stage["retry_at"] = now + _backoff(stage["retry_count"])
            stage["worker_offline"] = True
            stage["error"] = result.error
        elif item["status"] == "cancelled":
            self._cancel_stage_cleanup(item, stage_index)
        else:
            self._fail_item(item, stage_index, result.error or "worker reconciliation failed")
        self._save_item(item)

    def _handle_extract_result(self, session_id: Any, result: ActionResult, now: float) -> None:
        if not isinstance(session_id, str):
            return
        row = self.db.fetchone("SELECT * FROM preview_sessions WHERE id = ?", (session_id,))
        if row is None:
            return
        if row["clip_status"] != "preparing":
            return
        if result.ok:
            self.db.execute(
                "UPDATE preview_sessions SET clip_status = 'ready', clip_error = NULL WHERE id = ?",
                (session_id,),
            )
            return
        error = result.error or "clip extraction failed"
        self.db.execute(
            "UPDATE preview_sessions SET clip_status = 'failed', clip_error = ? WHERE id = ?",
            (error, session_id),
        )
        self._fail_preview_candidates(session_id, f"clip extraction failed: {error}")

    def _fail_preview_candidates(self, session_id: str, error: str) -> None:
        for item_row in self.db.fetchall(
            "SELECT * FROM items WHERE session_id = ? AND status NOT IN ('completed', 'failed', 'cancelled')",
            (session_id,),
        ):
            item = self._row_to_item(item_row)
            self._fail_item(item, item["stage_index"], error)
            self._save_item(item)

    def _handle_preview_download_result(
        self, session_id: Any, result: ActionResult, now: float
    ) -> None:
        if not isinstance(session_id, str):
            return
        row = self.db.fetchone("SELECT * FROM preview_sessions WHERE id = ?", (session_id,))
        if row is None:
            self._remove_tree(f"{WORK_ROOT}/work/sessions/{session_id}", allow_hidden=True)
            return
        if row["clip_status"] != "downloading":
            return
        if result.ok:
            staging = self._safe_work_path(self.preview_download_staging_rel(session_id))
            if staging is None or not staging.is_file():
                error = "download finished without producing the file"
                self.db.execute(
                    "UPDATE preview_sessions SET clip_status = 'failed', clip_error = ? WHERE id = ?",
                    (error, session_id),
                )
                self._remove_tree(f"{WORK_ROOT}/work/sessions/{session_id}", allow_hidden=True)
                self._fail_preview_candidates(session_id, f"source download failed: {error}")
                return
            dest_rel = row["source_relpath"]
            dest = library_path(self.config.library_dir, dest_rel)
            if dest.exists() or dest.is_symlink():
                if isinstance(row["source_jellyfin_id"], str) and row["source_jellyfin_id"]:
                    dest_rel = self._unique_jellyfin_filename(
                        PurePosixPath(dest_rel).name,
                        exclude_session_id=session_id,
                    )
                else:
                    dest_rel = self._unique_download_filename(
                        PurePosixPath(dest_rel).name,
                        exclude_session_id=session_id,
                    )
                dest = library_path(self.config.library_dir, dest_rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, dest)
            source_id = row["source_jellyfin_source_id"] or row["source_jellyfin_id"]
            if (
                isinstance(row["source_jellyfin_id"], str)
                and row["source_jellyfin_id"]
                and isinstance(source_id, str)
                and source_id
            ):
                self._remember_jellyfin_source(
                    row["source_jellyfin_id"],
                    source_id,
                    dest_rel,
                    now=now,
                    fingerprint=row["source_jellyfin_fingerprint"],
                )
            self.db.execute(
                "UPDATE preview_sessions SET source_relpath = ?, clip_status = 'pending', "
                "clip_error = NULL, download_progress = 100 WHERE id = ?",
                (dest_rel, session_id),
            )
            return
        error = result.error or "download failed"
        self.db.execute(
            "UPDATE preview_sessions SET clip_status = 'failed', clip_error = ? WHERE id = ?",
            (error, session_id),
        )
        self._remove_tree(f"{WORK_ROOT}/work/sessions/{session_id}", allow_hidden=True)
        self._fail_preview_candidates(session_id, f"source download failed: {error}")

    def _handle_download_result(self, item_id: Any, result: ActionResult, now: float) -> None:
        if not isinstance(item_id, str):
            return
        item = self._get_item(item_id)
        if item is None:
            # The record was deleted after cancelling; still remove the staging tree.
            self._remove_tree(f"{WORK_ROOT}/work/downloads/{item_id}", allow_hidden=True)
            return
        if item["status"] != "downloading":
            if item["status"] == "cancelled":
                self._remove_tree(f"{WORK_ROOT}/work/downloads/{item_id}", allow_hidden=True)
            return
        if item["download_state"] == "cancelled":
            self._remove_tree(f"{WORK_ROOT}/work/downloads/{item_id}", allow_hidden=True)
            return
        if result.ok:
            staging = self._safe_work_path(
                self.download_staging_rel(item_id, item["source_relpath"])
            )
            if staging is None or not staging.is_file():
                self._fail_download(item, "download finished without producing the file", now)
                return
            dest = library_path(self.config.library_dir, item["source_relpath"])
            if dest.exists() or dest.is_symlink():
                # An external file appeared at the planned name while downloading.
                if item.get("jellyfin_item_id"):
                    new_rel = self._unique_jellyfin_filename(
                        PurePosixPath(item["source_relpath"]).name,
                        exclude_item_id=item["id"],
                    )
                else:
                    new_rel = self._unique_download_filename(
                        PurePosixPath(item["source_relpath"]).name,
                        exclude_item_id=item["id"],
                    )
                item["source_relpath"] = new_rel
                item["label"] = PurePosixPath(new_rel).name
                dest = library_path(self.config.library_dir, new_rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, dest)
            if item.get("jellyfin_item_id"):
                source_id = (
                    item.get("jellyfin_source_id") or item["jellyfin_item_id"]
                )
                self._remember_jellyfin_source(
                    item["jellyfin_item_id"],
                    source_id,
                    item["source_relpath"],
                    now=now,
                    fingerprint=item.get("jellyfin_source_fingerprint"),
                )
            self._remove_tree(f"{WORK_ROOT}/work/downloads/{item_id}", allow_hidden=True)
            item["download_state"] = "completed"
            item["download_progress"] = 100.0
            item["download_error"] = None
            item["error"] = None
            item["status"] = "queued"
            self._save_item(item)
            return
        if result.error_kind == "cancelled":
            # Pause keeps the staging tree for --continue; cancel was handled above.
            return
        self._fail_download(item, result.error or "download failed", now)

    def _fail_download(self, item: dict[str, Any], error: str, now: float) -> None:
        self._remove_tree(f"{WORK_ROOT}/work/downloads/{item['id']}", allow_hidden=True)
        item["status"] = "failed"
        item["download_state"] = "failed"
        item["download_error"] = error
        item["error"] = error
        item["finished_at"] = now
        if item.get("jellyfin_delivery_state") == "scheduled":
            item["jellyfin_delivery_state"] = "none"
        self._save_item(item)

    def _fail_jellyfin_delivery(self, item: dict[str, Any], message: str) -> None:
        item["jellyfin_delivery_state"] = "failed"
        item["jellyfin_delivery_error"] = message
        item["jellyfin_delivery_retry_at"] = None
        item["jellyfin_delivery_progress"] = 0.0
        self._save_item(item)

    def _handle_jellyfin_upload_result(
        self, item_id: Any, result: ActionResult, now: float
    ) -> None:
        if not isinstance(item_id, str):
            return
        item = self._get_item(item_id)
        if item is None or item.get("jellyfin_delivery_state") != "uploading":
            return
        if result.ok:
            value = result.value
            path = value.get("path") if isinstance(value, dict) else None
            if isinstance(path, str) and path:
                original_path = (
                    value.get("originalPath") if isinstance(value, dict) else None
                )
                if bool(item.get("jellyfin_rename_original")):
                    if not isinstance(original_path, str) or not original_path:
                        self._fail_jellyfin_delivery(
                            item,
                            "Jellyfin delivery finished without returning the renamed original path",
                        )
                        return
                    item["jellyfin_original_path"] = original_path
                new_item_id = value.get("itemId") if isinstance(value, dict) else None
                if isinstance(new_item_id, str) and new_item_id:
                    try:
                        item["jellyfin_item_id"] = validate_item_id(new_item_id)
                    except ValueError:
                        pass
                item["jellyfin_delivery_state"] = "delivered"
                item["jellyfin_delivery_progress"] = 100.0
                item["jellyfin_delivery_error"] = None
                item["jellyfin_delivery_path"] = path
                item["jellyfin_delivery_retry_at"] = None
                item["jellyfin_delivery_attempts"] = 0
                self._save_item(item)
                return
            self._fail_jellyfin_delivery(
                item, "Jellyfin delivery finished without returning a file path"
            )
            return
        error = result.error or "Jellyfin delivery failed"
        if result.error_kind == "unreachable":
            attempts = int(item.get("jellyfin_delivery_attempts") or 0) + 1
            item["jellyfin_delivery_state"] = "pending"
            item["jellyfin_delivery_attempts"] = attempts
            item["jellyfin_delivery_retry_at"] = now + _backoff(attempts)
            item["jellyfin_delivery_progress"] = 0.0
            item["jellyfin_delivery_error"] = error
        else:
            self._fail_jellyfin_delivery(item, error)
            return
        self._save_item(item)

    def handle_jellyfin_upload_progress(self, item_id: str, percent: float) -> None:
        if not isinstance(percent, (int, float)) or isinstance(percent, bool):
            return
        value = float(percent)
        if not math.isfinite(value):
            return
        with self.db.transaction():
            item = self._get_item(item_id)
            if item is None or item.get("jellyfin_delivery_state") != "uploading":
                return
            new_percent = max(
                float(item.get("jellyfin_delivery_progress") or 0.0),
                max(0.0, min(100.0, value)),
            )
            if new_percent == float(item.get("jellyfin_delivery_progress") or 0.0):
                return
            item["jellyfin_delivery_progress"] = new_percent
            self._save_item(item)

    def retry_jellyfin_delivery(self, item_id: str) -> dict[str, Any]:
        with self.db.transaction():
            item = self._require_item(item_id)
            if item["kind"] != "full":
                raise ConflictError("only full-run jobs can be delivered to Jellyfin")
            if not item.get("jellyfin_item_id"):
                raise ConflictError("job did not come from Jellyfin")
            if item["status"] != "completed":
                raise ConflictError("only completed jobs can be delivered to Jellyfin")
            delivery_state = item.get("jellyfin_delivery_state")
            if delivery_state == "uploading":
                raise ConflictError("Jellyfin delivery is already in progress")
            if delivery_state == "delivered":
                raise ConflictError("job was already delivered to Jellyfin")
            if delivery_state not in ("failed", "pending"):
                raise ConflictError("Jellyfin delivery is not retryable")
            item["jellyfin_delivery_state"] = "pending"
            item["jellyfin_delivery_progress"] = 0.0
            item["jellyfin_delivery_error"] = None
            item["jellyfin_delivery_retry_at"] = 0.0
            item["jellyfin_delivery_attempts"] = 0
            self._save_item(item)
        return item

    def handle_download_progress(self, item_id: str, percent: float) -> None:
        if not isinstance(percent, (int, float)) or isinstance(percent, bool):
            return
        value = float(percent)
        if not math.isfinite(value):
            return
        with self.db.transaction():
            item = self._get_item(item_id)
            if item is None or item["status"] != "downloading" or item["download_state"] != "pending":
                return
            new_percent = max(item["download_progress"], max(0.0, min(100.0, value)))
            if new_percent == item["download_progress"]:
                return
            item["download_progress"] = new_percent
            item["updated_at"] = self.now()
            self._save_item(item)

    def handle_preview_download_progress(self, session_id: str, percent: float) -> None:
        if not isinstance(percent, (int, float)) or isinstance(percent, bool):
            return
        value = float(percent)
        if not math.isfinite(value):
            return
        with self.db.transaction():
            row = self.db.fetchone(
                "SELECT clip_status, download_progress FROM preview_sessions WHERE id = ?",
                (session_id,),
            )
            if row is None or row["clip_status"] != "downloading":
                return
            new_percent = max(row["download_progress"], max(0.0, min(100.0, value)))
            if new_percent == row["download_progress"]:
                return
            self.db.execute(
                "UPDATE preview_sessions SET download_progress = ? WHERE id = ?",
                (new_percent, session_id),
            )

    # ------------------------------------------------------------------ desired owner selection

    def _preview_clip_ready(self, item: dict[str, Any]) -> bool:
        row = self.db.fetchone(
            "SELECT clip_status FROM preview_sessions WHERE id = ?", (item.get("session_id"),)
        )
        return row is not None and row["clip_status"] == "ready"

    def _select_desired(
        self, now: float, settings: dict[str, Any], schedule: Schedule
    ) -> dict[str, Any] | None:
        previews = [
            self._row_to_item(row)
            for row in self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'preview' AND status NOT IN "
                "('completed', 'failed', 'cancelled', 'paused') ORDER BY position, rowid"
            )
        ]
        for preview in previews:
            if self._preview_clip_ready(preview):
                return preview
        for lane in ("priority", "normal"):
            rows = self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'full' AND queue = ? AND status NOT IN "
                "('completed', 'failed', 'cancelled', 'paused', 'downloading') "
                "ORDER BY position, rowid",
                (lane,),
            )
            for row in rows:
                item = self._row_to_item(row)
                index = item["stage_index"]
                if index < len(item["stages_state"]) and self._stage_allowed(
                    item, index, now, settings, schedule
                ):
                    return item
        return None

    def _find_executing_stage(self) -> tuple[dict[str, Any], int, dict[str, Any]] | None:
        for row in self.db.fetchall("SELECT * FROM items ORDER BY rowid"):
            item = self._row_to_item(row)
            for index, stage in enumerate(item["stages_state"]):
                if stage.get("block_slot") and stage["status"] in EXECUTING_STAGE_STATES:
                    return item, index, stage
        return None

    # ------------------------------------------------------------------ tick

    def tick(self) -> list[Action]:
        actions: list[Action] = self._queued_actions
        self._queued_actions = []
        with self.db.transaction():
            settings, schedule = self._settings_and_schedule()
            now = self.now()

            # Preview URL/Jellyfin source downloads run before clip extraction.
            for row in self.db.fetchall(
                "SELECT * FROM preview_sessions WHERE clip_status = 'download_pending' "
                "ORDER BY created_at"
            ):
                session_id = row["id"]
                dest = self._safe_work_path(self.preview_download_staging_rel(session_id))
                has_url = isinstance(row["source_url"], str) and bool(row["source_url"])
                has_jellyfin = (
                    isinstance(row["source_jellyfin_id"], str)
                    and bool(row["source_jellyfin_id"])
                )
                if dest is None or not (has_url or has_jellyfin):
                    error = "download work path escapes the library"
                    self.db.execute(
                        "UPDATE preview_sessions SET clip_status = 'failed', clip_error = ? "
                        "WHERE id = ?",
                        (error, session_id),
                    )
                    self._fail_preview_candidates(
                        session_id, f"source download failed: {error}"
                    )
                    continue
                self.db.execute(
                    "UPDATE preview_sessions SET clip_status = 'downloading' WHERE id = ?",
                    (session_id,),
                )
                payload: dict[str, Any] = {
                    "session_id": session_id,
                    "dest": str(dest),
                }
                if has_url:
                    payload["url"] = row["source_url"]
                else:
                    payload["jellyfin_item_id"] = row["source_jellyfin_id"]
                    if isinstance(row["source_jellyfin_source_id"], str) and row[
                        "source_jellyfin_source_id"
                    ]:
                        payload["jellyfin_source_id"] = row[
                            "source_jellyfin_source_id"
                        ]
                actions.append(
                    Action(
                        "start_preview_download",
                        ("start_preview_download", session_id),
                        payload,
                    )
                )

            # Preview clip extraction.
            for row in self.db.fetchall(
                "SELECT * FROM preview_sessions WHERE clip_status = 'pending' ORDER BY created_at"
            ):
                session_id = row["id"]
                try:
                    source_path = library_path(
                        self.config.library_dir, row["source_relpath"]
                    )
                except ValueError:
                    error = "preview source path escapes the library"
                    self.db.execute(
                        "UPDATE preview_sessions SET clip_status = 'failed', clip_error = ? "
                        "WHERE id = ?",
                        (error, session_id),
                    )
                    self._fail_preview_candidates(
                        session_id, f"clip extraction failed: {error}"
                    )
                    continue
                dest_path = self._safe_work_path(row["clip_relpath"])
                if dest_path is None:
                    error = "preview work path escapes the library"
                    self.db.execute(
                        "UPDATE preview_sessions SET clip_status = 'failed', clip_error = ? "
                        "WHERE id = ?",
                        (error, session_id),
                    )
                    self._fail_preview_candidates(
                        session_id, f"clip extraction failed: {error}"
                    )
                    continue
                self.db.execute(
                    "UPDATE preview_sessions SET clip_status = 'preparing' WHERE id = ?",
                    (session_id,),
                )
                actions.append(
                    Action(
                        "extract_clip",
                        ("extract_clip", session_id),
                        {
                            "session_id": session_id,
                            "source": str(source_path),
                            "dest": str(dest_path),
                            "timestamp": row["timestamp"],
                            "duration": row["duration"],
                        },
                    )
                )

            # URL/Jellyfin downloads run into an item-specific staging directory.
            for row in self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'full' AND status = 'downloading' "
                "AND download_state = 'pending' ORDER BY rowid"
            ):
                item = self._row_to_item(row)
                dest = self._safe_work_path(
                    self.download_staging_rel(item["id"], item["source_relpath"])
                )
                if dest is None:
                    self._fail_download(item, "download work path escapes the library", now)
                    continue
                payload: dict[str, Any] = {
                    "item_id": item["id"],
                    "dest": str(dest),
                }
                if item.get("jellyfin_item_id"):
                    payload["jellyfin_item_id"] = item["jellyfin_item_id"]
                    if item.get("jellyfin_source_id"):
                        payload["jellyfin_source_id"] = item["jellyfin_source_id"]
                else:
                    payload["url"] = item["source_url"]
                actions.append(
                    Action(
                        "start_download",
                        ("start_download", item["id"]),
                        payload,
                    )
                )

            # Deliver completed Jellyfin-sourced outputs back to Jellyfin as a new
            # version beside the original source file.
            for row in self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'full' AND status = 'completed' "
                "AND jellyfin_delivery_state = 'pending' ORDER BY rowid"
            ):
                item = self._row_to_item(row)
                retry_at = item.get("jellyfin_delivery_retry_at")
                if retry_at is not None and now < float(retry_at):
                    continue
                jellyfin_settings = settings.get("jellyfin") or {}
                base_url = str(jellyfin_settings.get("url") or "").rstrip("/")
                api_key = str(jellyfin_settings.get("api_key") or "")

                if not base_url or not api_key:
                    self._fail_jellyfin_delivery(item, "Jellyfin is not configured in Settings.")
                    continue
                if not item.get("jellyfin_item_id") or not item.get("jellyfin_source_name"):
                    self._fail_jellyfin_delivery(
                        item, "Jellyfin source information is missing for this job."
                    )
                    continue
                try:
                    output_path = library_path(self.config.library_dir, item["output_relpath"])
                    if not output_path.is_file():
                        self._fail_jellyfin_delivery(
                            item, "output file is missing from the shared library"
                        )
                        continue
                    technical_name = item["pipeline_snapshot"]["technical_name"]
                    if bool(item.get("jellyfin_rename_original")):
                        canonical_source = _safe_canonical_source_name(
                            item.get("jellyfin_canonical_stem")
                            or PurePosixPath(item["jellyfin_source_name"]).stem
                        )
                        filename = jellyfin_delivery_filename(
                            canonical_source, technical_name
                        )
                        original_filename = jellyfin_original_filename(canonical_source)
                    else:
                        filename = jellyfin_delivery_filename(
                            item["jellyfin_source_name"],
                            technical_name,
                        )
                        original_filename = None
                except ValueError as exc:
                    self._fail_jellyfin_delivery(
                        item, f"could not prepare Jellyfin delivery: {exc}"
                    )
                    continue
                item["jellyfin_delivery_state"] = "uploading"
                item["jellyfin_delivery_progress"] = 0.0
                item["jellyfin_delivery_error"] = None
                item["jellyfin_delivery_retry_at"] = None
                self._save_item(item)
                action_payload: dict[str, Any] = {
                    "item_id": item["id"],
                    "output_path": str(output_path),
                    "jellyfin_item_id": item["jellyfin_item_id"],
                    "filename": filename,
                    "upload_id": item["id"],
                    "base_url": base_url,
                    "api_key": api_key,
                }
                if original_filename is not None:
                    action_payload["original_filename"] = original_filename
                actions.append(
                    Action(
                        "jellyfin_upload",
                        ("jellyfin_upload", item["id"]),
                        action_payload,
                    )
                )

            # Worker cleanup/verification actions for any item/stage.
            used_job_ids = sorted(
                {
                    stage.get("worker_job_id")
                    for stage_row in self.db.fetchall("SELECT stages_state FROM items")
                    for stage in json.loads(stage_row["stages_state"])
                    if isinstance(stage.get("worker_job_id"), str) and stage.get("worker_job_id")
                }
            )
            for row in self.db.fetchall("SELECT * FROM items ORDER BY rowid"):
                item = self._row_to_item(row)
                for index, stage in enumerate(item["stages_state"]):
                    if stage["status"] == "cancelling" and stage.get("worker_job_id"):
                        if now >= float(stage.get("retry_at") or 0.0):
                            stage["control_attempt"] = (
                                int(stage.get("control_attempt") or 0) + 1
                            )
                            stage["retry_at"] = now + CONTROL_RETRY_INTERVAL
                            actions.append(
                                self._stage_action("cancel", item, index, stage, settings)
                            )
                            self._save_item(item)
                    elif stage["status"] == "reconciling" and now >= float(
                        stage.get("retry_at") or 0.0
                    ):
                        worker = item["pipeline_snapshot"]["stages"][index]["worker"]
                        extra: dict[str, Any] = {}
                        if stage.get("worker_job_id"):
                            extra["job_id"] = stage["worker_job_id"]
                        else:
                            extra["payload"] = self._stage_payload(item, index, settings)
                            extra["exclude_job_ids"] = used_job_ids
                            current_url = self._worker_base_url(settings, worker)
                            if current_url != self._stage_base_url(item, index, stage, settings):
                                extra["fallback_base_url"] = current_url
                        actions.append(
                            self._stage_action("reconcile", item, index, stage, settings, **extra)
                        )

            # Reflect schedule eligibility in waiting_schedule states without starting anything.
            for row in self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'full' AND status IN "
                "('queued', 'waiting_schedule', 'preempted') ORDER BY rowid"
            ):
                item = self._row_to_item(row)
                index = item["stage_index"]
                if index >= len(item["stages_state"]):
                    continue
                allowed = self._stage_allowed(item, index, now, settings, schedule)
                changed = False
                if not allowed and item["status"] in ("queued", "preempted"):
                    item["status"] = "waiting_schedule"
                    changed = True
                elif allowed and item["status"] == "waiting_schedule":
                    item["status"] = "queued" if item["started_at"] is None else "preempted"
                    changed = True
                if changed:
                    self._save_item(item)

            desired = self._select_desired(now, settings, schedule)
            desired_id = desired["id"] if desired else None

            # Running items that are no longer the desired owner must yield.
            for row in self.db.fetchall(
                "SELECT * FROM items WHERE kind = 'full' AND status = 'running' ORDER BY rowid"
            ):
                other = self._row_to_item(row)
                if other["id"] == desired_id:
                    continue
                index = other["stage_index"]
                allowed = index < len(other["stages_state"]) and self._stage_allowed(
                    other, index, now, settings, schedule
                )
                other["status"] = "preempted" if allowed else "waiting_schedule"
                self._save_item(other)

            executing = self._find_executing_stage()

            if executing is not None:
                item, index, stage = executing
                if stage["status"] in ("cancelling", "reconciling", "submitting"):
                    return actions

                if item["id"] != desired_id and stage["status"] == "running":
                    if now >= float(stage.get("retry_at") or 0.0):
                        if item["status"] == "running":
                            item["status"] = (
                                "waiting_schedule"
                                if not self._stage_allowed(item, index, now, settings, schedule)
                                else "preempted"
                            )
                        stage["status"] = "suspending"
                        stage["control_attempt"] = (
                            int(stage.get("control_attempt") or 0) + 1
                        )
                        stage["retry_at"] = 0.0
                        stage["retry_count"] = 0
                        stage["suspending_polls"] = 0
                        stage["worker_offline"] = False
                        stage["error"] = None
                        actions.append(self._stage_action("suspend", item, index, stage, settings))
                        self._save_item(item)
                    return actions

                if item["id"] == desired_id and stage["status"] == "running":
                    if not self._stage_allowed(item, index, now, settings, schedule):
                        if now >= float(stage.get("retry_at") or 0.0):
                            if item["status"] == "running":
                                item["status"] = "waiting_schedule"
                            stage["status"] = "suspending"
                            stage["control_attempt"] = (
                                int(stage.get("control_attempt") or 0) + 1
                            )
                            stage["retry_at"] = 0.0
                            stage["retry_count"] = 0
                            stage["worker_offline"] = False
                            stage["error"] = None
                            actions.append(self._stage_action("suspend", item, index, stage, settings))
                            self._save_item(item)
                        return actions
                    if item["status"] != "running":
                        item["status"] = "running"
                        self._save_item(item)

                if (
                    stage["status"] in ("running", "suspending", "resuming")
                    and stage.get("worker_job_id")
                    and now >= float(stage.get("retry_at") or 0.0)
                ):
                    actions.append(self._stage_action("poll", item, index, stage, settings))
                return actions

            if desired is None:
                return actions

            item = desired
            changed = False
            if item["status"] == "queued":
                item["status"] = "running"
                changed = True

            index = item["stage_index"]
            if index >= len(item["stages_state"]):
                self._fail_item(
                    item, max(0, len(item["stages_state"]) - 1), "invalid stage index"
                )
                self._save_item(item)
                return actions
            stage = item["stages_state"][index]

            if stage["status"] == "suspended":
                if not self._stage_allowed(item, index, now, settings, schedule):
                    if item["status"] != "waiting_schedule":
                        item["status"] = "waiting_schedule"
                        changed = True
                elif now < float(stage.get("retry_at") or 0.0):
                    if item["status"] != "running":
                        item["status"] = "running"
                        changed = True
                else:
                    item["status"] = "running"
                    if item["started_at"] is None:
                        item["started_at"] = now
                    stage["status"] = "resuming"
                    stage["control_attempt"] = (
                        int(stage.get("control_attempt") or 0) + 1
                    )
                    stage["block_slot"] = True
                    stage["retry_at"] = 0.0
                    stage["retry_count"] = 0
                    stage["resume_polls"] = 0
                    stage["worker_offline"] = False
                    stage["error"] = None
                    actions.append(self._stage_action("resume", item, index, stage, settings))
                    changed = True

            elif stage["status"] == "pending":
                if not self._stage_allowed(item, index, now, settings, schedule):
                    if item["status"] != "waiting_schedule":
                        item["status"] = "waiting_schedule"
                        changed = True
                elif item["ready_at"] is not None and now < item["ready_at"] or now < float(stage.get("retry_at") or 0.0):
                    if item["status"] != "running":
                        item["status"] = "running"
                        changed = True
                else:
                    if item["status"] != "running":
                        item["status"] = "running"
                        changed = True
                    if item["started_at"] is None:
                        item["started_at"] = now
                    payload = self._stage_payload(item, index, settings)
                    try:
                        self._ensure_output_parent(payload["output_rel"], allow_hidden=True)
                    except ValueError:
                        self._fail_item(
                            item, index, "output path escapes the library"
                        )
                        self._save_item(item)
                        return actions
                    stage["status"] = "submitting"
                    stage["block_slot"] = True
                    stage["base_url"] = payload["base_url"]
                    stage["retry_at"] = 0.0
                    stage["reconcile_attempts"] = 0
                    stage["worker_offline"] = False
                    stage["error"] = None
                    actions.append(
                        Action(
                            "dispatch",
                            ("dispatch", item["id"], index),
                            {
                                "item_id": item["id"],
                                "stage_index": index,
                                "base_url": payload["base_url"],
                                "worker": payload["worker"],
                                "payload": {
                                    "input": payload["input"],
                                    "output": payload["output"],
                                    "options": payload["options"],
                                },
                            },
                        )
                    )
                    changed = True

            if changed:
                self._save_item(item)
        return actions

    # ------------------------------------------------------------------ read helpers for state

    def read_items(self) -> list[dict[str, Any]]:
        return [self._row_to_item(row) for row in self.db.fetchall("SELECT * FROM items ORDER BY rowid")]

    def read_preview_sessions(self) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.db.fetchall("SELECT * FROM preview_sessions ORDER BY created_at DESC, rowid DESC")
        ]
