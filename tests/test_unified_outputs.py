from __future__ import annotations

import json
from pathlib import Path

from enhancia_server.config import Config
from enhancia_server.db import Database
from enhancia_server.engine import Engine

from .conftest import Harness


async def test_full_run_outputs_live_under_outputs_pipeline_slug(env: Harness):
    first = await env.create_pipeline("First")
    second = await env.create_pipeline("Second")
    env.make_file("source.mkv")
    one = await env.add_local("source.mkv", first["id"])
    two = await env.add_local("source.mkv", second["id"])
    assert one["output_relpath"] == "outputs/first/source - Enhanced (First).mkv"
    assert two["output_relpath"] == "outputs/second/source - Enhanced (Second).mkv"
    assert one["pipeline_slug"] == "first"
    assert two["pipeline_slug"] == "second"
    assert (env.library / "outputs" / "first").is_dir()
    assert (env.library / "outputs" / "second").is_dir()
    assert not (env.library / "first").exists()
    assert not (env.library / "second").exists()

    # Different pipelines can reuse the same explicit filename in their own folder.
    explicit_one = await env.add_local("source.mkv", first["id"], output_name="shared.mkv")
    explicit_two = await env.add_local("source.mkv", second["id"], output_name="shared.mkv")
    assert explicit_one["output_relpath"] == "outputs/first/shared.mkv"
    assert explicit_two["output_relpath"] == "outputs/second/shared.mkv"
    conflict = await env.client.post(
        "/api/items",
        json={
            "source": {"type": "local", "path": "source.mkv"},
            "pipeline_id": first["id"],
            "output_name": "shared.mkv",
        },
    )
    assert conflict.status_code == 409


def test_legacy_outputs_move_under_outputs_pipeline_slug_and_history_updates(
    tmp_path: Path,
) -> None:
    config = Config(library_dir=tmp_path / "library", state_dir=tmp_path / "state")
    config.ensure_dirs()
    library = config.library_dir
    old_output = library / "legacy-pipe" / "outputs" / "Movie - Enhanced (Old).mkv"
    old_output.parent.mkdir(parents=True)
    old_output.write_bytes(b"old-output")
    unreferenced = library / "legacy-pipe" / "outputs" / "Extra - Enhanced (Old).mkv"
    unreferenced.write_bytes(b"extra")
    existing = library / "outputs" / "legacy-pipe" / "Movie - Enhanced (Old).mkv"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"existing-output")

    db = Database(config.db_path)
    db.migrate()
    item_columns = (
        "id, kind, session_id, label, source_relpath, source_url, queue, position, "
        "pipeline_slug, pipeline_snapshot, output_relpath, status, stage_index, "
        "stages_state, created_at, updated_at"
    )
    db.execute(
        f"INSERT INTO items({item_columns}) VALUES ({', '.join('?' for _ in range(16))})",
        (
            "item_legacy",
            "full",
            None,
            old_output.name,
            "uploads/Movie.mkv",
            None,
            "normal",
            0,
            "legacy-pipe",
            json.dumps(
                {
                    "pipeline_id": None,
                    "technical_name": "Old",
                    "display_name": None,
                    "slug": "legacy-pipe",
                    "stages": [{"worker": "realviformer", "options": {}}],
                }
            ),
            "legacy-pipe/outputs/Movie - Enhanced (Old).mkv",
            "completed",
            0,
            "[]",
            1.0,
            2.0,
        ),
    )
    db.execute(
        f"INSERT INTO items({item_columns}) VALUES ({', '.join('?' for _ in range(16))})",
        (
            "item_nested",
            "preview",
            None,
            old_output.name,
            "legacy-pipe/outputs/Movie - Enhanced (Old).mkv",
            None,
            None,
            0,
            "legacy-pipe",
            json.dumps(
                {
                    "pipeline_id": None,
                    "technical_name": "custom",
                    "display_name": "Custom",
                    "slug": "custom",
                    "stages": [],
                }
            ),
            "previews/session/candidate/Movie.mkv",
            "queued",
            0,
            "[]",
            1.0,
            2.0,
        ),
    )
    db.execute(
        "INSERT INTO preview_sessions(id, source_relpath, timestamp, duration, "
        "clip_relpath, clip_status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "prev_legacy",
            "legacy-pipe/outputs/Movie - Enhanced (Old).mkv",
            0.0,
            1.0,
            ".enhancia/work/sessions/prev_legacy/input.mkv",
            "ready",
            1.0,
        ),
    )

    engine = Engine(db, config)
    moved = library / "outputs" / "legacy-pipe" / "Movie - Enhanced (Old) (2).mkv"
    assert moved.read_bytes() == b"old-output"
    assert (
        library / "outputs" / "legacy-pipe" / "Extra - Enhanced (Old).mkv"
    ).read_bytes() == b"extra"
    assert existing.read_bytes() == b"existing-output"
    assert not old_output.exists()
    assert not (library / "legacy-pipe" / "outputs").exists()
    assert not (library / "legacy-pipe").exists()
    item = engine._get_item("item_legacy")
    assert item is not None
    assert item["output_relpath"] == "outputs/legacy-pipe/Movie - Enhanced (Old) (2).mkv"
    nested = engine._get_item("item_nested")
    assert nested is not None
    assert nested["source_relpath"] == "outputs/legacy-pipe/Movie - Enhanced (Old) (2).mkv"
    assert nested["label"] == "Movie - Enhanced (Old) (2).mkv"
    session = db.fetchone(
        "SELECT source_relpath FROM preview_sessions WHERE id = ?", ("prev_legacy",)
    )
    assert session["source_relpath"] == "outputs/legacy-pipe/Movie - Enhanced (Old) (2).mkv"
    db.close()
