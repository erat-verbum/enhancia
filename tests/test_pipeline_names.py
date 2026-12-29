from __future__ import annotations

import json
from pathlib import Path

from enhancia_server.db import Database
from enhancia_server.engine import engine_output_filename


async def test_pipeline_technical_and_optional_display_names(env):
    created = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Upscale 4x",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert created.status_code == 201, created.text
    pipeline = created.json()
    assert pipeline["technical_name"] == "Upscale 4x"
    assert pipeline["display_name"] is None
    assert pipeline["slug"] == "upscale-4x"
    assert "name" not in pipeline

    named = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Restore-Fast",
            "display_name": "Fast Restoration",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert named.status_code == 201, named.text
    named_pipeline = named.json()
    assert named_pipeline["display_name"] == "Fast Restoration"
    assert named_pipeline["technical_name"] == "Restore-Fast"
    assert named_pipeline["slug"] == "restore-fast"

    # Technical names are unique case-insensitively; display names are not.
    duplicate = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "upscale 4x",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert duplicate.status_code == 409
    assert "already exists" in duplicate.json()["detail"]
    same_display = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Another Technical",
            "display_name": "Fast Restoration",
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert same_display.status_code == 201

    # Display name can be added/changed/cleared without changing technical name or slug.
    updated = await env.client.put(
        f"/api/pipelines/{pipeline['id']}",
        json={"display_name": "DVD Upscale"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["display_name"] == "DVD Upscale"
    assert updated.json()["technical_name"] == "Upscale 4x"
    assert updated.json()["slug"] == "upscale-4x"
    cleared = await env.client.put(
        f"/api/pipelines/{pipeline['id']}", json={"display_name": None}
    )
    assert cleared.status_code == 200
    assert cleared.json()["display_name"] is None

    # Changing the technical name keeps the folder slug and validates uniqueness.
    renamed = await env.client.put(
        f"/api/pipelines/{pipeline['id']}",
        json={"technical_name": "Upscale 8x"},
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["slug"] == "upscale-4x"
    assert renamed.json()["technical_name"] == "Upscale 8x"
    conflict = await env.client.put(
        f"/api/pipelines/{pipeline['id']}",
        json={"technical_name": "RESTORE-FAST"},
    )
    assert conflict.status_code == 409

    for bad in ("", "   ", "bad/name", "bad\\name", "bad\x00name", "bad\nname", ".hidden", "x" * 101):
        response = await env.client.post(
            "/api/pipelines",
            json={
                "technical_name": bad,
                "stages": [{"worker": "realviformer", "options": {}}],
            },
        )
        assert response.status_code == 400, (bad, response.text)
    bad_display = await env.client.post(
        "/api/pipelines",
        json={
            "technical_name": "Valid",
            "display_name": "x" * 101,
            "stages": [{"worker": "realviformer", "options": {}}],
        },
    )
    assert bad_display.status_code == 400


async def test_enhanced_output_filename_and_snapshot_isolation(env):
    pipeline = await env.create_pipeline(
        "Upscale 4x", [{"worker": "realviformer", "options": {}}]
    )
    env.make_file("folder/Input Film.mkv")
    first = await env.add_local("folder/Input Film.mkv", pipeline["id"])
    assert first["output_relpath"] == "outputs/upscale-4x/Input Film - Enhanced (Upscale 4x).mkv"
    assert first["pipeline_snapshot"]["technical_name"] == "Upscale 4x"
    assert first["pipeline_snapshot"]["display_name"] is None
    assert first["pipeline_snapshot"]["slug"] == "upscale-4x"
    assert "name" not in first["pipeline_snapshot"]

    explicit = await env.add_local(
        "folder/Input Film.mkv", pipeline["id"], output_name="custom.mkv"
    )
    assert explicit["output_relpath"] == "outputs/upscale-4x/custom.mkv"

    updated = await env.client.put(
        f"/api/pipelines/{pipeline['id']}",
        json={"technical_name": "Upscale 8x", "display_name": "Upscale"},
    )
    assert updated.status_code == 200, updated.text
    second = await env.add_local("folder/Input Film.mkv", pipeline["id"])
    assert second["output_relpath"] == "outputs/upscale-4x/Input Film - Enhanced (Upscale 8x).mkv"
    assert second["pipeline_snapshot"]["technical_name"] == "Upscale 8x"
    assert second["pipeline_snapshot"]["display_name"] == "Upscale"

    # Collision suffix is added after the full enhanced filename.
    third = await env.add_local("folder/Input Film.mkv", pipeline["id"])
    assert third["output_relpath"] == "outputs/upscale-4x/Input Film - Enhanced (Upscale 8x) (2).mkv"

    # Rerun uses the item's snapshot technical name, not the edited pipeline.
    await env.wait_status(first["id"], "running")
    job = env.workers["realviformer"].active_job_id()
    for _ in range(200):
        if job:
            break
        await __import__("asyncio").sleep(0.01)
        job = env.workers["realviformer"].active_job_id()
    assert job
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(first["id"], "completed")
    rerun = await env.client.post(f"/api/items/{first['id']}/rerun")
    assert rerun.status_code == 201, rerun.text
    assert rerun.json()["pipeline_snapshot"]["technical_name"] == "Upscale 4x"
    assert rerun.json()["output_relpath"] == "outputs/upscale-4x/Input Film - Enhanced (Upscale 4x) (2).mkv"


def test_enhanced_output_filename_sanitizes_and_limits():
    assert engine_output_filename("Movie.mkv", "Upscale 4x") == "Movie - Enhanced (Upscale 4x).mkv"
    assert engine_output_filename("Movie: Part.mkv", "Cut: Director?") == (
        "Movie: Part - Enhanced (Cut Director).mkv"
    )
    long_source = "A" * 196 + ".mkv"
    name = engine_output_filename(long_source, "Very Long Technical Name " * 20)
    assert len(name.encode("utf-8")) <= 200
    assert " - Enhanced (" in name
    assert name.endswith(".mkv")
    assert not any(ch in name for ch in '<>:"/\\|?*')
    assert engine_output_filename("Movie.mkv", "***") == "Movie - Enhanced (pipeline).mkv"


def test_legacy_pipeline_and_snapshot_are_normalized(tmp_path: Path) -> None:
    from enhancia_server.config import Config
    from enhancia_server.db import MIGRATIONS
    from enhancia_server.engine import Engine

    config = Config(library_dir=tmp_path / "library", state_dir=tmp_path / "state")
    legacy_db = Database(config.db_path)
    with legacy_db.transaction():
        for statements in MIGRATIONS[:3]:
            for sql in statements:
                legacy_db.execute(sql)
        legacy_db.execute("PRAGMA user_version = 3")
        legacy_db.execute(
            "INSERT INTO pipelines(id, slug, name, stages, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                "pipe_legacy",
                "legacy-slug",
                "Legacy Display",
                json.dumps([{"worker": "realviformer", "options": {}}]),
                1.0,
                1.0,
            ),
        )
        columns = [
            "id", "kind", "session_id", "label", "source_relpath", "source_url", "queue",
            "position", "pipeline_slug", "pipeline_snapshot", "output_relpath", "status",
            "stage_index", "stages_state", "ready_at", "error", "download_state",
            "download_progress", "download_error", "jellyfin_item_id", "jellyfin_source_name",
            "jellyfin_delivery_state", "jellyfin_delivery_progress", "jellyfin_delivery_error",
            "jellyfin_delivery_path", "jellyfin_delivery_retry_at",
            "jellyfin_delivery_attempts", "created_at", "started_at", "finished_at",
            "updated_at",
        ]
        row = {
            "id": "item_legacy", "kind": "full", "session_id": None, "label": "old.mkv",
            "source_relpath": "old.mkv", "source_url": None, "queue": "normal", "position": 0,
            "pipeline_slug": "legacy-slug",
            "pipeline_snapshot": json.dumps({
                "pipeline_id": "pipe_legacy", "name": "Legacy Display",
                "slug": "legacy-slug", "stages": [{"worker": "realviformer", "options": {}}],
            }),
            "output_relpath": "legacy-slug/outputs/old.mkv", "status": "completed",
            "stage_index": 0, "stages_state": json.dumps([]), "ready_at": None, "error": None,
            "download_state": "none", "download_progress": 0.0, "download_error": None,
            "jellyfin_item_id": None, "jellyfin_source_name": None,
            "jellyfin_delivery_state": "none", "jellyfin_delivery_progress": 0.0,
            "jellyfin_delivery_error": None, "jellyfin_delivery_path": None,
            "jellyfin_delivery_retry_at": None, "jellyfin_delivery_attempts": 0,
            "created_at": 1.0, "started_at": 1.0, "finished_at": 2.0, "updated_at": 2.0,
        }
        legacy_db.execute(
            f"INSERT INTO items({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
            [row[c] for c in columns],
        )
    legacy_db.close()

    db2 = Database(config.db_path)
    db2.migrate()
    engine = Engine(db2, config)
    pipelines = engine.list_pipelines()
    legacy = next(p for p in pipelines if p["id"] == "pipe_legacy")
    assert legacy["technical_name"] == "Legacy Display"
    assert legacy["display_name"] is None
    item = engine._get_item("item_legacy")
    assert item is not None
    snapshot = item["pipeline_snapshot"]
    assert snapshot["technical_name"] == "Legacy Display"
    assert snapshot["display_name"] is None
    db2.close()
