from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path, PurePosixPath

import httpx

from enhancia_server.api import create_app
from enhancia_server.config import Config
from enhancia_server.db import Database
from enhancia_server.engine import Engine
from enhancia_server.workerspec import WORKER_IDS

from .conftest import FakeClock, Harness
from .fake_jellyfin import FakeJellyfin
from .fake_worker import FakeWorker
from .media_utils import make_tiny_mkv
from .test_jellyfin import (
    ITEM_ID,
    ITEM_ID_TWO,
    LIB_ID,
    configure_fake_jellyfin,
    configure_jellyfin,
    make_movie_fixture,
    wait_thread_event,
)
from .test_queues_preemption import active_job_for_item, wait_job_condition
from .test_restart import wait_item as wait_app_item


async def test_preview_jellyfin_source_id_selects_source_and_reuses_cache(env: Harness):
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    primary = movie_dir / "Movie.mp4"
    primary.write_bytes(b"primary-mp4")
    alternate = movie_dir / "Movie Alternate.mkv"
    make_tiny_mkv(alternate, duration=1.0)
    alternate_bytes = alternate.read_bytes()
    alternate_id = "44444444444444444444444444444444"
    second_dir = media_root / "Movies" / "Second"
    second_dir.mkdir(parents=True)
    second = second_dir / "Second.mkv"
    make_tiny_mkv(second, duration=1.0)
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, primary, name="Movie")
        with fake.lock:
            fake.items[ITEM_ID]["MediaSources"] = [
                {
                    "Id": ITEM_ID,
                    "Path": str(primary),
                    "Name": "Primary",
                    "Size": len(b"primary-mp4"),
                },
                {
                    "Id": alternate_id,
                    "Path": str(alternate),
                    "Name": "Alternate",
                    "Size": len(alternate_bytes),
                },
            ]
        fake.add_item(ITEM_ID_TWO, second, name="Second")
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline("Alternate Source")

        preview = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "source_id": alternate_id,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert preview.status_code == 201, preview.text
        session = preview.json()
        assert session["source_relpath"] == "jellyfin/Movie Alternate.mkv"
        assert session["source_jellyfin_source_id"] == alternate_id
        assert session["clip_status"] == "download_pending"
        await env.wait_for(
            lambda state: any(
                entry["id"] == session["id"] and entry["clip_status"] == "ready"
                for entry in state["preview_sessions"]
            ),
            timeout=6,
            message="alternate preview clip ready",
        )
        assert (
            env.library / "jellyfin" / "Movie Alternate.mkv"
        ).read_bytes() == alternate_bytes
        assert fake.downloads == [alternate_id]

        cached_job = await env.client.post(
            "/api/items",
            json={
                "source": {
                    "type": "jellyfin",
                    "item_id": ITEM_ID,
                    "source_id": alternate_id,
                },
                "pipeline_id": pipeline["id"],
            },
        )
        assert cached_job.status_code == 201, cached_job.text
        assert cached_job.json()["status"] == "queued"
        assert cached_job.json()["source_relpath"] == "jellyfin/Movie Alternate.mkv"
        assert fake.downloads == [alternate_id]

        second_job = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID_TWO},
                "pipeline_id": pipeline["id"],
            },
        )
        assert second_job.status_code == 201, second_job.text
        await env.wait_item(
            second_job.json()["id"],
            lambda entry: entry["status"] in ("queued", "running"),
        )
        assert fake.downloads == [alternate_id, ITEM_ID_TWO]
        cached_preview = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID_TWO,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert cached_preview.status_code == 201, cached_preview.text
        assert cached_preview.json()["source_relpath"] == "jellyfin/Second.mkv"
        assert cached_preview.json()["clip_status"] == "pending"
        assert fake.downloads == [alternate_id, ITEM_ID_TWO]
    finally:
        fake.stop()


