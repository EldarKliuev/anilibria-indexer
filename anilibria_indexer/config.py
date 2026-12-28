"""Settings read from environment variables at startup."""

import os
import re

PLACEHOLDERS = {
    "title_latin_clean",
    "title_latin",
    "title_ru",
    "season",
    "episodes",
    "season_episodes",
    "year",
    "type",
    "quality",
    "codec",
}


def atoi(s: str | None) -> int | None:
    """Strict decimal integer: unlike int(), rejects spaces, underscores and huge values."""
    return int(s) if s and re.fullmatch(r"[+-]?[0-9]{1,18}", s) else None


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name) or default


def _bool(name: str, default: bool) -> bool:
    value = _str(name).lower()
    if value in ("1", "t", "true"):
        return True
    if value in ("0", "f", "false"):
        return False
    return default


def _positive(name: str, default: int) -> int:
    value = atoi(os.environ.get(name))
    return value if value and value > 0 else default


def validate_template(template: str) -> None:
    """Raises ValueError for unknown placeholders and unmatched or nested braces."""
    for name in re.findall(r"\{([^{}]*)\}", template):
        if name not in PLACEHOLDERS:
            raise ValueError(f"unknown placeholder: {{{name}}}")
    if re.search(r"[{}]", re.sub(r"\{[^{}]*\}", "", template)):
        raise ValueError("unmatched or nested braces")


def _template(name: str, default: str) -> str:
    template = _str(name, default)
    try:
        validate_template(template)
    except ValueError as e:
        raise SystemExit(f"Invalid {name}: {e}") from None
    return template


HOST = _str("HOST", "0.0.0.0")
PORT = _positive("PORT", 3649)
ANILIBERTY_API = _str("ANILIBERTY_API", "https://anilibria.top/api/v1")
ANILIBERTY_SITE = _str("ANILIBERTY_SITE", "https://anilibria.top")
API_KEY = _str("API_KEY")
# HTTP/SOCKS5 proxy for requests to AniLiberty and for the mapping list
UPSTREAM_PROXY = _str("UPSTREAM_PROXY")

TORRENT_TITLE_TEMPLATE = _template(
    "TORRENT_TITLE_TEMPLATE",
    "[AniLiberty] {title_latin_clean} - S{season} [RUS][{type} {quality} {codec}] ({year})",
)
TORRENT_MOVIE_TITLE_TEMPLATE = _template(
    "TORRENT_MOVIE_TITLE_TEMPLATE",
    "[AniLiberty] {title_latin_clean} ({year}) [RUS][{type} {quality} {codec}]",
)

DEFAULT_LIMIT = 25
MAX_LIMIT = 50
SEARCH_CONCURRENCY = 5

# Rewrite .torrent links to the local /download/{hash} endpoint
PROXY_DOWNLOADS = _bool("PROXY_DOWNLOADS", False)
BASE_URL = _str("BASE_URL").rstrip("/")

# Resolve TVDB seasons via MAL IDs and the Fribb anime-lists dataset
SEASON_MAPPING = _bool("SEASON_MAPPING", True)
MAPPING_URL = _str(
    "MAPPING_URL",
    "https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-full.json",
)
MAPPING_REFRESH_SECONDS = _positive("MAPPING_REFRESH_HOURS", 24) * 3600
CATALOG_REFRESH_SECONDS = _positive("CATALOG_REFRESH_HOURS", 6) * 3600
# An explicitly empty DATA_DIR disables the disk cache
DATA_DIR = os.environ.get("DATA_DIR", "data")

# qBittorrent WebUI; an empty URL disables the integration
QBIT_URL = _str("QBIT_URL").rstrip("/")
QBIT_USERNAME = _str("QBIT_USERNAME")
QBIT_PASSWORD = _str("QBIT_PASSWORD")
QBIT_CATEGORY = _str("QBIT_CATEGORY")
QBIT_RENAME_SECONDS = _positive("QBIT_RENAME_INTERVAL", 60)
