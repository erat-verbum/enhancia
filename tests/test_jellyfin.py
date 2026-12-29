from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx

from enhancia_server.api import create_app
from enhancia_server.config import Config
from enhancia_server.db import Database
from enhancia_server.engine import (
    Engine,
    jellyfin_delivery_filename,
    jellyfin_original_filename,
)
from enhancia_server.workerspec import WORKER_IDS

from .conftest import FakeClock, Harness
from .fake_jellyfin import FakeJellyfin
from .fake_worker import FakeWorker
from .media_utils import make_tiny_mkv
from .test_queues_preemption import active_job_for_item
from .test_restart import wait_item as wait_app_item

ITEM_ID = "11111111111111111111111111111111"
ITEM_ID_TWO = "22222222222222222222222222222222"
LIB_ID = "33333333333333333333333333333333"


async def configure_jellyfin(
    env: Harness, fake: FakeJellyfin, *, api_key: str = "test-key"
) -> None:
    await env.update_settings(jellyfin={"url": fake.url, "api_key": api_key})


async def wait_thread_event(event: threading.Event, timeout: float = 4.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if event.is_set():
            return True
        await asyncio.sleep(0.01)
    return False


def virtual_folder_request_count(fake: FakeJellyfin) -> int:
    return sum(
        1
        for method, path in fake.requests
        if method == "GET" and path.split("?", 1)[0] == "/Library/VirtualFolders"
    )


def last_items_request_params(fake: FakeJellyfin) -> dict[str, list[str]]:
    path = next(
        path
        for method, path in reversed(fake.requests)
        if method == "GET" and path.startswith("/Items?")
    )
    return parse_qs(urlsplit(path).query)


def test_jellyfin_delivery_filename_sanitizes_and_limits() -> None:
    assert (
        jellyfin_delivery_filename("Movie (2021).mkv", "Upscale")
        == "Movie (2021) - Enhanced (Upscale).mkv"
    )
    assert (
        jellyfin_delivery_filename("Show S01E01.mkv", 'Cut: Director?')
        == "Show S01E01 - Enhanced (Cut Director).mkv"
    )
    long_label = "Very Long Pipeline Name " * 20
    name = jellyfin_delivery_filename("Movie (2021).mkv", long_label)
    assert len(name.encode("utf-8")) <= 200
    assert name.startswith("Movie (2021) - Enhanced (")
    assert name.endswith(".mkv")
    assert not any(ch in name for ch in '<>:"/\\|?*')
    # Empty/symbol-only pipeline labels still produce a usable version name.
    assert jellyfin_delivery_filename("Movie.mkv", "***") == "Movie - Enhanced (pipeline).mkv"
    # Source stems and pipeline labels are both sanitized to the plugin contract.
    sanitized = jellyfin_delivery_filename("Movie: Part\u00851.mkv", "Cut\u0085: Director?")
    assert sanitized == "Movie Part 1 - Enhanced (Cut Director).mkv"
    assert not any(ch in sanitized for ch in '<>:"/\\|?*')
    assert not any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in sanitized)
    # A source name at the 200-byte limit still leaves room for the suffix.
    boundary = jellyfin_delivery_filename("A" * 196 + ".mkv", "Upscale")
    assert len(boundary.encode("utf-8")) <= 200
    assert boundary.endswith(".mkv")


