"""Torznab feed, category/season/episode filters and single episodes out of season packs."""

import asyncio
import logging
import posixpath
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree as ET

from . import api, config
from .config import atoi
from .models import EpisodePick, Item
from .titles import (
    episode_attr,
    episode_range,
    movie_title,
    resolve_tv,
    tv_episodes,
    tv_title,
)
from .torrentfile import File

log = logging.getLogger(__name__)

TORZNAB_NS = "http://torznab.com/schemas/2015/feed"
ET.register_namespace("torznab", TORZNAB_NS)

XML_HEADER = '<?xml version="1.0" encoding="UTF-8"?>\n'

CAPS_XML = (
    XML_HEADER
    + """<caps>
<server version="1.0" title="AniLibria Indexer" />
<limits max="50" default="25" />
<searching>
<search available="yes" supportedParams="q" />
<tv-search available="yes" supportedParams="q,season,ep,tvdbid" />
<movie-search available="yes" supportedParams="q" />
</searching>
<categories>
<category id="2000" name="Movies">
<subcat id="2030" name="Movies/SD" />
<subcat id="2040" name="Movies/HD" />
<subcat id="2045" name="Movies/UHD" />
<subcat id="2050" name="Movies/BluRay" />
<subcat id="2070" name="Movies/Anime" />
</category>
<category id="5000" name="TV">
<subcat id="5030" name="TV/SD" />
<subcat id="5040" name="TV/HD" />
<subcat id="5045" name="TV/UHD" />
<subcat id="5070" name="TV/Anime" />
</category>
</categories>
</caps>"""
)

MOVIE_CATEGORIES = [2000, 2030, 2040, 2045, 2050, 2070]

# Episode number in AniLiberty file names: Title_[01]_[HEVC].mkv
FILE_EPISODE_RE = re.compile(r"\[([0-9]{1,4})\]")
MEDIA_EXTENSIONS = {".mkv", ".mp4", ".avi", ".mka", ".ass", ".ssa", ".srt"}


def resolution(quality: str) -> str:
    quality = quality.lower()
    for marker, value in (("4k", "2160"), ("2160", "2160"), ("2k", "1440")):
        if marker in quality:
            return value
    return next((r for r in ("1080", "720", "576", "480", "360") if r in quality), "")


def categories(item: Item) -> list[int]:
    # Movies and TV share the layout: base, anime (+70), SD (+30), HD (+40), UHD (+45)
    base = 2000 if item.release.is_movie else 5000
    result = [base, base + 70]
    match resolution(item.torrent.quality.value):
        case "1440" | "1080" | "720":
            result.append(base + 40)
        case "2160":
            result.append(base + 45)
        case "576" | "480" | "360":
            result.append(base + 30)
    return result


@dataclass(frozen=True)
class Filter:
    categories: list[int] | None = None
    season: int | None = None  # 0 = TVDB specials
    episode: int = 0
    tvdb_id: int = 0

    def __bool__(self) -> bool:
        return bool(
            self.categories or self.season is not None or self.episode > 0 or self.tvdb_id > 0
        )

    def matches(self, item: Item) -> bool:
        if self.categories and not set(self.categories) & set(categories(item)):
            return False
        if self.season is None and self.episode <= 0 and self.tvdb_id <= 0:
            return True
        if item.release.is_movie:
            return False
        tv = resolve_tv(item.release)
        # Releases without a known TVDB ID are kept
        if self.tvdb_id > 0 and tv.tvdb_id and tv.tvdb_id != self.tvdb_id:
            return False
        if self.season is not None and tv.season != self.season:
            return False
        if self.episode > 0 and (episodes := episode_range(tv_episodes(item.torrent, tv))):
            return episodes[0] <= self.episode <= episodes[1]
        return True


def file_episode(path: str) -> int | None:
    """AniLiberty episode number of a media file ("..._[03]_...mkv" -> 3)."""
    stem, ext = posixpath.splitext(posixpath.basename(path))
    if ext.lower() not in MEDIA_EXTENSIONS:
        return None
    match = FILE_EPISODE_RE.search(stem)
    return int(match[1]) if match else None


def pick_episode(files: list[File], episode: int, offset: int) -> EpisodePick | None:
    """Files of a TVDB episode; None when it is absent or there is nothing else to skip."""
    numbers = [(f, file_episode(f.path)) for f in files]
    wanted = [f for f, n in numbers if n == episode - offset]
    others = any(n is not None and n != episode - offset for _, n in numbers)
    if not wanted or not others:
        return None
    return EpisodePick(episode, [f.index for f in wanted], sum(f.length for f in wanted))


