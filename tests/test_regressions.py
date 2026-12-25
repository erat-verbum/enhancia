from __future__ import annotations

import asyncio
import socket
import subprocess

from .conftest import Harness
from .media_utils import make_tiny_mkv
from .test_queues_preemption import active_job_for_item


def probe_duration_start(path) -> tuple[float, float]:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=start_time,duration",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = [line for line in result.stdout.strip().splitlines() if line]
    return float(lines[0]), float(lines[1])


def frame_hash(path, timestamp: float = 0.0) -> str:
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-f",
            "framemd5",
            "-",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = [line for line in result.stdout.splitlines() if line and not line.startswith("#")]
    assert lines, "no frame hash produced"
    return lines[0].split(",")[-1].strip()


def closed_port_url() -> str:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return f"http://127.0.0.1:{port}"


async def test_malformed_schedule_entries_return_400_and_do_not_change_settings(env: Harness):
    state = await env.get_state()
    original = state["settings"]["weekly_windows"]
    response = await env.client.put(
        "/api/settings", json={**state["settings"], "weekly_windows": ["bad"]}
    )
    assert response.status_code == 400, response.text
    response = await env.client.put(
        "/api/settings", json={**state["settings"], "extra_windows": [None]}
    )
    assert response.status_code == 400, response.text
    assert (await env.get_state())["settings"]["weekly_windows"] == original


async def test_restricted_head_allows_unrestricted_item_and_does_not_preempt_running_work(
    env: Harness,
):
    await env.update_settings(
        schedule_enabled=True,
        timezone="UTC",
        weekly_windows=[{"days": [2], "start": "13:00", "end": "14:00"}],  # Tuesday; now Monday
    )
    restricted = await env.create_pipeline("Restricted", [{"worker": "realviformer", "options": {}}])
    unrestricted = await env.create_pipeline(
        "Unrestricted", [{"worker": "subtitleconverter", "options": {}}]
    )
    for name in ("restricted.mkv", "subs.mkv", "subs2.mkv", "urgent.mkv"):
        env.make_file(name)

    waiting = await env.add_local("restricted.mkv", restricted["id"], queue="normal")
    await env.wait_item(waiting["id"], lambda i: i["status"] == "waiting_schedule")
    subs = await env.add_local("subs.mkv", unrestricted["id"], queue="normal")
    subs_job = await active_job_for_item(env, "subtitleconverter", subs)
    assert (await env.item(waiting["id"]))["status"] == "waiting_schedule"
    env.workers["subtitleconverter"].complete_job(subs_job)
    await env.wait_status(subs["id"], "completed")

    # A restricted priority item must not preempt a running unrestricted normal item.
    running = await env.add_local("subs2.mkv", unrestricted["id"], queue="normal")
    running_job = await active_job_for_item(env, "subtitleconverter", running)
    priority = await env.add_local("urgent.mkv", restricted["id"], queue="priority")
    await env.wait_item(priority["id"], lambda i: i["status"] == "waiting_schedule")
    await asyncio.sleep(0.1)
    still_running = await env.item(running["id"])
    assert still_running["status"] == "running"
    assert still_running["stages"][0]["status"] == "running"
    assert env.workers["subtitleconverter"].job_by_id(running_job)["state"] == "running"
    assert env.workers["realviformer"].active_job_id() is None
    env.workers["subtitleconverter"].complete_job(running_job)
    await env.wait_status(running["id"], "completed")
    assert (await env.item(waiting["id"]))["status"] == "waiting_schedule"
    assert (await env.item(priority["id"]))["status"] == "waiting_schedule"


async def test_worker_url_change_does_not_break_active_job(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)
    await env.update_settings(workers={"realviformer": closed_port_url()})
    env.workers["realviformer"].complete_job(job_id)
    done = await env.wait_status(item["id"], "completed")
    assert done["error"] is None


async def test_ambiguous_dispatch_response_reconciles_without_duplicate_submission(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    env.workers["realviformer"].fail_next_submit_500 = True
    item = await env.add_local("film.mkv", pipeline["id"])
    running = await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running" and i["stages"][0]["worker_job_id"],
    )
    assert env.workers["realviformer"].counter == 1
    assert running["stages"][0]["started_at"] is not None
    job_id = env.workers["realviformer"].active_job_id()
    assert job_id == running["stages"][0]["worker_job_id"]
    env.workers["realviformer"].complete_job(job_id)
    await env.wait_status(item["id"], "completed")
    assert env.workers["realviformer"].counter == 1