def test_engine_recover_resets_uploading_jellyfin_delivery(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    clock = FakeClock()
    config = Config(library_dir=library, state_dir=tmp_path / "state")
    db = Database(config.db_path)
    db.migrate()
    engine = Engine(db, config, clock=clock)
    pipeline = engine.create_pipeline(
        "Upscale", [{"worker": "realviformer", "options": {}}]
    )
    item = engine.add_item(
        source={
            "type": "jellyfin",
            "item_id": ITEM_ID,
            "filename": "Movie (2021).mkv",
        },
        pipeline_id=pipeline["id"],
    )
    with db.transaction():
        db.execute(
            "UPDATE items SET status = 'completed', jellyfin_delivery_state = 'uploading', "
            "jellyfin_delivery_progress = 55, jellyfin_delivery_error = 'temporary' "
            "WHERE id = ?",
            (item["id"],),
        )
    db.close()

    db2 = Database(config.db_path)
    db2.migrate()
    engine2 = Engine(db2, config, clock=clock)
    recovered = engine2._get_item(item["id"])
    assert recovered is not None
    assert recovered["jellyfin_delivery_state"] == "pending"
    assert recovered["jellyfin_delivery_progress"] == 0.0
    assert recovered["jellyfin_delivery_error"] is None
    assert recovered["jellyfin_delivery_retry_at"] == 0.0
    db2.close()


async def test_jellyfin_settings_redaction_connection_and_browsing(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    movie = movie_dir / "Movie (2021).mkv"
    movie.write_bytes(b"movie-bytes")
    show_dir = media_root / "Shows" / "Show" / "Season 01"
    show_dir.mkdir(parents=True)
    episode = show_dir / "Show S01E02.mkv"
    episode.write_bytes(b"episode-bytes")
    other = media_root / "Movies" / "Other.mp4"
    other.write_bytes(b"mp4-bytes")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, movie, name="Movie", ProductionYear=2021)
        fake.add_item(
            ITEM_ID_TWO,
            episode,
            name="Episode Name",
            item_type="Episode",
            SeriesName="Show",
            ParentIndexNumber=1,
            IndexNumber=2,
        )
        fake.add_item(
            "44444444444444444444444444444444",
            other,
            name="Other",
            item_type="Movie",
        )

        state = await env.get_state()
        assert state["jellyfin"] == {"configured": False, "api_key_set": False}
        assert state["settings"]["jellyfin"] == {"url": "", "api_key": ""}
        unconfigured = await env.client.get("/api/jellyfin/libraries")
        assert unconfigured.status_code == 422

        # Invalid URL/key are rejected without touching stored settings.
        base = (await env.get_state())["settings"]
        bad_url = await env.client.put(
            "/api/settings",
            json={**base, "jellyfin": {"url": "ftp://jellyfin", "api_key": "test-key"}},
        )
        assert bad_url.status_code == 400
        bad_key = await env.client.put(
            "/api/settings",
            json={**base, "jellyfin": {"url": fake.url, "api_key": 'bad"key'}},
        )
        assert bad_key.status_code == 400
        non_ascii_key = await env.client.put(
            "/api/settings",
            json={**base, "jellyfin": {"url": fake.url, "api_key": "kéy"}},
        )
        assert non_ascii_key.status_code == 400
        bad_space_url = await env.client.put(
            "/api/settings",
            json={**base, "jellyfin": {"url": "http://foo bar:8096", "api_key": "test-key"}},
        )
        assert bad_space_url.status_code == 400

        saved = await env.client.put(
            "/api/settings",
            json={**base, "jellyfin": {"url": fake.url + "/", "api_key": "test-key"}},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["jellyfin"] == {"url": fake.url, "api_key": ""}
        state = await env.get_state()
        assert state["jellyfin"] == {"configured": True, "api_key_set": True}
        assert state["settings"]["jellyfin"] == {"url": fake.url, "api_key": ""}

        # Saving unrelated settings with the redacted blank key preserves the stored key.
        await env.update_settings(inter_stage_delay_seconds=1)
        state = await env.get_state()
        assert state["jellyfin"]["api_key_set"] is True
        assert state["jellyfin"]["configured"] is True

        tested = await env.client.post("/api/jellyfin/test")
        assert tested.status_code == 200, tested.text
        body = tested.json()
        assert body["server_name"] == "Fake Jellyfin"
        assert body["version"] == "12.4.0"
        assert body["library_count"] == 1
        assert body["plugin_ready"] is True
        assert body["plugin_version"] == "1.2.0.0"

        wrong_key = await env.client.post(
            "/api/jellyfin/test", json={"url": fake.url, "api_key": "wrong-key"}
        )
        assert wrong_key.status_code == 502
        assert "rejected" in wrong_key.json()["detail"].lower()

        libraries = await env.client.get("/api/jellyfin/libraries")
        assert libraries.status_code == 200
        assert libraries.json() == [
            {"id": LIB_ID, "name": "Movies", "collection_type": "movies"}
        ]

        items = await env.client.get(
            "/api/jellyfin/items", params={"library_id": LIB_ID, "search": "Movie"}
        )
        assert items.status_code == 200, items.text
        listing = items.json()
        assert listing["total"] == 1
        assert len(listing["items"]) == 1
        assert listing["items"][0]["id"] == ITEM_ID
        assert listing["items"][0]["label"] == "Movie (2021)"
        assert listing["items"][0]["filename"] == "Movie (2021).mkv"
        assert listing["items"][0]["mkv"] is True

        episode_items = await env.client.get(
            "/api/jellyfin/items", params={"library_id": LIB_ID, "search": "Show"}
        )
        assert episode_items.status_code == 200
        ep = episode_items.json()["items"][0]
        assert ep["label"] == "Show S01E02 - Episode Name"
        assert ep["season"] == 1 and ep["episode"] == 2

        paged = await env.client.get(
            "/api/jellyfin/items", params={"library_id": LIB_ID, "start": 1, "limit": 1}
        )
        assert paged.status_code == 200
        assert paged.json()["total"] == 3
        assert len(paged.json()["items"]) == 1

        hidden = media_root / "Movies" / "Hidden" / ".hidden.mkv"
        hidden.parent.mkdir(parents=True)
        hidden.write_bytes(b"hidden")
        fake.add_item("55555555555555555555555555555555", hidden, name="Hidden")
        hidden_items = await env.client.get(
            "/api/jellyfin/items", params={"library_id": LIB_ID, "search": "Hidden"}
        )
        assert hidden_items.status_code == 200
        assert hidden_items.json()["items"][0]["mkv"] is False
        fake.items.pop("55555555555555555555555555555555")

        detail = await env.client.get(f"/api/jellyfin/items/{ITEM_ID}")
        assert detail.status_code == 200
        assert detail.json()["filename"] == "Movie (2021).mkv"

        missing = await env.client.get("/api/jellyfin/items/99999999999999999999999999999999")
        assert missing.status_code == 502

        # Plugin missing is reported as a warning, not a connection failure.
        fake.plugin = False
        tested_missing = await env.client.post("/api/jellyfin/test")
        assert tested_missing.status_code == 200
        assert tested_missing.json()["plugin_ready"] is False
        assert tested_missing.json()["plugin_error"]
        fake.plugin = True

        # Non-MKV items cannot be used as sources.
        pipeline = await env.create_pipeline("Upscale")
        non_mkv = await env.client.post(
            "/api/items",
            json={
                "source": {
                    "type": "jellyfin",
                    "item_id": "44444444444444444444444444444444",
                },
                "pipeline_id": pipeline["id"],
            },
        )
        assert non_mkv.status_code == 400
        assert "MKV" in non_mkv.json()["detail"]

        # Clearing the stored key disables Jellyfin.
        cleared = await env.client.put(
            "/api/settings",
            json={
                **state["settings"],
                "jellyfin": {
                    "url": fake.url,
                    "api_key": "",
                    "clear_api_key": True,
                },
            },
        )
        assert cleared.status_code == 200, cleared.text
        state = await env.get_state()
        assert state["jellyfin"]["api_key_set"] is False
        assert state["jellyfin"]["configured"] is False
        no_key = await env.client.post("/api/jellyfin/test")
        assert no_key.status_code == 422
        assert "API key" in no_key.json()["detail"]
    finally:
        fake.stop()


async def test_jellyfin_browsing_large_library_filters_sorts_caches_and_pages(
    env: Harness,
) -> None:
    fake = FakeJellyfin(env.root / "jellyfin-large")
    lib_id = "33333333333333333333333333333333"
    try:
        fake.add_library(lib_id, "Mixed")
        for index in range(1200):
            if index % 6 == 0:
                item_type = "Episode"
                extra = {
                    "SeriesName": "Bulk Show",
                    "ParentIndexNumber": 1,
                    "IndexNumber": index // 6 + 1,
                }
            elif index % 6 == 1:
                item_type = "Video"
                extra = {}
            else:
                item_type = "Movie"
                extra = {"ProductionYear": 2000 + index % 25}
            fake.add_item(
                f"{index + 1000:032x}",
                fake.media_root / f"Mixed {index:04d}.mkv",
                name=f"Mixed {index:04d}",
                library_id=lib_id,
                item_type=item_type,
                DateCreated=(
                    f"2024-{1 + index % 12:02d}-{1 + index % 28:02d}T00:00:00Z"
                ),
                **extra,
            )
        await configure_jellyfin(env, fake)

        libraries = await env.client.get("/api/jellyfin/libraries")
        assert libraries.status_code == 200, libraries.text
        assert [entry["name"] for entry in libraries.json()] == ["Mixed"]
        assert virtual_folder_request_count(fake) == 1

        first = await env.client.get(
            "/api/jellyfin/items", params={"library_id": lib_id, "limit": 50}
        )
        assert first.status_code == 200, first.text
        first_body = first.json()
        assert first_body["total"] == 1200
        assert len(first_body["items"]) == 50
        assert [entry["name"] for entry in first_body["items"][:3]] == [
            "Mixed 0000",
            "Mixed 0001",
            "Mixed 0002",
        ]
        assert virtual_folder_request_count(fake) == 1

        second = await env.client.get(
            "/api/jellyfin/items",
            params={
                "library_id": lib_id,
                "start": 50,
                "limit": 50,
                "with_total": "false",
            },
        )
        assert second.status_code == 200, second.text
        second_body = second.json()
        assert second_body["total"] is None
        assert second_body["items"][0]["name"] == "Mixed 0050"
        assert len(second_body["items"]) == 50
        assert last_items_request_params(fake)["EnableTotalRecordCount"] == ["false"]
        assert virtual_folder_request_count(fake) == 1

        for item_type, expected_total, include_types in [
            ("movies", 800, "Movie"),
            ("episodes", 200, "Episode"),
            ("other", 200, "Video,MusicVideo,HomeVideo"),
        ]:
            filtered = await env.client.get(
                "/api/jellyfin/items",
                params={
                    "library_id": lib_id,
                    "item_type": item_type,
                    "limit": 1,
                },
            )
            assert filtered.status_code == 200, filtered.text
            assert filtered.json()["total"] == expected_total
            params = last_items_request_params(fake)
            assert params["IncludeItemTypes"] == [include_types]

        bad_type = await env.client.get(
            "/api/jellyfin/items",
            params={"library_id": lib_id, "item_type": "shows"},
        )
        assert bad_type.status_code == 400
        assert "item_type" in bad_type.json()["detail"]

        by_year = await env.client.get(
            "/api/jellyfin/items",
            params={"library_id": lib_id, "sort": "year", "limit": 50},
        )
        assert by_year.status_code == 200, by_year.text
        assert by_year.json()["items"][0]["name"] == "Mixed 1199"
        sort_params = last_items_request_params(fake)
        assert sort_params["SortBy"] == ["ProductionYear,SortName"]
        assert sort_params["SortOrder"] == ["Descending"]

        recent = await env.client.get(
            "/api/jellyfin/items",
            params={"library_id": lib_id, "sort": "recent", "limit": 1},
        )
        assert recent.status_code == 200, recent.text
        recent_params = last_items_request_params(fake)
        assert recent_params["SortBy"] == ["DateCreated"]
        assert recent_params["SortOrder"] == ["Descending"]

        bad_sort = await env.client.get(
            "/api/jellyfin/items",
            params={"library_id": lib_id, "sort": "random"},
        )
        assert bad_sort.status_code == 400
        assert "sort" in bad_sort.json()["detail"]

        refreshed = await env.client.get(
            "/api/jellyfin/libraries", params={"refresh": "true"}
        )
        assert refreshed.status_code == 200, refreshed.text
        assert virtual_folder_request_count(fake) == 2
        followed = await env.client.get(
            "/api/jellyfin/items", params={"library_id": lib_id, "limit": 1}
        )
        assert followed.status_code == 200
        assert virtual_folder_request_count(fake) == 2

        env.clock.advance(61)
        expired = await env.client.get(
            "/api/jellyfin/items", params={"library_id": lib_id, "limit": 1}
        )
        assert expired.status_code == 200
        assert virtual_folder_request_count(fake) == 3
    finally:
        fake.stop()


async def test_jellyfin_browsing_fetches_locations_once_across_concurrent_pages(
    env: Harness,
) -> None:
    fake = FakeJellyfin(env.root / "jellyfin-concurrent")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, fake.media_root / "Movie.mkv", name="Movie")
        await configure_jellyfin(env, fake)
        responses = await asyncio.gather(
            *[
                env.client.get(
                    "/api/jellyfin/items",
                    params={"library_id": LIB_ID, "limit": 1},
                )
                for _ in range(5)
            ]
        )
        assert all(response.status_code == 200 for response in responses)
        assert all(response.json()["total"] == 1 for response in responses)
        assert virtual_folder_request_count(fake) == 1
        item_requests = [
            path
            for method, path in fake.requests
            if method == "GET" and path.startswith("/Items?")
        ]
        assert len(item_requests) == 5
    finally:
        fake.stop()


async def test_jellyfin_plugin_queue_context_enqueue_and_status(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    movie = movie_dir / "Movie (2021).mkv"
    movie.write_bytes(b"movie-bytes")
    other = media_root / "Movies" / "Other.mp4"
    other.write_bytes(b"mp4-bytes")
    show_dir = media_root / "Shows" / "Show"
    show_dir.mkdir(parents=True)
    episode_one = show_dir / "Show S01E01.mkv"
    episode_one.write_bytes(b"episode-one")
    episode_two = show_dir / "Show S01E02.mkv"
    episode_two.write_bytes(b"episode-two")
    episode_three = show_dir / "Show S01E03.mp4"
    episode_three.write_bytes(b"episode-three")
    series_id = "66666666666666666666666666666666"
    episode_two_id = "77777777777777777777777777777777"
    episode_three_id = "88888888888888888888888888888888"
    other_id = "99999999999999999999999999999999"
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, movie, name="Movie", ProductionYear=2021)
        fake.add_item(other_id, other, name="Other", item_type="Movie")
        fake.add_item(
            ITEM_ID_TWO,
            episode_one,
            name="Episode One",
            item_type="Episode",
            SeriesName="Show",
            ParentIndexNumber=1,
            IndexNumber=1,
            ParentId=series_id,
        )
        fake.add_item(
            episode_two_id,
            episode_two,
            name="Episode Two",
            item_type="Episode",
            SeriesName="Show",
            ParentIndexNumber=1,
            IndexNumber=2,
            ParentId=series_id,
        )
        fake.add_item(
            episode_three_id,
            episode_three,
            name="Episode Three",
            item_type="Episode",
            SeriesName="Show",
            ParentIndexNumber=1,
            IndexNumber=3,
            ParentId=series_id,
        )
        fake.add_item(series_id, show_dir, name="Show", item_type="Series")
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        # Add a second named pipeline via HTTP to verify labels/options are returned.
        second = await env.client.post(
            "/api/pipelines",
            json={
                "technical_name": "Clean",
                "display_name": "Clean Display",
                "stages": [{"worker": "realviformer", "options": {}}],
            },
        )
        assert second.status_code == 201, second.text

        movie_context = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")
        assert movie_context.status_code == 200, movie_context.text
        body = movie_context.json()
        assert body["item"] == {
            "id": ITEM_ID,
            "type": "Movie",
            "label": "Movie (2021)",
            "mkv": True,
            "queueable": True,
            "reason": None,
            "target_count": 1,
            "skipped_count": 0,
            "available_count": 1,
            "sources": [
                {
                    "id": ITEM_ID,
                    "name": "Movie (2021)",
                    "filename": "Movie (2021).mkv",
                    "mkv": True,
                    "default": True,
                    "size": len(b"movie-bytes"),
                }
            ],
        }
        assert body["active_jobs"] == []
        assert body["last_job"] is None
        assert {p["id"] for p in body["pipelines"]} == {
            pipeline["id"],
            second.json()["id"],
        }
        clean = next(
            p for p in body["pipelines"] if p["id"] == second.json()["id"]
        )
        assert clean["technical_name"] == "Clean"
        assert clean["display_name"] == "Clean Display"

        non_mkv = await env.client.get(f"/api/jellyfin/queue/{other_id}")
        assert non_mkv.status_code == 200, non_mkv.text
        assert non_mkv.json()["item"]["queueable"] is False
        assert "MKV" in non_mkv.json()["item"]["reason"]
        non_mkv_post = await env.client.post(
            f"/api/jellyfin/queue/{other_id}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert non_mkv_post.status_code == 400
        assert "MKV" in non_mkv_post.json()["detail"]

        series_context = await env.client.get(f"/api/jellyfin/queue/{series_id}")
        assert series_context.status_code == 200, series_context.text
        series = series_context.json()["item"]
        assert series["type"] == "Series"
        assert series["label"] == "Show"
        assert series["queueable"] is True
        assert series["target_count"] == 2
        assert series["skipped_count"] == 1
        assert series["available_count"] == 2

        episode_context = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID_TWO}")
        assert episode_context.status_code == 200, episode_context.text
        assert episode_context.json()["item"]["type"] == "Episode"
        assert episode_context.json()["item"]["target_count"] == 1

        created = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={"pipeline_id": pipeline["id"], "queue": "priority"},
        )
        assert created.status_code == 201, created.text
        assert created.json()["added"] == 1
        assert created.json()["skipped_active"] == 0
        created_item_id = created.json()["item_ids"][0]
        queued = await env.wait_item(
            created_item_id,
            lambda entry: entry["status"] in ("downloading", "queued", "running"),
        )
        assert queued["jellyfin_item_id"] == ITEM_ID
        assert queued["queue"] == "priority"

        active_context = (await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")).json()
        assert active_context["item"]["available_count"] == 0
        assert len(active_context["active_jobs"]) == 1
        assert active_context["active_jobs"][0]["id"] == created_item_id
        assert active_context["active_jobs"][0]["pipeline_name"] == "Upscale"
        assert active_context["active_jobs"][0]["can_cancel"] is True
        assert active_context["last_job"]["id"] == created_item_id

        duplicate = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert duplicate.status_code == 409
        assert "already" in duplicate.json()["detail"]

        cancelled = await env.client.post(f"/api/items/{created_item_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        after_cancel = (await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")).json()
        assert after_cancel["item"]["available_count"] == 1
        assert after_cancel["active_jobs"] == []
        assert after_cancel["last_job"]["status"] == "cancelled"
        assert after_cancel["last_job"]["can_cancel"] is False

        series_created = await env.client.post(
            f"/api/jellyfin/queue/{series_id}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert series_created.status_code == 201, series_created.text
        assert series_created.json()["added"] == 2
        assert len(series_created.json()["item_ids"]) == 2
        after_series = (await env.client.get(f"/api/jellyfin/queue/{series_id}")).json()
        assert after_series["item"]["available_count"] == 0
        assert len(after_series["active_jobs"]) == 2
        assert {
            job["jellyfin_item_id"] for job in after_series["active_jobs"]
        } == {ITEM_ID_TWO, episode_two_id}
        series_duplicate = await env.client.post(
            f"/api/jellyfin/queue/{series_id}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert series_duplicate.status_code == 409
        assert "already" in series_duplicate.json()["detail"]
    finally:
        fake.stop()


async def test_jellyfin_queue_summary_reports_stage_progress_and_overall_eta(
    env: Harness,
) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    movie = movie_dir / "Movie (2021).mkv"
    movie.write_bytes(b"movie-bytes")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, movie, name="Movie", ProductionYear=2021)
        await configure_jellyfin(env, fake)
        await env.update_settings(inter_stage_delay_seconds=30)
        pipeline = await env.create_pipeline(
            "Two Stage",
            [
                {"worker": "flashvsrplus", "options": {"mode": "4x-3x"}},
                {"worker": "subtitleconverter", "options": {}},
            ],
        )
        created = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["item_ids"][0]
        running = await env.wait_item(
            item_id,
            lambda entry: entry["status"] in ("queued", "running"),
            timeout=5,
        )
        job_id = await active_job_for_item(env, "flashvsrplus", running)
        env.workers["flashvsrplus"].set_progress(job_id, 40, 90)

        loop = asyncio.get_running_loop()
        deadline = loop.time() + 3.0
        body: dict | None = None
        while loop.time() < deadline:
            response = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")
            assert response.status_code == 200, response.text
            candidate = response.json()["active_jobs"]
            if (
                candidate
                and candidate[0]["stages"][0]["percent"] == 40.0
                and candidate[0]["stages"][0]["eta_seconds"] == 90
            ):
                body = response.json()
                break
            await asyncio.sleep(0.01)
        assert body is not None, "stage progress/ETA was not exposed in queue context"
        job = body["active_jobs"][0]
        assert job["can_pause"] is True
        assert job["can_resume"] is False
        assert job["can_cancel"] is True
        assert job["percent"] == 20.0
        assert job["stages"][0]["label"] == "FlashVSR+"
        assert job["stages"][0]["status"] == "running"
        assert job["stages"][0]["percent"] == 40.0
        assert job["stages"][0]["eta_seconds"] == 90
        assert job["stages"][0]["error"] is None
        assert job["stages"][1]["label"] == "Subtitle converter"
        assert job["stages"][1]["status"] == "pending"
        assert job["stages"][1]["percent"] == 0.0
        assert job["stages"][1]["eta_seconds"] is None
        # Current-stage ETA plus the inter-stage delay before the remaining stage.
        assert job["eta_seconds"] == 120
        assert job["eta_at"] is not None
        assert (
            datetime.fromisoformat(job["eta_at"]).timestamp()
            - env.clock()
            == 120
        )

        await env.update_settings(inter_stage_delay_seconds=0)
        env.workers["flashvsrplus"].complete_job(job_id)
        stage_two = await env.wait_item(
            item_id,
            lambda entry: entry["stage_index"] == 1 and entry["status"] == "running",
            timeout=5,
        )
        sub_job = await active_job_for_item(env, "subtitleconverter", stage_two)
        env.workers["subtitleconverter"].fail_job(
            sub_job, "no matching VobSub subtitle tracks to convert"
        )
        await env.wait_item(item_id, lambda entry: entry["status"] == "failed")
        failed_context = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")
        assert failed_context.status_code == 200, failed_context.text
        last_job = failed_context.json()["last_job"]
        assert last_job["can_pause"] is False
        assert last_job["can_resume"] is False
        assert last_job["can_cancel"] is False
        assert last_job["status"] == "failed"
        assert last_job["error"] == "no matching VobSub subtitle tracks to convert"
        assert last_job["eta_seconds"] is None
        assert last_job["eta_at"] is None
        assert last_job["stages"][0]["label"] == "FlashVSR+"
        assert last_job["stages"][0]["status"] == "completed"
        assert last_job["stages"][0]["percent"] == 100.0
        assert last_job["stages"][1]["label"] == "Subtitle converter"
        assert last_job["stages"][1]["status"] == "failed"
        assert (
            last_job["stages"][1]["error"]
            == "no matching VobSub subtitle tracks to convert"
        )
    finally:
        fake.stop()


async def test_jellyfin_queue_reports_pause_and_resume_capabilities(
    env: Harness,
) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    movie = movie_dir / "Movie (2021).mkv"
    movie.write_bytes(b"movie-bytes")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, movie, name="Movie", ProductionYear=2021)
        await configure_jellyfin(env, fake)
        env.workers["realviformer"].suspend_immediate = True
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        created = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["item_ids"][0]
        await env.wait_item(
            item_id,
            lambda entry: entry["status"] == "running",
            timeout=5,
        )
        running = (await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")).json()
        assert running["active_jobs"][0]["can_pause"] is True
        assert running["active_jobs"][0]["can_resume"] is False

        paused = await env.client.post(f"/api/items/{item_id}/pause")
        assert paused.status_code == 200, paused.text
        await env.wait_item(item_id, lambda entry: entry["status"] == "paused")
        paused_context = (await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")).json()
        paused_job = paused_context["active_jobs"][0]
        assert paused_job["status"] == "paused"
        assert paused_job["can_pause"] is False
        assert paused_job["can_resume"] is True
        assert paused_job["can_cancel"] is True

        resumed = await env.client.post(f"/api/items/{item_id}/resume")
        assert resumed.status_code == 200, resumed.text
        await env.wait_item(item_id, lambda entry: entry["status"] == "running")
        resumed_context = (await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")).json()
        resumed_job = resumed_context["active_jobs"][0]
        assert resumed_job["can_pause"] is True
        assert resumed_job["can_resume"] is False
        await env.client.post(f"/api/items/{item_id}/cancel")
        await env.wait_status(item_id, "cancelled")
    finally:
        env.workers["realviformer"].suspend_immediate = False
        fake.stop()


async def test_jellyfin_source_downloads_completes_and_delivers_versions(
    env: Harness,
) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie (2021).mkv"
    original.write_bytes(b"original-jellyfin-media")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
                "queue": "normal",
                "source_name": "Custom Source.mkv",
            },
        )
        assert created.status_code == 201, created.text
        item = created.json()
        assert item["status"] == "downloading"
        assert item["source_relpath"] == "jellyfin/Custom Source.mkv"
        assert item["jellyfin_item_id"] == ITEM_ID
        assert item["jellyfin_delivery_state"] == "scheduled"

        queued = await env.wait_item(
            item["id"], lambda entry: entry["status"] in ("queued", "running")
        )
        assert (env.library / "jellyfin" / "Custom Source.mkv").read_bytes() == (
            original.read_bytes()
        )
        assert original.read_bytes() == b"original-jellyfin-media"

        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)
        delivered = await env.wait_item(
            item["id"], lambda entry: entry["jellyfin_delivery_state"] == "delivered"
        )
        expected = movie_dir / "Movie (2021) - Enhanced (Upscale).mkv"
        assert expected.is_file()
        assert expected.read_bytes() == (
            env.library / delivered["output_relpath"]
        ).read_bytes()
        assert delivered["jellyfin_delivery_path"] == str(expected)
        assert delivered["jellyfin_delivery_progress"] == 100.0
        assert delivered["jellyfin_delivery_error"] is None
        assert original.read_bytes() == b"original-jellyfin-media"
        assert fake.library_updates == [str(expected)]

        # Re-running the same Jellyfin-sourced item delivers another version.
        rerun = await env.client.post(
            f"/api/items/{item['id']}/rerun", json={"queue": "normal"}
        )
        assert rerun.status_code == 201, rerun.text
        second = rerun.json()
        queued_second = await env.wait_item(
            second["id"], lambda entry: entry["status"] in ("queued", "running")
        )
        job2 = await active_job_for_item(env, "realviformer", queued_second)
        env.workers["realviformer"].complete_job(job2)
        delivered_second = await env.wait_item(
            second["id"],
            lambda entry: entry["jellyfin_delivery_state"] == "delivered",
        )
        expected_second = movie_dir / "Movie (2021) - Enhanced (Upscale) 2.mkv"
        assert expected_second.is_file()
        assert delivered_second["jellyfin_delivery_path"] == str(expected_second)
    finally:
        fake.stop()