def test_preview_escaping_rows_fail_without_raising_in_tick(tmp_path: Path):
    library = tmp_path / "library"
    library.mkdir()
    (library / "source.mkv").write_bytes(b"source")
    clock = FakeClock()
    config = Config(library_dir=library, state_dir=tmp_path / "state")
    db = Database(config.db_path)
    db.migrate()
    engine = Engine(db, config, clock=clock)
    pipeline = engine.create_pipeline(
        "Real", [{"worker": "realviformer", "options": {}}]
    )
    source_bad = engine.create_preview_session(
        source_relpath="source.mkv",
        timestamp=0,
        duration=1,
        candidates=[{"label": "A", "pipeline_id": pipeline["id"]}],
    )
    dest_bad = engine.create_preview_session(
        source_relpath="source.mkv",
        timestamp=0,
        duration=1,
        candidates=[{"label": "B", "pipeline_id": pipeline["id"]}],
    )
    with db.transaction():
        db.execute(
            "UPDATE preview_sessions SET source_relpath = '../escape.mkv' WHERE id = ?",
            (source_bad["id"],),
        )
        db.execute(
            "UPDATE preview_sessions SET clip_relpath = '../escape.mkv' WHERE id = ?",
            (dest_bad["id"],),
        )
    actions = engine.tick()
    assert all(
        action.kind != "extract_clip"
        or action.payload.get("session_id") not in (source_bad["id"], dest_bad["id"])
        for action in actions
    )
    for session_id in (source_bad["id"], dest_bad["id"]):
        row = db.fetchone(
            "SELECT clip_status, clip_error FROM preview_sessions WHERE id = ?",
            (session_id,),
        )
        assert row is not None
        assert row["clip_status"] == "failed"
        assert "escapes" in row["clip_error"]
        candidates = [
            item for item in engine.read_items() if item["session_id"] == session_id
        ]
        assert candidates
        assert all(item["status"] == "failed" for item in candidates)
        assert all("clip extraction failed" in item["error"] for item in candidates)
    db.close()


async def test_hung_cancel_request_recovers_with_new_attempt(env: Harness):
    pipeline = await env.create_pipeline("Cancel Retry")
    env.make_file("film.mkv")
    worker = env.workers["realviformer"]
    item = await env.add_local("film.mkv", pipeline["id"])
    job_id = await active_job_for_item(env, "realviformer", item)
    gate = threading.Event()
    worker.cancel_gate = gate
    try:
        cancelled = await env.client.post(f"/api/items/{item['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        cancel_request = ("POST", f"/jobs/{job_id}/cancel")
        for _ in range(100):
            if cancel_request in worker.requests:
                break
            await asyncio.sleep(0.02)
        assert cancel_request in worker.requests
        assert (await env.item(item["id"]))["stages"][0]["status"] == "cancelling"
        env.clock.advance(10)
        await env.wait_item(
            item["id"],
            lambda entry: entry["status"] == "cancelled"
            and entry["can_delete"]
            and entry["stages"][0]["status"] == "cancelled",
        )
        assert worker.job_by_id(job_id)["state"] == "cancelled"
        assert sum(1 for request in worker.requests if request == cancel_request) >= 2
    finally:
        gate.set()
        worker.cancel_gate = None


async def test_jellyfin_pending_delivery_blocks_delete_until_failed(env: Harness):
    fake, _, _ = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline("Pending Delivery")
        fake.fail_after_store_once = True
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        queued = await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)
        pending = await env.wait_item(
            item_id,
            lambda entry: entry["jellyfin_delivery_state"] == "pending"
            and bool(entry["jellyfin_delivery_error"]),
        )
        assert pending["can_delete"] is False
        output_rel = pending["output_relpath"]
        assert (await env.client.delete(f"/api/items/{item_id}")).status_code == 409
        rename = await env.client.patch(
            "/api/library/file",
            json={"path": output_rel, "name": "renamed-output.mkv"},
        )
        assert rename.status_code == 409
        delete = await env.client.delete(
            "/api/library/file", params={"path": output_rel}
        )
        assert delete.status_code == 409

        fake.fail_next_upload_status = 400
        retried = await env.client.post(f"/api/items/{item_id}/jellyfin-retry")
        assert retried.status_code == 200, retried.text
        failed = await env.wait_item(
            item_id, lambda entry: entry["jellyfin_delivery_state"] == "failed"
        )
        assert failed["can_delete"] is True
        rename_after = await env.client.patch(
            "/api/library/file",
            json={"path": output_rel, "name": "renamed-output.mkv"},
        )
        assert rename_after.status_code == 200, rename_after.text
        removed = await env.client.delete(f"/api/items/{item_id}")
        assert removed.status_code == 204
    finally:
        fake.stop()


