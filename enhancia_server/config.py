"""Runtime configuration for enhancia-server."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    library_dir: Path
    state_dir: Path
    host: str = "0.0.0.0"
    port: int = 8090
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    yt_dlp: str = "yt-dlp"
    tick_interval: float = 0.25
    worker_timeout: float = 5.0
    health_interval: float = 2.0
    proxy_cache_seconds: float = 30.0
    proxy_duration_limit: float = 60.0

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            library_dir=Path(os.environ.get("ENHANCIA_LIBRARY", "/library")),
            state_dir=Path(os.environ.get("ENHANCIA_STATE", "/state")),
            host=os.environ.get("ENHANCIA_HOST", "0.0.0.0"),
            port=int(os.environ.get("ENHANCIA_PORT", "8090")),
            ffmpeg=os.environ.get("ENHANCIA_FFMPEG", "ffmpeg"),
            ffprobe=os.environ.get("ENHANCIA_FFPROBE", "ffprobe"),
            yt_dlp=os.environ.get("ENHANCIA_YTDLP", "yt-dlp"),
        )

    @property
    def db_path(self) -> Path:
        return self.state_dir / "server.db"

    @property
    def proxy_cache_dir(self) -> Path:
        return self.state_dir / "proxy_cache"

    def ensure_dirs(self) -> None:
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.proxy_cache_dir.mkdir(parents=True, exist_ok=True)