async def test_jellyfin_delivery_retries_transient_and_manual_permanent_retry(
    env: Harness,
) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie (2021).mkv"
    original.write_bytes(b"source")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        fake.fail_after_store_once = True
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        item_id = created.json()["id"]
        queued = await env.wait_item(item_id, lambda i: i["status"] in ("queued", "running"))
        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)

        pending = await env.wait_item(
            item_id,
            lambda i: i["jellyfin_delivery_state"] == "pending"
            and bool(i["jellyfin_delivery_error"]),
        )
        assert "503" in pending["jellyfin_delivery_error"]
        assert pending["can_retry_jellyfin"] is True
        assert (movie_dir / "Movie (2021) - Enhanced (Upscale).mkv").is_file()
        # Not retried before the backoff expires.
        await asyncio.sleep(0.06)
        still = await env.item(item_id)
        assert still["jellyfin_delivery_state"] == "pending"
        assert len(fake.uploads) == 1

        env.clock.advance(1.5)
        delivered = await env.wait_item(
            item_id, lambda i: i["jellyfin_delivery_state"] == "delivered"
        )
        expected = movie_dir / "Movie (2021) - Enhanced (Upscale).mkv"
        assert delivered["jellyfin_delivery_path"] == str(expected)
        assert len(fake.uploads) == 1
        versions = sorted(
            path.name
            for path in movie_dir.glob("Movie (2021) - *.mkv")
        )
        assert versions == ["Movie (2021) - Enhanced (Upscale).mkv"]

        # A permanent 4xx failure stops retrying and can be retried manually.
        fake.fail_next_upload_status = 400
        rerun = await env.client.post(
            f"/api/items/{item_id}/rerun", json={"queue": "normal"}
        )
        assert rerun.status_code == 201
        rerun_id = rerun.json()["id"]
        queued2 = await env.wait_item(rerun_id, lambda i: i["status"] in ("queued", "running"))
        job2 = await active_job_for_item(env, "realviformer", queued2)
        env.workers["realviformer"].complete_job(job2)
        failed = await env.wait_item(
            rerun_id, lambda i: i["jellyfin_delivery_state"] == "failed"
        )
        assert "400" in failed["jellyfin_delivery_error"]
        assert failed["can_retry_jellyfin"] is True
        assert not (movie_dir / "Movie (2021) - Enhanced (Upscale) 2.mkv").exists()

        retried = await env.client.post(f"/api/items/{rerun_id}/jellyfin-retry")
        assert retried.status_code == 200, retried.text
        delivered2 = await env.wait_item(
            rerun_id, lambda i: i["jellyfin_delivery_state"] == "delivered"
        )
        expected2 = movie_dir / "Movie (2021) - Enhanced (Upscale) 2.mkv"
        assert delivered2["jellyfin_delivery_path"] == str(expected2)
        assert expected2.is_file()
        assert len(fake.uploads) == 2
    finally:
        fake.stop()


