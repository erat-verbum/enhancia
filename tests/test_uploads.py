from __future__ import annotations

from .conftest import Harness


async def upload(
    env: Harness,
    filename: str,
    content: bytes,
    pipeline_id: str,
    *,
    queue: str = "normal",
    output_name: str | None = None,
):
    params: dict[str, str] = {
        "filename": filename,
        "pipeline_id": pipeline_id,
        "queue": queue,
    }
    if output_name is not None:
        params["output_name"] = output_name
    return await env.client.post(
        "/api/items/upload",
        params=params,
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )


async def test_upload_streams_into_library_and_runs_pipeline(env: Harness):
    pipeline = await env.create_pipeline("Upload Test")
    response = await upload(env, "My Film.mkv", b"uploaded-mkv-bytes", pipeline["id"])
    assert response.status_code == 201, response.text
    item = response.json()
    assert item["source_relpath"] == "uploads/My Film.mkv"
    assert item["label"] == "My Film.mkv"
    assert item["source_url"] is None
    assert item["status"] == "queued"
    assert item["output_relpath"] == "upload-test/outputs/My Film - Enhanced (Upload Test).mkv"
    assert (env.library / "uploads" / "My Film.mkv").read_bytes() == b"uploaded-mkv-bytes"

    running = await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    job_id = running["stages"][0]["worker_job_id"]
    env.workers["realviformer"].complete_job(job_id)
    done = await env.wait_status(item["id"], "completed")
    assert done["error"] is None
    assert (env.library / item["output_relpath"]).read_bytes() == b"uploaded-mkv-bytes"
    staging = env.library / ".enhancia" / "work" / "uploads"
    assert not staging.exists() or not any(staging.iterdir())


async def test_upload_collision_avoids_overwriting_existing_file(env: Harness):
    pipeline = await env.create_pipeline("Upload Collision")
    env.make_file("uploads/film.mkv", b"original-file")
    first = await upload(env, "film.mkv", b"first-upload", pipeline["id"])
    assert first.status_code == 201, first.text
    assert first.json()["source_relpath"] == "uploads/film (2).mkv"
    second = await upload(env, "film.mkv", b"second-upload", pipeline["id"])
    assert second.status_code == 201, second.text
    assert second.json()["source_relpath"] == "uploads/film (3).mkv"
    assert (env.library / "uploads" / "film.mkv").read_bytes() == b"original-file"
    assert (env.library / "uploads" / "film (2).mkv").read_bytes() == b"first-upload"
    assert (env.library / "uploads" / "film (3).mkv").read_bytes() == b"second-upload"


async def test_upload_rejections_clean_staging_and_do_not_create_files(env: Harness):
    pipeline = await env.create_pipeline("Upload Reject")

    bad_name = await upload(env, "notes.txt", b"not-video", pipeline["id"])
    assert bad_name.status_code == 400
    assert "MKV" in bad_name.json()["detail"]

    for invalid in ("../evil.mkv", "sub/film.mkv", ".hidden.mkv"):
        response = await upload(env, invalid, b"data", pipeline["id"])
        assert response.status_code == 400, invalid

    empty = await upload(env, "empty.mkv", b"", pipeline["id"])
    assert empty.status_code == 400
    assert "empty" in empty.json()["detail"]

    missing_pipeline = await upload(env, "orphan.mkv", b"data", "missing")
    assert missing_pipeline.status_code == 404
    bad_output = await upload(
        env, "bad-output.mkv", b"data", pipeline["id"], output_name="not-an-mkv.txt"
    )
    assert bad_output.status_code == 400

    assert not (env.library / "uploads").exists()
    staging = env.library / ".enhancia" / "work" / "uploads"
    assert not staging.exists() or not any(staging.iterdir())
    assert (await env.get_state())["items"] == []
