"""Settings defaults and validation."""
from __future__ import annotations

import copy
import math
from typing import Any
from urllib.parse import urlsplit

from .jellyfin import validate_api_key, validate_url
from .timewindows import parse_schedule
from .workerspec import WORKER_IDS, default_worker_urls

DEFAULT_SETTINGS: dict[str, Any] = {
    "timezone": "UTC",
    "schedule_enabled": False,
    "weekly_windows": [],
    "skip_dates": [],
    "extra_windows": [],
    "inter_stage_delay_seconds": 60.0,
    "workers": default_worker_urls(),
    "jellyfin": {"url": "", "api_key": ""},
}


def default_settings() -> dict[str, Any]:
    return copy.deepcopy(DEFAULT_SETTINGS)


def public_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Return a settings copy safe to send to the browser (Jellyfin key redacted)."""
    jellyfin = settings.get("jellyfin")
    if not isinstance(jellyfin, dict):
        jellyfin = {}
    return {
        **settings,
        "jellyfin": {"url": str(jellyfin.get("url") or ""), "api_key": ""},
    }


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    return value


def normalize_settings(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("settings must be an object")
    unknown = set(raw) - set(DEFAULT_SETTINGS)
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(sorted(unknown))}")
    base = default_settings()
    result = {**base, **copy.deepcopy(raw)}

    result["timezone"] = _require_str(result["timezone"], "timezone")
    if not isinstance(result["schedule_enabled"], bool):
        raise ValueError("schedule_enabled must be a boolean")

    delay = result["inter_stage_delay_seconds"]
    if isinstance(delay, bool) or not isinstance(delay, (int, float)):
        raise ValueError("inter_stage_delay_seconds must be a non-negative number")
    try:
        delay_value = float(delay)
    except OverflowError as exc:
        raise ValueError("inter_stage_delay_seconds must be a finite number") from exc
    if not math.isfinite(delay_value) or delay_value < 0:
        raise ValueError("inter_stage_delay_seconds must be a non-negative finite number")
    result["inter_stage_delay_seconds"] = delay_value

    workers = result["workers"]
    if not isinstance(workers, dict):
        raise ValueError("workers must be an object")
    unknown = set(workers) - set(WORKER_IDS)
    if unknown:
        raise ValueError(f"unknown worker type(s): {', '.join(sorted(unknown))}")
    normalized_workers = default_worker_urls()
    for worker_id in WORKER_IDS:
        url = workers.get(worker_id, normalized_workers[worker_id])
        if not isinstance(url, str):
            raise ValueError(f"worker URL for {worker_id} must be a string")
        stripped = url.strip()
        if not stripped or any(ch.isspace() or ord(ch) < 32 for ch in stripped):
            raise ValueError(f"worker URL for {worker_id} must be an http(s) URL")
        try:
            parsed = urlsplit(stripped)
            port = parsed.port
        except ValueError as exc:
            raise ValueError(f"worker URL for {worker_id} is invalid") from exc
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError(f"worker URL for {worker_id} must be an http(s) URL")
        normalized_workers[worker_id] = stripped.rstrip("/")
    result["workers"] = normalized_workers

    jellyfin = result["jellyfin"]
    if not isinstance(jellyfin, dict):
        raise ValueError("jellyfin must be an object")
    unknown = set(jellyfin) - {"url", "api_key", "clear_api_key"}
    if unknown:
        raise ValueError(f"unknown Jellyfin setting(s): {', '.join(sorted(unknown))}")
    clear_key = jellyfin.get("clear_api_key", False)
    if not isinstance(clear_key, bool):
        raise ValueError("clear_api_key must be a boolean")
    result["jellyfin"] = {
        "url": validate_url(jellyfin.get("url", "")),
        "api_key": validate_api_key(jellyfin.get("api_key", "")),
    }

    if not isinstance(result["weekly_windows"], list):
        raise ValueError("weekly_windows must be a list")
    if not isinstance(result["skip_dates"], list):
        raise ValueError("skip_dates must be a list")
    if not isinstance(result["extra_windows"], list):
        raise ValueError("extra_windows must be a list")

    # parse_schedule performs full time/day/date validation.
    parse_schedule(result)
    return result