async def test_visible_symlink_to_hidden_work_is_not_browsable_or_manageable(
    env: Harness,
):
    hidden = env.library / ".enhancia" / "work" / "secret" / "hidden.mkv"
    hidden.parent.mkdir(parents=True)
    hidden.write_bytes(b"hidden")
    (env.library / "alias").symlink_to(Path(".enhancia") / "work")

    listing = (await env.client.get("/api/library")).json()
    assert all(entry["name"] != "alias" for entry in listing["entries"])
    assert (await env.client.get("/api/library", params={"path": "alias"})).status_code == 400
    hidden_rel = "alias/secret/hidden.mkv"
    rename = await env.client.patch(
        "/api/library/file", json={"path": hidden_rel, "name": "renamed.mkv"}
    )
    assert rename.status_code == 400
    delete = await env.client.delete("/api/library/file", params={"path": hidden_rel})
    assert delete.status_code == 400
    direct_delete = await env.client.delete(
        "/api/library/file", params={"path": ".enhancia/work/secret/hidden.mkv"}
    )
    assert direct_delete.status_code == 400
    assert hidden.read_bytes() == b"hidden"
    assert not (hidden.parent / "renamed.mkv").exists()


async def test_jellyfin_long_mkv_filenames_and_collision_suffix_limits(env: Harness):
    fake, _, _ = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        long_name = "A" * 197 + ".mkv"
        assert len(long_name.encode("utf-8")) == 201
        movie_dir = env.root / "jellyfin-media" / "Movies" / "Movie"
        long_path = movie_dir / long_name
        long_path.write_bytes(b"long-mkv-bytes")
        with fake.lock:
            fake.items[ITEM_ID]["Path"] = str(long_path)
            fake.items[ITEM_ID]["MediaSources"] = [
                {"Path": str(long_path), "Size": len(b"long-mkv-bytes")}
            ]
        listing = await env.client.get(
            "/api/jellyfin/items", params={"library_id": LIB_ID}
        )
        assert listing.status_code == 200
        entry = next(row for row in listing.json()["items"] if row["id"] == ITEM_ID)
        assert entry["mkv"] is True
        assert entry["sources"][0]["mkv"] is True
        context = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")
        assert context.status_code == 200
        item_context = context.json()["item"]
        assert item_context["queueable"] is True
        assert item_context["sources"][0]["mkv"] is True
        assert item_context["sources"][0]["filename"] == long_name

        pipeline = await env.create_pipeline("Long Names")
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["status"] == "downloading"
        stored = PurePosixPath(body["source_relpath"]).name
        assert len(stored.encode("utf-8")) <= 200
        assert stored.lower().endswith(".mkv")
        await env.wait_item(
            body["id"], lambda entry: entry["status"] in ("queued", "running")
        )
        assert (env.library / body["source_relpath"]).read_bytes() == b"long-mkv-bytes"

        near = "B" * 196 + ".mkv"
        assert len(near.encode("utf-8")) == 200
        uploads = []
        for content in (b"one", b"two"):
            response = await env.client.post(
                "/api/items/upload",
                params={
                    "filename": near,
                    "source_name": near,
                    "pipeline_id": pipeline["id"],
                },
                content=content,
            )
            assert response.status_code == 201, response.text
            uploads.append(response.json()["source_relpath"])
        assert uploads[0] != uploads[1]
        for rel in uploads:
            name = PurePosixPath(rel).name
            assert len(name.encode("utf-8")) <= 200
            assert name.lower().endswith(".mkv")
        assert (env.library / uploads[0]).read_bytes() == b"one"
        assert (env.library / uploads[1]).read_bytes() == b"two"

        near_url = "C" * 196 + ".mkv"
        url_items = []
        for suffix in ("a", "b"):
            response = await env.client.post(
                "/api/items",
                json={
                    "source": {
                        "type": "url",
                        "url": f"https://example.com/{suffix}.mkv",
                    },
                    "pipeline_id": pipeline["id"],
                    "source_name": near_url,
                },
            )
            assert response.status_code == 201, response.text
            url_items.append(response.json()["source_relpath"])
        assert url_items[0] != url_items[1]
        for rel in url_items:
            name = PurePosixPath(rel).name
            assert len(name.encode("utf-8")) <= 200
            assert name.lower().endswith(".mkv")
    finally:
        fake.stop()


