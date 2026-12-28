from __future__ import annotations

from .conftest import Harness
from .media_utils import make_tiny_mkv, probe
from .test_queues_preemption import active_job_for_item, wait_job_condition


async def test_preview_session_extracts_clip_and_renders_candidates_fifo(env: Harness):
    make_tiny_mkv(env.library / "source.mkv", duration=1.0)
    pipe = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [
                {"label": "RealViformer", "pipeline_id": pipe["id"]},
                {
                    "label": "Flash Custom",
                    "stages": [
                        {"worker": "flashvsrplus", "options": {"mode": "2x"}},
                        {"worker": "subtitleconverter", "options": {}},
                    ],
                },
            ],
        },
    )
    assert response.status_code == 201, response.text
    session = response.json()
    session_id = session["id"]
    assert session["clip_status"] == "pending"
    assert len(session["candidates"]) == 2

    # Clip extraction through real ffmpeg makes the session ready.
    state = await env.wait_for(
        lambda s: any(
            session["id"] == sess["id"] and sess["clip_status"] == "ready"
            for sess in s["preview_sessions"]
        ),
        message="clip ready",
    )
    sess = next(s for s in state["preview_sessions"] if s["id"] == session_id)
    clip_path = env.library / ".enhancia/work/sessions" / session_id / "input.mkv"
    assert clip_path.is_file() and clip_path.stat().st_size > 0
    candidates = {c["label"]: c for c in sess["candidates"]}
    item_real = next(i for i in state["items"] if i["id"] == candidates["RealViformer"]["item_id"])
    item_custom = next(i for i in state["items"] if i["id"] == candidates["Flash Custom"]["item_id"])
    assert item_real["output_relpath"] == f"previews/{session_id}/realviformer/source.mkv"
    assert item_custom["output_relpath"] == f"previews/{session_id}/flash-custom/source.mkv"

    # First candidate renders first, then the second; both use the extracted clip.
    first_job = await active_job_for_item(env, "realviformer", item_real)
    with env.workers["realviformer"].lock:
        params = env.workers["realviformer"].jobs[first_job]["parameters"]
    assert params["input"] == f"/input/.enhancia/work/sessions/{session_id}/input.mkv"
    assert params["output"] == f"/output/previews/{session_id}/realviformer/source.mkv"
    assert env.workers["flashvsrplus"].active_job_id() is None
    assert (await env.item(item_custom["id"]))["status"] == "queued"
    env.workers["realviformer"].complete_job(first_job)
    await env.wait_status(item_real["id"], "completed")

    second_job = await active_job_for_item(env, "flashvsrplus", item_custom)
    with env.workers["flashvsrplus"].lock:
        params = env.workers["flashvsrplus"].jobs[second_job]["parameters"]
    assert params["input"] == f"/input/.enhancia/work/sessions/{session_id}/input.mkv"
    assert params["output"] == f"/output/.enhancia/work/{item_custom['id']}/stage-0.mkv"
    assert params["options"]["mode"] == "2x"
    env.workers["flashvsrplus"].complete_job(second_job)
    # Stage 1 of the candidate runs on subtitleconverter and writes the final preview file.
    sub_job = await active_job_for_item(env, "subtitleconverter", item_custom)
    with env.workers["subtitleconverter"].lock:
        sub_params = env.workers["subtitleconverter"].jobs[sub_job]["parameters"]
    assert sub_params["input"] == f"/input/.enhancia/work/{item_custom['id']}/stage-0.mkv"
    assert sub_params["output"] == f"/output/previews/{session_id}/flash-custom/source.mkv"
    env.workers["subtitleconverter"].complete_job(sub_job)
    done = await env.wait_status(item_custom["id"], "completed")
    assert done["percent"] == 100.0

    # Session files persist until deletion; deleting removes preview outputs and records.
    preview_dir = env.library / "previews" / session_id
    preview_dir.mkdir(parents=True, exist_ok=True)
    (preview_dir / "marker.mkv").write_bytes(b"preview")
    delete = await env.client.delete(f"/api/previews/sessions/{session_id}")
    assert delete.status_code == 204, delete.text
    assert not preview_dir.exists()
    assert not (env.library / ".enhancia/work/sessions" / session_id).exists()
    state = await env.get_state()
    assert not state["preview_sessions"]
    assert not any(item["session_id"] == session_id for item in state["items"])