async def test_jellyfin_delivery_blocks_delete_while_uploading(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"source")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie")
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        item_id = created.json()["id"]
        queued = await env.wait_item(item_id, lambda i: i["status"] in ("queued", "running"))
        job = await active_job_for_item(env, "realviformer", queued)

        upload_gate = threading.Event()
        fake.upload_gate = upload_gate
        fake.upload_entered.clear()
        env.workers["realviformer"].complete_job(job)
        await env.wait_item(
            item_id, lambda i: i["jellyfin_delivery_state"] == "uploading"
        )
        assert await wait_thread_event(fake.upload_entered)
        blocked = await env.client.get("/api/state")
        serialized = next(i for i in blocked.json()["items"] if i["id"] == item_id)
        assert serialized["can_delete"] is False
        deleted = await env.client.delete(f"/api/items/{item_id}")
        assert deleted.status_code == 409
        retry_uploading = await env.client.post(f"/api/items/{item_id}/jellyfin-retry")
        assert retry_uploading.status_code == 409
        assert "already in progress" in retry_uploading.json()["detail"]
        # Renaming or deleting the output while it is uploading must also be blocked.
        rename_output = await env.client.patch(
            "/api/library/file",
            json={"path": serialized["output_relpath"], "name": "renamed-output.mkv"},
        )
        assert rename_output.status_code == 409
        delete_output = await env.client.delete(
            "/api/library/file", params={"path": serialized["output_relpath"]}
        )
        assert delete_output.status_code == 409

        upload_gate.set()
        delivered = await env.wait_item(
            item_id, lambda i: i["jellyfin_delivery_state"] == "delivered"
        )
        delivered_path = Path(delivered["jellyfin_delivery_path"])
        assert delivered_path.is_file()
        fake.upload_gate = None
        removed = await env.client.delete(f"/api/items/{item_id}")
        assert removed.status_code == 204
        assert delivered_path.is_file()
        assert (env.library / delivered["output_relpath"]).is_file()
    finally:
        if fake.upload_gate is not None:
            fake.upload_gate.set()
        fake.stop()


