import os

# Settings are read at import time; keep the developer's environment out of the tests
for name in ("API_KEY", "BASE_URL", "PROXY_DOWNLOADS", "QBIT_URL", "UPSTREAM_PROXY"):
    os.environ.pop(name, None)
os.environ["DATA_DIR"] = ""

import json

import pytest

from anilibria_indexer import mapping
from anilibria_indexer.models import Item, Release, Torrent

MAPPING = [
    {"mal_id": 38000, "tvdb_id": 348545, "season": {"tvdb": 1}},
    {"mal_id": 47778, "tvdb_id": 348545, "season": {"tvdb": 3}},
    {"mal_id": 49926, "tvdb_id": 348545, "season": {"tvdb": 2}},
    {"mal_id": 59192, "tvdb_id": 348545, "season": {"tvdb": 0}},
    {"mal_id": 64503, "tvdb_id": 424019, "season": {"tvdb": 2}, "episode_offset": {"tvdb": 12}},
    {"mal_id": 777, "tvdb_id": 555},
    {"mal_id": 222},
    {"anidb_id": 5, "tvdb_id": 777, "season": {"tvdb": 1}},
]


@pytest.fixture
def tvdb():
    mapping.load(json.dumps(MAPPING))
    yield
    mapping.reset()


def tv_item(mal=0, latin="", label="", **torrent) -> Item:
    release = Release(name={"english": latin}, type={"value": "TV"}, mal={"id": mal})
    fields = {
        "label": label,
        "type": {"value": "WEBRip"},
        "quality": {"value": "1080p"},
        "codec": {"value": "AVC"},
    }
    return Item(release, Torrent(**fields | torrent))