async def test_preview_render_preempts_full_run_and_resumes_it(env: Harness):
    make_tiny_mkv(env.library / "source.mkv", duration=1.0)
    pipe = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    env.make_file("film.mkv")
    full = await env.add_local("film.mkv", pipe["id"])
    full_job = await active_job_for_item(env, "realviformer", full)

    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "Preview", "pipeline_id": pipe["id"]}],
        },
    )
    assert response.status_code == 201
    session_id = response.json()["id"]
    state = await env.wait_for(
        lambda s: any(
            sess["id"] == session_id and sess["clip_status"] == "ready" for sess in s["preview_sessions"]
        )
    )
    candidate_item = next(
        i for i in state["items"] if i["kind"] == "preview" and i["session_id"] == session_id
    )
    await wait_job_condition(
        env.workers["realviformer"],
        lambda j: j["id"] == full_job and j["suspend_requested"],
    )
    assert (await env.item(full["id"]))["status"] == "preempted"
    assert (await env.item(candidate_item["id"]))["status"] == "queued"
    env.workers["realviformer"].confirm_suspend(full_job)
    preview_job = await active_job_for_item(env, "realviformer", candidate_item)
    assert preview_job != full_job
    assert (await env.item(candidate_item["id"]))["status"] == "running"
    assert (await env.item(full["id"]))["status"] == "preempted"

    env.workers["realviformer"].complete_job(preview_job)
    await env.wait_status(candidate_item["id"], "completed")
    # Full-run job resumes from its checkpoint.
    await env.wait_item(
        full["id"], lambda i: i["status"] == "running" and i["stages"][0]["status"] == "running"
    )
    assert env.workers["realviformer"].active_job_id() == full_job
    env.workers["realviformer"].complete_job(full_job)
    await env.wait_status(full["id"], "completed")


async def test_preview_render_bypasses_closed_window_and_can_add_candidates(env: Harness):
    make_tiny_mkv(env.library / "source.mkv", duration=1.0)
    await env.update_settings(
        schedule_enabled=True,
        timezone="UTC",
        weekly_windows=[{"days": [2], "start": "13:00", "end": "14:00"}],  # Tuesday; now Monday
    )
    pipe = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "First", "pipeline_id": pipe["id"]}],
        },
    )
    session_id = response.json()["id"]
    state = await env.wait_for(
        lambda s: any(
            sess["id"] == session_id and sess["clip_status"] == "ready" for sess in s["preview_sessions"]
        )
    )
    item = next(i for i in state["items"] if i["session_id"] == session_id)
    # Runs even though the schedule window is closed.
    job = await active_job_for_item(env, "realviformer", item)
    env.workers["realviformer"].complete_job(job)
    await env.wait_status(item["id"], "completed")

    added = await env.client.post(
        f"/api/previews/sessions/{session_id}/candidates",
        json={"label": "Second", "stages": [{"worker": "subtitleconverter", "options": {}}]},
    )
    assert added.status_code == 201, added.text
    added_item = added.json()
    state = await env.get_state()
    assert any(c["item_id"] == added_item["id"] for s in state["preview_sessions"] for c in s["candidates"])
    job2 = await active_job_for_item(env, "subtitleconverter", added_item)
    env.workers["subtitleconverter"].complete_job(job2)
    await env.wait_status(added_item["id"], "completed")


