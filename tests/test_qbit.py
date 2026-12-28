import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest
from conftest import tv_item

from anilibria_indexer.models import Item, Release, Torrent
from anilibria_indexer.qbit import Client, Selections, Worker, plan_priorities, plan_renames


class FakeQbit:
    """qBittorrent WebUI that requires a login cookie."""

    def __init__(self, torrents, files, login=(200, "Ok.")):
        self.login = login
        self.torrents = torrents
        self.files = files
        self.priorities = {}
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v2/")
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        if path == "auth/login":
            if form != {"username": "user", "password": "test"}:
                return httpx.Response(200, text="Fails.")
            status, text = self.login
            return httpx.Response(status, text=text, headers={"Set-Cookie": "SID=1; path=/"})
        if request.headers.get("cookie") != "SID=1":
            return httpx.Response(403)
        infohash = form.get("hash") or request.url.params.get("hash")
        self.requests.append((path, infohash))
        match path:
            case "torrents/info":
                return httpx.Response(200, json=self.torrents)
            case "torrents/files":
                priorities = self.priorities.get(infohash, {})
                return httpx.Response(
                    200,
                    json=[
                        {"name": name, "priority": priorities.get(i, 1)}
                        for i, name in enumerate(self.files.get(infohash, []))
                    ],
                )
            case "torrents/renameFile":
                names = self.files[infohash]
                names[names.index(form["oldPath"])] = form["newPath"]
            case "torrents/rename":
                next(t for t in self.torrents if t["hash"] == infohash)["name"] = form["name"]
            case "torrents/filePrio":
                for i in form["id"].split("|"):
                    self.priorities.setdefault(infohash, {})[int(i)] = int(form["priority"])
        return httpx.Response(200)

    def client(self, password="test"):
        return Client("http://qbittorrent:8080", "user", password, httpx.MockTransport(self))


@pytest.mark.parametrize(
    "path, season, offset, expected",
    [
        ("Dir [x]/Show_(TV)_[01]_[HEVC].mkv", 2, 0, "Dir [x]/Show_(TV)_S02E01_[HEVC].mkv"),
        ("Show_[01]_[HEVC].mkv", 2, 12, "Show_S02E13_[HEVC].mkv"),
        ("Show_[01].MKV", 1, 12, "Show_S01E13.MKV"),
        ("Subs/Show_[03].ass", 3, 0, "Subs/Show_S03E03.ass"),
        ("Show_[01].mkv", 1, 0, None),
        ("Show_S02E01_[01].mkv", 2, 0, None),
        ("cover_[01].jpg", 2, 0, None),
        ("Show_[HEVC].mkv", 2, 0, None),
        ("Show [01]/README", 2, 0, None),
        ("Show Part 2 [x]/Show_Part_2_[HEVC].nfo", 1, 0, "Show Part_2 [x]/Show_Part_2_[HEVC].nfo"),
    ],
)
def test_plan_renames(path, season, offset, expected):
    assert plan_renames([path], season, offset) == ([(path, expected)] if expected else [])


def test_plan_priorities():
    files = [{"priority": p} for p in (1, 1, 0, 7)]
    assert plan_priorities(files, [2, 3]) == ([0, 1], [2])


def test_worker_renames_only_aniliberty_series(tvdb):
    fake = FakeQbit(
        [
            {"hash": "KIMETSU", "name": "Kimetsu", "tracker": "http://tr.libria.fun:2710/announce"},
            {"hash": "foreign", "name": "[Group] Show", "tracker": "http://tracker.example"},
            {"hash": "fake", "name": "Show - AniLibria"},
            {"hash": "movie", "name": "Movie - AniLiberty"},
            {"hash": "magnet", "name": "Magnet - AniLiberty"},
        ],
        {
            "kimetsu": ["K_[01].mkv", "K_[02].mkv"],
            "foreign": ["Show_[01].mkv"],
            "fake": ["Show_[01].mkv"],
            "movie": ["Movie_[01].mkv"],
        },
    )
    releases = {
        "kimetsu": tv_item(49926),
        "movie": Item(Release(type={"value": "MOVIE"}), Torrent()),
        "magnet": tv_item(0, "Show Season 2"),
    }
    lookups = []

    async def lookup(infohash):
        lookups.append(infohash)
        return releases.get(infohash)

    async def scenario():
        worker = Worker(fake.client(), Selections(), lookup)
        await worker.run_once()
        fake.files["magnet"] = ["M_[01].mkv"]  # metadata has arrived
        await worker.run_once()

    asyncio.run(scenario())
    assert fake.files == {
        "kimetsu": ["K_S02E01.mkv", "K_S02E02.mkv"],
        "foreign": ["Show_[01].mkv"],
        "fake": ["Show_[01].mkv"],
        "movie": ["Movie_[01].mkv"],
        "magnet": ["M_S02E01.mkv"],
    }
    assert sorted(lookups) == ["fake", "kimetsu", "magnet", "movie"]  # once each
    assert ("torrents/files", "foreign") not in fake.requests