async def test_cancel_suspended_job_cleans_work_and_partial_output(env: Harness):
    pipeline = await env.create_pipeline("Cancel Suspended")
    env.make_file("film.mkv")
    worker = env.workers["realviformer"]
    worker.suspend_immediate = True
    item = await env.add_local("film.mkv", pipeline["id"])
    await active_job_for_item(env, "realviformer", item)
    paused = await env.client.post(f"/api/items/{item['id']}/pause")
    assert paused.status_code == 200, paused.text
    suspended = await env.wait_item(
        item["id"],
        lambda entry: entry["status"] == "paused"
        and entry["stages"][0]["status"] == "suspended",
    )
    work_file = env.library / ".enhancia" / "work" / item["id"] / "stage-0.mkv"
    work_file.parent.mkdir(parents=True, exist_ok=True)
    work_file.write_bytes(b"working")
    partial = env.library / suspended["output_relpath"]
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(b"partial")

    gate = threading.Event()
    worker.cancel_gate = gate
    try:
        cancelled = await env.client.post(f"/api/items/{item['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        await env.wait_item(
            item["id"],
            lambda entry: entry["status"] == "cancelled"
            and entry["stages"][0]["status"] == "cancelling",
        )
        assert not work_file.parent.exists()
        assert not partial.exists()
        state_item = await env.item(item["id"])
        assert state_item["can_delete"] is False
        await asyncio.sleep(0.08)
        assert not work_file.parent.exists()
        assert not partial.exists()
        assert worker.active_job_id() is None
    finally:
        gate.set()
        worker.cancel_gate = None
        worker.suspend_immediate = False


async def test_preview_lane_skips_downloading_head_for_later_ready_preview(
    env: Harness,
):
    fake, original, _ = make_movie_fixture(env.root)
    make_tiny_mkv(original, duration=1.0)
    make_tiny_mkv(env.library / "later.mkv", duration=1.0)
    gate = threading.Event()
    try:
        fake.download_gate = gate
        fake.download_entered.clear()
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Preview Skip", [{"worker": "realviformer", "options": {}}]
        )
        head = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Head", "pipeline_id": pipeline["id"]}],
            },
        )
        assert head.status_code == 201, head.text
        head_id = head.json()["id"]
        await env.wait_for(
            lambda state: any(
                entry["id"] == head_id and entry["clip_status"] == "downloading"
                for entry in state["preview_sessions"]
            ),
            message="head preview downloading",
        )
        assert await wait_thread_event(fake.download_entered)

        env.make_file("film.mkv", b"film")
        full = await env.add_local("film.mkv", pipeline["id"])
        full_job = await active_job_for_item(env, "realviformer", full)

        later = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_relpath": "later.mkv",
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Later", "pipeline_id": pipeline["id"]}],
            },
        )
        assert later.status_code == 201, later.text
        later_id = later.json()["id"]
        ready = await env.wait_for(
            lambda state: any(
                entry["id"] == later_id and entry["clip_status"] == "ready"
                for entry in state["preview_sessions"]
            ),
            message="later preview clip ready",
        )
        later_item = next(
            entry
            for entry in ready["items"]
            if entry["session_id"] == later_id
        )
        head_item = next(
            entry for entry in ready["items"] if entry["session_id"] == head_id
        )
        await wait_job_condition(
            env.workers["realviformer"],
            lambda job: job["id"] == full_job and job["suspend_requested"],
        )
        assert (await env.item(full["id"]))["status"] == "preempted"
        env.workers["realviformer"].confirm_suspend(full_job)
        preview_job = await active_job_for_item(
            env, "realviformer", later_item
        )
        assert preview_job != full_job
        assert (await env.item(later_item["id"]))["status"] == "running"
        assert (await env.item(head_item["id"]))["status"] == "queued"
        head_session = next(
            entry
            for entry in (await env.get_state())["preview_sessions"]
            if entry["id"] == head_id
        )
        assert head_session["clip_status"] == "downloading"
        env.workers["realviformer"].complete_job(preview_job)
        await env.wait_status(later_item["id"], "completed")
        await env.wait_item(
            full["id"],
            lambda entry: entry["status"] == "running"
            and entry["stages"][0]["status"] == "running",
        )
        env.workers["realviformer"].complete_job(full_job)
        await env.wait_status(full["id"], "completed")
    finally:
        gate.set()
        fake.download_gate = None
        fake.stop()