async def test_preview_validation_and_delete_rules(env: Harness):
    make_tiny_mkv(env.library / "source.mkv", duration=1.0)
    pipe = await env.create_pipeline("Real", [{"worker": "realviformer", "options": {}}])
    too_long = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 31,
            "candidates": [{"label": "A", "pipeline_id": pipe["id"]}],
        },
    )
    assert too_long.status_code == 400
    no_candidates = await env.client.post(
        "/api/previews/sessions",
        json={"source_relpath": "source.mkv", "timestamp": 0, "duration": 1, "candidates": []},
    )
    assert no_candidates.status_code == 400
    bad_stage = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "A", "stages": [{"worker": "flashvsrplus", "options": {}}]}],
        },
    )
    assert bad_stage.status_code == 400

    response = await env.client.post(
        "/api/previews/sessions",
        json={
            "source_relpath": "source.mkv",
            "timestamp": 0,
            "duration": 1,
            "candidates": [{"label": "A", "pipeline_id": pipe["id"]}],
        },
    )
    session_id = response.json()["id"]
    state = await env.wait_for(
        lambda s: any(
            sess["id"] == session_id and sess["clip_status"] == "ready" for sess in s["preview_sessions"]
        )
    )
    item = next(i for i in state["items"] if i["session_id"] == session_id)
    job = await active_job_for_item(env, "realviformer", item)
    # Cannot delete session while render is active.
    blocked = await env.client.delete(f"/api/previews/sessions/{session_id}")
    assert blocked.status_code == 409
    # Cancel active render, let worker confirm cancellation, then deletion works.
    await env.client.post(f"/api/items/{item['id']}/cancel")
    await env.wait_item(
        item["id"],
        lambda i: i["status"] == "cancelled" and i["stages"][0]["status"] == "cancelled",
    )
    assert env.workers["realviformer"].job_by_id(job)["state"] == "cancelled"
    deleted = await env.client.delete(f"/api/previews/sessions/{session_id}")
    assert deleted.status_code == 204


# ------------------------------------------------------------------ media proxy


async def test_proxy_offsets_align_short_preview_clip_with_later_source_timestamp(env: Harness):
    make_tiny_mkv(env.library / "source.mkv", duration=2.0, fps=10)
    make_tiny_mkv(env.library / "clip.mkv", duration=0.5, fps=10)
    base = {"left": "source.mkv", "right": "clip.mkv", "audio": "none"}
    # Timeline is limited by the shorter clip; left starts at source offset 1.0s while right starts at 0.
    response = await env.client.post(
        "/api/proxies", json={**base, "timestamp": 0, "duration": 1.0, "left_offset": 1.0}
    )
    assert response.status_code == 200, response.text
    proxy = response.json()
    assert 0.45 <= proxy["source_duration"] <= 0.6
    assert 0.45 <= proxy["window_duration"] <= 0.6
    info = probe(env.state_dir / "proxy_cache" / f"{proxy['id']}.mp4")
    assert info["width"] == 128 and info["height"] == 48

    # A different timestamp inside the overlap yields a smaller trailing window.
    later = await env.client.post(
        "/api/proxies",
        json={**base, "timestamp": 0.25, "duration": 1.0, "left_offset": 1.0},
    )
    assert later.status_code == 200, later.text
    assert 0.2 <= later.json()["window_duration"] <= 0.35
    assert later.json()["id"] != proxy["id"]

    # Past the end of the overlap is rejected.
    beyond = await env.client.post(
        "/api/proxies",
        json={**base, "timestamp": 0.6, "duration": 1.0, "left_offset": 1.0},
    )
    assert beyond.status_code == 400

    # Offsets are part of the cache identity.
    no_offset = await env.client.post("/api/proxies", json={**base, "timestamp": 0, "duration": 1.0})
    assert no_offset.status_code == 200
    assert no_offset.json()["id"] != proxy["id"]


