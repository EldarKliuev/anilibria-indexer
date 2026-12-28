"""Resolves MyAnimeList IDs to TheTVDB series, season and episode offset.

Uses the Fribb/anime-lists dataset (https://github.com/Fribb/anime-lists).
"""

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import NamedTuple

from . import api, config

log = logging.getLogger(__name__)

CACHE_FILE = "anime-list-full.json"


class Entry(NamedTuple):
    mal_id: int
    tvdb_id: int
    season: int | None  # 0 = specials, None = the list knows the series but not the season
    offset: int  # added to AniLiberty episode numbers to get TVDB numbering


_by_mal: dict[int, Entry] = {}


def load(data: bytes | str) -> None:
    """Replaces the active mapping with one parsed from the Fribb JSON list."""
    global _by_mal
    entries = {}
    try:
        for raw in json.loads(data):
            mal_id, tvdb_id = raw.get("mal_id") or 0, raw.get("tvdb_id") or 0
            if mal_id > 0 and tvdb_id > 0:
                entries[mal_id] = Entry(
                    mal_id,
                    tvdb_id,
                    (raw.get("season") or {}).get("tvdb"),
                    (raw.get("episode_offset") or {}).get("tvdb") or 0,
                )
    except (TypeError, AttributeError) as e:
        raise ValueError(f"unexpected mapping list format: {e}") from e
    if not entries:
        raise ValueError("mapping list contains no usable entries")
    _by_mal = entries


def reset() -> None:
    global _by_mal
    _by_mal = {}


def loaded() -> bool:
    return bool(_by_mal)


def lookup(mal_id: int) -> Entry | None:
    return _by_mal.get(mal_id)


def mal_ids_for_tvdb(tvdb_id: int, season: int | None = None) -> list[int]:
    """MAL IDs that belong to a TVDB series; season None means any season."""
    return sorted(
        e.mal_id
        for e in _by_mal.values()
        if e.tvdb_id == tvdb_id and (season is None or e.season == season)
    )


def _cache_path() -> Path | None:
    return Path(config.DATA_DIR, CACHE_FILE) if config.DATA_DIR else None


async def refresh() -> None:
    """Downloads the list, activates it and writes it to the cache file."""
    res = await api.client.get(config.MAPPING_URL, timeout=120)
    res.raise_for_status()
    await asyncio.to_thread(load, res.content)
    log.info("mapping: %d MAL entries", len(_by_mal))
    if path := _cache_path():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(res.content)
            tmp.replace(path)
        except OSError as e:
            log.warning("mapping: cannot write cache: %s", e)


async def init() -> None:
    """Loads the list from the cache, or from the network when the cache is missing or old."""
    path = _cache_path()
    if path and path.exists():
        try:
            load(path.read_bytes())
            log.info("mapping: %d MAL entries from cache", len(_by_mal))
            if time.time() - path.stat().st_mtime < config.MAPPING_REFRESH_SECONDS:
                return
        except (OSError, ValueError) as e:
            log.warning("mapping: ignoring broken cache %s: %s", path, e)
    try:
        await refresh()
    except api.UPSTREAM_ERRORS as e:
        log.warning("mapping: download failed: %r", e)
        if not loaded():
            log.warning("mapping: unavailable, seasons will be guessed from titles")