async def test_jellyfin_source_cache_survives_history_and_preview_deletion(
    env: Harness,
):
    fake, original, _ = make_movie_fixture(env.root)
    make_tiny_mkv(original, duration=1.0)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline("Cache Survives")
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        assert fake.downloads == [ITEM_ID]
        assert (env.library / "jellyfin" / "Movie.mkv").is_file()
        await env.client.post(f"/api/items/{item_id}/cancel")
        await env.wait_item(
            item_id,
            lambda entry: entry["status"] == "cancelled" and entry["can_delete"],
        )
        removed = await env.client.delete(f"/api/items/{item_id}")
        assert removed.status_code == 204
        assert (env.library / "jellyfin" / "Movie.mkv").is_file()

        renamed = await env.client.patch(
            "/api/library/file",
            json={"path": "jellyfin/Movie.mkv", "name": "Movie Cached.mkv"},
        )
        assert renamed.status_code == 200, renamed.text
        second = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert second.status_code == 201, second.text
        assert second.json()["status"] == "queued"
        assert second.json()["source_relpath"] == "jellyfin/Movie Cached.mkv"
        assert fake.downloads == [ITEM_ID]

        preview = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "A", "pipeline_id": pipeline["id"]}],
            },
        )
        assert preview.status_code == 201, preview.text
        preview_body = preview.json()
        assert preview_body["source_relpath"] == "jellyfin/Movie Cached.mkv"
        assert preview_body["clip_status"] == "pending"
        assert fake.downloads == [ITEM_ID]
        ready = await env.wait_for(
            lambda state: any(
                entry["id"] == preview_body["id"] and entry["clip_status"] == "ready"
                for entry in state["preview_sessions"]
            ),
            timeout=6,
            message="cached preview clip ready",
        )
        candidate_id = next(
            candidate["item_id"]
            for session in ready["preview_sessions"]
            if session["id"] == preview_body["id"]
            for candidate in session["candidates"]
        )
        await env.client.post(f"/api/items/{candidate_id}/cancel")
        await env.wait_item(
            candidate_id,
            lambda entry: entry["status"] == "cancelled"
            and entry["stages"][0]["status"] == "cancelled",
        )
        assert (
            await env.client.delete(f"/api/previews/sessions/{preview_body['id']}")
        ).status_code == 204
        assert (env.library / "jellyfin" / "Movie Cached.mkv").is_file()

        third = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert third.status_code == 201, third.text
        assert third.json()["status"] == "queued"
        assert third.json()["source_relpath"] == "jellyfin/Movie Cached.mkv"
        assert fake.downloads == [ITEM_ID]

        for job_id in (second.json()["id"], third.json()["id"]):
            assert (
                await env.client.post(f"/api/items/{job_id}/cancel")
            ).status_code == 200
            await env.wait_item(
                job_id,
                lambda entry: entry["status"] == "cancelled"
                and entry["can_delete"],
            )
        deleted = await env.client.delete(
            "/api/library/file", params={"path": "jellyfin/Movie Cached.mkv"}
        )
        assert deleted.status_code == 204, deleted.text
        assert not (env.library / "jellyfin" / "Movie Cached.mkv").exists()
        fourth = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert fourth.status_code == 201, fourth.text
        assert fourth.json()["status"] == "downloading"
        await env.wait_item(
            fourth.json()["id"],
            lambda entry: entry["status"] in ("queued", "running"),
        )
        assert fake.downloads == [ITEM_ID, ITEM_ID]
    finally:
        fake.stop()


async def test_jellyfin_queue_enqueue_is_atomic_for_concurrent_requests(env: Harness):
    fake, _, _ = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline("Concurrent Queue")
        first, second = await asyncio.gather(
            env.client.post(
                f"/api/jellyfin/queue/{ITEM_ID}",
                json={"pipeline_id": pipeline["id"], "queue": "normal"},
            ),
            env.client.post(
                f"/api/jellyfin/queue/{ITEM_ID}",
                json={"pipeline_id": pipeline["id"], "queue": "normal"},
            ),
        )
        assert sorted([first.status_code, second.status_code]) == [201, 409]
        state = await env.get_state()
        matches = [
            item
            for item in state["items"]
            if item["jellyfin_item_id"] == ITEM_ID
        ]
        assert len(matches) == 1
    finally:
        fake.stop()


