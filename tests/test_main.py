from xml.etree import ElementTree as ET

import httpx
import pytest
from fastapi.testclient import TestClient

from anilibria_indexer import api, config, qbit
from anilibria_indexer.main import app

HASH = "04241e64625a3b3fb8e2a5037d0f6bff0dd0a547"
TORRENT = {"hash": HASH, "label": "[WEBRip 1080p][1-12]", "quality": {"value": "1080p"}}
RELEASE = {
    "id": 7,
    "name": {"main": "Клинок", "english": "Kimetsu no Yaiba: Yuukaku-hen"},
    "mal": {"id": 47778},
    "poster": None,
}
MOVIE = {
    "id": 9,
    "name": {"english": "Suzume no Tojimari"},
    "year": 2022,
    "type": {"value": "MOVIE"},
}


@pytest.fixture
def upstream(monkeypatch):
    """Fake AniLiberty API; returns the list of requested URLs."""
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.raw_path.decode().removeprefix("/api/v1"))
        match request.url.path.removeprefix("/api/v1"):
            case "/anime/torrents":
                return httpx.Response(200, json={"data": [TORRENT | {"release": RELEASE}]})
            case "/anime/catalog/releases":
                return httpx.Response(200, json={"data": [{"id": 9}]})
            case "/anime/releases/9":
                return httpx.Response(200, json=MOVIE | {"torrents": [TORRENT]})
            case "/app/search/releases":
                return httpx.Response(200, json=[RELEASE, RELEASE | {"id": 8}])
            case "/anime/torrents/release/7":
                return httpx.Response(200, json=[TORRENT])
            case "/anime/releases/7":
                return httpx.Response(200, json=RELEASE | {"torrents": [TORRENT]})
            case path if path == f"/anime/torrents/{HASH}/file":
                return httpx.Response(200, content=b"d4:infoe")
        return httpx.Response(500)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(api, "client", client)
    monkeypatch.setattr(api, "_catalog", {})
    return requested


@pytest.fixture
def web():
    return TestClient(app)


def titles(response: httpx.Response) -> list[str]:
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/xml; charset=utf-8"
    return [t.text for t in ET.fromstring(response.content).findall("channel/item/title")]


def test_health_caps_and_errors(web):
    assert web.get("/health").json()["status"] == "ok"
    assert ET.fromstring(web.get("/torznab/api?t=caps").content).tag == "caps"
    unknown = web.get("/api?t=nope")
    assert unknown.status_code == 400 and 'code="201"' in unknown.text


def test_api_key(web, monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "secret")
    assert web.get("/health").status_code == 200
    denied = web.get("/api?t=caps")
    assert denied.status_code == 401 and 'code="100"' in denied.text
    assert web.get("/download/abc").status_code == 401
    assert web.get("/api?t=caps&apikey=wrong").status_code == 401
    assert web.get("/api?t=caps&apikey=secret").status_code == 200
    for headers in (
        {"X-Api-Key": "secret"},
        {"Authorization": "Bearer secret"},
        {"Authorization": "secret"},
    ):
        assert web.get("/api?t=caps", headers=headers).status_code == 200


def test_browse(web, upstream):
    # Junk values are ignored, the limit is capped
    assert len(titles(web.get("/api?limit=500&offset=100&season=&ep=x"))) == 1
    assert upstream == ["/anime/torrents?page=3&limit=50"]
    assert titles(web.get("/api?limit=-1")) == []


def test_text_search_skips_releases_that_failed(web, upstream):
    assert len(titles(web.get("/api?t=search&q=Kimetsu+2021"))) == 1
    assert upstream[0] == "/app/search/releases?query=Kimetsu"


def test_category_and_movie_filters(web, upstream):
    assert len(titles(web.get("/api?cat=2000,5070"))) == 1
    assert titles(web.get("/api?t=movie&q=Kimetsu")) == []


def test_latest_movies_come_from_the_catalog(web, upstream):
    # Radarr rejects an indexer whose movie feed is empty
    for query in ("t=movie", "t=search&cat=2000&cat=2040"):
        upstream.clear()
        assert titles(web.get(f"/api?{query}&limit=50&offset=50")) == [
            "[AniLiberty] Suzume no Tojimari (2022) [RUS][1080p]"
        ]
        assert upstream == [
            "/anime/catalog/releases?page=2&limit=25&include=id"
            "&f%5Btypes%5D=MOVIE&f%5Bsorting%5D=FRESH_AT_DESC",
            "/anime/releases/9",
        ]


def test_tvdb_search(web, upstream, tvdb):
    web.get("/api")  # the release gets into the index
    upstream.clear()
    assert titles(web.get("/api?t=tvsearch&tvdbid=348545&season=3")) == [
        "[AniLiberty] Kimetsu no Yaiba: Yuukaku-hen - S3 [RUS][1080p]"
    ]
    assert upstream == ["/anime/releases/7"]
    # Unknown series must not return the latest feed
    assert titles(web.get("/api?t=tvsearch&tvdbid=1")) == []
    assert upstream == ["/anime/releases/7"]


def test_upstream_failure(web, monkeypatch):
    transport = httpx.MockTransport(lambda _: httpx.Response(503))
    monkeypatch.setattr(api, "client", httpx.AsyncClient(transport=transport))
    assert web.get("/api").status_code == 500


def test_download(web, upstream, monkeypatch):
    selections = qbit.Selections()
    monkeypatch.setattr(qbit, "selections", selections)
    response = web.get(f"/download/{HASH}?files=2&pk=a%26b")
    assert response.content == b"d4:infoe"
    assert response.headers["content-type"] == "application/x-bittorrent"
    assert upstream == [f"/anime/torrents/{HASH}/file?pk=a%26b"]
    assert selections.pending() == {}  # qBittorrent is not configured

    monkeypatch.setattr(config, "QBIT_URL", "http://qbit")
    web.get(f"/download/{HASH}?files=2")
    assert selections.pending() == {HASH: [2]}
    assert web.get("/download/..%2Fx").status_code == 404
