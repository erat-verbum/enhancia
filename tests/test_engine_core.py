from __future__ import annotations

import asyncio
import json

import pytest

from enhancia_server.workerspec import validate_options

# ------------------------------------------------------------------ schemas & pipelines


def test_builtin_option_schemas_apply_defaults_and_reject_bad_options():
    assert validate_options("realviformer", {}) == {
        "mode": "4x-3x",
        "grain_preset": "Classic35",
        "input_pixels": "native",
    }
    with pytest.raises(ValueError, match="required"):
        validate_options("flashvsrplus", {})
    assert validate_options("flashvsrplus", {"mode": "2x"}) == {
        "mode": "2x",
        "grain_preset": "Classic35",
        "input_pixels": "native",
    }
    assert validate_options("realviformer", {"grain_preset": "none"})["grain_preset"] == "None"
    assert validate_options("flashvsrplus", {"mode": "2x", "grain_preset": None})["grain_preset"] == "None"
    with pytest.raises(ValueError, match="grain_preset"):
        validate_options("realviformer", {"grain_preset": "Bogus"})
    assert "langs" not in validate_options("subtitleconverter", {"langs": []})
    assert "tracks" not in validate_options("subtitleconverter", {"tracks": []})
    with pytest.raises(ValueError, match="unknown option"):
        validate_options("realviformer", {"bogus": 1})
    with pytest.raises(ValueError, match="must be one of"):
        validate_options("realviformer", {"mode": "8x"})
    with pytest.raises(ValueError, match="no_mux"):
        validate_options("subtitleconverter", {"no_mux": True})
    assert validate_options("subtitleconverter", {})["workers"] == 8


async def test_pipeline_crud_validation_snapshot_and_live_edit_isolation(env):
    response = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "DVD Upscale",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert response.status_code == 201
    pipeline = response.json()
    assert pipeline["slug"] == "dvd-upscale"
    assert "window_restricted" not in pipeline["stages"][0]
    assert pipeline["stages"][0]["options"]["mode"] == "4x-3x"

    # Technical names are unique case-insensitively; display names are optional.
    duplicate = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "dvd upscale",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert duplicate.status_code == 409

    # Validation errors return 400.
    bad = await env.client.post(
        "/api/pipelines", json={"technical_name": "Bad", "stages": []}
    )
    assert bad.status_code == 400
    bad_worker = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Bad",
            "stages": [{"worker": "flashvsrplus", "options": {}}],
        },
    )
    assert bad_worker.status_code == 400
    assert "required" in bad_worker.json()["detail"]

    # Renaming does not change the slug; stages can be edited.
    updated = await env.client.put(
        f"/api/pipelines/{pipeline['id']}",
        json={
            "technical_name": "Renamed",
            "display_name": "DVD Upscale",
            "stages": [
                {"worker": "subtitleconverter", "options": {}, "window_restricted": True}
            ],
        },
    )
    assert updated.status_code == 200
    assert updated.json()["slug"] == "dvd-upscale"
    assert updated.json()["technical_name"] == "Renamed"
    assert updated.json()["display_name"] == "DVD Upscale"
    assert "window_restricted" not in updated.json()["stages"][0]
    state = await env.get_state()
    assert "default_window_restricted" not in state["workers"][0]["schema"]

    # Snapshot isolation: item added before the edit keeps old snapshot, later item gets new one.
    env.make_file("movie.mkv")
    first = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Original",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    pipe = first.json()
    item1 = await env.add_local("movie.mkv", pipe["id"])
    await env.client.put(
        f"/api/pipelines/{pipe['id']}",
        json={"stages": [{"worker": "subtitleconverter", "options": {}}]},
    )
    item2 = await env.add_local("movie.mkv", pipe["id"])
    s1 = await env.wait_status(item1["id"], "running")
    s2 = await env.wait_status(item2["id"], "queued")
    assert s1["pipeline_snapshot"]["stages"][0]["worker"] == "realviformer"
    assert s2["pipeline_snapshot"]["stages"][0]["worker"] == "subtitleconverter"
    # Different output names due to collision handling.
    assert s1["output_relpath"] != s2["output_relpath"]
    assert s1["output_relpath"] == "outputs/original/movie - Enhanced (Original).mkv"
    assert s2["output_relpath"] == "outputs/original/movie - Enhanced (Original) (2).mkv"

    # Deleting a template leaves snapshots intact.
    await env.client.delete(f"/api/pipelines/{pipe['id']}")
    assert (await env.client.delete(f"/api/pipelines/{pipe['id']}")).status_code == 404