async def split_episode(
    items: list[Item], episode: int, fetch_files: Callable[[str], Awaitable[list[File]]]
) -> list[Item]:
    """Narrows multi-episode torrents down to the requested episode.

    Such an item is announced as a single episode with that file's size, and its download
    link carries the file indices so that the other files can be skipped. Items whose file
    list is unavailable or has no such episode are returned as is.
    """
    semaphore = asyncio.Semaphore(config.SEARCH_CONCURRENCY)

    async def narrow(item: Item) -> Item:
        if item.release.is_movie or not item.torrent.hash:
            return item
        tv = resolve_tv(item.release)
        episodes = tv_episodes(item.torrent, tv)
        if episodes and "-" not in episodes:
            return item  # already a single episode
        async with semaphore:
            try:
                files = await fetch_files(item.torrent.hash)
            except api.UPSTREAM_ERRORS as e:
                log.warning("file list of %s: %r", item.torrent.hash, e)
                return item
        return replace(item, episode=pick_episode(files, episode, tv.offset))

    return await asyncio.gather(*map(narrow, items))


def parse_file_indices(value: str) -> list[int]:
    numbers = (atoi(part.strip()) for part in value.split(","))
    return [n for n in numbers if n is not None and n >= 0]


def _pub_date(updated_at: str) -> str:
    try:
        date = datetime.fromisoformat(updated_at)
    except ValueError:
        date = None
    if date is None or date.tzinfo is None:
        date = datetime.now(UTC)
    return date.astimezone(UTC).strftime("%a, %d %b %Y %H:%M:%S UTC")


def build_feed(items: list[Item], base_url: str = "") -> str:
    base_url = base_url.rstrip("/") or config.BASE_URL
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "AniLiberty"
    ET.SubElement(channel, "link").text = config.ANILIBERTY_SITE
    for item in items:
        _add_item(channel, item, base_url)
    return XML_HEADER + ET.tostring(rss, encoding="unicode")


def _add_item(channel: ET.Element, item: Item, base_url: str) -> None:
    release, torrent = item.release, item.torrent
    # A single episode needs the local download endpoint, which remembers the files to download
    pick = item.episode if base_url and not release.is_movie else None

    tv, episodes = None, ""
    if release.is_movie:
        title = movie_title(release, torrent)
    else:
        tv = resolve_tv(release)
        episodes = f"E{pick.episode:02d}" if pick else tv_episodes(torrent, tv)
        title = tv_title(release, torrent, tv, episodes)

    guid, size, magnet = torrent.hash, torrent.size, torrent.magnet
    download_url = api.torrent_url(torrent.hash)
    if pick or (config.PROXY_DOWNLOADS and base_url):
        params = []
        if pick:
            guid, size = f"{guid}-E{pick.episode:02d}", pick.size
            magnet = ""  # it would bypass the endpoint and download the whole pack
            params.append("files=" + ",".join(map(str, pick.files)))
        if config.API_KEY:
            params.append("apikey=" + quote_plus(config.API_KEY))
        download_url = f"{base_url}/download/{torrent.hash}" + ("?" if params else "")
        download_url += "&".join(params)

    details_url = (
        f"{config.ANILIBERTY_SITE}/anime/releases/release/{release.alias or release.id or ''}"
    )
    cats = categories(item)

    node = ET.SubElement(channel, "item")

    def add(tag: str, text: str | int, **attrs: str) -> None:
        ET.SubElement(node, tag, attrs).text = str(text)

    def attr(name: str, value: str | int) -> None:
        ET.SubElement(node, f"{{{TORZNAB_NS}}}attr", name=name, value=str(value))

    add("title", title)
    add("guid", guid, isPermaLink="false")
    add("link", details_url)
    add("comments", details_url)
    add("pubDate", _pub_date(torrent.updated_at))
    add("size", size)
    add(
        "description",
        " / ".join(filter(None, (release.name.main, release.name.english, release.description))),
    )
    for cat in cats:
        add("category", cat)
    ET.SubElement(
        node, "enclosure", url=download_url, length=str(size), type="application/x-bittorrent"
    )

    if magnet:
        attr("magneturl", magnet)
    if torrent.hash:
        attr("infohash", torrent.hash)
    for cat in cats:
        attr("category", cat)
    attr("seeders", torrent.seeders)
    attr("peers", torrent.seeders + torrent.leechers)
    attr("grabs", torrent.completed_times)
    attr("minimumratio", 1)
    attr("minimumseedtime", 0)
    attr("downloadvolumefactor", 0)
    attr("uploadvolumefactor", 1)
    if res := resolution(torrent.quality.value):
        attr("resolution", res)
    if poster := release.poster.optimized.src or release.poster.src:
        attr("poster", poster)
    if release.year > 0:
        attr("year", release.year)
    if tv:
        if tv.tvdb_id:
            attr("tvdbid", tv.tvdb_id)
        if tv.season > 0 or tv.mapped:
            attr("season", tv.season)
        if episodes:
            attr("episode", episode_attr(episodes))
