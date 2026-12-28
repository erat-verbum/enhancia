"""On-demand cached side-by-side comparison proxies."""
from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from .config import Config
from .media import MediaTools

PROXY_ID_RE = re.compile(r"^[0-9a-f]{24}$")
PROXY_VERSION = "v6"
SOURCE_PROXY_VERSION = "s5"
MAX_CACHE_FILES = 100
MAX_CACHE_BYTES = 2 * 1024**3


class ProxyService:
    def __init__(self, config: Config, media: MediaTools):
        self.config = config
        self.media = media
        self.cache_dir = config.proxy_cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._media_slots = asyncio.Semaphore(2)

    def _lock(self, proxy_id: str) -> asyncio.Lock:
        lock = self._locks.get(proxy_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[proxy_id] = lock
        return lock

    def _prune_cache(self, keep_id: str) -> None:
        try:
            entries: list[tuple[float, Path, Path, int]] = []
            for video in self.cache_dir.glob("*.mp4"):
                meta = video.with_suffix(".json")
                try:
                    size = video.stat().st_size + (meta.stat().st_size if meta.exists() else 0)
                    entries.append((video.stat().st_mtime, video, meta, size))
                except OSError:
                    continue
            entries.sort(key=lambda item: item[0])
            total = sum(entry[3] for entry in entries)
            while entries and (len(entries) > MAX_CACHE_FILES or total > MAX_CACHE_BYTES):
                index = next(
                    (i for i, entry in enumerate(entries) if entry[1].stem != keep_id),
                    None,
                )
                if index is None:
                    break
                _, video, meta, size = entries.pop(index)
                video.unlink(missing_ok=True)
                meta.unlink(missing_ok=True)
                total -= size
        except OSError:
            pass

    async def get_proxy(
        self,
        left: Path,
        right: Path,
        *,
        timestamp: float,
        duration: float,
        audio: str,
        left_offset: float = 0.0,
        right_offset: float = 0.0,
    ) -> dict[str, Any]:
        if audio not in ("left", "right", "none"):
            raise ValueError("audio must be left, right or none")
        if not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            for value in (timestamp, duration, left_offset, right_offset)
        ):
            raise ValueError("timestamps, duration and offsets must be finite numbers")
        if timestamp < 0 or left_offset < 0 or right_offset < 0:
            raise ValueError("timestamps and offsets must be zero or positive")
        if duration <= 0:
            raise ValueError("duration must be positive")
        duration = min(duration, self.config.proxy_duration_limit)
        left_stat = left.stat()
        right_stat = right.stat()
        identity = "|".join(
            [
                PROXY_VERSION,
                str(left.resolve()),
                str(left_stat.st_size),
                str(left_stat.st_mtime_ns),
                str(left_stat.st_ino),
                str(left_stat.st_ctime_ns),
                str(right.resolve()),
                str(right_stat.st_size),
                str(right_stat.st_mtime_ns),
                str(right_stat.st_ino),
                str(right_stat.st_ctime_ns),
                f"{timestamp:.3f}",
                f"{duration:.3f}",
                audio,
                f"{left_offset:.3f}",
                f"{right_offset:.3f}",
            ]
        )
        proxy_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
        video_path = self.cache_dir / f"{proxy_id}.mp4"
        meta_path = self.cache_dir / f"{proxy_id}.json"
        async with self._lock(proxy_id):
            if not video_path.exists() or not meta_path.exists():
                async with self._media_slots:
                    left_info = await self.media.probe_video_info(left)
                    right_info = await self.media.probe_video_info(right)
                    fps_rational = left_info.fps_rational
                    left_duration = left_info.duration
                    right_duration = right_info.duration
                    timeline_duration = duration
                    if left_duration > 0 and right_duration > 0:
                        timeline_duration = min(
                            left_duration - left_offset, right_duration - right_offset
                        )
                        if timeline_duration <= 0 or timestamp >= timeline_duration:
                            raise ValueError("timestamp is beyond the end of the comparison")
                    window = min(duration, max(0.05, timeline_duration - timestamp))
                    cell_width = max(
                        2,
                        left_info.display_width,
                        right_info.display_width,
                    )
                    cell_height = max(
                        2,
                        left_info.display_height,
                        right_info.display_height,
                    )
                    cell_width = (cell_width + 1) // 2 * 2
                    cell_height = (cell_height + 1) // 2 * 2
                    await self.media.generate_proxy(
                        left,
                        right,
                        video_path,
                        left_start=timestamp + left_offset,
                        right_start=timestamp + right_offset,
                        duration=window,
                        audio=audio,
                        fps_rational=fps_rational,
                        cell_width=cell_width,
                        cell_height=cell_height,
                        left_info=left_info,
                        right_info=right_info,
                    )
                num, den = (int(part) for part in fps_rational.split("/"))
                meta = {
                    "fps": num / den,
                    "fps_rational": fps_rational,
                    "source_duration": timeline_duration,
                    "window_duration": window,
                    "width": cell_width * 2,
                    "height": cell_height,
                }
                tmp_meta = meta_path.with_name(meta_path.name + ".tmp")
                tmp_meta.write_text(json.dumps(meta))
                os.replace(tmp_meta, meta_path)
                self._prune_cache(proxy_id)
            meta = json.loads(meta_path.read_text())
        return {
            "id": proxy_id,
            "url": f"/api/proxies/{proxy_id}",
            **meta,
        }

    async def get_source_proxy(
        self,
        source: Path,
        *,
        timestamp: float,
        duration: float,
    ) -> dict[str, Any]:
        if not all(
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
            for value in (timestamp, duration)
        ):
            raise ValueError("timestamp and duration must be finite numbers")
        if timestamp < 0:
            raise ValueError("timestamp must be zero or positive")
        if duration <= 0:
            raise ValueError("duration must be positive")
        duration = min(duration, self.config.proxy_duration_limit)
        source_stat = source.stat()
        identity = "|".join(
            [
                SOURCE_PROXY_VERSION,
                str(source.resolve()),
                str(source_stat.st_size),
                str(source_stat.st_mtime_ns),
                str(source_stat.st_ino),
                str(source_stat.st_ctime_ns),
                f"{timestamp:.3f}",
                f"{duration:.3f}",
            ]
        )
        proxy_id = hashlib.sha256(identity.encode()).hexdigest()[:24]
        video_path = self.cache_dir / f"{proxy_id}.mp4"
        meta_path = self.cache_dir / f"{proxy_id}.json"
        async with self._lock(proxy_id):
            if not video_path.exists() or not meta_path.exists():
                async with self._media_slots:
                    source_info = await self.media.probe_video_info(source)
                    fps_rational = source_info.fps_rational
                    source_duration = source_info.duration
                    if source_duration > 0 and timestamp >= source_duration - 0.01:
                        raise ValueError("timestamp is beyond the end of the source")
                    if source_duration > 0 and source_duration - timestamp < 0.05:
                        raise ValueError("timestamp is too close to the end of the source")
                    window = (
                        min(duration, max(0.05, source_duration - timestamp))
                        if source_duration > 0
                        else duration
                    )
                    await self.media.generate_source_proxy(
                        source,
                        video_path,
                        start=timestamp,
                        duration=window,
                        source_info=source_info,
                    )
                num, den = (int(part) for part in fps_rational.split("/"))
                meta = {
                    "fps": num / den,
                    "fps_rational": fps_rational,
                    "source_duration": source_duration,
                    "window_duration": window,
                    "width": 1280,
                    "height": 720,
                }
                tmp_meta = meta_path.with_name(meta_path.name + ".tmp")
                tmp_meta.write_text(json.dumps(meta))
                os.replace(tmp_meta, meta_path)
                self._prune_cache(proxy_id)
            meta = json.loads(meta_path.read_text())
        return {
            "id": proxy_id,
            "url": f"/api/proxies/{proxy_id}",
            **meta,
        }

    def path_for(self, proxy_id: str) -> Path:
        if not PROXY_ID_RE.fullmatch(proxy_id):
            raise FileNotFoundError(proxy_id)
        path = self.cache_dir / f"{proxy_id}.mp4"
        if not path.is_file():
            raise FileNotFoundError(proxy_id)
        return path
