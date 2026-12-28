"""qBittorrent integration: renames episode files and skips the files nobody asked for.

AniLiberty numbers files within a release ("..._[01]_...mkv"), while the indexer announces
season packs in TVDB numbering. Sonarr parses "[01]" as S01E01 and refuses to import it, so
"[01]" is rewritten to "S02E01" with the same season and offset as in the release title.
Renaming does not change the infohash, so seeding continues.
"""

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from . import api, config
from .models import Item
from .titles import movie_title, resolve_tv
from .torznab import FILE_EPISODE_RE, MEDIA_EXTENSIONS

log = logging.getLogger(__name__)

# Cheap pre-filter before asking AniLiberty: torrent name or tracker must mention it
ANILIBERTY_RE = re.compile(r"anili(bria|berty)|libria\.fun", re.IGNORECASE)
# File already carries SxxEyy (renamed earlier or by hand)
SEASON_EPISODE_RE = re.compile(r"S[0-9]{1,2}E[0-9]{1,4}", re.IGNORECASE)
# Sonarr reads "2nd Season Part 2" in a torrent or folder name as episode 2 and refuses to
# import S02E14 from it, but ignores "Part_2"
PART_RE = re.compile(r"\bpart[ .-]?(?=[0-9])", re.IGNORECASE)

# A grab that never reached qBittorrent is forgotten after this time
PENDING_TTL = timedelta(hours=24)
# Applied selections are kept to merge later grabs from the same torrent
KEEP_TTL = timedelta(days=90)
# Right after a grab qBittorrent is polled often, so that skipped files barely start downloading
FAST_WINDOW = timedelta(minutes=3)
FAST_POLL_SECONDS = 5


class Client:
    """Minimal qBittorrent WebUI API v2 client."""

    def __init__(
        self,
        base_url: str,
        username: str = "",
        password: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._credentials = {"username": username, "password": password}
        # qBittorrent rejects requests whose Referer does not match its host
        self._http = httpx.AsyncClient(
            base_url=base_url, headers={"Referer": base_url}, timeout=30, transport=transport
        )

    async def login(self) -> None:
        """Authenticates the session; no-op without credentials (WebUI auth bypass)."""
        if not any(self._credentials.values()):
            return
        res = await self._http.post("/api/v2/auth/login", data=self._credentials)
        res.raise_for_status()
        # Success is 204 in qBittorrent 5.3 and 200 "Ok." in 4.6, which also fails with 200
        if res.status_code != 204 and res.text.strip() != "Ok.":
            raise ValueError(f"qBittorrent login failed: {res.text.strip()[:200]}")

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        res = await self._http.request(method, "/api/v2/torrents/" + path, **kwargs)
        if res.status_code == 403:  # the session has expired
            await self.login()
            res = await self._http.request(method, "/api/v2/torrents/" + path, **kwargs)
        res.raise_for_status()
        return res

    async def torrents(self, category: str = "") -> list[dict]:
        params = {"category": category} if category else None
        return (await self._request("GET", "info", params=params)).json()

    async def files(self, infohash: str) -> list[dict]:
        """Files in torrent order: the position is the file ID used by set_priority."""
        return (await self._request("GET", "files", params={"hash": infohash})).json()

    async def rename_file(self, infohash: str, old: str, new: str) -> None:
        data = {"hash": infohash, "oldPath": old, "newPath": new}
        await self._request("POST", "renameFile", data=data)

    async def rename_torrent(self, infohash: str, name: str) -> None:
        await self._request("POST", "rename", data={"hash": infohash, "name": name})

    async def set_priority(self, infohash: str, ids: list[int], priority: int) -> None:
        """0 = do not download, 1 = normal."""
        data = {"hash": infohash, "id": "|".join(map(str, ids)), "priority": priority}
        await self._request("POST", "filePrio", data=data)


class Selections:
    """Files requested through single-episode downloads, by lowercase infohash.

    Persisted as {hash: {"files": [2], "pending": true, "updated": "<ISO 8601>"}},
    pending means "not applied in qBittorrent yet".
    """

    def __init__(self, path: Path | None = None):
        self._path = path
        self.items: dict[str, dict] = {}
        self.wake = asyncio.Event()
        if path and path.exists():
            try:
                self.items = {
                    infohash: {
                        "files": [int(n) for n in s["files"]],
                        "pending": bool(s["pending"]),
                        "updated": datetime.fromisoformat(s["updated"]).astimezone(UTC),
                    }
                    for infohash, s in json.loads(path.read_bytes()).items()
                }
            except (OSError, ValueError, LookupError, TypeError, AttributeError) as e:
                log.warning("qbit: cannot read %s: %r", path, e)

    def add(self, infohash: str, files: list[int]) -> None:
        """Remembers that only these files are wanted (merged with earlier grabs)."""
        infohash = infohash.lower()
        earlier = self.items.get(infohash, {}).get("files", [])
        files = sorted({*earlier, *files})
        self.items[infohash] = {"files": files, "pending": True, "updated": datetime.now(UTC)}
        self._save()
        log.info("qbit: %s: only files %s will be downloaded", infohash, files)
        self.wake.set()

    def pending(self) -> dict[str, list[int]]:
        return {h: s["files"] for h, s in self.items.items() if s["pending"]}

    def applied(self, infohash: str, files: list[int]) -> None:
        """files is what was applied: a newer grab keeps the selection pending."""
        selection = self.items.get(infohash)
        if selection and selection["files"] == files:
            selection["pending"] = False
            self._save()

    def expire(self, now: datetime) -> None:
        kept = {
            h: s
            for h, s in self.items.items()
            if now - s["updated"] <= (PENDING_TTL if s["pending"] else KEEP_TTL)
        }
        if len(kept) != len(self.items):
            self.items = kept
            self._save()

    def has_fresh(self, now: datetime) -> bool:
        """True while a fresh grab is waiting for its torrent to appear in qBittorrent."""
        return any(s["pending"] and now - s["updated"] < FAST_WINDOW for s in self.items.values())

    def _save(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items, indent=2, default=datetime.isoformat))
            tmp.replace(self._path)
        except OSError as e:
            log.warning("qbit: cannot save selections: %s", e)


