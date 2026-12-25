from __future__ import annotations

import asyncio
import json
import subprocess
import threading

import pytest

from enhancia_server.paths import normalize_relpath

from .conftest import Harness
from .fake_worker import FakeWorker
from .media_utils import make_tiny_mkv
from .test_queues_preemption import active_job_for_item, wait_job_condition


async def test_reconcile_prefers_new_nonterminal_job_over_stale_terminal(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    first = await env.add_local("film.mkv", pipeline["id"])
    old_job = await active_job_for_item(env, "realviformer", first)
    assert (await env.client.post(f"/api/items/{first['id']}/cancel")).status_code == 200
    await env.wait_item(
        first["id"], lambda i: i["status"] == "cancelled" and i["can_delete"]
    )
    assert env.workers["realviformer"].job_by_id(old_job)["state"] == "cancelled"
    assert (await env.client.delete(f"/api/items/{first['id']}")).status_code == 204

    env.workers["realviformer"].fail_next_submit_500 = True
    second = await env.add_local("film.mkv", pipeline["id"])
    assert second["output_relpath"] == first["output_relpath"]
    running = await env.wait_item(
        second["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    new_job = running["stages"][0]["worker_job_id"]
    assert new_job != old_job
    assert env.workers["realviformer"].counter == 2
    assert env.workers["realviformer"].active_job_id() == new_job
    env.workers["realviformer"].complete_job(new_job)
    done = await env.wait_status(second["id"], "completed")
    assert done["error"] is None


async def test_ambiguous_dispatch_reconciles_persisted_worker_url(env: Harness):
    old = env.workers["realviformer"]
    new = FakeWorker("realviformer", env.library)
    try:
        pipeline = await env.create_pipeline()
        env.make_file("film.mkv")
        old.fail_next_submit_500 = True
        old.list_jobs_failures = 1000
        item = await env.add_local("film.mkv", pipeline["id"])
        await env.wait_item(
            item["id"], lambda i: i["stages"][0]["status"] == "reconciling"
        )
        for _ in range(40):
            if any(method == "GET" and path == "/jobs" for method, path in old.requests):
                break
            env.clock.advance(1)
            await asyncio.sleep(0.02)
        assert any(method == "GET" and path == "/jobs" for method, path in old.requests)

        await env.update_settings(workers={"realviformer": new.url})
        before_old_gets = sum(1 for r in old.requests if r == ("GET", "/jobs"))
        for _ in range(3):
            env.clock.advance(1)
            await asyncio.sleep(0.03)
        assert sum(1 for r in old.requests if r == ("GET", "/jobs")) > before_old_gets
        assert not [r for r in new.requests if r == ("GET", "/jobs") or r[0] == "POST"]
        assert new.counter == 0

        old.list_jobs_failures = 0
        for _ in range(40):
            env.clock.advance(1)
            state = await env.item(item["id"])
            if state["stages"][0]["status"] == "running":
                break
            await asyncio.sleep(0.02)
        recovered = await env.item(item["id"])
        assert recovered["stages"][0]["status"] == "running"
        job_id = recovered["stages"][0]["worker_job_id"]
        assert old.counter == 1
        assert new.counter == 0
        assert old.job_by_id(job_id)["state"] == "running"
        old.complete_job(job_id)
        await env.wait_status(item["id"], "completed")
    finally:
        new.stop()


async def test_cancel_while_dispatch_in_flight_is_not_overwritten_to_failed(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    gate = threading.Event()
    env.workers["realviformer"].submit_gate = gate
    try:
        item = await env.add_local("film.mkv", pipeline["id"])
        await env.wait_item(
            item["id"], lambda i: i["stages"][0]["status"] == "submitting"
        )
        cancelled = await env.client.post(f"/api/items/{item['id']}/cancel")
        assert cancelled.status_code == 200
        gate.set()
        final = await env.wait_item(
            item["id"], lambda i: i["status"] == "cancelled" and i["can_delete"]
        )
        assert final["error"] is None
        assert final["stages"][0]["status"] == "cancelled"
    finally:
        gate.set()


async def test_missing_resume_capability_fails_item_instead_of_looping(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job = await active_job_for_item(env, "realviformer", normal)
    urgent = await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    await wait_job_condition(
        env.workers["realviformer"],
        lambda j: j["id"] == normal_job and j["suspend_requested"],
    )
    env.workers["realviformer"].confirm_suspend(normal_job)
    urgent_job = await active_job_for_item(env, "realviformer", urgent)
    env.workers["realviformer"].resume_status_override = 405
    env.workers["realviformer"].complete_job(urgent_job)
    failed = await env.wait_item(normal["id"], lambda i: i["status"] == "failed")
    assert "resume" in (failed["error"] or "").lower()
    resume_requests = [
        r
        for r in env.workers["realviformer"].requests
        if r == ("POST", f"/jobs/{normal_job}/resume")
    ]
    assert len(resume_requests) == 1
    await asyncio.sleep(0.15)
    assert (
        len(
            [
                r
                for r in env.workers["realviformer"].requests
                if r == ("POST", f"/jobs/{normal_job}/resume")
            ]
        )
        == 1
    )


async def test_cancelling_suspended_item_does_not_block_active_item(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("a.mkv")
    env.make_file("b.mkv")
    first = await env.add_local("a.mkv", pipeline["id"], queue="normal")
    first_job = await active_job_for_item(env, "realviformer", first)
    second = await env.add_local("b.mkv", pipeline["id"], queue="priority")
    await wait_job_condition(
        env.workers["realviformer"],
        lambda j: j["id"] == first_job and j["suspend_requested"],
    )
    env.workers["realviformer"].confirm_suspend(first_job)
    second_job = await active_job_for_item(env, "realviformer", second)

    gate = threading.Event()
    env.workers["realviformer"].cancel_gate = gate
    try:
        assert (await env.client.post(f"/api/items/{first['id']}/cancel")).status_code == 200
        await env.wait_item(
            first["id"], lambda i: i["stages"][0]["status"] == "cancelling"
        )
        # The active priority item must still be polled and complete while the
        # cancelled suspended job's cancel request is still blocked.
        env.workers["realviformer"].complete_job(second_job)
        await env.wait_item(second["id"], lambda i: i["status"] == "completed")
        gate.set()
        await env.wait_item(
            first["id"],
            lambda i: i["status"] == "cancelled"
            and i["can_delete"]
            and i["stages"][0]["status"] == "cancelled",
        )
    finally:
        gate.set()


async def test_validation_rejects_nonfinite_and_malformed_inputs(env: Harness):
    json_headers = {"Content-Type": "application/json"}
    bad_delay = await env.client.put(
        "/api/settings",
        content='{"inter_stage_delay_seconds": 1e999}',
        headers=json_headers,
    )
    assert bad_delay.status_code == 400
    unknown = await env.client.put("/api/settings", json={"bogus_setting": 1})
    assert unknown.status_code == 400
    overflow = await env.client.put(
        "/api/settings", json={"inter_stage_delay_seconds": 10**400}
    )
    assert overflow.status_code == 400
    bad_port = await env.client.put(
        "/api/settings", json={"workers": {"realviformer": "http://127.0.0.1:badport"}}
    )
    assert bad_port.status_code == 400
    bad_query = await env.client.put(
        "/api/settings",
        json={"workers": {"realviformer": "http://127.0.0.1:8080?x=1"}},
    )
    assert bad_query.status_code == 400

    bad_stage = await env.client.post(
        "/api/pipelines",
        json={"name": "Bad", "stages": [{"worker": ["realviformer"], "options": {}}]},
    )
    assert bad_stage.status_code == 400

    make_tiny_mkv(env.library / "source.mkv", duration=0.5)
    pipeline = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    bad_timestamp = await env.client.post(
        "/api/previews/sessions",
        content=(
            '{"source_relpath":"source.mkv","timestamp":1e999,"duration":1,'
            f'"candidates":[{{"label":"A","pipeline_id":"{pipeline["id"]}"}}]}}'
        ),
        headers=json_headers,
    )
    assert bad_timestamp.status_code == 400
    bad_pid = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "A", "pipeline_id": ["x"]}],
        },
    )
    assert bad_pid.status_code == 400
    bad_proxy = await env.client.post(
        "/api/proxies",
        content=(
            '{"left":"source.mkv","right":"source.mkv","timestamp":1e999,"duration":1}'
        ),
        headers=json_headers,
    )
    assert bad_proxy.status_code == 400


async def test_hidden_paths_and_symlink_escapes_are_contained(env: Harness, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "victim.txt"
    victim.write_text("keep")
    (env.library / "link-out").symlink_to(outside)
    listing = (await env.client.get("/api/library")).json()
    assert all(entry["name"] != "link-out" for entry in listing["entries"])
    with pytest.raises(ValueError):
        normalize_relpath(".secret/file.mkv")
    with pytest.raises(ValueError):
        normalize_relpath(".enhancia/work/item.mkv")

    (env.library / ".enhancia").symlink_to(outside)
    engine = env.app.state.engine
    assert engine._safe_work_path(".enhancia/work") is None
    engine._cleanup_orphan_work()
    assert victim.exists()


async def test_preview_clip_extraction_preserves_subtitles(env: Harness, tmp_path):
    srt = tmp_path / "subs.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:00,900\nHello\n", encoding="utf-8")
    source = env.library / "source.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x48:rate=10:duration=1.0",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.0",
            "-i",
            str(srt),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-map",
            "2:s",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-c:s",
            "srt",
            "-shortest",
            str(source),
        ],
        check=True,
    )
    pipeline = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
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
        message="clip ready",
    )
    clip = env.library / ".enhancia/work/sessions" / session_id / "input.mkv"
    probed = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "s",
            "-show_entries",
            "stream=codec_name",
            "-of",
            "json",
            str(clip),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(probed.stdout)["streams"]
    assert any(stream["codec_name"] == "subrip" for stream in streams)


