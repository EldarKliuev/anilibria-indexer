import asyncio
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import tv_item

from anilibria_indexer import config, mapping, torrentfile
from anilibria_indexer.models import EpisodePick, Item, Release, Torrent
from anilibria_indexer.torznab import (
    Filter,
    build_feed,
    parse_file_indices,
    pick_episode,
    split_episode,
)

# Real AniLiberty torrent: five episodes, stored out of order
FILES = torrentfile.files(Path(__file__, "../data/ao_no_hako_s2.torrent").resolve().read_bytes())
MOVIE = Item(
    Release(type={"value": "MOVIE"}), Torrent(hash="moviehash", quality={"value": "1080p"})
)


def test_torrent_files():
    assert FILES == [
        (0, "Ao_no_Hako_2nd_Season_[02].mkv", 1666294552),
        (1, "Ao_no_Hako_2nd_Season_[01].mkv", 979334548),
        (2, "Ao_no_Hako_2nd_Season_[03].mkv", 982571891),
        (3, "Ao_no_Hako_2nd_Season_[04].mkv", 983509472),
        (4, "Ao_no_Hako_2nd_Season_[05].mkv", 996599702),
    ]
    single = b"d4:infod6:lengthi42e4:name9:movie.mkvee"
    assert torrentfile.files(single) == [(0, "movie.mkv", 42)]
    nested = b"d4:infod5:filesld6:lengthi5e4:pathl4:Subs9:a_[1].asseee4:name4:Showee"
    assert torrentfile.files(nested) == [(0, "Subs/a_[1].ass", 5)]


@pytest.mark.parametrize("data", [b"", b"d4:info", b"li1e", b"d4:infod4:name1:xee", b"l" * 9999])
def test_malformed_torrent(data):
    with pytest.raises(ValueError):
        torrentfile.files(data)


def test_mapping(tvdb):
    assert mapping.lookup(64503) == (64503, 424019, 2, 12)
    assert mapping.lookup(222) is None
    assert mapping.mal_ids_for_tvdb(348545) == [38000, 47778, 49926, 59192]
    assert mapping.mal_ids_for_tvdb(348545, 0) == [59192]
    assert mapping.mal_ids_for_tvdb(555, 0) == []  # the season is unknown


@pytest.mark.parametrize("data", ["[]", "not json", "[1]", '{"a": 1}'])
def test_mapping_rejects_and_keeps_the_old_list(tvdb, data):
    with pytest.raises(ValueError):
        mapping.load(data)
    assert mapping.loaded()


def test_filter(tvdb):
    s1 = tv_item(38000, "Kimetsu no Yaiba", "[1-26]")
    s3 = tv_item(47778, "Kimetsu no Yaiba: Yuukaku-hen", "[1-11]")
    shifted = tv_item(64503, "Yozakura-san 2nd Season Part 2", "[1-4]")
    unmapped = tv_item(0, "Kimetsu no Yaiba Recap", "[1]")
    items = [s1, s3, shifted, unmapped, MOVIE]

    def matching(**options):
        return [i for i in items if Filter(**options).matches(i)]

    assert not Filter()
    assert Filter(season=0)
    assert matching(categories=[2000]) == [MOVIE]
    assert matching(season=3) == [s3]
    assert matching(season=0) == []
    assert matching(tvdb_id=348545) == [s1, s3, unmapped]
    assert matching(season=1, episode=5) == [s1]
    # Episodes are compared in TVDB numbering: 1-4 is 13-16
    assert matching(season=2, episode=14) == [shifted]
    assert matching(season=2, episode=2) == []


def test_pick_episode():
    assert pick_episode(FILES, 3, 0) == EpisodePick(3, [2], 982571891)
    assert pick_episode(FILES, 15, 12).files == [2]
    extra = [torrentfile.File(5, "Subs/A_[03].ass", 10), torrentfile.File(6, "cover_[03].jpg", 5)]
    assert pick_episode(FILES + extra, 3, 0) == EpisodePick(3, [2, 5], 982571901)
    assert pick_episode(FILES, 9, 0) is None
    assert pick_episode(FILES[2:3], 3, 0) is None  # nothing else to skip


def test_split_episode():
    pack = tv_item(0, "Ao no Hako", "[1-5]", hash="pack")
    single = tv_item(0, "Ao no Hako", "[3]", hash="single")
    broken = tv_item(0, "Ao no Hako", "[1-5]", hash="broken")
    fetched = []

    async def fetch(infohash):
        fetched.append(infohash)
        if infohash == "broken":
            raise ValueError("boom")
        return FILES

    result = asyncio.run(split_episode([pack, single, broken, MOVIE], 3, fetch))
    assert result == [replace(pack, episode=EpisodePick(3, [2], 982571891)), single, broken, MOVIE]
    assert fetched == ["pack", "broken"]


def test_feed_with_mapping(tvdb):
    feed = build_feed(
        [tv_item(64503, "A & B", "[1-4]", hash="abc", updated_at="2020-01-05T00:00:00+03:00")]
    )
    for part in (
        "<title>[AniLiberty] A &amp; B - S2 [RUS][WEBRip 1080p x264]</title>",
        "<pubDate>Sat, 04 Jan 2020 21:00:00 UTC</pubDate>",
        'url="https://anilibria.top/api/v1/anime/torrents/abc/file"',
        '<torznab:attr name="tvdbid" value="424019" />',
        '<torznab:attr name="season" value="2" />',
        '<torznab:attr name="episode" value="13-16" />',
        '<torznab:attr name="category" value="5040" />',
    ):
        assert part in feed


def test_feed_with_single_episode(monkeypatch):
    monkeypatch.setattr(config, "API_KEY", "a&b")
    item = tv_item(0, "Ao no Hako 2nd Season", "[1-5]", hash="abc", size=99, magnet="magnet:?x")
    item = replace(item, episode=EpisodePick(3, [2, 5], 42))
    feed = build_feed([item], "http://indexer:3649")
    for part in (
        "Ao no Hako - S02E03 [RUS]",
        '<guid isPermaLink="false">abc-E03</guid>',
        "<size>42</size>",
        'url="http://indexer:3649/download/abc?files=2,5&amp;apikey=a%26b"',
        '<torznab:attr name="episode" value="3" />',
        '<torznab:attr name="infohash" value="abc" />',
    ):
        assert part in feed
    assert "magneturl" not in feed
    # Without a base URL the pick cannot be served and the pack is announced as is
    assert "<size>99</size>" in build_feed([item])


def test_feed_with_proxied_downloads(monkeypatch):
    monkeypatch.setattr(config, "PROXY_DOWNLOADS", True)
    feed = build_feed([MOVIE], "http://localhost:3649")
    assert 'url="http://localhost:3649/download/moviehash"' in feed


def test_parse_file_indices():
    assert parse_file_indices("2, 5,x,-1") == [2, 5]