async def test_legacy_window_flags_and_priority_bypass_setting_are_stripped(env):
    pipeline = await env.create_pipeline("Legacy")
    env.make_file("legacy.mkv")
    item = await env.add_local("legacy.mkv", pipeline["id"])
    db = env.app.state.db
    stages = json.loads(db.fetchone("SELECT stages FROM pipelines WHERE id = ?", (pipeline["id"],))["stages"])
    stages[0]["window_restricted"] = True
    db.execute(
        "UPDATE pipelines SET stages = ? WHERE id = ?",
        (json.dumps(stages), pipeline["id"]),
    )
    snapshot = json.loads(
        db.fetchone("SELECT pipeline_snapshot FROM items WHERE id = ?", (item["id"],))[
            "pipeline_snapshot"
        ]
    )
    snapshot["stages"][0]["window_restricted"] = False
    db.execute(
        "UPDATE items SET pipeline_snapshot = ? WHERE id = ?",
        (json.dumps(snapshot), item["id"]),
    )
    stored_settings = json.loads(
        db.fetchone("SELECT value FROM settings WHERE key = 'app'")["value"]
    )
    stored_settings["priority_bypass_windows"] = True
    db.execute(
        "UPDATE settings SET value = ? WHERE key = 'app'", (json.dumps(stored_settings),)
    )

    state = await env.get_state()
    assert "priority_bypass_windows" not in state["settings"]
    stored_pipeline = next(p for p in state["pipelines"] if p["id"] == pipeline["id"])
    assert "window_restricted" not in stored_pipeline["stages"][0]
    stored_item = next(i for i in state["items"] if i["id"] == item["id"])
    assert "window_restricted" not in stored_item["pipeline_snapshot"]["stages"][0]
    assert "window_restricted" not in stored_item["stages"][0]


async def test_output_naming_and_editing_before_start(env):
    pipeline = await env.create_pipeline("My Pipe")
    env.make_file("folder/Input Film.mkv")
    item = await env.add_local("folder/Input Film.mkv", pipeline["id"], queue="normal")
    assert item["output_relpath"] == "outputs/my-pipe/Input Film - Enhanced (My Pipe).mkv"
    assert (env.library / "outputs" / "my-pipe").is_dir()

    # Explicit output name works and collision is rejected.
    item2 = await env.add_local("folder/Input Film.mkv", pipeline["id"], output_name="custom.mkv")
    assert item2["output_relpath"] == "outputs/my-pipe/custom.mkv"
    conflict = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "local", "path": "folder/Input Film.mkv"},
            "pipeline_id": pipeline["id"],
            "output_name": "custom.mkv",
        },
    )
    assert conflict.status_code == 409

    # item1 has already started; item2 stays queued and can still be edited.
    await env.wait_status(item["id"], "running")
    other = await env.create_pipeline(
        "Other",
        [{"worker": "flashvsrplus", "options": {"mode": "4x"}}],
    )
    edited = await env.client.patch(
        f"/api/items/{item2['id']}",
        json={
            "pipeline_id": other["id"],
            "stages": [{"worker": "flashvsrplus", "options": {"mode": "2x"}}],
            "output_name": "renamed.mkv",
        },
    )
    assert edited.status_code == 200, edited.text
    state_item = await env.item(item2["id"])
    assert state_item["pipeline_slug"] == "other"
    assert state_item["output_relpath"] == "outputs/other/renamed.mkv"
    assert state_item["pipeline_snapshot"]["stages"][0]["options"]["mode"] == "2x"
    assert "window_restricted" not in state_item["pipeline_snapshot"]["stages"][0]

    # Once the first stage has started, editing is rejected.
    locked = await env.client.patch(f"/api/items/{item['id']}", json={"output_name": "nope.mkv"})
    assert locked.status_code == 409


# ------------------------------------------------------------------ execution & chaining


