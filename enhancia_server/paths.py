"""Library path safety, slugs and read-only browsing."""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

WORK_ROOT = ".enhancia"
MAX_MKV_FILENAME_BYTES = 200
MAX_JELLYFIN_FILENAME_BYTES = 255


def normalize_relpath(value: str, *, allow_hidden: bool = False) -> str:
    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ValueError("invalid library path")
    path = PurePosixPath(value)
    if path.is_absolute():
        raise ValueError("library paths must be relative")
    parts = [part for part in path.parts if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError("library path escapes the library")
    if not allow_hidden and any(part.startswith(".") for part in parts):
        raise ValueError("hidden paths are not directly accessible")
    return "/".join(parts)


def library_path(library_dir: Path, relpath: str, *, allow_hidden: bool = False) -> Path:
    clean = normalize_relpath(relpath, allow_hidden=allow_hidden)
    root = library_dir.resolve()
    if not allow_hidden:
        current = root
        for part in PurePosixPath(clean).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("symlinked library paths are not allowed")
            if not current.exists():
                break
    candidate = (root / clean).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("library path escapes the library")
    if not allow_hidden:
        relative = candidate.relative_to(root)
        if any(part.startswith(".") for part in relative.parts):
            raise ValueError("hidden paths are not directly accessible")
    return candidate


def slugify(value: str, fallback: str = "item", max_length: int = 60) -> str:
    text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    slug = slug[:max_length].strip("-")
    return slug or fallback


def source_slug_from_url(url: str) -> str:
    parsed = urlsplit(url)
    segment = unquote(PurePosixPath(parsed.path).name)
    stem = segment.rsplit(".", 1)[0] if "." in segment else segment
    slug = slugify(stem, fallback="")
    if len(slug) < 2 or slug in {"watch", "video", "index", "download"}:
        slug = slugify(parsed.netloc.split("@")[-1].split(":")[0], fallback="download")
    return slug or "download"


def is_mkv_name(name: str) -> bool:
    return name.lower().endswith(".mkv")


def _plain_mkv_name_error(name: Any) -> str | None:
    if (
        not isinstance(name, str)
        or not name
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or name in (".", "..")
        or name.startswith(".")
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
    ):
        return "filename must be a plain MKV filename"
    if not is_mkv_name(name):
        return "file must be an MKV file"
    return None


def is_plain_mkv_filename(name: Any, *, max_bytes: int | None = None) -> bool:
    """Classify whether a value is a usable plain MKV filename."""
    return _plain_mkv_name_error(name) is None and (
        max_bytes is None or len(name.encode("utf-8")) <= max_bytes
    )


def validate_mkv_filename(
    name: str, *, max_bytes: int | None = MAX_MKV_FILENAME_BYTES
) -> str:
    problem = _plain_mkv_name_error(name)
    if problem is not None:
        raise ValueError(problem)
    if max_bytes is not None and len(name.encode("utf-8")) > max_bytes:
        raise ValueError(f"filename must be at most {max_bytes} UTF-8 bytes")
    return name


def browse_library(library_dir: Path, relpath: str = "") -> dict[str, Any]:
    clean = "" if not relpath else normalize_relpath(relpath)
    directory = library_dir.resolve() if not clean else library_path(library_dir, clean)
    if not directory.is_dir():
        raise ValueError("directory not found")
    root = library_dir.resolve()
    entries: list[dict[str, Any]] = []
    for child in sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
        if child.name.startswith(".") or child.is_symlink():
            continue
        try:
            resolved = child.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved != root and root not in resolved.parents:
            continue
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if resolved.is_dir():
            child_rel = f"{clean}/{child.name}" if clean else child.name
            entries.append({"name": child.name, "relpath": child_rel, "type": "directory"})
        elif resolved.is_file() and is_mkv_name(child.name):
            child_rel = f"{clean}/{child.name}" if clean else child.name
            entries.append(
                {
                    "name": child.name,
                    "relpath": child_rel,
                    "type": "file",
                    "size": resolved.stat().st_size,
                }
            )
    return {"path": clean, "entries": entries}
