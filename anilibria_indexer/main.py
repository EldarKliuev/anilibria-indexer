import asyncio
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from . import api, config, mapping, qbit, torznab
from .config import atoi
from .models import Item, Release, Torrent
from .titles import movie_title, tv_title

log = logging.getLogger(__name__)

MOVIE_ACTIONS = ("movie", "movie-search", "moviesearch")
SEARCH_ACTIONS = ("", "browse", "search", "tvsearch", "tv", *MOVIE_ACTIONS)


async def _repeat(job: Callable[[], Awaitable[None]], interval: int, delay: int = 0) -> None:
    await asyncio.sleep(delay)
    while True:
        try:
            await job()
        except api.UPSTREAM_ERRORS as e:
            log.warning("%s failed: %r", job.__qualname__, e)
        except Exception:
            log.exception("%s failed", job.__qualname__)
        await asyncio.sleep(interval)


async def _log_settings() -> None:
    show = Torrent(
        type={"value": "WEBRip"},
        quality={"value": "1080p"},
        codec={"value": "x264"},
        label="[1-23]",
    )
    series = Release(name={"english": "Monogatari Series: Second Season"}, year=2013)
    movie = Release(name={"english": "Gekijouban Steins;Gate: Fuka Ryouiki no Deja vu"}, year=2013)
    log.info("API key: %s", "enabled" if config.API_KEY else "disabled")
    log.info("season mapping: %s", "enabled" if config.SEASON_MAPPING else "disabled")
    log.info("qBittorrent: %s", config.QBIT_URL or "disabled")
    log.info("TV title example: %s", tv_title(series, show))
    log.info("movie title example: %s", movie_title(movie, show))
    if config.UPSTREAM_PROXY:
        try:
            await api.client.head(config.ANILIBERTY_SITE)
            log.info("upstream proxy: ok")
        except httpx.HTTPError as e:
            log.warning("upstream proxy: unreachable: %r", e)


@asynccontextmanager
async def lifespan(_: FastAPI):
    jobs = []
    if config.SEASON_MAPPING:
        await mapping.init()
        interval = config.MAPPING_REFRESH_SECONDS
        jobs.append(_repeat(mapping.refresh, interval, delay=interval))
        jobs.append(_repeat(api.refresh_catalog, config.CATALOG_REFRESH_SECONDS))
    if config.QBIT_URL:
        jobs.append(qbit.create_worker().run_forever())
    await _log_settings()
    tasks = [asyncio.create_task(job) for job in jobs]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await api.client.aclose()


# Every parameter is lenient and every response is raw XML, so the OpenAPI pages would be empty
app = FastAPI(title="AniLibria Indexer", lifespan=lifespan, openapi_url=None)


def _xml(content: str, status_code: int = 200) -> Response:
    return Response(content, status_code, media_type="application/xml; charset=utf-8")


def _xml_error(code: int, description: str, status_code: int) -> Response:
    error = f'<error code="{code}" description="{description}" />'
    return _xml(torznab.XML_HEADER + error, status_code)


@app.middleware("http")
async def require_api_key(request: Request, call_next):
    path = request.url.path
    if config.API_KEY and path not in ("/", "/health"):
        key = request.query_params.get("apikey") or request.headers.get("X-Api-Key")
        if not key:
            key = re.sub(r"(?i)^bearer ", "", request.headers.get("Authorization", ""))
        if not secrets.compare_digest(key.encode(), config.API_KEY.encode()):
            if path.startswith(("/api", "/torznab")):
                return _xml_error(100, "Invalid API Key", 401)
            return JSONResponse({"error": "Unauthorized: Invalid or missing API key"}, 401)
    return await call_next(request)


@app.api_route("/", methods=["GET", "HEAD"])
@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    return {"status": "ok", "name": "AniLibria Indexer"}