async def test_jellyfin_download_resumes_partial_file_with_range(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"0123456789abcdef")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie")
        await configure_jellyfin(env, fake)
        dest = env.root / "partial-download.mkv"
        dest.write_bytes(b"0123456789")
        progress: list[float] = []
        await env.app.state.jellyfin.download_item(ITEM_ID, dest, progress.append)
        assert dest.read_bytes() == b"0123456789abcdef"
        assert fake.download_ranges == ["bytes=10-"]
        assert progress[-1] == 100.0
    finally:
        fake.stop()


async def test_jellyfin_download_failure_is_readable(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"source")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie")
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        fake.fail_next_download_status = 500
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        failed = await env.wait_item(item_id, lambda i: i["status"] == "failed")
        assert "Jellyfin download failed (500)" in failed["error"]
        assert "simulated download failure" in failed["error"]
        assert failed["jellyfin_delivery_state"] == "none"
        assert not (env.library / "jellyfin" / "Movie.mkv").exists()
    finally:
        fake.stop()


async def test_jellyfin_preview_source_extracts_clip_and_cancels_download(
    env: Harness,
) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie (2021).mkv"
    make_tiny_mkv(original, duration=1.0)
    gate = None
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Real", [{"worker": "realviformer", "options": {}}]
        )
        created = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert created.status_code == 201, created.text
        session = created.json()
        assert session["source_relpath"] == "jellyfin/Movie (2021).mkv"
        assert session["source_jellyfin_id"] == ITEM_ID
        assert session["source_url"] is None
        assert session["clip_status"] == "download_pending"
        ready = await env.wait_for(
            lambda s: any(
                entry["id"] == session["id"] and entry["clip_status"] == "ready"
                for entry in s["preview_sessions"]
            ),
            timeout=6,
            message="Jellyfin preview clip ready",
        )
        assert (env.library / "jellyfin" / "Movie (2021).mkv").read_bytes() == (
            original.read_bytes()
        )
        assert (
            env.library
            / ".enhancia/work/sessions"
            / session["id"]
            / "input.mkv"
        ).is_file()
        item = next(
            entry for entry in ready["items"] if entry["session_id"] == session["id"]
        )
        job = await active_job_for_item(env, "realviformer", item)
        env.workers["realviformer"].complete_job(job)
        await env.wait_item(item["id"], lambda i: i["status"] == "completed")
        assert fake.uploads == []

        # Deleting a session while its Jellyfin source download is running cancels it
        # without leaving a library file or session work directory.
        gate = threading.Event()
        fake.download_gate = gate
        fake.download_entered.clear()
        delayed = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "source_name": "Delayed Preview.mkv",
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert delayed.status_code == 201, delayed.text
        delayed_id = delayed.json()["id"]
        await env.wait_for(
            lambda s: any(
                entry["id"] == delayed_id and entry["clip_status"] == "downloading"
                for entry in s["preview_sessions"]
            ),
            message="delayed preview downloading",
        )
        assert await wait_thread_event(fake.download_entered)
        deleted = await env.client.delete(f"/api/previews/sessions/{delayed_id}")
        assert deleted.status_code == 204, deleted.text
        gate.set()
        fake.download_gate = None
        gate = None

        async def cleared() -> bool:
            state = await env.get_state()
            return (
                not any(entry["id"] == delayed_id for entry in state["preview_sessions"])
                and not (env.library / "jellyfin" / "Delayed Preview.mkv").exists()
                and not (
                    env.library
                    / ".enhancia/work/sessions"
                    / delayed_id
                ).exists()
            )

        for _ in range(150):
            if await cleared():
                break
            await asyncio.sleep(0.02)
        assert await cleared()
    finally:
        if gate is not None:
            gate.set()
        fake.download_gate = None
        fake.stop()


async def test_jellyfin_preview_download_failure_is_readable(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"source")
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie")
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Real", [{"worker": "realviformer", "options": {}}]
        )
        fake.fail_next_download_status = 500
        created = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["id"]
        state = await env.wait_for(
            lambda s: any(
                entry["id"] == session_id and entry["clip_status"] == "failed"
                for entry in s["preview_sessions"]
            ),
            message="Jellyfin preview download failed",
        )
        failed = next(entry for entry in state["preview_sessions"] if entry["id"] == session_id)
        assert "simulated download failure" in (failed["clip_error"] or "")
        assert not (env.library / "jellyfin" / "Movie.mkv").exists()
        item = next(entry for entry in state["items"] if entry["session_id"] == session_id)
        assert item["status"] == "failed"
        assert "source download failed" in (item["error"] or "")
        assert fake.uploads == []
    finally:
        fake.stop()


