"""Subprocess wrappers for ffmpeg, ffprobe and yt-dlp."""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import Config

FFMPEG_TIMEOUT = 300.0
FFPROBE_TIMEOUT = 30.0


class MediaError(Exception):
    pass


@dataclass(frozen=True)
class VideoInfo:
    fps_rational: str
    duration: float
    width: int
    height: int
    display_width: int
    display_height: int
    color_space: str | None = None
    color_transfer: str | None = None
    color_primaries: str | None = None
    color_range: str | None = None


_UNKNOWN_COLOR_VALUES = {"", "unknown", "unspecified", "reserved"}

_SPACE_VALUES = {
    "bt709": "bt709",
    "bt470bg": "bt470bg",
    "smpte170m": "smpte170m",
    "smpte240m": "smpte240m",
    "fcc": "fcc",
    "ycgco": "ycgco",
    "gbr": "gbr",
    "bt2020nc": "bt2020nc",
}
_PRIMARIES_VALUES = {
    "bt709": "bt709",
    "bt470m": "bt470m",
    "bt470bg": "bt470bg",
    "smpte170m": "smpte170m",
    "smpte240m": "smpte240m",
    "film": "film",
    "bt2020": "bt2020",
    "smpte428": "smpte428",
    "smpte431": "smpte431",
    "smpte432": "smpte432",
    "jedec-p22": "jedec-p22",
    "ebu3213": "ebu3213",
}
_TRANSFER_VALUES = {
    "bt709": "bt709",
    "bt470m": "bt470m",
    "bt470bg": "bt470bg",
    "smpte170m": "smpte170m",
    "smpte240m": "smpte240m",
    "linear": "linear",
    "iec61966-2-1": "iec61966-2-1",
    "iec61966-2-4": "iec61966-2-4",
    "bt2020-10": "bt2020-10",
    "bt2020-12": "bt2020-12",
    "vlog": "vlog",
}
_RANGE_VALUES = {
    "tv": "tv",
    "limited": "tv",
    "mpeg": "tv",
    "pc": "pc",
    "full": "pc",
    "jpeg": "pc",
}

_PROXY_SETPARAMS = (
    "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"
)
_PROXY_COLOR_OUTPUT_ARGS = [
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
    "-color_range",
    "tv",
]


def _clean_color_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    if cleaned in _UNKNOWN_COLOR_VALUES:
        return None
    return cleaned


def _proxy_color_filter(info: VideoInfo) -> str | None:
    """Build a BT.709/limited conversion filter for explicitly tagged non-BT.709 input.

    Untagged/unknown properties are not guessed: conversion only runs when at least one
    property is explicitly tagged with a known non-target value. Missing properties are
    treated as the target for that dimension so they are not altered.
    """
    specs = (
        ("space", "ispace", info.color_space, _SPACE_VALUES),
        ("range", "irange", info.color_range, _RANGE_VALUES),
        ("primaries", "iprimaries", info.color_primaries, _PRIMARIES_VALUES),
        ("trc", "itrc", info.color_transfer, _TRANSFER_VALUES),
    )
    targets = {"space": "bt709", "range": "tv", "primaries": "bt709", "trc": "bt709"}
    inputs: dict[str, str] = {}
    differs = False
    for key, _option, raw, mapping in specs:
        if raw is None:
            inputs[key] = targets[key]
            continue
        mapped = mapping.get(raw)
        if mapped is None:
            # Explicit metadata the filter cannot faithfully convert: leave pixels alone.
            return None
        inputs[key] = mapped
        if mapped != targets[key]:
            differs = True
    if not differs:
        return None
    options = [f"{option}={inputs[key]}" for key, option, _raw, _mapping in specs]
    options += [
        "space=bt709",
        "range=tv",
        "primaries=bt709",
        "trc=bt709",
    ]
    return "colorspace=" + ":".join(options)