async def test_proxy_generation_cache_range_and_audio_variants(env: Harness):
    make_tiny_mkv(env.library / "left.mkv", duration=1.0, fps=10, source="testsrc")
    make_tiny_mkv(env.library / "right.mkv", duration=1.0, fps=10, width=128, height=96, source="smptebars")
    request = {
        "left": "left.mkv",
        "right": "right.mkv",
        "timestamp": 0,
        "duration": 0.4,
        "audio": "left",
    }
    response = await env.client.post("/api/proxies", json=request)
    assert response.status_code == 200, response.text
    proxy = response.json()
    assert proxy["fps"] == 10.0
    assert proxy["width"] == 256 and proxy["height"] == 96
    assert proxy["window_duration"] == 0.4
    assert proxy["source_duration"] > 0.9
    proxy_url = proxy["url"]
    assert proxy_url.startswith("/api/proxies/")

    # Cached second request returns the same id.
    again = await env.client.post("/api/proxies", json=request)
    assert again.json()["id"] == proxy["id"]

    # Probe the generated side-by-side file.
    proxy_file = env.state_dir / "proxy_cache" / f"{proxy['id']}.mp4"
    info = probe(proxy_file)
    assert info["width"] == 256 and info["height"] == 96
    assert info["r_frame_rate"] == "10/1"

    # Full response and byte-range response.
    full = await env.client.get(proxy_url)
    assert full.status_code == 200
    size = proxy_file.stat().st_size
    assert full.headers["content-length"] == str(size)
    assert full.headers["accept-ranges"] == "bytes"
    assert len(full.content) == size

    partial = await env.client.get(proxy_url, headers={"Range": "bytes=10-109"})
    assert partial.status_code == 206
    assert partial.headers["content-range"] == f"bytes 10-109/{size}"
    assert len(partial.content) == 100
    assert partial.content == proxy_file.read_bytes()[10:110]

    suffix = await env.client.get(proxy_url, headers={"Range": "bytes=-50"})
    assert suffix.status_code == 206 and len(suffix.content) == 50
    bad = await env.client.get(proxy_url, headers={"Range": "bytes=999999999-"})
    assert bad.status_code == 416

    head = await env.client.head(proxy_url)
    assert head.status_code == 200
    assert head.headers["content-length"] == str(size)
    assert head.headers["accept-ranges"] == "bytes"
    assert head.content == b""
    head_range = await env.client.head(proxy_url, headers={"Range": "bytes=0-9"})
    assert head_range.status_code == 206
    assert head_range.headers["content-range"] == f"bytes 0-9/{size}"
    assert head_range.content == b""
    multi = await env.client.get(proxy_url, headers={"Range": "bytes=0-1,3-4"})
    assert multi.status_code == 200 and len(multi.content) == size
    unknown_unit = await env.client.get(proxy_url, headers={"Range": "items=0-1"})
    assert unknown_unit.status_code == 200 and len(unknown_unit.content) == size
    signed = await env.client.get(proxy_url, headers={"Range": "bytes=+0-2"})
    assert signed.status_code == 200 and len(signed.content) == size

    # Audio variants produce distinct cached proxies.
    response_right = await env.client.post("/api/proxies", json={**request, "audio": "right"})
    response_none = await env.client.post("/api/proxies", json={**request, "audio": "none"})
    assert response_right.json()["id"] != proxy["id"]
    assert response_none.json()["id"] != proxy["id"]

    # Missing file / invalid path are rejected, unknown proxy is 404.
    missing = await env.client.post(
        "/api/proxies", json={**request, "left": "nope.mkv"}
    )
    assert missing.status_code == 400
    escape = await env.client.post("/api/proxies", json={**request, "left": "../outside.mkv"})
    assert escape.status_code == 400
    assert (await env.client.get("/api/proxies/" + "0" * 24)).status_code == 404


def _make_color_segments(path, colors, *, width=64, height=48, fps=10, seconds=1.0):
    import subprocess

    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for color in colors:
        command += [
            "-f",
            "lavfi",
            "-i",
            f"color=c={color}:s={width}x{height}:r={fps}:d={seconds}",
        ]
    labels = "".join(f"[{i}:v]" for i in range(len(colors)))
    command += [
        "-filter_complex",
        f"{labels}concat=n={len(colors)}:v=1:a=0[v]",
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    subprocess.run(command, check=True)


def _sample_proxy_pixel(proxy_path, crop_x, width=64, height=48):
    import subprocess

    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            "0.25",
            "-i",
            str(proxy_path),
            "-frames:v",
            "1",
            "-vf",
            f"crop={width}:{height}:{crop_x}:0,scale=1:1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
    )
    return tuple(raw[:3])


