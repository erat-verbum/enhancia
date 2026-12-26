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


async def test_priority_and_preview_bypass_schedule_while_normal_restricts_all_stages(
    env: Harness,
):
    await env.update_settings(
        schedule_enabled=True,
        timezone="UTC",
        weekly_windows=[{"days": [0], "start": "13:00", "end": "14:00"}],  # Monday, now Monday noon
    )
    real = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    subs = await env.create_pipeline("Subs", [{"worker": "subtitleconverter", "options": {}}])
    multi = await env.create_pipeline(
        "Multi",
        [
            {"worker": "subtitleconverter", "options": {}},
            {"worker": "realviformer", "options": {}},
        ],
    )
    for name in ("subs.mkv", "real.mkv", "prio-subs.mkv", "prio-real.mkv", "multi.mkv"):
        env.make_file(name)

    # Normal queue: every stage waits, including subtitle-converter.
    normal_subs = await env.add_local("subs.mkv", subs["id"], queue="normal")
    await env.wait_item(normal_subs["id"], lambda i: i["status"] == "waiting_schedule")
    normal_real = await env.add_local("real.mkv", real["id"], queue="normal")
    await env.wait_item(normal_real["id"], lambda i: i["status"] == "waiting_schedule")
    multi_item = await env.add_local("multi.mkv", multi["id"], queue="normal")
    await env.wait_item(multi_item["id"], lambda i: i["status"] == "waiting_schedule")
    assert env.workers["subtitleconverter"].active_job_id() is None
    assert env.workers["realviformer"].active_job_id() is None

    # Priority queue ignores windows for every stage.
    priority_subs = await env.add_local("prio-subs.mkv", subs["id"], queue="priority")
    subs_job = await active_job_for_item(env, "subtitleconverter", priority_subs)
    env.workers["subtitleconverter"].complete_job(subs_job)
    await env.wait_status(priority_subs["id"], "completed")
    priority_real = await env.add_local("prio-real.mkv", real["id"], queue="priority")
    real_job = await active_job_for_item(env, "realviformer", priority_real)
    env.workers["realviformer"].complete_job(real_job)
    await env.wait_status(priority_real["id"], "completed")
    assert (await env.item(normal_subs["id"]))["status"] == "waiting_schedule"

    # Moving a waiting normal item to priority makes it run immediately.
    moved = await env.client.post(
        f"/api/items/{normal_subs['id']}/move", json={"queue": "priority"}
    )
    assert moved.status_code == 200, moved.text
    moved_job = await active_job_for_item(env, "subtitleconverter", normal_subs)
    env.workers["subtitleconverter"].complete_job(moved_job)
    await env.wait_status(normal_subs["id"], "completed")

    # Window opens: the earlier waiting normal item runs first, then the multi-stage item.
    env.clock.set_datetime(utc(2026, 1, 5, 13, 0))
    normal_real_job = await active_job_for_item(env, "realviformer", normal_real)
    env.workers["realviformer"].complete_job(normal_real_job)
    await env.wait_status(normal_real["id"], "completed")
    stage0_job = await active_job_for_item(env, "subtitleconverter", multi_item)
    env.clock.set_datetime(utc(2026, 1, 5, 14, 0))
    env.workers["subtitleconverter"].complete_job(stage0_job)
    waiting_next = await env.wait_item(
        multi_item["id"],
        lambda i: i["status"] == "waiting_schedule" and i["stage_index"] == 1,
    )
    assert waiting_next["wait_reason"] == "outside time window"
    assert env.workers["realviformer"].active_job_id() is None

    # Next Monday's window: every normal stage resumes, then completes.
    env.clock.set_datetime(utc(2026, 1, 12, 13, 0))
    next_job = await active_job_for_item(env, "realviformer", multi_item)
    env.workers["realviformer"].complete_job(next_job)
    await env.wait_status(multi_item["id"], "completed")