async def test_jellyfin_source_download_can_pause_and_resume(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"jellyfin-source")
    gate = threading.Event()
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie")
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        fake.download_gate = gate
        fake.download_entered.clear()
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        await env.wait_item(item_id, lambda entry: entry["status"] == "downloading")
        assert await wait_thread_event(fake.download_entered)
        paused = await env.client.post(f"/api/items/{item_id}/pause")
        assert paused.status_code == 200, paused.text
        await env.wait_item(item_id, lambda entry: entry["wait_reason"] == "download paused")

        fake.download_gate = None
        gate.set()
        await asyncio.sleep(0.05)
        resumed = await env.client.post(f"/api/items/{item_id}/resume")
        assert resumed.status_code == 200, resumed.text
        queued = await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        assert queued["download_state"] == "completed"
        assert (env.library / "jellyfin" / "Movie.mkv").read_bytes() == b"jellyfin-source"
        assert original.read_bytes() == b"jellyfin-source"
    finally:
        fake.download_gate = None
        gate.set()
        fake.stop()


async def test_jellyfin_reuses_cached_source_across_jobs_and_previews(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie (2021).mkv"
    make_tiny_mkv(original, duration=1.0)
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        first = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert first.status_code == 201, first.text
        first_item = first.json()
        assert first_item["status"] == "downloading"
        assert first_item["source_relpath"] == "jellyfin/Movie (2021).mkv"
        await env.wait_item(
            first_item["id"], lambda i: i["status"] in ("queued", "running")
        )
        assert fake.downloads == [ITEM_ID]
        cancelled = await env.client.post(f"/api/items/{first_item['id']}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        await env.wait_status(first_item["id"], "cancelled")

        # A second job for the same Jellyfin source reuses the library copy and
        # starts queued without downloading again or creating a collision copy.
        second = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert second.status_code == 201, second.text
        second_item = second.json()
        assert second_item["status"] == "queued"
        assert second_item["download_state"] == "none"
        assert second_item["source_relpath"] == "jellyfin/Movie (2021).mkv"
        assert sorted(path.name for path in (env.library / "jellyfin").iterdir()) == [
            "Movie (2021).mkv"
        ]
        assert fake.downloads == [ITEM_ID]
        await env.client.post(f"/api/items/{second_item['id']}/cancel")
        await env.wait_status(second_item["id"], "cancelled")

        rerun = await env.client.post(
            f"/api/items/{first_item['id']}/rerun", json={"queue": "normal"}
        )
        assert rerun.status_code == 201, rerun.text
        assert rerun.json()["source_relpath"] == "jellyfin/Movie (2021).mkv"
        assert rerun.json()["status"] == "queued"
        assert fake.downloads == [ITEM_ID]
        await env.client.post(f"/api/items/{rerun.json()['id']}/cancel")
        await env.wait_status(rerun.json()["id"], "cancelled")

        preview = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert preview.status_code == 201, preview.text
        preview_body = preview.json()
        assert preview_body["source_relpath"] == "jellyfin/Movie (2021).mkv"
        assert preview_body["clip_status"] == "pending"
        assert fake.downloads == [ITEM_ID]
        ready = await env.wait_for(
            lambda s: any(
                entry["id"] == preview_body["id"] and entry["clip_status"] == "ready"
                for entry in s["preview_sessions"]
            ),
            timeout=6,
            message="cached Jellyfin preview clip ready",
        )
        assert any(entry["id"] == preview_body["id"] for entry in ready["preview_sessions"])
        assert fake.downloads == [ITEM_ID]
    finally:
        fake.stop()


async def test_jellyfin_cache_invalidates_when_remote_source_changes(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie (2021).mkv"
    make_tiny_mkv(original, duration=1.0)
    first_bytes = original.read_bytes()
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        with fake.lock:
            fake.items[ITEM_ID]["MediaSources"] = [
                {
                    "Path": str(original),
                    "Size": len(first_bytes),
                    "ETag": "etag-v1",
                }
            ]
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        first = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert first.status_code == 201, first.text
        first_item = first.json()
        assert first_item["status"] == "downloading"
        await env.wait_item(
            first_item["id"], lambda entry: entry["status"] in ("queued", "running")
        )
        first_cache = env.library / first_item["source_relpath"]
        assert first_cache.read_bytes() == first_bytes
        assert fake.downloads == [ITEM_ID]
        await env.client.post(f"/api/items/{first_item['id']}/cancel")
        await env.wait_status(first_item["id"], "cancelled")

        make_tiny_mkv(original, duration=1.5, source="smptebars")
        second_bytes = original.read_bytes()
        assert second_bytes != first_bytes
        with fake.lock:
            fake.items[ITEM_ID]["MediaSources"] = [
                {
                    "Path": str(original),
                    "Size": len(second_bytes),
                    "ETag": "etag-v2",
                }
            ]
        second = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert second.status_code == 201, second.text
        second_item = second.json()
        assert second_item["status"] == "downloading"
        assert second_item["source_relpath"] != first_item["source_relpath"]
        await env.wait_item(
            second_item["id"], lambda entry: entry["status"] in ("queued", "running")
        )
        second_cache = env.library / second_item["source_relpath"]
        assert second_cache.read_bytes() == second_bytes
        assert first_cache.read_bytes() == first_bytes
        assert fake.downloads == [ITEM_ID, ITEM_ID]
        await env.client.post(f"/api/items/{second_item['id']}/cancel")
        await env.wait_status(second_item["id"], "cancelled")

        # A preview resolves the same remote fingerprint and reuses the refreshed copy.
        preview = await env.client.post(
            "/api/previews/sessions",
            json={
                "source_jellyfin_id": ITEM_ID,
                "timestamp": 0,
                "duration": 1,
                "candidates": [{"label": "Real", "pipeline_id": pipeline["id"]}],
            },
        )
        assert preview.status_code == 201, preview.text
        assert preview.json()["source_relpath"] == second_item["source_relpath"]
        assert preview.json()["clip_status"] == "pending"
        assert fake.downloads == [ITEM_ID, ITEM_ID]
    finally:
        fake.stop()


async def test_jellyfin_queue_selects_and_caches_specific_source_file(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie (2021).mkv"
    original.write_bytes(b"original-source")
    alternate = movie_dir / "Movie (2021) - Enhanced.mkv"
    alternate.write_bytes(b"alternate-source")
    extra = movie_dir / "Movie (2021) - Extras.mp4"
    extra.write_bytes(b"mp4-source")
    alt_id = "44444444444444444444444444444444"
    mp4_id = "55555555555555555555555555555555"
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        with fake.lock:
            fake.items[ITEM_ID]["MediaSources"] = [
                {
                    "Id": ITEM_ID,
                    "Path": str(original),
                    "Name": "Original",
                    "Size": len(original.read_bytes()),
                },
                {
                    "Id": alt_id,
                    "Path": str(alternate),
                    "Name": "Enhanced",
                    "Size": len(alternate.read_bytes()),
                },
                {
                    "Id": mp4_id,
                    "Path": str(extra),
                    "Name": "Extras",
                    "Size": len(extra.read_bytes()),
                },
            ]
        await configure_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        context = await env.client.get(f"/api/jellyfin/queue/{ITEM_ID}")
        assert context.status_code == 200, context.text
        item_context = context.json()["item"]
        assert item_context["queueable"] is True
        assert item_context["sources"] == [
            {
                "id": ITEM_ID,
                "name": "Original",
                "filename": "Movie (2021).mkv",
                "mkv": True,
                "default": True,
                "size": len(b"original-source"),
            },
            {
                "id": alt_id,
                "name": "Enhanced",
                "filename": "Movie (2021) - Enhanced.mkv",
                "mkv": True,
                "default": False,
                "size": len(b"alternate-source"),
            },
            {
                "id": mp4_id,
                "name": "Extras",
                "filename": "Movie (2021) - Extras.mp4",
                "mkv": False,
                "default": False,
                "size": len(b"mp4-source"),
            },
        ]

        selected = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={
                "pipeline_id": pipeline["id"],
                "queue": "normal",
                "source_id": alt_id,
            },
        )
        assert selected.status_code == 201, selected.text
        selected_id = selected.json()["item_ids"][0]
        selected_item = await env.wait_item(
            selected_id, lambda i: i["status"] in ("queued", "running")
        )
        assert selected_item["jellyfin_item_id"] == ITEM_ID
        assert selected_item["source_relpath"] == "jellyfin/Movie (2021) - Enhanced.mkv"
        assert (
            env.library / "jellyfin" / "Movie (2021) - Enhanced.mkv"
        ).read_bytes() == b"alternate-source"
        assert fake.downloads == [alt_id]
        assert original.read_bytes() == b"original-source"
        await env.client.post(f"/api/items/{selected_id}/cancel")
        await env.wait_status(selected_id, "cancelled")

        # Reusing the same selected source does not download or create a new copy.
        again = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={
                "pipeline_id": pipeline["id"],
                "queue": "normal",
                "source_id": alt_id,
            },
        )
        assert again.status_code == 201, again.text
        again_id = again.json()["item_ids"][0]
        again_item = await env.wait_item(
            again_id, lambda i: i["status"] in ("queued", "running")
        )
        assert again_item["source_relpath"] == "jellyfin/Movie (2021) - Enhanced.mkv"
        assert fake.downloads == [alt_id]
        await env.client.post(f"/api/items/{again_id}/cancel")
        await env.wait_status(again_id, "cancelled")

        # A different selected source gets its own cached library file.
        default_source = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={"pipeline_id": pipeline["id"], "queue": "normal"},
        )
        assert default_source.status_code == 201, default_source.text
        default_id = default_source.json()["item_ids"][0]
        default_item = await env.wait_item(
            default_id, lambda i: i["status"] in ("queued", "running")
        )
        assert default_item["source_relpath"] == "jellyfin/Movie (2021).mkv"
        assert (
            env.library / "jellyfin" / "Movie (2021).mkv"
        ).read_bytes() == b"original-source"
        assert fake.downloads == [alt_id, ITEM_ID]
        await env.client.post(f"/api/items/{default_id}/cancel")
        await env.wait_status(default_id, "cancelled")

        missing = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={
                "pipeline_id": pipeline["id"],
                "queue": "normal",
                "source_id": "99999999999999999999999999999999",
            },
        )
        assert missing.status_code == 400
        assert "source file was not found" in missing.json()["detail"]

        non_mkv = await env.client.post(
            f"/api/jellyfin/queue/{ITEM_ID}",
            json={
                "pipeline_id": pipeline["id"],
                "queue": "normal",
                "source_id": mp4_id,
            },
        )
        assert non_mkv.status_code == 400
        assert "MKV" in non_mkv.json()["detail"]
    finally:
        fake.stop()