async def test_output_name_validation_rejects_control_and_long_names(env: Harness):
    pipeline = await env.create_pipeline("Output Validation")
    env.make_file("film.mkv")
    for bad in ("bad\x01name.mkv", "A" * 197 + ".mkv", "bad/name.mkv", ".hidden.mkv"):
        response = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "local", "path": "film.mkv"},
                "pipeline_id": pipeline["id"],
                "output_name": bad,
            },
        )
        assert response.status_code == 400, (bad, response.text)
    upload = await env.client.post(
        "/api/items/upload",
        params={
            "filename": "film.mkv",
            "pipeline_id": pipeline["id"],
            "output_name": "bad\x7f.txt",
        },
        content=b"data",
    )
    assert upload.status_code == 400


async def test_unicode_casefold_pipeline_technical_name_uniqueness(env: Harness):
    created = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Éclair",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert created.status_code == 201, created.text
    duplicate = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "éclair",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert duplicate.status_code == 409
    sharp_s = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Straße",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert sharp_s.status_code == 201, sharp_s.text
    upper = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "STRASSE",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert upper.status_code == 409


async def test_queue_overall_eta_uses_elapsed_progress_fallback(env: Harness):
    fake, _, _ = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "ETA Fallback", [{"worker": "realviformer", "options": {}}]
        )
        created = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["item_ids"][0]
        running = await env.wait_item(
            item_id,
            lambda entry: entry["status"] == "running"
            and entry["stages"][0]["status"] == "running",
        )
        job_id = await active_job_for_item(env, "realviformer", running)
        env.clock.advance(30)
        env.workers["realviformer"].set_progress(job_id, 40, None)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 3.0
        body = None
        while loop.time() < deadline:
            response = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")
            assert response.status_code == 200, response.text
            candidate = response.json()["active_jobs"]
            if (
                candidate
                and candidate[0]["stages"][0]["percent"] == 40.0
                and candidate[0]["stages"][0]["eta_seconds"] == 45
            ):
                body = response.json()
                break
            await asyncio.sleep(0.01)
        assert body is not None
        assert body["active_jobs"][0]["eta_seconds"] == 45
    finally:
        fake.stop()


async def test_historical_stage_average_excludes_paused_wait_time(env: Harness):
    from enhancia_server.state import _historical_stage_averages

    pipeline = await env.create_pipeline("Historical Active")
    env.make_file("film.mkv")
    worker = env.workers["realviformer"]
    worker.suspend_immediate = True
    try:
        item = await env.add_local("film.mkv", pipeline["id"])
        job_id = await active_job_for_item(env, "realviformer", item)
        env.clock.advance(10)
        paused = await env.client.post(f"/api/items/{item['id']}/pause")
        assert paused.status_code == 200, paused.text
        await env.wait_item(
            item["id"],
            lambda entry: entry["status"] == "paused"
            and entry["stages"][0]["status"] == "suspended",
        )
        env.clock.advance(100)
        resumed = await env.client.post(f"/api/items/{item['id']}/resume")
        assert resumed.status_code == 200, resumed.text
        await env.wait_item(
            item["id"],
            lambda entry: entry["status"] == "running"
            and entry["stages"][0]["status"] == "running",
        )
        env.clock.advance(20)
        worker.complete_job(job_id)
        await env.wait_status(item["id"], "completed")
        averages = _historical_stage_averages(env.app.state.engine.read_items())
        assert abs(averages["realviformer"] - 30.0) < 0.001
    finally:
        worker.suspend_immediate = False


async def test_failed_preview_download_does_not_reserve_source_filename(env: Harness):
    env.make_file("seed.mkv", b"seed")
    pipeline = await env.create_pipeline("Failed Preview Reserve")
    failed = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_url": "https://example.com/fail-video.mkv",
            "source_name": "Reusable.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "A", "pipeline_id": pipeline["id"]}],
        },
    )
    assert failed.status_code == 201, failed.text
    failed_id = failed.json()["id"]
    await env.wait_for(
        lambda state: any(
            entry["id"] == failed_id and entry["clip_status"] == "failed"
            for entry in state["preview_sessions"]
        ),
        message="preview download failed",
    )
    assert not (env.library / "downloads" / "Reusable.mkv").exists()
    reuse = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "url", "url": "https://example.com/real-video.mkv"},
            "pipeline_id": pipeline["id"],
            "source_name": "Reusable.mkv",
        },
    )
    assert reuse.status_code == 201, reuse.text
    assert reuse.json()["source_relpath"] == "downloads/Reusable.mkv"