async def test_suspend_race_with_completed_job_completes_instead_of_failing(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job = await active_job_for_item(env, "realviformer", normal)
    env.workers["realviformer"].complete_on_suspend_once = True
    urgent = await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    normal_done = await env.wait_status(normal["id"], "completed")
    assert normal_done["error"] is None
    assert env.workers["realviformer"].job_by_id(normal_job)["state"] == "completed"
    urgent_job = await active_job_for_item(env, "realviformer", urgent)
    env.workers["realviformer"].complete_job(urgent_job)
    await env.wait_status(urgent["id"], "completed")


async def test_lost_suspend_response_is_reconciled_without_failure(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job = await active_job_for_item(env, "realviformer", normal)
    env.workers["realviformer"].fail_next_suspend_after_apply = True
    urgent = await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    for _ in range(80):
        if env.workers["realviformer"].job_by_id(normal_job)["state"] == "suspended":
            break
        await asyncio.sleep(0.02)
    assert env.workers["realviformer"].job_by_id(normal_job)["state"] == "suspended"
    # Advance the fake clock past the retry backoff so reconciliation runs.
    for _ in range(40):
        env.clock.advance(1)
        if env.workers["realviformer"].active_job_id() not in (None, normal_job):
            break
        await asyncio.sleep(0.03)
    urgent_job = await active_job_for_item(env, "realviformer", urgent)
    assert urgent_job != normal_job
    assert (await env.item(normal["id"]))["status"] == "preempted"
    env.workers["realviformer"].complete_job(urgent_job)
    await env.wait_status(urgent["id"], "completed")
    resumed = await env.wait_item(
        normal["id"],
        lambda i: i["status"] == "running" and i["stages"][0]["status"] == "running",
    )
    assert resumed["error"] is None
    assert env.workers["realviformer"].active_job_id() == normal_job
    env.workers["realviformer"].complete_job(normal_job)
    await env.wait_status(normal["id"], "completed")


async def test_cancelling_active_item_blocks_next_dispatch_and_preserves_output_path(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("a.mkv")
    env.make_file("b.mkv")
    first = await env.add_local("a.mkv", pipeline["id"], queue="normal")
    job_a = await active_job_for_item(env, "realviformer", first)
    second = await env.add_local("b.mkv", pipeline["id"], queue="normal")
    await env.wait_item(second["id"], lambda i: i["status"] == "queued")
    assert (await env.client.post(f"/api/items/{first['id']}/cancel")).status_code == 200
    await env.wait_item(
        first["id"],
        lambda i: i["status"] == "cancelled" and i["stages"][0]["status"] == "cancelled",
    )
    job_b = await active_job_for_item(env, "realviformer", second)
    assert job_b != job_a
    assert env.workers["realviformer"].job_by_id(job_a)["state"] == "cancelled"
    running_b = await env.wait_status(second["id"], "running")
    assert running_b["output_relpath"] != first["output_relpath"]
    assert running_b["error"] is None
    env.workers["realviformer"].complete_job(job_b)
    await env.wait_status(second["id"], "completed")


async def test_preview_clip_extraction_is_accurate_at_nonzero_timestamp(env: Harness):
    make_tiny_mkv(
        env.library / "keyframed.mkv", duration=2.0, fps=10, gop=100, bframes=2
    )
    pipeline = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "keyframed.mkv",
            "timestamp": 0.8,
            "duration": 0.5,
            "candidates": [{"label": "A", "pipeline_id": pipeline["id"]}],
        },
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["id"]
    await env.wait_for(
        lambda s: any(
            sess["id"] == session_id and sess["clip_status"] == "ready"
            for sess in s["preview_sessions"]
        ),
        timeout=6.0,
        message="preview clip ready",
    )
    clip = env.library / ".enhancia/work/sessions" / session_id / "input.mkv"
    start, duration = probe_duration_start(clip)
    assert abs(start) < 0.11, f"clip start_time was {start}"
    assert 0.35 <= duration <= 0.7, f"clip duration was {duration}"
    assert frame_hash(clip, 0.0) == frame_hash(env.library / "keyframed.mkv", 0.8)
    assert not list(clip.parent.glob("*.tmp.mkv"))


async def test_preview_timestamp_beyond_eof_fails_clip_readably(env: Harness):
    make_tiny_mkv(env.library / "short.mkv", duration=1.0, fps=10)
    pipeline = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "short.mkv",
            "timestamp": 10.0,
            "duration": 0.5,
            "candidates": [{"label": "A", "pipeline_id": pipeline["id"]}],
        },
    )
    session_id = response.json()["id"]
    state = await env.wait_for(
        lambda s: any(
            sess["id"] == session_id and sess["clip_status"] == "failed"
            for sess in s["preview_sessions"]
        ),
        timeout=6.0,
        message="clip failed",
    )
    session = next(s for s in state["preview_sessions"] if s["id"] == session_id)
    assert "beyond the end" in (session["clip_error"] or "")
    candidates = [i for i in state["items"] if i["session_id"] == session_id]
    assert candidates and all(i["status"] == "failed" for i in candidates)
    assert not (env.library / ".enhancia/work/sessions" / session_id / "input.mkv").exists()