def test_worker_hides_part_number_from_sonarr(tvdb):
    fake = FakeQbit(
        [{"hash": "x", "name": "Show 2nd Season Part 2 - AniLiberty"}],
        {"x": ["Show 2nd Season Part 2 - AniLiberty/Show_Part_2_[02].mkv"]},
    )

    async def lookup(_):
        return tv_item(64503)

    asyncio.run(Worker(fake.client(), Selections(), lookup).run_once())
    assert fake.torrents[0]["name"] == "Show 2nd Season Part_2 - AniLiberty"
    assert fake.files["x"] == ["Show 2nd Season Part_2 - AniLiberty/Show_Part_2_S02E14.mkv"]


def test_worker_adds_year_to_movie_for_radarr():
    names = ["Suzume - AniLiberty", "Suzume (2022) - AniLiberty"]
    fake = FakeQbit(
        [{"hash": str(i), "name": name} for i, name in enumerate(names)],
        {"0": ["Suzume.mkv"], "1": ["Suzume.mkv"]},
    )
    name = {"english": "Heaven&#039;s Feel"}
    release = Release(name=name, year=2022, type={"value": "MOVIE"})

    async def lookup(_):
        return Item(release, Torrent(quality={"value": "1080p"}))

    asyncio.run(Worker(fake.client(), Selections(), lookup).run_once())
    assert [t["name"] for t in fake.torrents] == [
        "[AniLiberty] Heaven's Feel (2022) [RUS][1080p]",
        names[1],
    ]
    assert fake.files == {"0": ["Suzume.mkv"], "1": ["Suzume.mkv"]}


def test_worker_applies_selections():
    fake = FakeQbit([], {"pack": ["2.mkv", "1.mkv", "3.mkv"], "other": ["a.mkv"]})

    async def scenario():
        selections = Selections()
        worker = Worker(fake.client(), selections)
        selections.add("PACK", [2])
        await worker.run_once()
        assert selections.pending() == {"pack": [2]}  # waits for the torrent

        fake.torrents = [{"hash": "pack", "name": "x"}, {"hash": "other", "name": "y"}]
        await worker.run_once()
        assert selections.pending() == {}
        assert fake.priorities == {"pack": {0: 0, 1: 0}}

        selections.add("pack", [1])  # a second episode from the same pack
        await worker.run_once()
        assert fake.priorities == {"pack": {0: 0, 1: 1}}

    asyncio.run(scenario())


@pytest.mark.parametrize("login", [(200, "Ok."), (204, "")])  # qBittorrent 4.6 and 5.3
def test_login(login):
    fake = FakeQbit([{"hash": "x"}], {}, login)
    assert asyncio.run(fake.client().torrents()) == [{"hash": "x"}]


def test_worker_survives_wrong_password():
    fake = FakeQbit([], {})
    asyncio.run(Worker(fake.client(password="wrong"), Selections()).run_once())
    assert fake.requests == []


def test_selections_persist_merge_and_expire(tmp_path):
    path = tmp_path / "data" / "selections.json"
    selections = Selections(path)
    selections.add("ABC", [2])
    selections.add("abc", [0, 2])
    assert selections.pending() == {"abc": [0, 2]}
    assert selections.has_fresh(datetime.now(UTC))
    selections.applied("abc", [2])  # stale: a newer grab added files
    assert selections.pending()
    selections.applied("abc", [0, 2])
    assert not selections.pending()

    selections = Selections(path)
    assert selections.items["abc"]["files"] == [0, 2]
    selections.add("lost", [1])
    selections.expire(datetime.now(UTC) + timedelta(hours=25))
    assert list(selections.items) == ["abc"]
    selections.expire(datetime.now(UTC) + timedelta(days=91))
    assert not Selections(path).items


def test_selections_read_go_format_and_survive_garbage(tmp_path):
    path = tmp_path / "selections.json"
    path.write_text(
        '{"abc": {"files": [2], "pending": true, "updated": "2026-01-02T03:04:05.123456789+03:00"}}'
    )
    assert Selections(path).pending() == {"abc": [2]}
    path.write_text('{"abc": 1}')
    assert Selections(path).items == {}