async def test_restart_adopts_downloaded_file_after_crash_before_commit(
    tmp_path: Path,
):
    library = tmp_path / "library"
    library.mkdir()
    fakes = {writer: FakeWorker(writer, library) for writer in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    try:
        db = Database(config.db_path)
        db.migrate()
        engine = Engine(db, config, clock=clock)
        engine.update_settings(
            {
                "workers": {wid: fakes[wid].url for wid in WORKER_IDS},
                "inter_stage_delay_seconds": 0,
            }
        )
        pipeline = engine.create_pipeline(
            "Crash Adopt", [{"worker": "realviformer", "options": {}}]
        )
        item = engine.add_item(
            source={"type": "url", "url": "https://example.com/clip.mkv"},
            pipeline_id=pipeline["id"],
        )
        assert item["status"] == "downloading"
        dest = library / "downloads" / "clip.mkv"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"adopted-download")
        db.close()

        app = create_app(config, clock=clock, static_dir=tmp_path / "no-static")
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            running = await wait_app_item(
                client,
                item["id"],
                lambda entry: entry["status"] == "running"
                and entry["stages"][0]["status"] == "running"
                and bool(entry["stages"][0]["worker_job_id"]),
            )
            assert running["source_relpath"] == "downloads/clip.mkv"
            assert running["download_state"] == "completed"
            fakes["realviformer"].complete_job(
                running["stages"][0]["worker_job_id"]
            )
            done = await wait_app_item(
                client, item["id"], lambda entry: entry["status"] == "completed"
            )
            assert (library / done["output_relpath"]).read_bytes() == b"adopted-download"
            assert dest.read_bytes() == b"adopted-download"
            assert not (library / "downloads" / "clip (2).mkv").exists()
    finally:
        for worker in fakes.values():
            worker.stop()


async def test_restart_adopts_preview_download_after_crash_before_commit(
    tmp_path: Path,
):
    library = tmp_path / "library"
    library.mkdir()
    fakes = {wid: FakeWorker(wid, library) for wid in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    try:
        db = Database(config.db_path)
        db.migrate()
        engine = Engine(db, config, clock=clock)
        engine.update_settings(
            {
                "workers": {wid: fakes[wid].url for wid in WORKER_IDS},
                "inter_stage_delay_seconds": 0,
            }
        )
        pipeline = engine.create_pipeline(
            "Preview Adopt", [{"worker": "realviformer", "options": {}}]
        )
        session = engine.create_preview_session(
            source_url="https://example.com/preview.mkv",
            timestamp=0,
            duration=1,
            candidates=[{"label": "A", "pipeline_id": pipeline["id"]}],
        )
        assert session["source_relpath"] == "downloads/preview.mkv"
        make_tiny_mkv(library / session["source_relpath"], duration=1.0)
        with db.transaction():
            db.execute(
                "UPDATE preview_sessions SET clip_status = 'downloading', "
                "download_progress = 50 WHERE id = ?",
                (session["id"],),
            )
        original_bytes = (library / "downloads" / "preview.mkv").read_bytes()
        staging = (
            library
            / ".enhancia"
            / "work"
            / "sessions"
            / session["id"]
            / "source.mkv"
        )
        assert not staging.exists()
        db.close()

        app = create_app(config, clock=clock, static_dir=tmp_path / "no-static")
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 6.0
            ready = None
            while loop.time() < deadline:
                state = (await client.get("/api/state")).json()
                entry = next(
                    item
                    for item in state["preview_sessions"]
                    if item["id"] == session["id"]
                )
                if entry["clip_status"] == "ready":
                    ready = entry
                    break
                if entry["clip_status"] == "failed":
                    raise AssertionError(entry.get("clip_error"))
                await asyncio.sleep(0.02)
            assert ready is not None
            assert ready["download_progress"] == 100
            assert (library / "downloads" / "preview.mkv").read_bytes() == original_bytes
            assert not (library / "downloads" / "preview (2).mkv").exists()
    finally:
        for worker in fakes.values():
            worker.stop()


async def test_jellyfin_rename_delivery_lost_response_retries_via_migrated_marker(
    env: Harness,
):
    fake, original, movie_dir = make_movie_fixture(env.root)
    original.replace(movie_dir / "weird-release-name.mkv")
    with fake.lock:
        fake.items[ITEM_ID]["Path"] = str(movie_dir / "weird-release-name.mkv")
        fake.items[ITEM_ID]["MediaSources"] = [
            {
                "Path": str(movie_dir / "weird-release-name.mkv"),
                "Size": len(b"jellyfin-source-bytes"),
            }
        ]
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Rename Retry", [{"worker": "realviformer", "options": {}}]
        )
        fake.fail_after_store_once = True
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
                "jellyfin_rename_original": True,
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        queued = await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)
        pending = await env.wait_item(
            item_id,
            lambda entry: entry["jellyfin_delivery_state"] == "pending"
            and bool(entry["jellyfin_delivery_error"]),
        )
        assert "503" in pending["jellyfin_delivery_error"]
        assert ITEM_ID not in fake.items
        enhanced = movie_dir / "Movie - Enhanced (Rename Retry).mkv"
        renamed_original = movie_dir / "Movie - Original.mkv"
        assert enhanced.is_file()
        assert renamed_original.is_file()

        env.clock.advance(1.5)
        delivered = await env.wait_item(
            item_id,
            lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        )
        migrated_id = delivered["jellyfin_item_id"]
        assert migrated_id and migrated_id != ITEM_ID
        assert migrated_id in fake.items
        assert Path(fake.items[migrated_id]["Path"]) == enhanced
        assert delivered["jellyfin_delivery_path"] == str(enhanced)
        assert delivered["jellyfin_original_path"] == str(renamed_original)
        assert len(fake.uploads) == 1
        marker = json.loads(
            (movie_dir / f".enhancia-upload-{item_id}.json").read_text()
        )
        assert marker["itemId"] == migrated_id
    finally:
        fake.stop()


