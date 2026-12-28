"""AniLiberty API client and the MAL ID -> release index built from its catalog."""

import asyncio
import logging
from urllib.parse import quote

import httpx

from . import config, torrentfile
from .models import Item, Release, Torrent

log = logging.getLogger(__name__)

# Everything a failed or malformed upstream response can raise
# (JSON and pydantic validation errors are ValueErrors)
UPSTREAM_ERRORS = (httpx.HTTPError, ValueError)

MAX_TORRENT_BYTES = 10 * 1024 * 1024

client = httpx.AsyncClient(
    headers={"User-Agent": "AniLibria-Indexer/1.0"},
    proxy=config.UPSTREAM_PROXY or None,
    timeout=15,
    follow_redirects=True,
)

_catalog: dict[int, list[int]] = {}  # MAL ID -> AniLiberty release IDs
_torrent_files: dict[str, list[torrentfile.File]] = {}


async def _get_json(path: str, **params):
    res = await client.get(
        config.ANILIBERTY_API + path, params=params or None, headers={"Accept": "application/json"}
    )
    res.raise_for_status()
    return res.json()


async def _get_list(path: str, **params) -> list:
    data = await _get_json(path, **params)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list")
    return data


async def _get_object(path: str, **params) -> dict:
    data = await _get_json(path, **params)
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected an object")
    return data


async def latest_torrents(limit: int, page: int) -> list[Item]:
    data = await _get_object("/anime/torrents", page=page, limit=limit)
    items = [
        Item(Release.model_validate(t.get("release") or {}), Torrent.model_validate(t))
        for t in data.get("data") or []
    ]
    for item in items:
        _remember(item.release)
    return items


async def latest_movies(limit: int, page: int) -> list[Item]:
    """Movies are too rare in the latest torrents, so they come from the catalog."""
    # shortcut: assumes two torrents per movie, a page with more of them is cut to the limit
    data = await _get_object(
        "/anime/catalog/releases",
        page=page,
        limit=(limit + 1) // 2,
        include="id",
        **{"f[types]": "MOVIE", "f[sorting]": "FRESH_AT_DESC"},
    )
    return await releases_by_ids([Release.model_validate(r).id for r in data.get("data") or []])


async def search_torrents(query: str, limit: int) -> list[Item]:
    """Searches releases by name, then fetches their torrents in small parallel batches."""
    found = await _get_list("/app/search/releases", query=query)
    releases = [Release.model_validate(r) for r in found]
    for release in releases:
        _remember(release)

    async def torrents(release: Release) -> list[Item]:
        try:
            data = await _get_list(f"/anime/torrents/release/{release.id}")
            return [Item(release, Torrent.model_validate(t)) for t in data]
        except UPSTREAM_ERRORS as e:
            log.warning("torrents of release %d: %r", release.id, e)
            return []

    items: list[Item] = []
    for i in range(0, len(releases), config.SEARCH_CONCURRENCY):
        if len(items) >= limit:
            break
        batch = releases[i : i + config.SEARCH_CONCURRENCY]
        for result in await asyncio.gather(*map(torrents, batch)):
            items += result
    return items[:limit]


async def releases_by_ids(ids: list[int]) -> list[Item]:
    semaphore = asyncio.Semaphore(config.SEARCH_CONCURRENCY)

    async def fetch(release_id: int) -> list[Item]:
        async with semaphore:
            try:
                release = Release.model_validate(await _get_object(f"/anime/releases/{release_id}"))
            except UPSTREAM_ERRORS as e:
                log.warning("release %d: %r", release_id, e)
                return []
        _remember(release)
        return [Item(release, t) for t in release.torrents]

    return [item for items in await asyncio.gather(*map(fetch, ids)) for item in items]


async def torrent_by_hash(infohash: str) -> Item | None:
    """Looks up a torrent by infohash; None when AniLiberty does not know it."""
    try:
        data = await _get_object(f"/anime/torrents/{quote(infohash, safe='')}")
    except httpx.HTTPStatusError as e:
        if e.response.status_code == 404:
            return None
        raise
    release = Release.model_validate(data.get("release") or {})
    return Item(release, Torrent.model_validate(data)) if release.id else None


def torrent_url(infohash: str) -> str:
    return f"{config.ANILIBERTY_API}/anime/torrents/{quote(infohash, safe='')}/file"


async def torrent_files(infohash: str) -> list[torrentfile.File]:
    """Downloads a .torrent and returns its file list; cached by infohash."""
    key = infohash.lower()
    if key not in _torrent_files:
        data = b""
        async with client.stream("GET", torrent_url(infohash)) as res:
            res.raise_for_status()
            async for chunk in res.aiter_bytes():
                data += chunk
                if len(data) > MAX_TORRENT_BYTES:
                    raise ValueError("torrent file is too large")
        _torrent_files[key] = torrentfile.files(data)
    return _torrent_files[key]


def _remember(release: Release) -> None:
    """Makes a release seen in any response searchable before the next catalog refresh."""
    if release.mal_id > 0 and release.id > 0:
        ids = _catalog.setdefault(release.mal_id, [])
        if release.id not in ids:
            ids.append(release.id)


def release_ids_for_mal(mal_ids: list[int]) -> list[int]:
    return sorted({release_id for mal in mal_ids for release_id in _catalog.get(mal, [])})


async def refresh_catalog() -> None:
    """Walks the whole AniLiberty catalog (IDs only) and adds it to the index."""
    releases: list[Release] = []
    page = total_pages = 1
    while page <= total_pages:
        data = await _get_object(
            "/anime/catalog/releases", page=page, limit=50, include="id,mal.id,shikimori.id"
        )
        try:
            total_pages = data["meta"]["pagination"]["total_pages"]
            releases += [Release.model_validate(r) for r in data["data"]]
        except (LookupError, TypeError) as e:
            raise ValueError(f"catalog page {page}: {e!r}") from e
        page += 1
    for release in releases:
        _remember(release)
    log.info("catalog: indexed %d releases", len(releases))