async def test_multistage_pipeline_chains_paths_and_cleans_work(env):
    pipeline = await env.create_pipeline(
        "Chain",
        [
            {"worker": "subtitleconverter", "options": {}},
            {"worker": "flashvsrplus", "options": {"mode": "4x"}},
            {"worker": "realviformer", "options": {"mode": "4x-2x"}},
        ],
    )
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    item_id = item["id"]

    # Stage 0: subtitleconverter.
    await env.wait_status(item_id, "running")
    sub_worker = env.workers["subtitleconverter"]
    for _ in range(200):
        if sub_worker.active_job_id():
            break
        await asyncio.sleep(0.01)
    sub_job_id = sub_worker.active_job_id()
    assert sub_job_id
    sub_job = sub_worker.job_by_id(sub_job_id)
    assert sub_job["parameters"]["input"] == "/input/film.mkv"
    assert sub_job["parameters"]["output"] == f"/output/.enhancia/work/{item_id}/stage-0.mkv"
    assert sub_job["parameters"]["options"]["workers"] == 8
    sub_worker.set_progress(sub_job_id, 40, 12)
    await env.wait_item(item_id, lambda i: i["percent"] >= 13.0)
    sub_worker.complete_job(sub_job_id)

    # Stage 1: flashvsrplus, after cooldown (0 in tests).
    await env.wait_item(
        item_id, lambda i: i["stage_index"] == 1 and i["stages"][1]["status"] in ("submitting", "running")
    )
    flash_worker = env.workers["flashvsrplus"]
    for _ in range(200):
        if flash_worker.active_job_id():
            break
        await asyncio.sleep(0.01)
    flash_job = flash_worker.job_by_id(flash_worker.active_job_id() or "")
    assert flash_job["parameters"]["input"] == f"/input/.enhancia/work/{item_id}/stage-0.mkv"
    assert flash_job["parameters"]["output"] == f"/output/.enhancia/work/{item_id}/stage-1.mkv"
    assert flash_job["parameters"]["options"]["mode"] == "4x"
    flash_worker.complete_job(flash_job["id"])

    # Stage 2 is final: writes directly to the final output path.
    await env.wait_item(item_id, lambda i: i["stage_index"] == 2)
    real_worker = env.workers["realviformer"]
    for _ in range(200):
        if real_worker.active_job_id():
            break
        await asyncio.sleep(0.01)
    real_job = real_worker.job_by_id(real_worker.active_job_id() or "")
    assert real_job["parameters"]["input"] == f"/input/.enhancia/work/{item_id}/stage-1.mkv"
    assert real_job["parameters"]["output"] == "/output/outputs/chain/film - Enhanced (Chain).mkv"
    real_worker.complete_job(real_job["id"])

    done = await env.wait_status(item_id, "completed")
    assert done["percent"] == 100.0
    assert all(stage["status"] == "completed" for stage in done["stages"])
    assert not (env.library / ".enhancia" / "work" / item_id).exists()
    assert done["wait_reason"] is None


async def test_inter_stage_cooldown_waits_before_next_dispatch(env):
    pipeline = await env.create_pipeline(
        "Cool",
        [
            {"worker": "realviformer", "options": {}},
            {"worker": "flashvsrplus", "options": {"mode": "2x"}},
        ],
    )
    await env.update_settings(inter_stage_delay_seconds=10)
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    await env.wait_status(item["id"], "running")
    worker = env.workers["realviformer"]
    for _ in range(200):
        if worker.active_job_id():
            break
        await asyncio.sleep(0.01)
    worker.complete_job(worker.active_job_id() or "")
    await env.wait_item(item["id"], lambda i: i["stage_index"] == 1)
    await asyncio.sleep(0.1)
    state_item = await env.item(item["id"])
    assert state_item["status"] == "running"
    assert state_item["wait_reason"] == "inter-stage delay"
    assert env.workers["flashvsrplus"].active_job_id() is None
    env.clock.advance(10.1)
    await env.wait_item(item["id"], lambda i: i["stages"][1]["status"] == "running")
    assert env.workers["flashvsrplus"].active_job_id() is not None


async def test_stage_failure_stops_pipeline_and_cleans_up(env):
    pipeline = await env.create_pipeline(
        "Fail",
        [
            {"worker": "realviformer", "options": {}},
            {"worker": "flashvsrplus", "options": {"mode": "2x"}},
        ],
    )
    env.make_file("film.mkv")
    item = await env.add_local("film.mkv", pipeline["id"])
    await env.wait_status(item["id"], "running")
    worker = env.workers["realviformer"]
    for _ in range(200):
        if worker.active_job_id():
            break
        await asyncio.sleep(0.01)
    worker.fail_job(worker.active_job_id() or "", "bad video stream")
    failed = await env.wait_status(item["id"], "failed")
    assert failed["error"] == "bad video stream"
    assert failed["stages"][0]["status"] == "failed"
    assert failed["stages"][1]["status"] == "pending"
    assert env.workers["flashvsrplus"].active_job_id() is None
    assert not (env.library / ".enhancia" / "work" / item["id"]).exists()