@app.api_route("/download/{infohash}", methods=["GET", "HEAD"])
async def download(infohash: str, files: str = "", pk: str = ""):
    """Relays a .torrent file from AniLiberty."""
    if not (infohash.isascii() and infohash.isalnum()):
        return PlainTextResponse("Not Found", 404)
    # Single-episode item: only these files of the pack are to be downloaded
    if config.QBIT_URL and (indices := torznab.parse_file_indices(files)):
        qbit.selections.add(infohash, indices)
    try:
        res = await api.client.get(api.torrent_url(infohash), params={"pk": pk} if pk else None)
    except httpx.HTTPError as e:
        return PlainTextResponse(f"Upstream error: {e!r}", 502)
    headers = {"Content-Type": res.headers.get("Content-Type", "application/x-bittorrent")}
    if disposition := res.headers.get("Content-Disposition"):
        headers["Content-Disposition"] = disposition
    return Response(res.content, res.status_code, headers)


@app.api_route("/api", methods=["GET", "HEAD"])
@app.api_route("/torznab", methods=["GET", "HEAD"])
@app.api_route("/torznab/api", methods=["GET", "HEAD"])
async def torznab_api(request: Request):
    action = request.query_params.get("t", "").lower()
    if action == "caps":
        return _xml(torznab.CAPS_XML)
    if action not in SEARCH_ACTIONS:
        return _xml_error(201, "Unknown Torznab action", 400)
    try:
        return _xml(await _search(request, action))
    except api.UPSTREAM_ERRORS as e:
        log.warning("search failed: %r", e)
        return PlainTextResponse(f"Internal Server Error: {e}", 500)


async def _search(request: Request, action: str) -> str:
    params = request.query_params
    # Radarr appends the year to the title, AniLiberty search does not understand it
    query = re.sub(r"\s+[0-9]{4}$", "", params.get("q", ""))
    limit = atoi(params.get("limit"))
    limit = config.DEFAULT_LIMIT if limit is None else max(0, min(limit, config.MAX_LIMIT))
    offset = max(0, atoi(params.get("offset")) or 0)

    cats = [atoi(c.strip()) for value in params.getlist("cat") for c in value.split(",")]
    cats = [c for c in cats if c is not None]
    if not cats and action in MOVIE_ACTIONS:
        cats = torznab.MOVIE_CATEGORIES
    season = atoi(params.get("season"))
    wanted = torznab.Filter(
        categories=cats,
        season=season if season is not None and season >= 0 else None,
        episode=max(0, atoi(params.get("ep")) or 0),
        tvdb_id=max(0, atoi(params.get("tvdbid", "").lower().removeprefix("tvdb")) or 0),
    )
    log.info("search: t=%s q=%r limit=%d offset=%d %s", action, query, limit, offset, wanted)

    items = await _find(query, limit, offset, wanted)
    if wanted:
        items = [item for item in items if wanted.matches(item)]
    items = items[:limit]
    # Announce packs as the requested episode only. With QBIT_URL the other files are skipped
    # after the grab; without it the whole pack is downloaded and Sonarr imports one episode.
    if wanted.episode:
        items = await torznab.split_episode(items, wanted.episode, api.torrent_files)
    return torznab.build_feed(items, config.BASE_URL or _request_base_url(request))


async def _find(query: str, limit: int, offset: int, wanted: torznab.Filter) -> list[Item]:
    if wanted.tvdb_id:
        # TVDB series -> MAL entries -> AniLiberty releases
        mal_ids = mapping.mal_ids_for_tvdb(wanted.tvdb_id, wanted.season)
        if release_ids := api.release_ids_for_mal(mal_ids):
            return await api.releases_by_ids(release_ids)
        if not query:
            return []  # never fall back to the unfiltered latest feed
    if query:
        return await api.search_torrents(query, config.MAX_LIMIT * 2 if wanted else limit)
    if not limit:
        return []
    page = offset // limit + 1
    if wanted.categories and all(c // 1000 == 2 for c in wanted.categories):
        return await api.latest_movies(limit, page)
    return await api.latest_torrents(limit, page)


def _request_base_url(request: Request) -> str:
    https = request.url.scheme == "https" or request.headers.get("X-Forwarded-Proto") == "https"
    host = request.headers.get("host") or f"{config.HOST}:{config.PORT}"
    return f"{'https' if https else 'http'}://{host}"


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Request logs would contain API keys
    logging.getLogger("httpx").setLevel(logging.WARNING)
    uvicorn.run(app, host=config.HOST, port=config.PORT, access_log=False, log_config=None)
