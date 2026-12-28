import pytest
from conftest import tv_item

from anilibria_indexer import config
from anilibria_indexer.models import Release
from anilibria_indexer.titles import (
    clean_final_title,
    clean_title_season,
    episode_attr,
    extract_episodes,
    extract_season,
    resolve_tv,
    shift_episodes,
    single_episode_template,
    tv_title,
)


@pytest.mark.parametrize(
    "label, expected",
    [
        ("Samayou 3rd Season - AniLiberty.TOP [WEBRip 1080p][AVC][1-12]", "E01-E12"),
        ("Frieren [WEBRip 1080p][HEVC][05]", "E05"),
        ("Frieren [WEBRip 1080p][HEVC][01-24 из 24]", "E01-E24"),
        ("[E01-E23]", "E01-E23"),
        ("Frieren [WEBRip 1080p]", ""),
        ("Frieren []", ""),
        ("No brackets at all", ""),
    ],
)
def test_extract_episodes(label, expected):
    assert extract_episodes(label) == expected


@pytest.mark.parametrize(
    "title, season, clean",
    [
        ("Some Title Season 3", 3, "Some Title"),
        ("Some Title 2nd Season", 2, "Some Title"),
        ("Title 4", 4, "Title"),
        ("Title with 200 in it", 1, "Title with 200 in it"),
        ("Title 3rd season part 2", 3, "Title part 2"),
        ("Another Title -", 1, "Another Title"),
        ("Monogatari Series: Second Season", 2, "Monogatari Series"),
        ("Monogatari Series: Off & Monster Season", 1, "Monogatari Series: Off & Monster Season"),
        ("One Punch Man 2nd Season. Episode Zero", 2, "One Punch Man Episode Zero"),
        ("Sakamoto Days Part 2", 2, "Sakamoto Days"),
        ("Shakugan no Shana Second", 2, "Shakugan no Shana"),
        ("Around 40 Otoko no Isekai Tsuuhan", 1, "Around 40 Otoko no Isekai Tsuuhan"),
        ("Maou Gakuin no Futekigousha II", 2, "Maou Gakuin no Futekigousha"),
        ("Kimetsu Movie 1: Mugenjou-hen", 1, "Kimetsu Movie 1: Mugenjou-hen"),
        ("Детективное агентство Хаматора [TV-2]", 2, "Детективное агентство Хаматора"),
        ("Diamond no Ace: Act II Second Season", 2, "Diamond no Ace: Act II"),
        ("Diamond no Ace: Act II", 2, "Diamond no Ace: Act II"),
        ("", 1, ""),
    ],
)
def test_season_in_title(title, season, clean):
    assert extract_season(title) == season
    assert clean_title_season(title) == clean


@pytest.mark.parametrize(
    "title, expected",
    [
        ("Title - S01 [RUS] [] [x265] (, 2023)", "Title - S01 [RUS] [x265] (2023)"),
        ("Title - S01 [RUS] [ ] [x265] (Ru, )", "Title - S01 [RUS] [x265] (Ru)"),
        ("Title [RUS] [] [] (, )", "Title [RUS]"),
        ("- Title - S01 ,", "Title - S01"),
        ("() [] {} (, ) [, ] {, }", ""),
        ("Title -  [RUS]", "Title - [RUS]"),
    ],
)
def test_clean_final_title(title, expected):
    assert clean_final_title(title) == expected


def test_shift_episodes():
    assert shift_episodes("E01-E04", 12) == "E13-E16"
    assert shift_episodes("E05", 16) == "E21"
    assert shift_episodes("E99-E100", 1) == "E100-E101"
    assert shift_episodes("E01-E12", 0) == "E01-E12"
    assert shift_episodes("", 12) == ""


def test_episode_attr():
    assert episode_attr("E05") == "5"
    assert episode_attr("E01-E24") == "1-24"


@pytest.mark.parametrize(
    "mal, title, season, tvdb_id, mapped",
    [
        (47778, "Kimetsu no Yaiba: Yuukaku-hen", 3, 348545, True),
        (59192, "Kimetsu Special 4", 0, 348545, True),
        (777, "Some Show 3rd Season", 3, 555, False),
        (1, "Other Show Season 2", 2, 0, False),
    ],
)
def test_resolve_tv(tvdb, mal, title, season, tvdb_id, mapped):
    tv = resolve_tv(tv_item(mal, title).release)
    assert (tv.season, tv.tvdb_id, tv.mapped) == (season, tvdb_id, mapped)


def test_resolve_tv_falls_back_to_shikimori_and_russian_title(tvdb):
    assert resolve_tv(Release(mal=None, shikimori={"id": 47778})).season == 3
    assert resolve_tv(Release(name={"main": "Сериал 2", "english": "Show"})).season == 2


@pytest.mark.parametrize(
    "template, label, expected",
    [
        ("{title_latin_clean} - {season_episodes}", "[1-23]", "Monogatari - S02E01-E23"),
        ("{title_latin_clean} - {season_episodes}", "[05]", "Monogatari - S02E05"),
        ("{title_latin_clean} - {season_episodes} ({year})", "", "Monogatari - S02"),
        ("{title_latin_clean} - S{season} [{codec}]", "[1-23]", "Monogatari - S2 [x264]"),
        # Sonarr would take "S2" for the whole season
        ("{title_latin_clean} - S{season} [{codec}]", "[05]", "Monogatari - S02E05 [x264]"),
    ],
)
def test_tv_title(monkeypatch, template, label, expected):
    monkeypatch.setattr(config, "TORRENT_TITLE_TEMPLATE", template)
    item = tv_item(0, "Monogatari: Second Season", label)
    assert tv_title(item.release, item.torrent) == expected


def test_single_episode_template():
    assert single_episode_template("{title_ru} {episodes}") == "{title_ru} {episodes}"
    assert single_episode_template("{title_ru}") == "{title_ru} {season_episodes}"


@pytest.mark.parametrize("template", ["{nope}", "{}", "{year", "year}", "{{year}}"])
def test_validate_template_rejects(template):
    with pytest.raises(ValueError):
        config.validate_template(template)


def test_atoi_is_strict():
    assert [config.atoi(s) for s in ("12", "-1", "", None, " 1", "1_0", "x", "9" * 5000)] == [
        12, -1, None, None, None, None, None, None,
    ]  # fmt: skip