async def configure_fake_jellyfin(env: Harness, fake: FakeJellyfin) -> None:
    await env.update_settings(jellyfin={"url": fake.url, "api_key": "test-key"})


def make_movie_fixture(root: Path) -> tuple[FakeJellyfin, Path, Path]:
    media_root = root / "jellyfin-media"
    fake = FakeJellyfin(media_root)
    movie_dir = media_root / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"jellyfin-source-bytes")
    fake.add_library(LIB_ID, "Movies")
    fake.add_item(ITEM_ID, original, name="Movie")
    return fake, original, movie_dir


async def test_jellyfin_retry_rejects_invalid_states(env: Harness) -> None:
    fake, _, _ = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        env.make_file("local.mkv", b"local-source")
        local = await env.add_local("local.mkv", pipeline["id"])
        running = await env.wait_item(local["id"], lambda i: i["status"] == "running")
        job = await active_job_for_item(env, "realviformer", running)
        env.workers["realviformer"].complete_job(job)
        await env.wait_status(local["id"], "completed")
        local_retry = await env.client.post(f"/api/items/{local['id']}/jellyfin-retry")
        assert local_retry.status_code == 409
        assert "did not come from Jellyfin" in local_retry.json()["detail"]

        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        queued = await env.wait_item(item_id, lambda i: i["status"] in ("queued", "running"))
        early_retry = await env.client.post(f"/api/items/{item_id}/jellyfin-retry")
        assert early_retry.status_code == 409
        assert "only completed jobs" in early_retry.json()["detail"]

        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)
        delivered = await env.wait_item(
            item_id, lambda i: i["jellyfin_delivery_state"] == "delivered"
        )
        assert delivered["can_retry_jellyfin"] is False
        delivered_retry = await env.client.post(f"/api/items/{item_id}/jellyfin-retry")
        assert delivered_retry.status_code == 409
        assert "already delivered" in delivered_retry.json()["detail"]
    finally:
        fake.stop()


async def test_jellyfin_failed_and_cancelled_runs_are_never_delivered(env: Harness) -> None:
    fake, original, movie_dir = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        failed_create = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert failed_create.status_code == 201, failed_create.text
        failed_id = failed_create.json()["id"]
        queued = await env.wait_item(failed_id, lambda i: i["status"] in ("queued", "running"))
        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].fail_job(job, "simulated worker failure")
        failed = await env.wait_status(failed_id, "failed")
        assert failed["jellyfin_delivery_state"] == "none"
        assert failed["jellyfin_delivery_path"] is None

        cancelled_create = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert cancelled_create.status_code == 201, cancelled_create.text
        cancelled_id = cancelled_create.json()["id"]
        await env.wait_item(cancelled_id, lambda i: i["status"] in ("queued", "running"))
        cancelled = await env.client.post(f"/api/items/{cancelled_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        terminal = await env.wait_status(cancelled_id, "cancelled")
        assert terminal["jellyfin_delivery_state"] == "none"
        assert terminal["jellyfin_delivery_path"] is None

        await asyncio.sleep(0.05)
        assert fake.uploads == []
        assert sorted(path.name for path in movie_dir.iterdir()) == ["Movie.mkv"]
        assert original.read_bytes() == b"jellyfin-source-bytes"
    finally:
        fake.stop()


async def test_jellyfin_source_download_cancel_cleans_staging(env: Harness) -> None:
    movie_dir = env.root / "jellyfin-media" / "Movies" / "Movie"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "Movie.mkv"
    original.write_bytes(b"source-download-to-cancel")
    fake = FakeJellyfin(env.root / "jellyfin-media")
    gate = threading.Event()
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie")
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        fake.download_gate = gate
        fake.download_entered.clear()
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        await env.wait_item(item_id, lambda i: i["status"] == "downloading")
        assert await wait_thread_event(fake.download_entered)
        cancelled = await env.client.post(f"/api/items/{item_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        fake.download_gate = None
        gate.set()
        await env.wait_status(item_id, "cancelled")
        for _ in range(100):
            staging = env.library / ".enhancia" / "work" / "downloads" / item_id
            if not staging.exists() and not (env.library / "jellyfin" / "Movie.mkv").exists():
                break
            await asyncio.sleep(0.02)
        assert not (env.library / "jellyfin" / "Movie.mkv").exists()
        assert not (env.library / ".enhancia" / "work" / "downloads" / item_id).exists()
        assert original.read_bytes() == b"source-download-to-cancel"
    finally:
        fake.download_gate = None
        gate.set()
        fake.stop()


async def test_jellyfin_upload_resumes_after_restart_with_same_upload_id(tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    fake, original, movie_dir = make_movie_fixture(tmp_path)
    fakes = {worker_id: FakeWorker(worker_id, library) for worker_id in WORKER_IDS}
    clock = FakeClock()
    config = Config(
        library_dir=library,
        state_dir=tmp_path / "state",
        tick_interval=0.02,
        worker_timeout=1.0,
        health_interval=0.05,
    )
    upload_gate = threading.Event()
    app1 = create_app(config, clock=clock, static_dir=tmp_path / "no-static")
    try:
        async with app1.router.lifespan_context(app1), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app1), base_url="http://test"
        ) as client:
                state = (await client.get("/api/state")).json()
                settings = state["settings"]
                settings["workers"] = {
                    worker_id: fakes[worker_id].url for worker_id in WORKER_IDS
                }
                settings["inter_stage_delay_seconds"] = 0
                settings["jellyfin"] = {"url": fake.url, "api_key": "test-key"}
                saved = await client.put("/api/settings", json=settings)
                assert saved.status_code == 200, saved.text
                pipeline_response = await client.post(
                    "/api/pipelines",
                    json={
                        "technical_name": "Upscale",
                        "stages": [{"worker": "realviformer", "options": {}}],
                    },
                )
                assert pipeline_response.status_code == 201, pipeline_response.text
                pipeline = pipeline_response.json()
                created = await client.post(
                    "/api/items",
                    json={
                        "source": {"type": "jellyfin", "item_id": ITEM_ID},
                        "pipeline_id": pipeline["id"],
                    },
                )
                assert created.status_code == 201, created.text
                item = created.json()
                item_id = item["id"]
                queued = await wait_app_item(
                    client, item_id, lambda entry: entry["status"] in ("queued", "running")
                )
                job = await active_job_for_item(
                    SimpleNamespace(workers=fakes), "realviformer", queued
                )
                fake.upload_gate = upload_gate
                fake.upload_entered.clear()
                fakes["realviformer"].complete_job(job)
                await wait_app_item(
                    client,
                    item_id,
                    lambda entry: entry["jellyfin_delivery_state"] == "uploading",
                )
                assert await wait_thread_event(fake.upload_entered)

        # Simulate a crash while the upload request was in flight, then release the old request.
        upload_gate.set()
        await asyncio.sleep(0.05)
        fake.upload_gate = None

        app2 = create_app(config, clock=clock, static_dir=tmp_path / "no-static")
        async with app2.router.lifespan_context(app2), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app2), base_url="http://test"
        ) as client:
                delivered = await wait_app_item(
                    client,
                    item_id,
                    lambda entry: entry["jellyfin_delivery_state"] == "delivered",
                    timeout=6.0,
                )
                assert delivered["jellyfin_delivery_path"].endswith("/Movie - Enhanced (Upscale).mkv")
                assert len(fake.uploads) == 1
                assert fake.uploads[0]["upload_id"] == item_id
                expected = movie_dir / "Movie - Enhanced (Upscale).mkv"
                assert expected.is_file()
                assert expected.read_bytes() == (
                    library / delivered["output_relpath"]
                ).read_bytes()
                assert expected.read_bytes() == b"jellyfin-source-bytes"
                assert original.read_bytes() == b"jellyfin-source-bytes"
                assert (
                    movie_dir / f".enhancia-upload-{item_id}.json"
                ).is_file()
    finally:
        upload_gate.set()
        fake.upload_gate = None
        for worker in fakes.values():
            worker.stop()
        fake.stop()


