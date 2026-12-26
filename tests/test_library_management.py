from __future__ import annotations

from .conftest import Harness
from .media_utils import make_tiny_mkv


async def test_library_rename_updates_references_and_never_overwrites(env: Harness):
    source = env.library / "dir" / "source.mkv"
    make_tiny_mkv(source, duration=1.0)
    original = source.read_bytes()
    pipeline = await env.create_pipeline("Manage")
    item = await env.add_local("dir/source.mkv", pipeline["id"])
    running = await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    job = running["stages"][0]["worker_job_id"]
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(item["id"], "completed")

    preview = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "dir/source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
        },
    )
    assert preview.status_code == 201, preview.text
    session_id = preview.json()["id"]
    await env.wait_for(
        lambda s: any(
            entry["id"] == session_id and entry["clip_status"] == "ready"
            for entry in s["preview_sessions"]
        ),
        message="preview clip ready",
    )

    renamed = await env.client.patch(
        "/api/library/file", json={"path": "dir/source.mkv", "name": "renamed.mkv"}
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["relpath"] == "dir/renamed.mkv"
    assert not source.exists()
    assert (env.library / "dir" / "renamed.mkv").read_bytes() == original
    state = await env.get_state()
    renamed_item = next(i for i in state["items"] if i["id"] == item["id"])
    assert renamed_item["source_relpath"] == "dir/renamed.mkv"
    assert renamed_item["label"] == "renamed.mkv"
    assert renamed_item["can_rerun"] is True
    session = next(s for s in state["preview_sessions"] if s["id"] == session_id)
    assert session["source_relpath"] == "dir/renamed.mkv"

    output_rel = renamed_item["output_relpath"]
    renamed_output = await env.client.patch(
        "/api/library/file", json={"path": output_rel, "name": "renamed-output.mkv"}
    )
    assert renamed_output.status_code == 200, renamed_output.text
    new_output_rel = renamed_output.json()["relpath"]
    assert new_output_rel.endswith("/outputs/renamed-output.mkv")
    state = await env.get_state()
    updated_item = next(i for i in state["items"] if i["id"] == item["id"])
    assert updated_item["output_relpath"] == new_output_rel
    assert (env.library / new_output_rel).is_file()

    # Existing targets are never overwritten, and invalid names are rejected.
    env.make_file("dir/taken.mkv", b"keep")
    conflict = await env.client.patch(
        "/api/library/file", json={"path": "dir/renamed.mkv", "name": "taken.mkv"}
    )
    assert conflict.status_code == 409
    assert (env.library / "dir/taken.mkv").read_bytes() == b"keep"
    assert (env.library / "dir/renamed.mkv").read_bytes() == original
    for bad_name in ("notes.txt", ".hidden.mkv", "../escape.mkv", "sub/new.mkv"):
        bad = await env.client.patch(
            "/api/library/file", json={"path": "dir/renamed.mkv", "name": bad_name}
        )
        assert bad.status_code == 400, bad_name
    missing = await env.client.patch(
        "/api/library/file", json={"path": "dir/missing.mkv", "name": "x.mkv"}
    )
    assert missing.status_code == 404


async def test_library_rename_and_delete_blocked_for_active_work(env: Harness):
    env.make_file("film.mkv", b"active-source")
    pipeline = await env.create_pipeline("Manage Active")
    item = await env.add_local("film.mkv", pipeline["id"])
    await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    rename = await env.client.patch(
        "/api/library/file", json={"path": "film.mkv", "name": "renamed.mkv"}
    )
    assert rename.status_code == 409
    delete = await env.client.delete("/api/library/file", params={"path": "film.mkv"})
    assert delete.status_code == 409
    assert (env.library / "film.mkv").read_bytes() == b"active-source"
    assert not (env.library / "renamed.mkv").exists()


async def test_library_delete_removes_file_and_history_keeps_missing_source(env: Harness):
    env.make_file("film.mkv", b"delete-me")
    pipeline = await env.create_pipeline("Manage Delete")
    item = await env.add_local("film.mkv", pipeline["id"])
    running = await env.wait_item(
        item["id"],
        lambda i: i["stages"][0]["status"] == "running"
        and bool(i["stages"][0]["worker_job_id"]),
    )
    env.workers["realviformer"].complete_job(running["stages"][0]["worker_job_id"])
    await env.wait_status(item["id"], "completed")
    assert (await env.item(item["id"]))["can_rerun"] is True

    deleted = await env.client.delete("/api/library/file", params={"path": "film.mkv"})
    assert deleted.status_code == 204, deleted.text
    assert not (env.library / "film.mkv").exists()
    state = await env.get_state()
    kept = next(i for i in state["items"] if i["id"] == item["id"])
    assert kept["status"] == "completed"
    assert kept["can_rerun"] is False
    rerun = await env.client.post(f"/api/items/{item['id']}/rerun")
    assert rerun.status_code == 409

    env.make_file("notes.txt", b"text")
    assert (
        await env.client.delete("/api/library/file", params={"path": "notes.txt"})
    ).status_code == 400
    assert (
        await env.client.delete("/api/library/file", params={"path": ".hidden.mkv"})
    ).status_code == 400
    assert (
        await env.client.delete("/api/library/file", params={"path": "../outside.mkv"})
    ).status_code == 400
    assert (
        await env.client.delete("/api/library/file", params={"path": "missing.mkv"})
    ).status_code == 404