async def test_proxy_frame_alignment_respects_per_file_offsets(env: Harness):
    _make_color_segments(env.library / "left.mkv", ["red", "lime"])
    _make_color_segments(env.library / "right.mkv", ["blue", "white"])
    response = await env.client.post(
        "/api/proxies",
        json={
            "left": "left.mkv",
            "right": "right.mkv",
            "timestamp": 0.25,
            "duration": 1.0,
            "audio": "none",
            "left_offset": 0.75,
            "right_offset": 0.0,
        },
    )
    assert response.status_code == 200, response.text
    proxy_file = env.state_dir / "proxy_cache" / f"{response.json()['id']}.mp4"
    left_pixel = _sample_proxy_pixel(proxy_file, 0)
    right_pixel = _sample_proxy_pixel(proxy_file, 64)
    # Left samples source at timestamp+offset = 1.0s (lime), right samples 0.25s (blue).
    assert left_pixel[1] > left_pixel[0] + 60 and left_pixel[1] > left_pixel[2] + 60
    assert right_pixel[2] > right_pixel[0] + 60 and right_pixel[2] > right_pixel[1] + 60


async def test_source_proxy_returns_cached_playable_selected_window(env: Harness):
    _make_color_segments(
        env.library / "source.mkv", ["red", "lime"], width=320, height=180
    )
    request = {"path": "source.mkv", "timestamp": 1.1, "duration": 0.5}
    response = await env.client.post("/api/source-proxy", json=request)
    assert response.status_code == 200, response.text
    proxy = response.json()
    assert 1.9 <= proxy["source_duration"] <= 2.1
    assert 0.45 <= proxy["window_duration"] <= 0.55
    assert proxy["width"] == 1280 and proxy["height"] == 720
    assert proxy["url"].startswith("/api/proxies/")
    proxy_file = env.state_dir / "proxy_cache" / f"{proxy['id']}.mp4"
    info = probe(proxy_file)
    assert info["width"] == 1280 and info["height"] == 720
    pixel = _sample_proxy_pixel(proxy_file, 0, width=1280, height=720)
    assert pixel[1] > pixel[0] + 60 and pixel[1] > pixel[2] + 60
    assert (await env.client.get(proxy["url"])).status_code == 200

    again = await env.client.post("/api/source-proxy", json=request)
    assert again.status_code == 200
    assert again.json()["id"] == proxy["id"]

    later = await env.client.post(
        "/api/source-proxy", json={**request, "timestamp": 1.6, "duration": 0.5}
    )
    assert later.status_code == 200, later.text
    assert later.json()["id"] != proxy["id"]
    assert 0.3 <= later.json()["window_duration"] <= 0.45

    beyond = await env.client.post(
        "/api/source-proxy", json={**request, "timestamp": 2.0}
    )
    assert beyond.status_code == 400
    bad_duration = await env.client.post(
        "/api/source-proxy", json={**request, "duration": 0}
    )
    assert bad_duration.status_code == 400
    missing = await env.client.post(
        "/api/source-proxy", json={**request, "path": "missing.mkv"}
    )
    assert missing.status_code == 400
    escape = await env.client.post(
        "/api/source-proxy", json={**request, "path": "../outside.mkv"}
    )
    assert escape.status_code == 400


def _make_solid_sar_video(path, color, width, height, sar, *, fps=10, duration=1.0):
    import subprocess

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
            f"color=c={color}:s={width}x{height}:r={fps}:d={duration}",
            "-vf",
            f"setsar={sar}",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
    )


def _nonblack_columns(path, *, width=64, height=18, timestamp=0.25):
    import subprocess

    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(timestamp),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:{height},format=gray",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    cols = [
        x
        for x in range(width)
        if max(raw[y * width + x] for y in range(height)) > 20
    ]
    return cols