# Shared by the download endpoint and the worker
selections = Selections(
    Path(config.DATA_DIR, "file_selections.json") if config.QBIT_URL and config.DATA_DIR else None
)


def _tag_episode(name: str, season: int, offset: int) -> str:
    """Replaces "[NN]" in an episode file name with SxxEyy."""
    # Sonarr resolves plain numbers of the first season itself
    if season < 1 or (season == 1 and offset == 0):
        return name
    stem, dot, ext = name.rpartition(".")
    match = FILE_EPISODE_RE.search(stem)
    if not match or dot + ext.lower() not in MEDIA_EXTENSIONS or SEASON_EPISODE_RE.search(stem):
        return name
    tag = f"S{season:02d}E{int(match[1]) + offset:02d}"
    return stem[: match.start()] + tag + stem[match.end() :] + dot + ext


def plan_renames(paths: list[str], season: int, offset: int) -> list[tuple[str, str]]:
    """(old, new) paths of the files to rename.

    The folder is changed together with the file: qBittorrent 4.6 applies renames
    asynchronously, and a separate folder rename would undo the file ones.
    """
    renames = []
    for path in paths:
        folder, slash, name = path.rpartition("/")
        new = PART_RE.sub("Part_", folder) + slash + _tag_episode(name, season, offset)
        if new != path:
            renames.append((path, new))
    return renames


def plan_priorities(files: list[dict], wanted: list[int]) -> tuple[list[int], list[int]]:
    """Changes that leave only the wanted files: IDs to skip and IDs to re-enable."""
    skip = [i for i, f in enumerate(files) if i not in wanted and f["priority"] != 0]
    enable = [i for i, f in enumerate(files) if i in wanted and f["priority"] == 0]
    return skip, enable


class Worker:
    def __init__(
        self,
        client: Client,
        selections: Selections,
        lookup: Callable[[str], Awaitable[Item | None]] = api.torrent_by_hash,
        category: str = "",
    ):
        self._client = client
        self._selections = selections
        self._lookup = lookup
        self._category = category
        self._done: set[str] = set()  # hashes that need no further renaming

    async def run_forever(self) -> None:
        while True:
            try:
                await self.run_once()
            except Exception:
                log.exception("qbit: check failed")
            wait = config.QBIT_RENAME_SECONDS
            if self._selections.has_fresh(datetime.now(UTC)):
                wait = min(wait, FAST_POLL_SECONDS)
            try:
                await asyncio.wait_for(self._selections.wake.wait(), wait)
            except TimeoutError:
                continue
            self._selections.wake.clear()
            await asyncio.sleep(2)  # give the client a moment to add the grabbed torrent

    async def run_once(self) -> None:
        try:
            torrents = await self._client.torrents(self._category)
        except api.UPSTREAM_ERRORS as e:
            log.warning("qbit: list torrents: %r", e)
            return
        self._selections.expire(datetime.now(UTC))
        # Selections go first: the files to skip are already being downloaded
        for step in (self._apply_selection, self._rename):
            for torrent in torrents:
                try:
                    await step(torrent["hash"].lower(), torrent)
                except api.UPSTREAM_ERRORS as e:
                    log.warning("qbit: %s: %r", torrent["name"], e)

    async def _apply_selection(self, infohash: str, torrent: dict) -> None:
        wanted = self._selections.pending().get(infohash)
        if not wanted:
            return
        files = await self._client.files(infohash)
        if not files:
            return  # metadata of a magnet link is not downloaded yet
        skip, enable = plan_priorities(files, wanted)
        if skip:
            await self._client.set_priority(infohash, skip, 0)
        if enable:
            await self._client.set_priority(infohash, enable, 1)
        self._selections.applied(infohash, wanted)
        log.info("qbit: %r: only files %s of %d are wanted", torrent["name"], wanted, len(files))

    async def _rename(self, infohash: str, torrent: dict) -> None:
        if infohash in self._done:
            return
        if ANILIBERTY_RE.search(f"{torrent['name']}\n{torrent.get('tracker')}"):
            files = await self._client.files(infohash)
            if not files:
                return  # checked again on the next run
            # The authoritative check: the hash must belong to an AniLiberty release
            item = await self._lookup(infohash)
            name = torrent["name"]
            if item and item.release.is_movie:
                # Radarr cannot parse a name without a year and refuses to import the movie
                if item.release.year and str(item.release.year) not in name:
                    name = movie_title(item.release, item.torrent)
            elif item:
                tv = resolve_tv(item.release)
                for old, new in plan_renames([f["name"] for f in files], tv.season, tv.offset):
                    await self._client.rename_file(infohash, old, new)
                    log.info("qbit: %s -> %s", old, new.rpartition("/")[2])
                name = PART_RE.sub("Part_", name)
            if name != torrent["name"]:
                await self._client.rename_torrent(infohash, name)
                log.info("qbit: %s -> %s", torrent["name"], name)
        self._done.add(infohash)


def create_worker() -> Worker:
    client = Client(config.QBIT_URL, config.QBIT_USERNAME, config.QBIT_PASSWORD)
    return Worker(client, selections, category=config.QBIT_CATEGORY)