class MediaTools:
    def __init__(self, config: Config):
        self.config = config

    async def _ffmpeg(self, args: list[str]) -> None:
        process = await asyncio.create_subprocess_exec(
            self.config.ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            _, stderr = await asyncio.wait_for(
                process.communicate(), timeout=FFMPEG_TIMEOUT
            )
        except asyncio.TimeoutError:
            await self._terminate(process)
            raise MediaError("ffmpeg timed out")
        except asyncio.CancelledError:
            await self._terminate(process)
            raise
        if process.returncode != 0:
            message = stderr.decode(errors="replace").strip()[-600:]
            raise MediaError(message or f"ffmpeg exited with {process.returncode}")

    @staticmethod
    async def _terminate(process: asyncio.subprocess.Process) -> None:
        if process.returncode is not None:
            return
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except asyncio.TimeoutError:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
            await process.wait()

    async def extract_clip(self, source: Path, dest: Path, timestamp: float, duration: float) -> None:
        _, source_duration = await self.probe_video(source)
        if source_duration > 0 and timestamp >= source_duration - 0.01:
            raise MediaError("preview timestamp is beyond the end of the video")
        if source_duration > 0 and source_duration - timestamp < 0.05:
            raise MediaError("preview timestamp is too close to the end of the video")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp.mkv")
        tmp.unlink(missing_ok=True)
        # Transcoding (lossless x264) with accurate seek is required: stream-copy seeking
        # snaps to keyframes and produces wrong timestamps/segments for ordinary MKV files.
        args = [
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(source),
            "-t",
            f"{duration:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-map",
            "0:s?",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "0",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-c:s",
            "copy",
            "-reset_timestamps",
            "1",
            "-avoid_negative_ts",
            "make_zero",
            str(tmp),
        ]
        try:
            await self._ffmpeg(args)
            try:
                _, out_duration = await self.probe_video(tmp)
            except MediaError as exc:
                raise MediaError("preview clip extraction produced an invalid video") from exc
            if out_duration <= 0.02:
                raise MediaError("preview clip extraction produced an empty clip")
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    async def probe_video(self, path: Path) -> tuple[str, float]:
        info = await self.probe_video_info(path)
        return info.fps_rational, info.duration

    async def probe_video_info(self, path: Path) -> VideoInfo:
        process = await asyncio.create_subprocess_exec(
            self.config.ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=r_frame_rate,width,height,sample_aspect_ratio,"
            "color_space,color_transfer,color_primaries,color_range:format=duration",
            "-of",
            "json",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(), timeout=FFPROBE_TIMEOUT
            )
        except asyncio.TimeoutError:
            await self._terminate(process)
            raise MediaError("ffprobe timed out")
        except asyncio.CancelledError:
            await self._terminate(process)
            raise
        if process.returncode != 0:
            raise MediaError(stderr.decode(errors="replace").strip()[-400:] or "ffprobe failed")
        try:
            data = json.loads(stdout.decode())
            stream = data["streams"][0]
            fps = str(stream.get("r_frame_rate") or "25/1")
            if not re.fullmatch(r"\d+/\d+", fps):
                fps = "25/1"
            num, den = (int(part) for part in fps.split("/"))
            if num <= 0 or den <= 0 or num > 10_000_000 or den > 10_000_000:
                fps = "25/1"
            duration = float(data.get("format", {}).get("duration") or 0.0)
            if not math.isfinite(duration):
                duration = 0.0
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            sar = str(stream.get("sample_aspect_ratio") or "1:1")
            sar_ratio = 1.0
            if sar not in ("0:1", "N/A"):
                try:
                    sep = ":" if ":" in sar else "/"
                    sar_num, sar_den = (int(part) for part in sar.split(sep, 1))
                    if sar_num > 0 and sar_den > 0:
                        sar_ratio = sar_num / sar_den
                except (ValueError, TypeError):
                    sar_ratio = 1.0
            if width <= 0:
                width = 0
            if height <= 0:
                height = 0
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise MediaError("could not read video metadata") from exc
        if duration > 0:
            # Container duration can be longer than the video stream when a subtitle or
            # audio packet extends past the last video frame. Use the last video packet.
            tail_start = max(0.0, duration - 300.0)
            tail_end = await self._probe_video_end(path, tail_start, den / num)
            if tail_end is not None:
                duration = tail_end
        display_width = max(2, int(width * sar_ratio) // 2 * 2) if width > 0 else 0
        display_height = height
        return VideoInfo(
            fps_rational=fps,
            duration=duration,
            width=width,
            height=height,
            display_width=display_width,
            display_height=display_height,
            color_space=_clean_color_value(stream.get("color_space")),
            color_transfer=_clean_color_value(stream.get("color_transfer")),
            color_primaries=_clean_color_value(stream.get("color_primaries")),
            color_range=_clean_color_value(stream.get("color_range")),
        )

    async def _probe_video_end(
        self, path: Path, tail_start: float, frame_duration: float
    ) -> float | None:
        process = await asyncio.create_subprocess_exec(
            self.config.ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-read_intervals",
            f"{tail_start:.3f}%",
            "-show_entries",
            "packet=pts_time,duration_time",
            "-of",
            "csv=p=0",
            str(path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout, _ = await asyncio.wait_for(
                process.communicate(), timeout=FFPROBE_TIMEOUT
            )
        except asyncio.TimeoutError:
            await self._terminate(process)
            return None
        except asyncio.CancelledError:
            await self._terminate(process)
            raise
        if process.returncode != 0:
            return None
        ends: list[float] = []
        for line in stdout.decode(errors="replace").splitlines():
            parts = line.strip().split(",")
            if not parts or not parts[0]:
                continue
            try:
                pts = float(parts[0])
            except ValueError:
                continue
            if not math.isfinite(pts):
                continue
            packet_duration = frame_duration
            if len(parts) > 1 and parts[1]:
                try:
                    parsed = float(parts[1])
                    if math.isfinite(parsed) and parsed > 0:
                        packet_duration = parsed
                except ValueError:
                    pass
            ends.append(pts + packet_duration)
        if not ends:
            return None
        end = max(ends)
        return end if end > 0 and math.isfinite(end) else None

    async def generate_proxy(
        self,
        left: Path,
        right: Path,
        output: Path,
        *,
        left_start: float,
        right_start: float,
        duration: float,
        audio: str,
        fps_rational: str,
        cell_width: int,
        cell_height: int,
        left_info: VideoInfo | None = None,
        right_info: VideoInfo | None = None,
    ) -> None:
        if left_info is None:
            left_info = await self.probe_video_info(left)
        if right_info is None:
            right_info = await self.probe_video_info(right)
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_name(output.name + ".tmp.mp4")
        tmp.unlink(missing_ok=True)
        cell = (
            "scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1,"
            f"scale={cell_width}:{cell_height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={cell_width}:{cell_height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
        )
        left_color = _proxy_color_filter(left_info)
        right_color = _proxy_color_filter(right_info)
        left_prefix = f"{left_color}," if left_color else ""
        right_prefix = f"{right_color}," if right_color else ""
        filter_graph = (
            f"[0:v:0]{left_prefix}{cell},fps={fps_rational},"
            f"setpts=PTS-STARTPTS,format=yuv420p,{_PROXY_SETPARAMS}[l];"
            f"[1:v:0]{right_prefix}{cell},fps={fps_rational},"
            f"setpts=PTS-STARTPTS,format=yuv420p,{_PROXY_SETPARAMS}[r];"
            f"[l][r]hstack=inputs=2:shortest=1,format=yuv420p,{_PROXY_SETPARAMS}[v]"
        )
        args = [
            "-ss",
            f"{left_start:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            str(left),
            "-ss",
            f"{right_start:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            str(right),
            "-filter_complex",
            filter_graph,
            "-map",
            "[v]",
        ]
        if audio == "left":
            args += ["-map", "0:a:0?"]
        elif audio == "right":
            args += ["-map", "1:a:0?"]
        else:
            args += ["-an"]
        args += ["-t", f"{duration:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18"]
        if audio != "none":
            args += ["-c:a", "aac", "-b:a", "128k"]
        args += [*_PROXY_COLOR_OUTPUT_ARGS, "-movflags", "+faststart", str(tmp)]
        try:
            await self._ffmpeg(args)
            os.replace(tmp, output)
        finally:
            tmp.unlink(missing_ok=True)

    async def generate_source_proxy(
        self,
        source: Path,
        output: Path,
        *,
        start: float,
        duration: float,
        source_info: VideoInfo | None = None,
    ) -> None:
        if source_info is None:
            source_info = await self.probe_video_info(source)
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_name(output.name + ".tmp.mp4")
        tmp.unlink(missing_ok=True)
        color_filter = _proxy_color_filter(source_info)
        color_prefix = f"{color_filter}," if color_filter else ""
        filters = (
            f"{color_prefix}scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1,"
            "scale=1280:720:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1,"
            f"format=yuv420p,{_PROXY_SETPARAMS}"
        )
        args = [
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{duration:.3f}",
            "-i",
            str(source),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            filters,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            *_PROXY_COLOR_OUTPUT_ARGS,
            "-movflags",
            "+faststart",
            str(tmp),
        ]
        try:
            await self._ffmpeg(args)
            os.replace(tmp, output)
        finally:
            tmp.unlink(missing_ok=True)

    async def download(
        self,
        url: str,
        dest: Path,
        on_progress: Callable[[float], None] | None = None,
    ) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        command = [
            self.config.yt_dlp,
            "--no-playlist",
            "--newline",
            "--continue",
            "--remux-video",
            "mkv",
            "--merge-output-format",
            "mkv",
            "--progress-template",
            "download:ENHANCIA_PROGRESS=%(progress._percent_str)s",
            "-o",
            str(dest),
            url,
        ]
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
            limit=1024 * 1024,
        )
        tail: list[str] = []
        try:
            assert process.stdout is not None
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    break
                line = raw.decode(errors="replace").strip()
                if line.startswith("ENHANCIA_PROGRESS="):
                    number = line.split("=", 1)[1].strip().rstrip("%").strip()
                    try:
                        percent = float(number)
                    except ValueError:
                        continue
                    if not math.isfinite(percent):
                        continue
                    if on_progress is not None:
                        on_progress(max(0.0, min(100.0, percent)))
                elif line:
                    tail.append(line)
                    if len(tail) > 12:
                        tail.pop(0)
            code = await process.wait()
        except BaseException:
            await self._terminate(process)
            raise
        if code != 0:
            raise MediaError("\n".join(tail[-5:]) or f"yt-dlp exited with {code}")
        if not dest.exists():
            raise MediaError("yt-dlp finished without producing the output file")