async def test_anamorphic_sources_fill_cells_in_compare_and_source_proxies(env: Harness):
    # 160x120 with SAR 4:3 displays as 16:9; 320x180 with square pixels is also 16:9.
    _make_solid_sar_video(env.library / "anamorphic.mkv", "lime", 160, 120, "4/3")
    _make_solid_sar_video(env.library / "square.mkv", "red", 320, 180, "1/1")
    response = await env.client.post(
        "/api/proxies",
        json={
            "left": "anamorphic.mkv",
            "right": "square.mkv",
            "timestamp": 0,
            "duration": 0.5,
            "audio": "none",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["width"] == 640 and response.json()["height"] == 180
    proxy_file = env.state_dir / "proxy_cache" / f"{response.json()['id']}.mp4"
    cols = _nonblack_columns(proxy_file)
    left = [x for x in cols if x < 32]
    right = [x for x in cols if x >= 32]
    assert left and left[0] <= 1 and left[-1] >= 30
    assert right and right[0] <= 33 and right[-1] >= 62

    source = await env.client.post(
        "/api/source-proxy",
        json={"path": "anamorphic.mkv", "timestamp": 0, "duration": 0.5},
    )
    assert source.status_code == 200, source.text
    source_file = env.state_dir / "proxy_cache" / f"{source.json()['id']}.mp4"
    source_cols = _nonblack_columns(source_file)
    assert source_cols and source_cols[0] <= 1 and source_cols[-1] >= 62


async def test_proxy_ignores_subtitle_tail_beyond_video_duration(env: Harness, tmp_path):
    import subprocess

    make_tiny_mkv(env.library / "full.mkv", duration=2.0, fps=10)
    srt = tmp_path / "tail.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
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
            "testsrc=size=64x48:rate=10:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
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
            str(env.library / "clip-with-subtitle-tail.mkv"),
        ],
        check=True,
    )
    response = await env.client.post(
        "/api/proxies",
        json={
            "left": "full.mkv",
            "right": "clip-with-subtitle-tail.mkv",
            "timestamp": 0,
            "duration": 2.0,
            "audio": "left",
        },
    )
    assert response.status_code == 200, response.text
    proxy = response.json()
    assert 0.9 <= proxy["source_duration"] <= 1.1
    assert 0.9 <= proxy["window_duration"] <= 1.1
    proxy_file = env.state_dir / "proxy_cache" / f"{proxy['id']}.mp4"
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nw=1:nk=1",
            str(proxy_file),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert 0.8 <= float(result.stdout.strip()) <= 1.15

    source = await env.client.post(
        "/api/source-proxy",
        json={"path": "clip-with-subtitle-tail.mkv", "timestamp": 0, "duration": 2.0},
    )
    assert source.status_code == 200, source.text
    assert 0.9 <= source.json()["source_duration"] <= 1.1


# ------------------------------------------------------------ color management


def _make_colored_video(
    path,
    colors,
    *,
    tagged=None,
    width=64,
    height=48,
    fps=10,
    seconds=0.4,
):
    import subprocess

    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for red, green, blue in colors:
        command += [
            "-f",
            "lavfi",
            "-i",
            f"color=c=0x{red:02x}{green:02x}{blue:02x}:s={width}x{height}:r={fps}:d={seconds}",
        ]
    parts = [f"[{i}:v]format=rgb24[c{i}]" for i in range(len(colors))]
    labels = "".join(f"[c{i}]" for i in range(len(colors)))
    parts.append(f"{labels}concat=n={len(colors)}:v=1:a=0[cat]")
    if tagged is None:
        parts.append("[cat]format=yuv420p[v]")
    else:
        space, transfer, primaries, color_range = tagged
        # setparams tags the frames; libx264 propagates those tags to the stream.
        # This avoids ffmpeg-version-specific encoder option names (e.g. bt470bg).
        parts.append(
            "[cat]colorspace=ispace=gbr:irange=pc:iprimaries=bt709:itrc=bt709:"
            f"space={space}:range={color_range}:primaries={primaries}:trc={transfer}:"
            f"format=yuv420p,setparams=range={color_range}:colorspace={space}:"
            f"color_primaries={primaries}:color_trc={transfer}[v]"
        )
    command += [
        "-filter_complex",
        ";".join(parts),
        "-map",
        "[v]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(path),
    ]
    subprocess.run(command, check=True)


