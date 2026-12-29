"""Jellyfin REST API client, source download and plugin upload helpers."""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import httpx

from .paths import (
    MAX_JELLYFIN_FILENAME_BYTES,
    is_plain_mkv_filename,
    validate_mkv_filename,
)

ITEM_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
BROWSING_ITEM_TYPES = {
    "all": "Movie,Episode,Video,MusicVideo,HomeVideo",
    "movies": "Movie",
    "episodes": "Episode",
    "other": "Video,MusicVideo,HomeVideo",
}
BROWSING_SORTS = {
    "name": ("SortName", "Ascending"),
    "year": ("ProductionYear,SortName", "Descending"),
    "recent": ("DateCreated", "Descending"),
}
FOLDERS_CACHE_SECONDS = 60.0


class JellyfinError(Exception):
    """Upstream Jellyfin or plugin error carrying the HTTP status to return."""

    def __init__(self, message: str, *, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


class JellyfinUnreachable(JellyfinError):
    """Network failure, timeout or 5xx response."""


class JellyfinRejected(JellyfinError):
    """Jellyfin or the plugin answered with a 4xx validation/conflict error."""


class JellyfinNotConfigured(JellyfinError):
    def __init__(self, message: str = "Jellyfin is not configured in Settings."):
        super().__init__(message, status_code=422)


def validate_item_id(value: Any) -> str:
    if not isinstance(value, str) or not ITEM_ID_RE.fullmatch(value.strip()):
        raise ValueError("jellyfin_item_id is invalid")
    return value.strip()


def validate_api_key(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Jellyfin API key must be a string")  # noqa: TRY004
    key = value.strip()
    if any(
        not ch.isascii()
        or not ch.isprintable()
        or ch.isspace()
        or ch in '"\\'
        for ch in key
    ):
        raise ValueError("Jellyfin API key is invalid")
    return key


def validate_url(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("Jellyfin URL must be a string")  # noqa: TRY004
    url = value.strip().rstrip("/")
    if not url:
        return ""
    if any(ch.isspace() or not ch.isprintable() for ch in url):
        raise ValueError("Jellyfin URL must be an http(s) URL")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("Jellyfin URL is invalid") from exc
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError("Jellyfin URL must be an http(s) URL")
    return url


def _auth_headers(api_key: str) -> dict[str, str]:
    token = validate_api_key(api_key)
    return {
        "Authorization": f'MediaBrowser Token="{token}"',
        "Accept": "application/json",
    }


def _error_message(status_code: int, raw: bytes | str) -> str:
    text = raw.decode(errors="replace") if isinstance(raw, bytes) else raw
    message = ""
    try:
        body = json.loads(text) if text else None
    except ValueError:
        body = None
    if isinstance(body, dict):
        for key in ("error", "detail", "Detail", "title", "Title", "message", "Message"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                message = value.strip()
                break
    if not message:
        message = text.strip()[:300]
    return message or f"HTTP {status_code}"


def _item_path(item: dict[str, Any]) -> str:
    path = item.get("Path")
    if isinstance(path, str) and path:
        return path
    sources = item.get("MediaSources")
    if isinstance(sources, list):
        for source in sources:
            if isinstance(source, dict):
                candidate = source.get("Path")
                if isinstance(candidate, str) and candidate:
                    return candidate
    return ""


def _path_filename(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1] if path else ""


def _is_valid_item_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return validate_item_id(value)
    except ValueError:
        return None


def source_fingerprint(raw: dict[str, Any]) -> str | None:
    """Return a stable identity for a Jellyfin media source's current file contents."""
    parts: dict[str, Any] = {}
    size = raw.get("Size")
    if isinstance(size, (int, float)) and not isinstance(size, bool) and size >= 0:
        parts["size"] = int(size)
    for key in ("ETag", "Etag", "etag"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            parts["etag"] = value.strip()
            break
    for key in ("DateModified", "LastModified", "ModifiedDate"):
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            parts["modified"] = value.strip()
            break
    if not parts:
        return None
    return json.dumps(parts, sort_keys=True, separators=(",", ":"))


def item_sources(item: dict[str, Any]) -> list[dict[str, Any]]:
    """Return normalized media source/version records with their internal paths."""
    item_id = _is_valid_item_id(item.get("Id"))
    primary_path = item.get("Path") if isinstance(item.get("Path"), str) else ""
    raw_sources = item.get("MediaSources")
    sources: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw_sources, list):
        for raw in raw_sources:
            if not isinstance(raw, dict):
                continue
            path = raw.get("Path")
            if not isinstance(path, str) or not path:
                continue
            source_id = _is_valid_item_id(raw.get("Id"))
            if source_id is None and path == primary_path:
                source_id = item_id
            if source_id is None or source_id in seen:
                continue
            filename = _path_filename(path)
            mkv = is_plain_mkv_filename(filename)
            raw_name = raw.get("Name")
            name = str(raw_name).strip() if isinstance(raw_name, str) and raw_name.strip() else ""
            if not name:
                name = PurePosixPath(filename).stem or filename or source_id
            size = raw.get("Size")
            sources.append(
                {
                    "id": source_id,
                    "name": name,
                    "filename": filename,
                    "path": path,
                    "mkv": mkv,
                    "default": source_id == item_id or (bool(primary_path) and path == primary_path),
                    "size": int(size) if isinstance(size, (int, float)) and size >= 0 else None,
                    "fingerprint": source_fingerprint(raw),
                }
            )
            seen.add(source_id)
    if not sources and primary_path and item_id is not None:
        filename = _path_filename(primary_path)
        mkv = is_plain_mkv_filename(filename)
        sources.append(
            {
                "id": item_id,
                "name": PurePosixPath(filename).stem or filename or item_id,
                "filename": filename,
                "path": primary_path,
                "mkv": mkv,
                "default": True,
                "size": None,
                "fingerprint": None,
            }
        )
    return sources


def public_item_sources(item: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": source["id"],
            "name": source["name"],
            "filename": source["filename"],
            "mkv": source["mkv"],
            "default": source["default"],
            "size": source["size"],
        }
        for source in item_sources(item)
    ]


def select_item_source(
    item: dict[str, Any], source_id: Any = None
) -> dict[str, Any]:
    sources = item_sources(item)
    if source_id is not None:
        clean_id = validate_item_id(source_id)
        for source in sources:
            if source["id"] == clean_id:
                if not source["mkv"]:
                    raise ValueError("Jellyfin item must be an MKV file")
                return source
        raise ValueError("Jellyfin source file was not found for this item")
    for source in sources:
        if source["default"] and source["mkv"]:
            return source
    for source in sources:
        if source["mkv"]:
            return source
    raise ValueError("Jellyfin item must be an MKV file")


def source_filename(source: dict[str, Any]) -> str:
    filename = source.get("filename")
    if not isinstance(filename, str) or not filename.lower().endswith(".mkv"):
        raise ValueError("Jellyfin item must be an MKV file")
    return validate_mkv_filename(filename, max_bytes=MAX_JELLYFIN_FILENAME_BYTES)


def _canonical_stem_for_path(
    path: str, item_type: str, library_locations: list[str] | None
) -> str:
    normalized = path.replace("\\", "/")
    filename = normalized.rsplit("/", 1)[-1] if normalized else ""
    stem = PurePosixPath(filename).stem if filename else ""
    if not stem or item_type != "Movie" or not library_locations:
        return stem
    parent_path = normalized.rsplit("/", 1)[0] if "/" in normalized else ""
    parent = parent_path.rsplit("/", 1)[-1] if parent_path else ""
    if not parent:
        return stem
    locations = {loc.replace("\\", "/").rstrip("/") for loc in library_locations if loc}
    if parent_path.rstrip("/") in locations:
        return stem
    return parent


def _canonical_stem(item: dict[str, Any], library_locations: list[str] | None) -> str:
    return _canonical_stem_for_path(
        _item_path(item), str(item.get("Type") or ""), library_locations
    )


def summarize_item(
    item: dict[str, Any], *, library_locations: list[str] | None = None
) -> dict[str, Any]:
    path = _item_path(item)
    filename = _path_filename(path)
    item_id = item.get("Id")
    if not isinstance(item_id, str) or not item_id:
        raise ValueError("Jellyfin item has no id")
    name = str(item.get("Name") or filename or "Untitled")
    item_type = str(item.get("Type") or "")
    series = item.get("SeriesName")
    season = item.get("ParentIndexNumber")
    episode = item.get("IndexNumber")
    year = item.get("ProductionYear")
    if item_type == "Episode" and isinstance(series, str) and series:
        label = series
        if isinstance(season, int) and isinstance(episode, int):
            label += f" S{season:02d}E{episode:02d}"
        if name and name.lower() != series.lower():
            label += f" - {name}"
    elif isinstance(year, int) and year > 0 and item_type == "Movie":
        label = f"{name} ({year})"
    else:
        label = name
    ticks = item.get("RunTimeTicks")
    runtime = round(ticks / 10_000_000, 1) if isinstance(ticks, (int, float)) and ticks > 0 else None
    size = None
    raw_sources = item.get("MediaSources")
    if isinstance(raw_sources, list) and raw_sources and isinstance(raw_sources[0], dict):
        candidate = raw_sources[0].get("Size")
        if isinstance(candidate, (int, float)) and candidate >= 0:
            size = int(candidate)
    sources = item_sources(item)
    mkv = any(source["mkv"] for source in sources)
    return {
        "id": item_id,
        "label": label,
        "name": name,
        "filename": filename,
        "canonical_stem": _canonical_stem(item, library_locations),
        "mkv": mkv,
        "sources": [
            {
                "id": source["id"],
                "name": source["name"],
                "filename": source["filename"],
                "mkv": source["mkv"],
                "default": source["default"],
                "size": source["size"],
            }
            for source in sources
        ],
        "type": item_type,
        "production_year": year if isinstance(year, int) else None,
        "series_name": series if isinstance(series, str) else None,
        "season": season if isinstance(season, int) else None,
        "episode": episode if isinstance(episode, int) else None,
        "runtime_seconds": runtime,
        "size": size,
    }


class JellyfinService:
    """Talks to Jellyfin's REST API and the Enhancia Jellyfin plugin."""

    def __init__(
        self,
        settings_provider: Callable[[], dict[str, Any]],
        *,
        timeout: httpx.Timeout | None = None,
        clock: Callable[[], float] | None = None,
        folders_cache_seconds: float = FOLDERS_CACHE_SECONDS,
    ):
        self._settings_provider = settings_provider
        self._clock = clock or time.monotonic
        self._folders_cache_seconds = max(0.0, folders_cache_seconds)
        self._folders_cache: dict[
            tuple[str, str], tuple[float, list[dict[str, Any]]]
        ] = {}
        self._folders_lock = asyncio.Lock()
        self.http = httpx.AsyncClient(
            timeout=timeout
            or httpx.Timeout(connect=10.0, read=60.0, write=120.0, pool=10.0)
        )

    async def close(self) -> None:
        await self.http.aclose()

    # ------------------------------------------------------------------ config / requests

    def stored_config(self) -> tuple[str, str]:
        settings = self._settings_provider()
        jellyfin = settings.get("jellyfin") if isinstance(settings, dict) else None
        if not isinstance(jellyfin, dict):
            jellyfin = {}
        url = validate_url(jellyfin.get("url", ""))
        key = validate_api_key(jellyfin.get("api_key", ""))
        return url, key

    def _config(self) -> tuple[str, str]:
        url, key = self.stored_config()
        if not url or not key:
            raise JellyfinNotConfigured()
        return url.rstrip("/"), key

    @staticmethod
    def _url(base_url: str, path: str) -> str:
        return base_url.rstrip("/") + path

    async def _request(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        if base_url is None or api_key is None:
            stored_url, stored_key = self._config()
            base_url = base_url or stored_url
            api_key = api_key or stored_key
        headers = _auth_headers(api_key)
        try:
            return await self.http.request(
                method,
                self._url(base_url, path),
                headers=headers,
                params=params,
            )
        except httpx.InvalidURL as exc:
            raise JellyfinRejected("Jellyfin URL is invalid") from exc
        except httpx.HTTPError as exc:
            raise JellyfinUnreachable(f"could not reach Jellyfin at {base_url}: {exc}") from exc

    @staticmethod
    def _raise_for_status(response: httpx.Response, action: str) -> None:
        if response.status_code < 400:
            return
        status = response.status_code
        message = _error_message(status, response.content)
        if status in (401, 403):
            raise JellyfinRejected(f"Jellyfin rejected the API key ({status}): {message}")
        if status >= 500 or status in (408, 429):
            raise JellyfinUnreachable(f"Jellyfin {action} failed ({status}): {message}")
        raise JellyfinRejected(f"Jellyfin {action} failed ({status}): {message}")

    async def _json(
        self,
        method: str,
        path: str,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        response = await self._request(
            method, path, base_url=base_url, api_key=api_key, params=params
        )
        self._raise_for_status(response, f"{method} {path}")
        try:
            return response.json()
        except ValueError as exc:
            raise JellyfinRejected("Jellyfin returned invalid JSON") from exc

    # ------------------------------------------------------------------ browsing

    async def _virtual_folders(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        base_url, api_key = self._config()
        cache_key = (base_url, api_key)
        now = self._clock()
        if not refresh:
            cached = self._folders_cache.get(cache_key)
            if cached is not None and cached[0] > now:
                return [dict(row) for row in cached[1]]
        async with self._folders_lock:
            now = self._clock()
            if not refresh:
                cached = self._folders_cache.get(cache_key)
                if cached is not None and cached[0] > now:
                    return [dict(row) for row in cached[1]]
            data = await self._json(
                "GET",
                "/Library/VirtualFolders",
                base_url=base_url,
                api_key=api_key,
            )
            if not isinstance(data, list):
                raise JellyfinRejected("Jellyfin returned an invalid library list")
            rows = [dict(row) for row in data if isinstance(row, dict)]
            self._folders_cache[cache_key] = (
                self._clock() + self._folders_cache_seconds,
                rows,
            )
            return [dict(row) for row in rows]

    async def list_libraries(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        rows = await self._virtual_folders(refresh=refresh)
        libraries: list[dict[str, Any]] = []
        for row in rows:
            name = row.get("Name")
            item_id = row.get("ItemId")
            if not isinstance(name, str) or not isinstance(item_id, str) or not item_id:
                continue
            collection = row.get("CollectionType")
            libraries.append(
                {
                    "id": item_id,
                    "name": name,
                    "collection_type": collection if isinstance(collection, str) else None,
                }
            )
        return sorted(libraries, key=lambda entry: entry["name"].lower())

    @staticmethod
    def _browsing_choice(value: Any, allowed: dict[str, Any], name: str) -> str:
        clean = value.strip().lower() if isinstance(value, str) else ""
        if clean not in allowed:
            raise ValueError(f"{name} must be one of: {', '.join(allowed)}")
        return clean

    async def list_items(
        self,
        library_id: str,
        *,
        search: str = "",
        start: int = 0,
        limit: int = 50,
        item_type: str = "all",
        sort: str = "name",
        with_total: bool = True,
        refresh: bool = False,
    ) -> dict[str, Any]:
        library_id = validate_item_id(library_id)
        if start < 0:
            raise ValueError("start must be non-negative")
        limit = max(1, min(int(limit), 100))
        clean_type = self._browsing_choice(item_type, BROWSING_ITEM_TYPES, "item_type")
        clean_sort = self._browsing_choice(sort, BROWSING_SORTS, "sort")
        sort_by, sort_order = BROWSING_SORTS[clean_sort]
        params: dict[str, Any] = {
            "ParentId": library_id,
            "Recursive": "true",
            "IncludeItemTypes": BROWSING_ITEM_TYPES[clean_type],
            "Fields": "Path,MediaSources,ProductionYear,SeriesName,SeasonName,IndexNumber,ParentIndexNumber,RunTimeTicks",
            "SortBy": sort_by,
            "SortOrder": sort_order,
            "StartIndex": str(start),
            "Limit": str(limit),
            "EnableImages": "false",
            "EnableUserData": "false",
            "EnableTotalRecordCount": "true" if with_total else "false",
        }
        if search and search.strip():
            params["SearchTerm"] = search.strip()
        data, locations = await asyncio.gather(
            self._json("GET", "/Items", params=params),
            self._library_locations(refresh=refresh),
        )
        if not isinstance(data, dict):
            raise JellyfinRejected("Jellyfin returned an invalid item list")
        raw_items = data.get("Items")
        if not isinstance(raw_items, list):
            raw_items = []
        items = [
            summarize_item(row, library_locations=locations)
            for row in raw_items
            if isinstance(row, dict)
        ]
        if with_total:
            total: int | None = data.get("TotalRecordCount")
            if not isinstance(total, int) or total < len(items):
                total = start + len(items)
        else:
            total = None
        return {"items": items, "total": total, "start": start, "limit": limit}

    async def _item_user_id(self) -> str:
        users = await self._json("GET", "/Users")
        if isinstance(users, list):
            for entry in users:
                if not isinstance(entry, dict):
                    continue
                candidate = entry.get("Id")
                if isinstance(candidate, str) and candidate:
                    try:
                        return validate_item_id(candidate)
                    except ValueError:
                        continue
        raise JellyfinRejected("Jellyfin returned no usable users")

    async def get_item(self, item_id: Any) -> dict[str, Any]:
        clean_id = validate_item_id(item_id)
        user_id = await self._item_user_id()
        response = await self._request(
            "GET",
            f"/Items/{clean_id}",
            params={"userId": user_id, "Fields": "Path,MediaSources"},
        )
        self._raise_for_status(response, "item lookup")
        try:
            data = response.json()
        except ValueError as exc:
            raise JellyfinRejected("Jellyfin returned an invalid item") from exc
        if not isinstance(data, dict):
            raise JellyfinRejected("Jellyfin returned an invalid item")
        return data

    async def _library_locations(self, *, refresh: bool = False) -> list[str]:
        rows = await self._virtual_folders(refresh=refresh)
        locations: list[str] = []
        for row in rows:
            raw = row.get("Locations")
            if isinstance(raw, list):
                locations.extend(loc for loc in raw if isinstance(loc, str) and loc)
        return locations

    async def describe_item(
        self, item_id: Any, *, source_id: Any = None
    ) -> dict[str, Any]:
        clean_id = validate_item_id(item_id)
        data = await self.get_item(clean_id)
        locations = await self._library_locations()
        summary = summarize_item(data, library_locations=locations)
        source = select_item_source(data, source_id)
        filename = source_filename(source)
        canonical = _canonical_stem_for_path(
            source["path"], str(data.get("Type") or ""), locations
        )
        return {
            "id": clean_id,
            "source_id": source["id"],
            "filename": filename,
            "canonical_stem": canonical or PurePosixPath(filename).stem,
            "fingerprint": source.get("fingerprint"),
            "summary": summary,
        }

    async def _list_children(self, parent_id: str, item_types: str) -> list[dict[str, Any]]:
        clean_id = validate_item_id(parent_id)
        rows: list[dict[str, Any]] = []
        start = 0
        limit = 200
        while True:
            data = await self._json(
                "GET",
                "/Items",
                params={
                    "ParentId": clean_id,
                    "Recursive": "true",
                    "IncludeItemTypes": item_types,
                    "Fields": (
                        "Path,MediaSources,ProductionYear,SeriesName,SeasonName,"
                        "IndexNumber,ParentIndexNumber,RunTimeTicks"
                    ),
                    "SortBy": "ParentIndexNumber,IndexNumber,SortName",
                    "SortOrder": "Ascending",
                    "StartIndex": str(start),
                    "Limit": str(limit),
                    "EnableImages": "false",
                    "EnableUserData": "false",
                    "EnableTotalRecordCount": "true",
                },
            )
            if not isinstance(data, dict):
                raise JellyfinRejected("Jellyfin returned an invalid item list")
            page = data.get("Items")
            if not isinstance(page, list):
                page = []
            rows.extend(row for row in page if isinstance(row, dict))
            total = data.get("TotalRecordCount")
            if not page or len(page) < limit:
                break
            if isinstance(total, int) and len(rows) >= total:
                break
            start += len(page)
            if start >= 10000:
                break
        return rows

    async def queue_target(self, item_id: Any) -> dict[str, Any]:
        """Resolve a Jellyfin item into queueable MKV source targets and eligibility."""
        clean_id = validate_item_id(item_id)
        data = await self.get_item(clean_id)
        locations = await self._library_locations()
        summary = summarize_item(data, library_locations=locations)
        item_type = summary["type"]
        if item_type in ("Series", "Season"):
            children = await self._list_children(clean_id, "Episode")
            targets: list[dict[str, Any]] = []
            skipped = 0
            for child in children:
                try:
                    source = select_item_source(child)
                    filename = source_filename(source)
                except ValueError:
                    skipped += 1
                    continue
                child_summary = summarize_item(child, library_locations=locations)
                canonical = _canonical_stem_for_path(
                    source["path"], str(child.get("Type") or ""), locations
                )
                targets.append(
                    {
                        "id": child_summary["id"],
                        "source_id": source["id"],
                        "filename": filename,
                        "canonical_stem": canonical or PurePosixPath(filename).stem,
                        "fingerprint": source.get("fingerprint"),
                    }
                )
            reason = None
            if not targets:
                reason = (
                    "No MKV episodes found"
                    if children
                    else "No episodes found for this item"
                )
            return {
                "item": {
                    "id": clean_id,
                    "type": item_type,
                    "label": summary["label"],
                    "mkv": bool(targets),
                    "queueable": bool(targets),
                    "reason": reason,
                    "target_count": len(targets),
                    "skipped_count": skipped,
                    "sources": [],
                },
                "targets": targets,
            }

        if item_type in ("Movie", "Episode", "Video", "MusicVideo", "HomeVideo"):
            public_sources = public_item_sources(data)
            try:
                source = select_item_source(data)
            except ValueError:
                return {
                    "item": {
                        "id": clean_id,
                        "type": item_type,
                        "label": summary["label"],
                        "mkv": False,
                        "queueable": False,
                        "reason": "Only MKV files can be processed",
                        "target_count": 0,
                        "skipped_count": 0,
                        "sources": public_sources,
                    },
                    "targets": [],
                }
            try:
                filename = source_filename(source)
            except ValueError as exc:
                return {
                    "item": {
                        "id": clean_id,
                        "type": item_type,
                        "label": summary["label"],
                        "mkv": True,
                        "queueable": False,
                        "reason": str(exc),
                        "target_count": 0,
                        "skipped_count": 0,
                        "sources": public_sources,
                    },
                    "targets": [],
                }
            canonical = _canonical_stem_for_path(
                source["path"], item_type, locations
            )
            return {
                "item": {
                    "id": clean_id,
                    "type": item_type,
                    "label": summary["label"],
                    "mkv": True,
                    "queueable": True,
                    "reason": None,
                    "target_count": 1,
                    "skipped_count": 0,
                    "sources": public_sources,
                },
                "targets": [
                    {
                        "id": clean_id,
                        "source_id": source["id"],
                        "filename": filename,
                        "canonical_stem": canonical or PurePosixPath(filename).stem,
                        "fingerprint": source.get("fingerprint"),
                    }
                ],
            }

        return {
            "item": {
                "id": clean_id,
                "type": item_type,
                "label": summary["label"],
                "mkv": False,
                "queueable": False,
                "reason": "Only movies, TV shows and TV episodes can be queued",
                "target_count": 0,
                "skipped_count": 0,
                "sources": [],
            },
            "targets": [],
        }

    async def test_connection(
        self, *, url: str | None = None, api_key: str | None = None
    ) -> dict[str, Any]:
        stored_url, stored_key = self.stored_config()
        target_url = validate_url(url) if url is not None and url.strip() else stored_url
        if api_key is not None and api_key.strip():
            target_key = validate_api_key(api_key)
        elif target_url == stored_url:
            # Only reuse the stored key for the URL it was saved with; never send it
            # to an arbitrary caller-supplied host.
            target_key = stored_key
        else:
            target_key = ""
        if not target_url:
            raise JellyfinNotConfigured("Enter a Jellyfin URL.")
        if not target_key:
            raise JellyfinError("Enter a Jellyfin API key.", status_code=422)
        info = await self._json(
            "GET", "/System/Info", base_url=target_url, api_key=target_key
        )
        if not isinstance(info, dict):
            raise JellyfinRejected("Jellyfin returned invalid server information")
        folders = await self._json(
            "GET", "/Library/VirtualFolders", base_url=target_url, api_key=target_key
        )
        library_count = len(folders) if isinstance(folders, list) else 0
        plugin_ready = False
        plugin_version = None
        plugin_error = None
        try:
            ping = await self._json(
                "GET", "/Enhancia/Ping", base_url=target_url, api_key=target_key
            )
            if isinstance(ping, dict) and ping.get("status") == "ok":
                plugin_ready = True
                version = ping.get("version")
                plugin_version = version if isinstance(version, str) else None
            else:
                plugin_error = "plugin ping returned an unexpected response"
        except JellyfinError as exc:
            plugin_error = str(exc)
        return {
            "server_name": info.get("ServerName") if isinstance(info.get("ServerName"), str) else None,
            "version": info.get("Version") if isinstance(info.get("Version"), str) else None,
            "library_count": library_count,
            "plugin_ready": plugin_ready,
            "plugin_version": plugin_version,
            "plugin_error": plugin_error,
        }

    # ------------------------------------------------------------------ download

    async def download_item(
        self,
        item_id: str,
        dest: Path,
        progress: Callable[[float], None],
    ) -> None:
        clean_id = validate_item_id(item_id)
        base_url, api_key = self._config()
        dest.parent.mkdir(parents=True, exist_ok=True)
        existing = dest.stat().st_size if dest.is_file() and not dest.is_symlink() else 0
        last_reported = -1.0
        for attempt in range(2):
            headers = _auth_headers(api_key)
            headers["Accept"] = "*/*"
            offset = existing if attempt == 0 else 0
            if offset > 0:
                headers["Range"] = f"bytes={offset}-"
            try:
                async with self.http.stream(
                    "GET",
                    self._url(base_url, f"/Items/{clean_id}/Download"),
                    headers=headers,
                ) as response:
                    if response.status_code == 416 and offset > 0 and attempt == 0:
                        dest.unlink(missing_ok=True)
                        existing = 0
                        continue
                    if response.status_code not in (200, 206):
                        raw = await response.aread()
                        message = _error_message(response.status_code, raw)
                        if response.status_code in (401, 403):
                            raise JellyfinRejected(
                                f"Jellyfin rejected the download ({response.status_code}): {message}"
                            )
                        raise JellyfinRejected(
                            f"Jellyfin download failed ({response.status_code}): {message}"
                        )
                    resumed = response.status_code == 206 and offset > 0
                    base_size = offset if resumed else 0
                    length_header = response.headers.get("content-length")
                    content_length = (
                        int(length_header)
                        if length_header and length_header.isdigit()
                        else None
                    )
                    total = base_size + content_length if content_length is not None else None
                    if not resumed:
                        existing = 0
                    written = base_size
                    mode = "ab" if resumed else "wb"
                    with dest.open(mode) as handle:
                        async for chunk in response.aiter_bytes(chunk_size=128 * 1024):
                            if not chunk:
                                continue
                            await asyncio.to_thread(handle.write, chunk)
                            written += len(chunk)
                            if total and total > 0:
                                percent = min(100.0, written * 100.0 / total)
                                if percent >= last_reported + 0.5 or percent >= 100.0:
                                    last_reported = percent
                                    progress(percent)
                        await asyncio.to_thread(handle.flush)
                    if content_length is not None and written != total:
                        raise JellyfinError(
                            f"Jellyfin download was interrupted ({written} of {total} bytes)"
                        )
                    progress(100.0)
                    return
            except httpx.InvalidURL as exc:
                raise JellyfinRejected("Jellyfin URL is invalid") from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise JellyfinUnreachable(f"could not download from Jellyfin: {exc}") from exc
        raise JellyfinError("Jellyfin download failed")

    # ------------------------------------------------------------------ plugin upload

    async def upload_output(
        self,
        *,
        base_url: str,
        api_key: str,
        item_id: str,
        filename: str,
        upload_id: str,
        output_path: Path,
        progress: Callable[[float], None],
        original_filename: str | None = None,
    ) -> dict[str, Any]:
        clean_id = validate_item_id(item_id)
        if original_filename is not None and not isinstance(original_filename, str):
            raise ValueError("original_filename must be a string")
        if original_filename:
            response = await self._request(
                "GET", "/Enhancia/Ping", base_url=base_url, api_key=api_key
            )
            if response.status_code in (404, 405):
                raise JellyfinRejected(
                    "Jellyfin plugin does not support renaming the original file; "
                    "update the Enhancia plugin on Jellyfin."
                )
            self._raise_for_status(response, "GET /Enhancia/Ping")
            try:
                ping = response.json()
            except ValueError as exc:
                raise JellyfinRejected(
                    "Jellyfin plugin returned an invalid ping response"
                ) from exc
            features = ping.get("features") if isinstance(ping, dict) else None
            if not isinstance(features, list) or "rename-original" not in features:
                raise JellyfinRejected(
                    "Jellyfin plugin does not support renaming the original file; "
                    "update the Enhancia plugin on Jellyfin."
                )
        size = output_path.stat().st_size
        base_url = base_url.rstrip("/")
        headers = _auth_headers(api_key)
        headers["Content-Type"] = "application/octet-stream"
        headers["Content-Length"] = str(size)
        params: dict[str, str] = {"filename": filename, "uploadId": upload_id}
        if original_filename:
            params["originalFilename"] = original_filename
        last_reported = -1.0

        async def chunks():
            nonlocal last_reported
            sent = 0
            with output_path.open("rb") as handle:
                while True:
                    chunk = await asyncio.to_thread(handle.read, 1024 * 1024)
                    if not chunk:
                        break
                    sent += len(chunk)
                    if size > 0:
                        percent = min(100.0, sent * 100.0 / size)
                        if percent >= last_reported + 0.5 or percent >= 100.0:
                            last_reported = percent
                            progress(percent)
                    yield chunk

        try:
            async with self.http.stream(
                "POST",
                self._url(base_url, f"/Enhancia/Upload/{clean_id}"),
                headers=headers,
                params=params,
                content=chunks(),
            ) as response:
                raw = await response.aread()
                if response.status_code in (200, 201):
                    try:
                        body = response.json()
                    except ValueError as exc:
                        raise JellyfinRejected(
                            "Jellyfin plugin returned an invalid delivery response"
                        ) from exc
                    if not isinstance(body, dict):
                        raise JellyfinRejected(
                            "Jellyfin plugin returned an invalid delivery response"
                        )
                    path = body.get("path")
                    if not isinstance(path, str) or not path:
                        raise JellyfinRejected(
                            "Jellyfin delivery response did not include a path"
                        )
                    if original_filename and not body.get("originalPath"):
                        raise JellyfinRejected(
                            "Jellyfin delivery response did not include the renamed original path"
                        )
                    progress(100.0)
                    return {**body, "path": path}
                message = _error_message(response.status_code, raw)
                status = response.status_code
                if status in (401, 403):
                    raise JellyfinRejected(
                        f"Jellyfin rejected the API key ({status}): {message}"
                    )
                if status >= 500 or status in (408, 429):
                    raise JellyfinUnreachable(
                        f"Jellyfin delivery failed ({status}): {message}"
                    )
                raise JellyfinRejected(
                    f"Jellyfin delivery failed ({status}): {message}"
                )
        except httpx.InvalidURL as exc:
            raise JellyfinRejected("Jellyfin URL is invalid") from exc
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise JellyfinUnreachable(f"could not reach Jellyfin plugin: {exc}") from exc
