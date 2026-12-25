from __future__ import annotations

from datetime import datetime, timezone

import pytest

from enhancia_server.settings import default_settings, normalize_settings
from enhancia_server.timewindows import parse_schedule, schedule_allows

from .conftest import Harness
from .test_queues_preemption import active_job_for_item, wait_job_condition


def utc(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


# ------------------------------------------------------------------ pure rules


def schedule(**overrides):
    raw = default_settings()
    raw.update(overrides)
    return parse_schedule(raw)


def test_disabled_schedule_allows_everything():
    sched = schedule(schedule_enabled=False)
    assert schedule_allows(utc(2026, 1, 5, 3), sched)


def test_same_day_weekly_window():
    sched = schedule(
        schedule_enabled=True,
        weekly_windows=[{"days": [0], "start": "09:00", "end": "17:00"}],
    )
    assert not schedule_allows(utc(2026, 1, 5, 8, 59), sched)  # Monday
    assert schedule_allows(utc(2026, 1, 5, 9, 0), sched)
    assert schedule_allows(utc(2026, 1, 5, 16, 59), sched)
    assert not schedule_allows(utc(2026, 1, 5, 17, 0), sched)
    assert not schedule_allows(utc(2026, 1, 6, 12, 0), sched)  # Tuesday not selected


def test_weekly_window_crossing_midnight():
    sched = schedule(
        schedule_enabled=True,
        weekly_windows=[{"days": [0, 1, 2, 3, 4], "start": "23:00", "end": "07:00"}],
    )
    # Monday 23:30 starts Monday's window.
    assert schedule_allows(utc(2026, 1, 5, 23, 30), sched)
    # Tuesday 03:00 is carried over from Monday.
    assert schedule_allows(utc(2026, 1, 6, 3, 0), sched)
    # Monday 03:00 comes from Sunday, which is not listed.
    assert not schedule_allows(utc(2026, 1, 5, 3, 0), sched)
    # Saturday 03:00 is carried over from Friday.
    assert schedule_allows(utc(2026, 1, 10, 3, 0), sched)
    # Sunday 23:30 starts Sunday, not listed.
    assert not schedule_allows(utc(2026, 1, 11, 23, 30), sched)


def test_skip_dates_and_extra_windows():
    sched = schedule(
        schedule_enabled=True,
        weekly_windows=[{"days": [0], "start": "09:00", "end": "17:00"}],
        skip_dates=["2026-01-05"],
        extra_windows=[{"date": "2026-01-06", "start": "18:00", "end": "20:00"}],
    )
    assert not schedule_allows(utc(2026, 1, 5, 12, 0), sched)  # skipped Monday
    assert not schedule_allows(utc(2026, 1, 6, 12, 0), sched)
    assert schedule_allows(utc(2026, 1, 6, 18, 30), sched)
    assert not schedule_allows(utc(2026, 1, 6, 20, 0), sched)


def test_timezone_is_applied():
    sched = schedule(
        timezone="America/New_York",
        schedule_enabled=True,
        weekly_windows=[{"days": [0], "start": "09:00", "end": "10:00"}],
    )
    # 2026-01-05 is EST (UTC-5); 14:30 UTC = 09:30 local.
    assert schedule_allows(utc(2026, 1, 5, 14, 30), sched)
    assert not schedule_allows(utc(2026, 1, 5, 15, 30), sched)


def test_settings_validation_errors():
    with pytest.raises(ValueError):
        normalize_settings({**default_settings(), "schedule_enabled": True, "weekly_windows": []})
    with pytest.raises(ValueError, match="differ"):
        normalize_settings(
            {
                **default_settings(),
                "weekly_windows": [{"days": [0], "start": "09:00", "end": "09:00"}],
            }
        )
    with pytest.raises(ValueError, match="unknown timezone"):
        normalize_settings({**default_settings(), "timezone": "Mars/Olympus"})
    with pytest.raises(ValueError, match="worker URL"):
        normalize_settings({**default_settings(), "workers": {"realviformer": "not-a-url"}})
    with pytest.raises(ValueError, match="non-negative"):
        normalize_settings({**default_settings(), "inter_stage_delay_seconds": -1})


# ------------------------------------------------------------------ integration


async def test_restricted_stage_waits_for_window_pauses_and_resumes(env: Harness):
    await env.update_settings(
        schedule_enabled=True,
        timezone="UTC",
        weekly_windows=[{"days": [0, 1], "start": "13:00", "end": "14:00"}],
    )
    pipeline = await env.create_pipeline("Night", [{"worker": "realviformer", "options": {}}])
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    item_id = item["id"]

    waiting = await env.wait_item(item_id, lambda i: i["status"] == "waiting_schedule")
    assert waiting["wait_reason"] == "outside time window"
    assert env.workers["realviformer"].active_job_id() is None

    # Window opens: dispatch.
    env.clock.set_datetime(utc(2026, 1, 5, 13, 0))
    job_id = await active_job_for_item(env, "realviformer", item)
    await env.wait_status(item_id, "running")

    # Window closes while running: suspend requested, then worker confirms.
    env.clock.set_datetime(utc(2026, 1, 5, 14, 0))
    await wait_job_condition(
        env.workers["realviformer"], lambda j: j["id"] == job_id and j["suspend_requested"]
    )
    closing = await env.item(item_id)
    assert closing["status"] == "waiting_schedule"
    assert closing["wait_reason"] == "pausing for time window"
    env.workers["realviformer"].confirm_suspend(job_id)
    await env.wait_item(
        item_id,
        lambda i: i["status"] == "waiting_schedule" and i["stages"][0]["status"] == "suspended",
    )
    assert (await env.item(item_id))["wait_reason"] == "outside time window"
    assert env.workers["realviformer"].active_job_id() is None

    # Next day's window opens: automatic resume of the same worker job.
    env.clock.set_datetime(utc(2026, 1, 6, 13, 1))
    resumed = await env.wait_item(
        item_id,
        lambda i: i["status"] == "running" and i["stages"][0]["status"] == "running",
    )
    assert resumed["wait_reason"] is None
    env.workers["realviformer"].complete_job(job_id)
    await env.wait_status(item_id, "completed")


async def test_priority_bypass_and_unrestricted_stages_run_outside_window(env: Harness):
    await env.update_settings(
        schedule_enabled=True,
        timezone="UTC",
        weekly_windows=[{"days": [2], "start": "13:00", "end": "14:00"}],  # Tuesday, now is Monday
    )
    restricted = await env.create_pipeline("Restricted", [{"worker": "realviformer", "options": {}}])
    unrestricted = await env.create_pipeline(
        "Subs", [{"worker": "subtitleconverter", "options": {}}]
    )
    env.make_file("a.mkv")
    env.make_file("b.mkv")
    env.make_file("c.mkv")

    # Unrestricted subtitle-converter stage runs immediately outside windows.
    subs_item = await env.add_local("c.mkv", unrestricted["id"])
    subs_job = await active_job_for_item(env, "subtitleconverter", subs_item)
    env.workers["subtitleconverter"].complete_job(subs_job)
    await env.wait_status(subs_item["id"], "completed")

    # Normal restricted item waits.
    normal = await env.add_local("a.mkv", restricted["id"], queue="normal")
    await env.wait_item(normal["id"], lambda i: i["status"] == "waiting_schedule")

    # Priority restricted item waits too by default.
    priority = await env.add_local("b.mkv", restricted["id"], queue="priority")
    await env.wait_item(priority["id"], lambda i: i["status"] == "waiting_schedule")
    assert env.workers["realviformer"].active_job_id() is None

    # Enabling the bypass lets the priority item run outside the window.
    await env.update_settings(priority_bypass_windows=True)
    job_id = await active_job_for_item(env, "realviformer", priority)
    await env.wait_status(priority["id"], "running")
    assert (await env.item(normal["id"]))["status"] == "waiting_schedule"
    env.workers["realviformer"].complete_job(job_id)
    await env.wait_status(priority["id"], "completed")
    assert (await env.item(normal["id"]))["status"] == "waiting_schedule"