def _probe_color_tags(path):
    import json
    import subprocess

    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,color_space,color_transfer,color_primaries,color_range",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)["streams"][0]


def _assert_bt709_limited(path):
    tags = _probe_color_tags(path)
    assert tags.get("color_space") == "bt709"
    assert tags.get("color_transfer") == "bt709"
    assert tags.get("color_primaries") == "bt709"
    assert tags.get("color_range") == "tv"


def _sample_managed_rgb(
    path,
    timestamp,
    *,
    x,
    y,
    source_props=("bt709", "tv", "bt709", "bt709"),
):
    """Decode one frame to RGB using explicit input color metadata (no auto-guessing)."""
    import subprocess

    space, color_range, primaries, transfer = source_props
    vf = (
        f"colorspace=ispace={space}:irange={color_range}:iprimaries={primaries}:"
        f"itrc={transfer}:space=gbr:range=pc:primaries=bt709:trc=bt709,"
        f"format=rgb24,crop=16:16:{x - 8}:{y - 8},scale=1:1:flags=area"
    )
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            vf,
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
    )
    return tuple(raw[:3])


def _sample_yuv(path, timestamp, *, x, y):
    import subprocess

    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            f"crop=2:2:{x - 1}:{y - 1}",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "yuv420p",
            "-",
        ]
    )
    return (sum(raw[:4]) / 4, float(raw[4]), float(raw[5]))


def _assert_rgb_close(actual, expected, tolerance):
    assert all(abs(a - e) <= tolerance for a, e in zip(actual, expected)), (
        actual,
        expected,
    )


async def test_source_proxy_converts_bt470bg_to_bt709_with_accurate_colors(env: Harness):
    colors = [(180, 50, 50), (50, 140, 80), (70, 90, 180)]
    source = env.library / "pal.mkv"
    _make_colored_video(
        source,
        colors,
        tagged=("bt470bg", "bt470bg", "bt470bg", "tv"),
    )
    source_tags = _probe_color_tags(source)
    assert source_tags["color_space"] == "bt470bg"
    assert source_tags["color_primaries"] == "bt470bg"
    assert source_tags["color_transfer"] == "bt470bg"

    response = await env.client.post(
        "/api/source-proxy",
        json={"path": "pal.mkv", "timestamp": 0, "duration": 1.2},
    )
    assert response.status_code == 200, response.text
    proxy_file = env.state_dir / "proxy_cache" / f"{response.json()['id']}.mp4"
    _assert_bt709_limited(proxy_file)

    for index, color in enumerate(colors):
        actual = _sample_managed_rgb(
            proxy_file,
            index * 0.4 + 0.2,
            x=640,
            y=360,
        )
        _assert_rgb_close(actual, color, tolerance=16)


