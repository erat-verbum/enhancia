"""Pure time-window schedule rules."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class WeeklyWindow:
    days: tuple[int, ...]  # Monday=0 .. Sunday=6
    start: time
    end: time


@dataclass(frozen=True)
class ExtraWindow:
    day: date
    start: time
    end: time


@dataclass(frozen=True)
class Schedule:
    enabled: bool
    timezone: str
    weekly: tuple[WeeklyWindow, ...]
    skip_dates: frozenset[date]
    extra: tuple[ExtraWindow, ...]


def parse_hhmm(value: str) -> time:
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise ValueError("time must use HH:MM format")
    hour, minute = value[:2], value[3:]
    if not (
        hour.isascii()
        and minute.isascii()
        and hour.isdigit()
        and minute.isdigit()
    ):
        raise ValueError("time must use HH:MM format")
    h, m = int(hour), int(minute)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError("time is out of range")
    return time(h, m)


def parse_iso_date(value: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("date must use YYYY-MM-DD format")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("date must use YYYY-MM-DD format") from exc


def validate_timezone(name: str) -> None:
    if not isinstance(name, str) or not name:
        raise ValueError("timezone is required")
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown timezone: {name}") from exc


def parse_schedule(settings: dict[str, Any]) -> Schedule:
    """Validate and build a Schedule from the settings dictionary."""
    validate_timezone(settings.get("timezone", "UTC"))
    weekly: list[WeeklyWindow] = []
    for window in settings.get("weekly_windows", []):
        if not isinstance(window, dict):
            raise ValueError("weekly window entries must be objects")
        days = window.get("days")
        if not isinstance(days, list) or not days or any(
            not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in days
        ):
            raise ValueError("each weekly window needs at least one day from 0 (Mon) to 6 (Sun)")
        if len(set(days)) != len(days):
            raise ValueError("weekly window days must be unique")
        start = parse_hhmm(window.get("start", ""))
        end = parse_hhmm(window.get("end", ""))
        if start == end:
            raise ValueError("window start and end must differ")
        weekly.append(WeeklyWindow(tuple(sorted(days)), start, end))

    skip_dates: set[date] = set()
    for raw in settings.get("skip_dates", []):
        skip_dates.add(parse_iso_date(raw))

    extra: list[ExtraWindow] = []
    for window in settings.get("extra_windows", []):
        if not isinstance(window, dict):
            raise ValueError("one-off window entries must be objects")
        extra_start = parse_hhmm(window.get("start", ""))
        extra_end = parse_hhmm(window.get("end", ""))
        if extra_start == extra_end:
            raise ValueError("window start and end must differ")
        extra.append(ExtraWindow(parse_iso_date(window.get("date")), extra_start, extra_end))

    enabled = bool(settings.get("schedule_enabled", False))
    if not isinstance(settings.get("schedule_enabled", False), bool):
        raise ValueError("schedule_enabled must be a boolean")
    if enabled and not weekly and not extra:
        raise ValueError("an enabled schedule requires at least one window")
    return Schedule(
        enabled=enabled,
        timezone=settings.get("timezone", "UTC"),
        weekly=tuple(weekly),
        skip_dates=frozenset(skip_dates),
        extra=tuple(extra),
    )


def _weekly_active(local: datetime, windows: tuple[WeeklyWindow, ...]) -> bool:
    now_minutes = local.hour * 60 + local.minute + local.second / 60
    previous_day = (local.weekday() - 1) % 7
    for window in windows:
        start_m = window.start.hour * 60 + window.start.minute
        end_m = window.end.hour * 60 + window.end.minute
        if window.start < window.end:
            if local.weekday() in window.days and start_m <= now_minutes < end_m:
                return True
        else:
            # Started on one of the listed days before midnight, or carried over.
            if local.weekday() in window.days and now_minutes >= start_m:
                return True
            if previous_day in window.days and now_minutes < end_m:
                return True
    return False


def _extra_active(local: datetime, windows: tuple[ExtraWindow, ...]) -> bool:
    now_minutes = local.hour * 60 + local.minute + local.second / 60
    for window in windows:
        start_m = window.start.hour * 60 + window.start.minute
        end_m = window.end.hour * 60 + window.end.minute
        if window.start < window.end:
            if local.date() == window.day and start_m <= now_minutes < end_m:
                return True
        else:
            if local.date() == window.day and now_minutes >= start_m:
                return True
            if local.date() == window.day + timedelta(days=1) and now_minutes < end_m:
                return True
    return False


def schedule_allows(now_utc: datetime, schedule: Schedule) -> bool:
    """Return True when restricted work is allowed at this instant."""
    if not schedule.enabled:
        return True
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    local = now_utc.astimezone(ZoneInfo(schedule.timezone))
    if local.date() in schedule.skip_dates:
        return False
    return _weekly_active(local, schedule.weekly) or _extra_active(local, schedule.extra)