async def test_failed_and_cancelled_items_remove_partial_outputs(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("a.mkv")
    env.make_file("b.mkv")
    first = await env.add_local("a.mkv", pipeline["id"])
    first_job = await active_job_for_item(env, "realviformer", first)
    partial = env.library / first["output_relpath"]
    partial.write_bytes(b"partial")
    env.workers["realviformer"].fail_job(first_job, "boom")
    failed = await env.wait_status(first["id"], "failed")
    assert failed["error"] == "boom"
    assert not partial.exists()

    second = await env.add_local("b.mkv", pipeline["id"])
    second_job = await active_job_for_item(env, "realviformer", second)
    partial_second = env.library / second["output_relpath"]
    partial_second.write_bytes(b"partial")
    assert (await env.client.post(f"/api/items/{second['id']}/cancel")).status_code == 200
    await env.wait_item(
        second["id"],
        lambda i: i["status"] == "cancelled"
        and i["can_delete"]
        and i["stages"][0]["status"] == "cancelled",
    )
    assert env.workers["realviformer"].job_by_id(second_job)["state"] == "cancelled"
    assert not partial_second.exists()


async def test_waiting_schedule_items_can_be_reordered_and_moved(env: Harness):
    pipeline = await env.create_pipeline()
    for name in ("a.mkv", "b.mkv", "c.mkv"):
        env.make_file(name)
    await env.update_settings(
        schedule_enabled=True,
        timezone="UTC",
        weekly_windows=[{"days": [1], "start": "13:00", "end": "14:00"}],
    )
    a = await env.add_local("a.mkv", pipeline["id"])
    b = await env.add_local("b.mkv", pipeline["id"])
    c = await env.add_local("c.mkv", pipeline["id"])
    for item in (a, b, c):
        await env.wait_status(item["id"], "waiting_schedule")

    reorder = await env.client.post(
        "/api/queues/normal/reorder", json={"item_ids": [c["id"], b["id"], a["id"]]}
    )
    assert reorder.status_code == 200, reorder.text
    state = await env.get_state()
    positions = {i["id"]: i["position"] for i in state["items"]}
    assert positions[c["id"]] < positions[b["id"]] < positions[a["id"]]

    moved = await env.client.post(f"/api/items/{c['id']}/move", json={"queue": "priority"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["queue"] == "priority"
    await env.update_settings(priority_bypass_windows=True)
    job = await active_job_for_item(env, "realviformer", c)
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(c["id"], "completed")
    assert (await env.item(a["id"]))["status"] == "waiting_schedule"


async def test_can_rerun_false_when_source_is_gone(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("gone.mkv")
    item = await env.add_local("gone.mkv", pipeline["id"])
    job = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(item["id"], "completed")
    (env.library / "gone.mkv").unlink()
    state = await env.get_state()
    stored = next(i for i in state["items"] if i["id"] == item["id"])
    assert stored["can_rerun"] is False


async def test_download_completion_never_overwrites_existing_library_file(env: Harness):
    pipeline = await env.create_pipeline()
    response = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/hold/clip.mkv"},
            "pipeline_id": pipeline["id"],
        },
    )
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["source_relpath"] == "downloads/clip.mkv"
    await env.wait_item(item["id"], lambda i: i["download_progress"] >= 10)
    destination = env.library / "downloads" / "clip.mkv"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"external-file")
    state = await env.wait_for(
        lambda s: any(
            i["id"] == item["id"] and i["download_state"] == "completed"
            for i in s["items"]
        ),
        timeout=5.0,
    )
    stored = next(i for i in state["items"] if i["id"] == item["id"])
    assert stored["source_relpath"] != "downloads/clip.mkv"
    assert destination.read_bytes() == b"external-file"
    new_source = env.library / stored["source_relpath"]
    assert new_source.read_bytes() == b"fake-download"
    assert stored["label"] == new_source.name
    await env.client.post(f"/api/items/{item['id']}/cancel")
    await env.wait_item(
        item["id"], lambda i: i["status"] == "cancelled" and i["can_delete"]
    )


async def test_missing_suspend_endpoint_cancels_job_and_reports_error(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job = await active_job_for_item(env, "realviformer", normal)
    env.workers["realviformer"].suspend_status_override = 404
    urgent = await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    failed = await env.wait_item(normal["id"], lambda i: i["status"] == "failed")
    assert "suspend" in (failed["error"] or "").lower()
    assert env.workers["realviformer"].job_by_id(normal_job)["state"] == "cancelled"
    urgent_job = await active_job_for_item(env, "realviformer", urgent)
    env.workers["realviformer"].complete_job(urgent_job)
    await env.wait_status(urgent["id"], "completed")


async def test_cancelling_active_item_blocks_dispatch_until_confirmation(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("a.mkv")
    env.make_file("b.mkv")
    first = await env.add_local("a.mkv", pipeline["id"])
    first_job = await active_job_for_item(env, "realviformer", first)
    second = await env.add_local("b.mkv", pipeline["id"])
    gate = threading.Event()
    env.workers["realviformer"].cancel_gate = gate
    try:
        assert (await env.client.post(f"/api/items/{first['id']}/cancel")).status_code == 200
        await env.wait_item(
            first["id"], lambda i: i["stages"][0]["status"] == "cancelling"
        )
        await asyncio.sleep(0.15)
        assert env.workers["realviformer"].active_job_id() == first_job
        assert env.workers["realviformer"].counter == 1
        assert (await env.item(second["id"]))["status"] == "queued"
        gate.set()
        await env.wait_item(
            first["id"],
            lambda i: i["status"] == "cancelled"
            and i["can_delete"]
            and i["stages"][0]["status"] == "cancelled",
        )
        second_job = await active_job_for_item(env, "realviformer", second)
        assert second_job != first_job
        env.workers["realviformer"].complete_job(second_job)
        await env.wait_status(second["id"], "completed")
    finally:
        gate.set()


async def test_malformed_poll_response_retries_instead_of_failing(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].malformed_get_job_once = True
    for _ in range(100):
        state = await env.item(item["id"])
        if state["stages"][0]["worker_offline"]:
            break
        env.clock.advance(1)
        await asyncio.sleep(0.02)
    assert state["status"] == "running"
    assert state["stages"][0]["worker_offline"] is True
    env.clock.advance(5)
    env.workers["realviformer"].complete_job(job_id)
    for _ in range(100):
        state = await env.item(item["id"])
        if state["status"] == "completed":
            break
        env.clock.advance(1)
        await asyncio.sleep(0.02)
    assert state["status"] == "completed"
    assert state["error"] is None


async def test_malformed_accepted_submit_record_reconciles_without_duplicate(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    env.workers["realviformer"].malformed_submit_once = True
    item = await env.add_local("film.mkv", pipeline["id"])
    running = await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    job_id = running["stages"][0]["worker_job_id"]
    assert env.workers["realviformer"].counter == 1
    assert env.workers["realviformer"].active_job_id() == job_id
    env.workers["realviformer"].complete_job(job_id)
    done = await env.wait_status(item["id"], "completed")
    assert done["error"] is None


async def test_submit_429_retries_after_empty_reconcile_grace(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    worker = env.workers["realviformer"]
    worker.submit_status_once = 429
    item = await env.add_local("film.mkv", pipeline["id"])
    running = await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    assert worker.counter == 1
    get_jobs = sum(1 for request in worker.requests if request == ("GET", "/jobs"))
    assert get_jobs >= 5
    job_id = running["stages"][0]["worker_job_id"]
    worker.complete_job(job_id)
    done = await env.wait_status(item["id"], "completed")
    assert done["error"] is None


async def test_immediate_suspend_record_releases_slot_and_updates_state(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    worker = env.workers["realviformer"]
    worker.suspend_immediate = True
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job = await active_job_for_item(env, "realviformer", normal)
    urgent = await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    await env.wait_item(
        normal["id"],
        lambda i: i["status"] == "preempted"
        and i["stages"][0]["status"] == "suspended",
    )
    assert worker.job_by_id(normal_job)["state"] == "suspended"
    urgent_job = await active_job_for_item(env, "realviformer", urgent)
    worker.complete_job(urgent_job)
    await env.wait_status(urgent["id"], "completed")
    resumed = await env.wait_item(
        normal["id"],
        lambda i: i["status"] == "running"
        and i["stages"][0]["status"] == "running",
    )
    assert resumed["stages"][0]["worker_job_id"] == normal_job
    worker.complete_job(normal_job)
    await env.wait_status(normal["id"], "completed")


async def test_repeated_running_poll_while_suspending_reissues_suspend(env: Harness):
    pipeline = await env.create_pipeline()
    env.make_file("normal.mkv")
    env.make_file("urgent.mkv")
    worker = env.workers["realviformer"]
    normal = await env.add_local("normal.mkv", pipeline["id"], queue="normal")
    normal_job = await active_job_for_item(env, "realviformer", normal)
    await env.add_local("urgent.mkv", pipeline["id"], queue="priority")
    await wait_job_condition(
        worker, lambda j: j["id"] == normal_job and j["suspend_requested"]
    )
    suspend_path = ("POST", f"/jobs/{normal_job}/suspend")
    for _ in range(120):
        if sum(1 for request in worker.requests if request == suspend_path) >= 2:
            break
        await asyncio.sleep(0.025)
    assert sum(1 for request in worker.requests if request == suspend_path) >= 2
    state = await env.item(normal["id"])
    assert state["status"] == "preempted"
    worker.confirm_suspend(normal_job)
    # Let the priority item dispatch, then finish it and verify normal resumes.
    urgent_job = None
    for _ in range(100):
        active = worker.active_job_id()
        if active and active != normal_job:
            urgent_job = active
            break
        await asyncio.sleep(0.02)
    assert urgent_job
    worker.complete_job(urgent_job)
    await env.wait_item(
        normal["id"],
        lambda i: i["status"] == "running"
        and i["stages"][0]["status"] == "running",
    )
    worker.complete_job(normal_job)
    await env.wait_status(normal["id"], "completed")


async def test_proxy_cache_prunes_and_invalidates_replaced_file(env: Harness, monkeypatch):
    import os

    import enhancia_server.proxies as proxies_module

    monkeypatch.setattr(proxies_module, "MAX_CACHE_FILES", 1)
    make_tiny_mkv(env.library / "left.mkv", duration=1.0, fps=10, source="testsrc")
    make_tiny_mkv(env.library / "right.mkv", duration=1.0, fps=10, source="smptebars")
    payload = {"left": "left.mkv", "right": "right.mkv", "duration": 0.3, "audio": "none"}
    first = await env.client.post("/api/proxies", json={**payload, "timestamp": 0})
    assert first.status_code == 200, first.text
    first_id = first.json()["id"]
    cache = env.state_dir / "proxy_cache"
    assert (cache / f"{first_id}.mp4").is_file()
    second = await env.client.post("/api/proxies", json={**payload, "timestamp": 0.2})
    assert second.status_code == 200, second.text
    second_id = second.json()["id"]
    assert second_id != first_id
    assert not (cache / f"{first_id}.mp4").exists()
    assert not (cache / f"{first_id}.json").exists()
    assert (await env.client.get(f"/api/proxies/{first_id}")).status_code == 404
    assert (cache / f"{second_id}.mp4").is_file()

    right = env.library / "right.mkv"
    stat = right.stat()
    replacement = env.library / "right.tmp.mkv"
    replacement.write_bytes(right.read_bytes())
    os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    os.replace(replacement, right)
    third = await env.client.post("/api/proxies", json={**payload, "timestamp": 0.2})
    assert third.status_code == 200, third.text
    assert third.json()["id"] != second_id


async def test_yt_dlp_long_line_terminates_child_process(tmp_path, monkeypatch):
    import os

    from enhancia_server.config import Config
    from enhancia_server.media import MediaTools

    script = tmp_path / "bad_ytdlp.py"
    pidfile = tmp_path / "child.pid"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, time\n"
        "open(os.environ['PIDFILE'], 'w').write(str(os.getpid()))\n"
        "sys.stdout.write('x' * 2_000_000)\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("PIDFILE", str(pidfile))
    media = MediaTools(
        Config(library_dir=tmp_path / "library", state_dir=tmp_path / "state", yt_dlp=str(script))
    )
    with pytest.raises(Exception):
        await asyncio.wait_for(
            media.download("https://example.com/x", tmp_path / "out.mkv"), timeout=5
        )
    pid = int(pidfile.read_text())
    try:
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            await asyncio.sleep(0.02)
        else:
            pytest.fail("yt-dlp child process was not terminated")
    finally:
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass


async def test_ffmpeg_timeout_terminates_subprocess(tmp_path, monkeypatch):
    import enhancia_server.media as media_module
    from enhancia_server.config import Config
    from enhancia_server.media import MediaError, MediaTools

    monkeypatch.setattr(media_module, "FFMPEG_TIMEOUT", 0.1)
    media = MediaTools(Config(library_dir=tmp_path / "library", state_dir=tmp_path / "state"))
    with pytest.raises(MediaError, match="timed out"):
        await media._ffmpeg(
            [
                "-f",
                "lavfi",
                "-i",
                "testsrc=duration=60:size=1280x720:rate=30",
                "-f",
                "null",
                "-",
            ]
        )


async def test_worker_control_timeout_has_no_read_deadline():
    import httpx

    from enhancia_server.workers import WorkerClient

    http = httpx.AsyncClient()
    try:
        client = WorkerClient(http, 2.0)
        assert client.control_timeout.connect == 2.0
        assert client.control_timeout.read is None
    finally:
        await http.aclose()
