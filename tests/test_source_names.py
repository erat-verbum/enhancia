from __future__ import annotations

from .conftest import Harness
from .media_utils import make_tiny_mkv
from .test_queues_preemption import active_job_for_item


async def test_upload_item_accepts_custom_source_name_and_collision_suffix(env: Harness):
    pipeline = await env.create_pipeline("Named Upload")
    first = await env.client.post(
        "/api/items/upload",
        params={
            "filename": "camera-original.mkv",
            "source_name": "My Upload.mkv",
            "pipeline_id": pipeline["id"],
        },
        content=b"upload-bytes",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert first.status_code == 201, first.text
    item = first.json()
    assert item["source_relpath"] == "uploads/My Upload.mkv"
    assert item["label"] == "My Upload.mkv"
    assert item["output_relpath"] == "outputs/named-upload/My Upload - Enhanced (Named Upload).mkv"
    assert (env.library / "uploads" / "My Upload.mkv").read_bytes() == b"upload-bytes"
    assert not (env.library / "uploads" / "camera-original.mkv").exists()

    second = await env.client.post(
        "/api/items/upload",
        params={
            "filename": "camera-original.mkv",
            "source_name": "My Upload.mkv",
            "pipeline_id": pipeline["id"],
        },
        content=b"second-bytes",
    )
    assert second.status_code == 201, second.text
    assert second.json()["source_relpath"] == "uploads/My Upload (2).mkv"

    for bad in ("notes.txt", "../escape.mkv", ".hidden.mkv", "folder/name.mkv"):
        rejected = await env.client.post(
            "/api/items/upload",
            params={
                "filename": "camera-original.mkv",
                "source_name": bad,
                "pipeline_id": pipeline["id"],
            },
            content=b"bad",
        )
        assert rejected.status_code == 400, bad
    assert not (env.library / "uploads" / "notes.txt").exists()


async def test_url_item_accepts_custom_source_name(env: Harness):
    pipeline = await env.create_pipeline("Named URL")
    response = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/original.mkv"},
            "pipeline_id": pipeline["id"],
            "source_name": "My URL Clip.mkv",
        },
    )
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["source_relpath"] == "downloads/My URL Clip.mkv"
    assert item["label"] == "My URL Clip.mkv"
    assert item["output_relpath"] == "outputs/named-url/My URL Clip - Enhanced (Named URL).mkv"
    job = await active_job_for_item(env, "realviformer", item)
    assert (env.library / "downloads" / "My URL Clip.mkv").read_bytes() == b"fake-download"
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(item["id"], "completed")

    second = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/other.mkv"},
            "pipeline_id": pipeline["id"],
            "source_name": "My URL Clip.mkv",
        },
    )
    assert second.status_code == 201, second.text
    assert second.json()["source_relpath"] == "downloads/My URL Clip (2).mkv"

    bad = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/x.mkv"},
            "pipeline_id": pipeline["id"],
            "source_name": "not-video.txt",
        },
    )
    assert bad.status_code == 400
    env.make_file("local.mkv")
    local_bad = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "local", "path": "local.mkv"},
            "pipeline_id": pipeline["id"],
            "source_name": "ignored.mkv",
        },
    )
    assert local_bad.status_code == 400


async def test_preview_upload_and_url_sources_accept_custom_names(env: Harness):
    seed = env.library / "seed.mkv"
    make_tiny_mkv(seed, duration=1.0)
    uploaded = await env.client.post(
        "/api/library/uploads",
        params={"filename": "original.mkv", "source_name": "Preview Named.mkv"},
        content=seed.read_bytes(),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["relpath"] == "uploads/Preview Named.mkv"
    assert (env.library / "uploads" / "Preview Named.mkv").read_bytes() == seed.read_bytes()

    pipeline = await env.create_pipeline("Named Preview")
    preview_upload = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "uploads/Preview Named.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert preview_upload.status_code == 201, preview_upload.text

    preview_url = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_url": "https://example.com/real-original.mkv",
            "source_name": "Preview URL Named.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert preview_url.status_code == 201, preview_url.text
    session = preview_url.json()
    assert session["source_relpath"] == "downloads/Preview URL Named.mkv"
    await env.wait_for(
        lambda s: any(
            entry["id"] == session["id"] and entry["clip_status"] == "ready"
            for entry in s["preview_sessions"]
        ),
        message="named URL preview ready",
    )
    assert (env.library / "downloads" / "Preview URL Named.mkv").read_bytes() == seed.read_bytes()

    bad_upload = await env.client.post(
        "/api/library/uploads",
        params={"filename": "original.mkv", "source_name": "bad.txt"},
        content=seed.read_bytes(),
    )
    assert bad_upload.status_code == 400
    bad_preview_name = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "seed.mkv",
            "source_name": "extra.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert bad_preview_name.status_code == 400
    bad_preview_url_name = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_url": "https://example.com/x.mkv",
            "source_name": "bad.txt",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert bad_preview_url_name.status_code == 400
