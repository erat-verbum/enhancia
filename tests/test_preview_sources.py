from __future__ import annotations

import asyncio

from .conftest import Harness
from .media_utils import make_tiny_mkv
from .test_queues_preemption import active_job_for_item


async def test_library_upload_and_preview_session_from_upload(env: Harness):
    seed = env.library / "seed.mkv"
    make_tiny_mkv(seed, duration=1.0)
    uploaded = await env.client.post(
        "/api/library/uploads",
        params={"filename": "Client Clip.mkv"},
        content=seed.read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 201, uploaded.text
    relpath = uploaded.json()["relpath"]
    assert relpath == "uploads/Client Clip.mkv"
    assert (env.library / relpath).read_bytes() == seed.read_bytes()

    duplicate = await env.client.post(
        "/api/library/uploads",
        params={"filename": "Client Clip.mkv"},
        content=seed.read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert duplicate.status_code == 201, duplicate.text
    assert duplicate.json()["relpath"] == "uploads/Client Clip (2).mkv"

    bad = await env.client.post(
        "/api/library/uploads",
        params={"filename": "notes.txt"},
        content=b"data",
    )
    assert bad.status_code == 400
    empty = await env.client.post(
        "/api/library/uploads",
        params={"filename": "empty.mkv"},
        content=b"",
    )
    assert empty.status_code == 400

    pipeline = await env.create_pipeline("Preview Upload")
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": relpath,
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert response.status_code == 201, response.text
    session = response.json()
    assert session["source_url"] is None
    state = await env.wait_for(
        lambda s: any(
            entry["id"] == session["id"] and entry["clip_status"] == "ready"
            for entry in s["preview_sessions"]
        ),
        message="uploaded preview clip ready",
    )
    item = next(i for i in state["items"] if i["session_id"] == session["id"])
    job = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(item["id"], "completed")


async def test_preview_url_downloads_source_then_extracts_clip(env: Harness):
    seed = env.library / "seed.mkv"
    make_tiny_mkv(seed, duration=1.0)
    pipeline = await env.create_pipeline("Preview URL")
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_url": "https://example.com/real-video.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert response.status_code == 201, response.text
    session = response.json()
    assert session["source_url"] == "https://example.com/real-video.mkv"
    assert session["source_relpath"] == "downloads/real-video.mkv"
    assert session["clip_status"] == "download_pending"

    state = await env.wait_for(
        lambda s: any(
            entry["id"] == session["id"] and entry["clip_status"] == "ready"
            for entry in s["preview_sessions"]
        ),
        message="URL preview clip ready",
    )
    saved = next(entry for entry in state["preview_sessions"] if entry["id"] == session["id"])
    assert saved["download_progress"] == 100.0
    assert (env.library / "downloads" / "real-video.mkv").read_bytes() == seed.read_bytes()
    item = next(i for i in state["items"] if i["session_id"] == session["id"])
    job = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(item["id"], "completed")


async def test_preview_url_download_failure_fails_session_and_candidates(env: Harness):
    pipeline = await env.create_pipeline("Preview URL fail")
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_url": "https://example.com/fail-video.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert response.status_code == 201, response.text
    session = response.json()
    state = await env.wait_for(
        lambda s: any(
            entry["id"] == session["id"] and entry["clip_status"] == "failed"
            for entry in s["preview_sessions"]
        ),
        message="URL preview download failed",
    )
    failed = next(entry for entry in state["preview_sessions"] if entry["id"] == session["id"])
    assert "simulated download failure" in (failed["clip_error"] or "")
    assert not (env.library / "downloads" / "fail-video.mkv").exists()
    item = next(i for i in state["items"] if i["session_id"] == session["id"])
    assert item["status"] == "failed"
    assert "source download failed" in (item["error"] or "")
    staging = env.library / ".enhancia" / "work" / "sessions" / session["id"]
    assert not staging.exists() or not any(staging.iterdir())


async def test_preview_session_delete_cancels_inflight_download(env: Harness):
    pipeline = await env.create_pipeline("Preview URL delete")
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_url": "https://example.com/hold-real-video.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert response.status_code == 201, response.text
    session = response.json()
    await env.wait_for(
        lambda s: any(
            entry["id"] == session["id"] and entry["clip_status"] == "downloading"
            for entry in s["preview_sessions"]
        ),
        message="URL preview downloading",
    )
    deleted = await env.client.delete(f"/api/previews/sessions/{session['id']}")
    assert deleted.status_code == 204, deleted.text
    for _ in range(100):
        if not (env.library / ".enhancia" / "work" / "sessions" / session["id"]).exists():
            break
        await asyncio.sleep(0.02)
    assert not (env.library / ".enhancia" / "work" / "sessions" / session["id"]).exists()
    assert not (env.library / "downloads" / "hold-real-video.mkv").exists()
    state = await env.get_state()
    assert not state["preview_sessions"]
    assert not state["items"]


async def test_preview_source_validation_rejects_bad_or_ambiguous_sources(env: Harness):
    make_tiny_mkv(env.library / "seed.mkv", duration=1.0)
    pipeline = await env.create_pipeline("Preview Validate")
    base = {
        "timestamp": 0,
        "duration": 1,
        "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
    }
    both = await env.client.post(
        "/api/previews/sessions",
        json={**base, "source_relpath": "seed.mkv", "source_url": "https://example.com/x.mkv"},
    )
    assert both.status_code == 400
    bad_url = await env.client.post(
        "/api/previews/sessions", json={**base, "source_url": "ftp://example.com/x.mkv"}
    )
    assert bad_url.status_code == 400