async def test_compare_proxy_converts_both_sides_independently_and_order_invariant(
    env: Harness,
):
    bt470bg_colors = [(180, 50, 50), (50, 140, 80)]
    bt709_colors = [(70, 90, 180), (180, 180, 180)]
    _make_colored_video(
        env.library / "pal.mkv",
        bt470bg_colors,
        tagged=("bt470bg", "bt470bg", "bt470bg", "tv"),
    )
    _make_colored_video(
        env.library / "rec709.mkv",
        bt709_colors,
        tagged=("bt709", "bt709", "bt709", "tv"),
    )

    async def render(left, right):
        response = await env.client.post(
            "/api/proxies",
            json={
                "left": left,
                "right": right,
                "timestamp": 0,
                "duration": 0.8,
                "audio": "none",
            },
        )
        assert response.status_code == 200, response.text
        path = env.state_dir / "proxy_cache" / f"{response.json()['id']}.mp4"
        _assert_bt709_limited(path)
        return path

    forward = await render("pal.mkv", "rec709.mkv")
    swapped = await render("rec709.mkv", "pal.mkv")
    for index in range(2):
        timestamp = index * 0.4 + 0.2
        forward_left = _sample_managed_rgb(forward, timestamp, x=32, y=24)
        forward_right = _sample_managed_rgb(forward, timestamp, x=96, y=24)
        swapped_left = _sample_managed_rgb(swapped, timestamp, x=32, y=24)
        swapped_right = _sample_managed_rgb(swapped, timestamp, x=96, y=24)
        _assert_rgb_close(forward_left, bt470bg_colors[index], tolerance=16)
        _assert_rgb_close(swapped_right, bt470bg_colors[index], tolerance=16)
        _assert_rgb_close(forward_right, bt709_colors[index], tolerance=10)
        _assert_rgb_close(swapped_left, bt709_colors[index], tolerance=10)
        _assert_rgb_close(forward_left, swapped_right, tolerance=6)
        _assert_rgb_close(forward_right, swapped_left, tolerance=6)


async def test_untagged_source_proxy_and_compare_proxy_do_not_invent_color_conversion(
    env: Harness,
):
    source = env.library / "untagged.mkv"
    _make_colored_video(source, [(51, 102, 153)])
    source_tags = _probe_color_tags(source)
    assert source_tags.get("color_space") in (None, "unknown")
    assert source_tags.get("color_primaries") in (None, "unknown")
    assert source_tags.get("color_transfer") in (None, "unknown")
    source_yuv = _sample_yuv(source, 0.2, x=32, y=24)

    response = await env.client.post(
        "/api/source-proxy",
        json={"path": "untagged.mkv", "timestamp": 0, "duration": 0.4},
    )
    assert response.status_code == 200, response.text
    proxy_file = env.state_dir / "proxy_cache" / f"{response.json()['id']}.mp4"
    _assert_bt709_limited(proxy_file)
    proxy_yuv = _sample_yuv(proxy_file, 0.2, x=640, y=360)
    assert all(abs(a - b) <= 3 for a, b in zip(proxy_yuv, source_yuv)), (
        proxy_yuv,
        source_yuv,
    )

    compare = await env.client.post(
        "/api/proxies",
        json={
            "left": "untagged.mkv",
            "right": "untagged.mkv",
            "timestamp": 0,
            "duration": 0.4,
            "audio": "none",
        },
    )
    assert compare.status_code == 200, compare.text
    compare_file = env.state_dir / "proxy_cache" / f"{compare.json()['id']}.mp4"
    _assert_bt709_limited(compare_file)
    for x in (32, 96):
        side_yuv = _sample_yuv(compare_file, 0.2, x=x, y=24)
        assert all(abs(a - b) <= 3 for a, b in zip(side_yuv, source_yuv)), (
            side_yuv,
            source_yuv,
        )


async def test_source_proxy_preserves_explicit_bt709_limited_source(env: Harness):
    colors = [(180, 50, 50), (50, 140, 80), (70, 90, 180)]
    source = env.library / "rec709.mkv"
    _make_colored_video(source, colors, tagged=("bt709", "bt709", "bt709", "tv"))
    source_tags = _probe_color_tags(source)
    assert source_tags["color_space"] == "bt709"
    assert source_tags["color_primaries"] == "bt709"
    assert source_tags["color_transfer"] == "bt709"
    assert source_tags["color_range"] == "tv"

    response = await env.client.post(
        "/api/source-proxy",
        json={"path": "rec709.mkv", "timestamp": 0, "duration": 1.2},
    )
    assert response.status_code == 200, response.text
    proxy_file = env.state_dir / "proxy_cache" / f"{response.json()['id']}.mp4"
    _assert_bt709_limited(proxy_file)

    for index, color in enumerate(colors):
        actual = _sample_managed_rgb(
            proxy_file,
            index * 0.4 + 0.2,
            x=640,
            y=360,
        )
        _assert_rgb_close(actual, color, tolerance=10)
