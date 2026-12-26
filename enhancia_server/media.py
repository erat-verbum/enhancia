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
            "stream=r_frame_rate,width,height,sample_aspect_ratio:format=duration",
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
    ) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_name(output.name + ".tmp.mp4")
        tmp.unlink(missing_ok=True)
        cell = (
            "scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1,"
            f"scale={cell_width}:{cell_height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={cell_width}:{cell_height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
        )
        filter_graph = (
            f"[0:v:0]{cell},fps={fps_rational},setpts=PTS-STARTPTS[l];"
            f"[1:v:0]{cell},fps={fps_rational},setpts=PTS-STARTPTS[r];"
            f"[l][r]hstack=inputs=2:shortest=1,format=yuv420p[v]"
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
        args += ["-movflags", "+faststart", str(tmp)]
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
    ) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        tmp = output.with_name(output.name + ".tmp.mp4")
        tmp.unlink(missing_ok=True)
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
            "scale=w='trunc(iw*sar/2)*2':h=ih,setsar=1,"
            "scale=1280:720:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=1280:720:(ow-iw)/2:(oh-ih)/2:black,setsar=1",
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