async def test_worker_offline_retries_indefinitely_then_succeeds(env):
    pipeline = await env.create_pipeline()
    env.make_file("film.mkv")
    # Point realviformer at a closed local port.
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    bad_port = sock.getsockname()[1]
    sock.close()
    await env.update_settings(workers={"realviformer": f"http://127.0.0.1:{bad_port}"})
    item = await env.add_local("film.mkv", pipeline["id"])
    await env.wait_item(item["id"], lambda i: i["wait_reason"] == "worker offline, retrying")
    # Advance well past any reasonable timeout; it must still be retrying, not failed.
    for _ in range(8):
        env.clock.advance(10)
        await asyncio.sleep(0.03)
    still = await env.item(item["id"])
    assert still["status"] == "running"
    assert still["wait_reason"] == "worker offline, retrying"

    # Bring the real worker back.
    await env.update_settings(workers={"realviformer": env.workers["realviformer"].url})
    env.clock.advance(60)
    for _ in range(300):
        if env.workers["realviformer"].active_job_id():
            break
        await asyncio.sleep(0.01)
    job_id = env.workers["realviformer"].active_job_id()
    assert job_id
    env.workers["realviformer"].complete_job(job_id)
    done = await env.wait_status(item["id"], "completed")
    assert done["error"] is None


# ------------------------------------------------------------------ URL downloads


async def test_url_download_succeeds_then_runs_full_item(env):
    pipeline = await env.create_pipeline()
    response = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/videos/funny_cat.mp4"},
            "pipeline_id": pipeline["id"],
        },
    )
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["status"] == "downloading"
    assert item["source_relpath"] == "downloads/funny-cat.mkv"
    assert item["output_relpath"] == "outputs/test/funny-cat - Enhanced (Test).mkv"

    # It downloads at any time (no schedule), then enters the queue and runs.
    await env.wait_status(item["id"], "running")
    assert (env.library / "downloads" / "funny-cat.mkv").read_bytes() == b"fake-download"
    state = await env.get_state()
    assert next(i for i in state["items"] if i["id"] == item["id"])["download_state"] == "completed"


async def test_url_download_failure_is_readable(env):
    pipeline = await env.create_pipeline()
    response = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/fail.mkv"},
            "pipeline_id": pipeline["id"],
        },
    )
    item = response.json()
    failed = await env.wait_status(item["id"], "failed")
    assert "simulated download failure" in failed["error"]
    assert failed["download_state"] == "failed"
    assert not (env.library / "downloads" / "fail.mkv").exists()
    assert not (env.library / ".enhancia" / "work" / "downloads" / item["id"]).exists()


async def test_url_download_pause_and_cancel(env):
    pipeline = await env.create_pipeline()
    response = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/slow-video.mkv"},
            "pipeline_id": pipeline["id"],
        },
    )
    item = response.json()
    item_id = item["id"]
    downloading = await env.wait_item(item_id, lambda i: i["download_progress"] > 0)
    assert downloading["percent"] == downloading["download_progress"]
    paused = await env.client.post(f"/api/items/{item_id}/pause")
    assert paused.status_code == 200
    await env.wait_item(item_id, lambda i: i["wait_reason"] == "download paused")
    progress_at_pause = (await env.item(item_id))["download_progress"]
    await asyncio.sleep(0.15)
    assert (await env.item(item_id))["download_progress"] <= progress_at_pause + 1

    resumed = await env.client.post(f"/api/items/{item_id}/resume")
    assert resumed.status_code == 200
    await env.wait_item(item_id, lambda i: i["wait_reason"] == "downloading")

    cancelled = await env.client.post(f"/api/items/{item_id}/cancel")
    assert cancelled.status_code == 200
    await env.wait_status(item_id, "cancelled")
    await asyncio.sleep(0.1)
    assert not (env.library / "downloads" / "slow-video.mkv").exists()
    assert not (env.library / ".enhancia" / "work" / "downloads" / item_id).exists()
    # Cancelled item can be deleted from history.
    deleted = await env.client.delete(f"/api/items/{item_id}")
    assert deleted.status_code == 204