def test_jellyfin_original_filename_sanitizes_and_limits() -> None:
    assert jellyfin_original_filename("Movie (2021).mkv") == "Movie (2021) - Original.mkv"
    assert jellyfin_original_filename("Movie: Part\u00851.mkv") == "Movie Part 1 - Original.mkv"
    long_name = "A" * 196 + ".mkv"
    name = jellyfin_original_filename(long_name)
    assert len(name.encode("utf-8")) <= 200
    assert name.endswith(" - Original.mkv")


async def test_jellyfin_rename_original_uses_movie_folder_name_and_delivers_versions(env: Harness) -> None:
    media_root = env.root / "jellyfin-media"
    movie_dir = media_root / "Movies" / "Movie (2021)"
    movie_dir.mkdir(parents=True)
    original = movie_dir / "weird-release-name.mkv"
    original.write_bytes(b"jellyfin-original-bytes")
    fake = FakeJellyfin(media_root)
    try:
        fake.add_library(LIB_ID, "Movies")
        fake.add_item(ITEM_ID, original, name="Movie", ProductionYear=2021)
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )

        detail = await env.client.get(f"/api/jellyfin/items/{ITEM_ID}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["canonical_stem"] == "Movie (2021)"
        assert detail.json()["filename"] == "weird-release-name.mkv"

        # A flat library file uses its own stem because its parent is a library root.
        flat = media_root / "Flat Movie (2020).mkv"
        flat.write_bytes(b"flat")
        fake.add_item(ITEM_ID_TWO, flat, name="Flat Movie", ProductionYear=2020)
        flat_detail = await env.client.get(f"/api/jellyfin/items/{ITEM_ID_TWO}")
        assert flat_detail.status_code == 200, flat_detail.text
        assert flat_detail.json()["canonical_stem"] == "Flat Movie (2020)"

        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
                "jellyfin_rename_original": True,
            },
        )
        assert created.status_code == 201, created.text
        item = created.json()
        assert item["jellyfin_rename_original"] is True
        assert item["jellyfin_original_filename"] == "Movie (2021) - Original.mkv"
        assert item["jellyfin_original_path"] is None
        item_id = item["id"]

        queued = await env.wait_item(
            item_id, lambda entry: entry["status"] in ("queued", "running")
        )
        job = await active_job_for_item(env, "realviformer", queued)
        env.workers["realviformer"].complete_job(job)
        delivered = await env.wait_item(
            item_id, lambda entry: entry["jellyfin_delivery_state"] == "delivered"
        )
        enhanced = movie_dir / "Movie (2021) - Enhanced (Upscale).mkv"
        renamed_original = movie_dir / "Movie (2021) - Original.mkv"
        assert delivered["jellyfin_delivery_path"] == str(enhanced)
        assert delivered["jellyfin_original_path"] == str(renamed_original)
        assert enhanced.is_file()
        assert renamed_original.is_file()
        assert not original.exists()
        assert renamed_original.read_bytes() == b"jellyfin-original-bytes"
        assert enhanced.read_bytes() == (
            env.library / delivered["output_relpath"]
        ).read_bytes()
        upload = fake.uploads[-1]
        assert upload["filename"] == "Movie (2021) - Enhanced (Upscale).mkv"
        assert upload["original_filename"] == "Movie (2021) - Original.mkv"
        assert fake.library_updates[-2:] == [str(enhanced), str(renamed_original)]
        marker_data = json.loads(
            (movie_dir / f".enhancia-upload-{item_id}.json").read_text()
        )
        assert marker_data["path"] == str(enhanced)
        assert marker_data["originalPath"] == str(renamed_original)

        # Re-running after the original was renamed must not rename it again.
        rerun = await env.client.post(f"/api/items/{item_id}/rerun")
        assert rerun.status_code == 201, rerun.text
        assert rerun.json()["jellyfin_rename_original"] is False
        assert rerun.json()["jellyfin_original_filename"] is None
        rerun_id = rerun.json()["id"]
        queued2 = await env.wait_item(
            rerun_id, lambda entry: entry["status"] in ("queued", "running")
        )
        job2 = await active_job_for_item(env, "realviformer", queued2)
        env.workers["realviformer"].complete_job(job2)
        delivered2 = await env.wait_item(
            rerun_id, lambda entry: entry["jellyfin_delivery_state"] == "delivered"
        )
        assert delivered2["jellyfin_delivery_path"] == str(
            movie_dir / "weird-release-name - Enhanced (Upscale).mkv"
        )
        assert delivered2["jellyfin_original_path"] is None
        assert renamed_original.read_bytes() == b"jellyfin-original-bytes"
        assert not (movie_dir / "Movie (2021) - Original 2.mkv").exists()
    finally:
        fake.stop()


async def test_jellyfin_rename_original_validation(env: Harness) -> None:
    fake, _, _ = make_movie_fixture(env.root)
    try:
        await configure_fake_jellyfin(env, fake)
        pipeline = await env.create_pipeline(
            "Upscale", [{"worker": "realviformer", "options": {}}]
        )
        env.make_file("local.mkv")
        local = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "local", "path": "local.mkv"},
                "pipeline_id": pipeline["id"],
                "jellyfin_rename_original": True,
            },
        )
        assert local.status_code == 400
        assert "Jellyfin" in local.json()["detail"]
        created = await env.client.post(
            "/api/items",
            json={
                "source": {"type": "jellyfin", "item_id": ITEM_ID},
                "pipeline_id": pipeline["id"],
            },
        )
        assert created.status_code == 201, created.text
        item_id = created.json()["id"]
        assert created.json()["jellyfin_rename_original"] is False
        toggled = await env.client.patch(
            f"/api/items/{item_id}", json={"jellyfin_rename_original": True}
        )
        assert toggled.status_code == 200, toggled.text
        assert toggled.json()["jellyfin_rename_original"] is True
        assert toggled.json()["jellyfin_original_filename"] == "Movie - Original.mkv"
        await env.wait_item(item_id, lambda i: i["status"] in ("queued", "running"))
        # Non-Jellyfin items cannot enable the option while editing.
        env.make_file("local2.mkv")
        local_item = await env.add_local("local2.mkv", pipeline["id"])
        bad = await env.client.patch(
            f"/api/items/{local_item['id']}", json={"jellyfin_rename_original": True}
        )
        assert bad.status_code == 400
    finally:
        fake.stop()