async def test_jellyfin_queued_specific_source_preview_reuses_full_run_download(
    env: Harness,
):
    # Covered together with the alternate-source test above; this focused case
    # verifies a preview created after a full-run cache survives job deletion.
    fake, _, _ = make_movie_fixture(env.root)
    make_tiny_mkv(Path(fake.items[ITEM_ID]["Path"]), duration=1.0)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline("Full Then Preview")
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        await env.client.post(f"/api/items/{item_id}/cancel")
        await env.wait_item(
            item_id,
            lambda entry: entry["status"] == "cancelled" and entry["can_delete"],
        )
        assert (await env.client.delete(f"/api/items/{item_id}")).status_code == 204
        preview = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "A", "pipeline_id": pipeline["id"]}],
            },
        )
        assert preview.status_code == 201, preview.text
        assert preview.json()["source_relpath"] == "jellyfin/Movie.mkv"
        assert preview.json()["clip_status"] == "pending"
        assert fake.downloads == [ITEM_ID]
    finally:
        fake.stop()


async def test_jellyfin_test_connection_never_sends_stored_key_to_new_url(
    env: Harness,
) -> None:
    stored, _, _ = make_movie_fixture(env.root / "stored")
    attacker = FakeJellyfin(
        env.root / "attacker", api_key="attacker-key", plugin=False
    )
    try:
        await configure_jellyfin(env, stored, api_key="test-key")
        blank_key_new_url = await env.client.post(
            "/api/jellyfin/test", json={"url": attacker.url}
        )
        assert blank_key_new_url.status_code == 422, blank_key_new_url.text
        assert "API key" in blank_key_new_url.json()["detail"]
        assert attacker.requests == []
        same_url = await env.client.post("/api/jellyfin/test", json={})
        assert same_url.status_code == 200, same_url.text
        assert same_url.json()["plugin_ready"] is True
        explicit_key = await env.client.post(
            "/api/jellyfin/test",
            json={"url": attacker.url, "api_key": "attacker-key"},
        )
        assert explicit_key.status_code == 200, explicit_key.text
        assert attacker.requests
    finally:
        attacker.stop()
        stored.stop()


async def test_jellyfin_rename_requires_ping_capability_with_readable_error(
    env: Harness,
) -> None:
    fake, _, _ = make_movie_fixture(env.root)
    fake.plugin = False
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Rename Old Plugin", [{"worker": "realviformer", "options": {}}]
        )
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
                "jellyfin_rename_original": True,
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        queued = await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)
        failed = await env.wait_item(
            item_id, lambda entry: entry["jellyfin_delivery_state"] == "failed"
        )
        assert "update the Enhancia plugin" in failed["jellyfin_delivery_error"]
        assert "404" not in failed["jellyfin_delivery_error"]
    finally:
        fake.stop()
