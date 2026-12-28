"""Season, episode and title parsing, and release titles built from templates."""

import re
from typing import NamedTuple

from . import config, mapping
from .config import atoi
from .models import Release, Torrent

SEASON_WORDS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5,
    "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
    "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5,
    "vi": 6, "vii": 7, "viii": 8, "ix": 9, "x": 10,
}  # fmt: skip


class TVInfo(NamedTuple):
    """TVDB placement of a TV release."""

    season: int
    tvdb_id: int = 0  # 0 when unknown
    offset: int = 0
    mapped: bool = False  # season comes from the MAL -> TVDB mapping, not from the title


def season_number(word: str) -> int | None:
    word = word.lower().strip(".,:;[]()").removeprefix("tv-")
    if word in SEASON_WORDS:
        return SEASON_WORDS[word]
    number = atoi(word.rstrip("stndrdth"))  # 1st, 2nd, 3rd, 4th
    return number if number and 0 < number < 20 else None


def _is_season_word(word: str) -> bool:
    return word.rstrip(".,:;").lower() == "season"


def extract_season(title: str) -> int:
    words = title.split()
    for i, word in enumerate(words):
        if _is_season_word(word):
            # "Season 2", then "2nd Season"
            for neighbour in words[i + 1 : i + 2] + words[max(i - 1, 0) : i]:
                if number := season_number(neighbour):
                    return number
    return (season_number(words[-1]) if words else None) or 1


def clean_title_season(title: str) -> str:
    """Removes season markers and the trailing season number from a latin title."""
    words = title.split()
    kept: list[str] = []
    explicit = False
    i = 0
    while i < len(words):
        if _is_season_word(words[i]):
            if i + 1 < len(words) and season_number(words[i + 1]):
                explicit = True
                i += 2
                continue
            if i > 0 and season_number(words[i - 1]):
                explicit = True
                del kept[-1:]
                i += 1
                continue
        kept.append(words[i])
        i += 1

    if not explicit and kept and (season_number(kept[-1]) or 0) > 1:
        # "Act II" is a part of the name, not a season
        if [w.lower() for w in kept[-2:-1]] != ["act"]:
            kept.pop()
            if kept and kept[-1].lower() == "part":
                kept.pop()

    result = " ".join(kept).rstrip(" -:/,;[({").replace(" .", ".").replace(" ,", ",")
    return result or title


def _pad(number: str) -> str:
    return "0" + number if len(number) == 1 else number


def _strip_e(episode: str) -> str:
    return episode.removeprefix("E").removeprefix("e")


def extract_episodes(label: str) -> str:
    """Episodes from the last brackets of a label: "[1-12]" -> "E01-E12", "[05]" -> "E05"."""
    start, end = label.rfind("["), label.rfind("]")
    if start == -1 or start > end:
        return ""
    content = label[start + 1 : end].split()
    episodes = _strip_e(content[0]) if content else ""
    if not re.match(r"[0-9]", episodes):
        return ""
    first, dash, last = episodes.partition("-")
    if dash:
        return f"E{_pad(_strip_e(first))}-E{_pad(_strip_e(last))}"
    return "E" + _pad(first)


def episode_range(episodes: str) -> tuple[int, int] | None:
    """First and last number: "E01-E12" -> (1, 12), "E05" -> (5, 5), otherwise None."""
    numbers = [atoi(e.removeprefix("E")) for e in episodes.split("-", 1)]
    return None if None in numbers else (numbers[0], numbers[-1])


def shift_episodes(episodes: str, offset: int) -> str:
    numbers = episode_range(episodes)
    if not offset or not numbers:
        return episodes
    shifted = [f"E{_pad(str(n + offset))}" for n in numbers]
    return "-".join(shifted) if "-" in episodes else shifted[0]


def episode_attr(episodes: str) -> str:
    """Torznab attribute value: "E01-E12" -> "1-12", "E05" -> "5"."""
    numbers = episode_range(episodes)
    if not numbers:
        return episodes.replace("E", "")
    return f"{numbers[0]}-{numbers[1]}" if "-" in episodes else str(numbers[0])


def resolve_tv(release: Release) -> TVInfo:
    """Season, TVDB ID and episode offset, preferring the mapping list over title parsing."""
    entry = mapping.lookup(release.mal_id)
    if entry and entry.season is not None:
        return TVInfo(entry.season, entry.tvdb_id, entry.offset, mapped=True)
    season = extract_season(release.name.english)
    if season == 1:
        season = extract_season(release.name.main)
    return TVInfo(season, entry.tvdb_id if entry else 0)


def tv_episodes(torrent: Torrent, tv: TVInfo) -> str:
    """Episodes of a torrent in TVDB numbering."""
    return shift_episodes(extract_episodes(torrent.label), tv.offset)


def clean_codec(codec: str) -> str:
    lower = codec.lower()
    if "x265" in lower or "hevc" in lower:
        return "x265"
    if "x264" in lower or "h264" in lower or "avc" in lower:
        return "x264"
    return codec


def clean_final_title(title: str) -> str:
    """Removes empty brackets and stray separators left by empty placeholders."""
    title = " ".join(title.split())
    before = None
    while title != before:
        before = title
        title = re.sub(r"([(\[{]), ", r"\1", title)
        title = re.sub(r", ([)\]}])", r"\1", title)
        title = re.sub(r"\( ?\)|\[ ?\]|\{ ?\}", "", title)
        title = re.sub(r"([(\[]) ", r"\1", title)
        title = re.sub(r" ([)\],])", r"\1", title)
        title = " ".join(title.split())
    title = title.removeprefix(",").removeprefix("-").removesuffix(",").removesuffix("-")
    return " ".join(title.split())


def _render(template: str, release: Release, torrent: Torrent, **values: str) -> str:
    values = {
        "title_latin": release.name.english,
        "title_latin_clean": release.name.english,
        "title_ru": release.name.main,
        "year": str(release.year or ""),
        "type": torrent.type.value,
        "quality": torrent.quality.value,
        "codec": clean_codec(torrent.codec.value),
    } | values
    return clean_final_title(re.sub(r"\{([^{}]*)\}", lambda m: values.get(m[1], ""), template))


def movie_title(release: Release, torrent: Torrent) -> str:
    return _render(config.TORRENT_MOVIE_TITLE_TEMPLATE, release, torrent)


def single_episode_template(template: str) -> str:
    """Adds the episode to a template that names only the season.

    Otherwise Sonarr would grab a single episode as the whole season.
    """
    if "{episodes}" in template or "{season_episodes}" in template:
        return template
    for marker in ("S{season}", "s{season}"):
        if marker in template:
            return template.replace(marker, "{season_episodes}", 1)
    return template + " {season_episodes}"


def tv_title(
    release: Release, torrent: Torrent, tv: TVInfo | None = None, episodes: str | None = None
) -> str:
    """episodes is in TVDB numbering; by default they are taken from the torrent label."""
    if tv is None:
        tv = resolve_tv(release)
    if episodes is None:
        episodes = tv_episodes(torrent, tv)
    template = config.TORRENT_TITLE_TEMPLATE
    if episodes and "-" not in episodes:
        template = single_episode_template(template)
    return _render(
        template,
        release,
        torrent,
        title_latin_clean=clean_title_season(release.name.english),
        season=str(tv.season),
        episodes=episodes,
        season_episodes=f"S{tv.season:02d}{episodes}",
    )
