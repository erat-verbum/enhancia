from __future__ import annotations

import subprocess
from pathlib import Path


def make_tiny_mkv(
    path: Path,
    *,
    width: int = 64,
    height: int = 48,
    duration: float = 1.0,
    fps: int = 10,
    source: str = "testsrc",
    audio: bool = True,
    gop: int | None = None,
    bframes: int | None = None,
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"{source}=size={width}x{height}:rate={fps}:duration={duration}",
    ]
    if audio:
        command += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}"]
    command += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    if gop is not None:
        command += ["-g", str(gop)]
    if bframes is not None:
        command += ["-bf", str(bframes)]
    if audio:
        command += ["-c:a", "aac", "-shortest"]
    command += [str(path)]
    subprocess.run(command, check=True)
    return path


def probe(path: Path) -> dict:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,r_frame_rate,nb_frames",
            "-of",
            "json",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    import json

    return json.loads(result.stdout)["streams"][0]
