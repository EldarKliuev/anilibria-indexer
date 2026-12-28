import html
from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator, model_validator


class ApiModel(BaseModel):
    """AniLiberty sends null for missing values and objects; treat it as "use the default"."""

    @model_validator(mode="before")
    @classmethod
    def _drop_nulls(cls, data):
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v is not None}
        return data


class Value(ApiModel):
    value: str = ""


class Ref(ApiModel):
    id: int = 0


class Name(ApiModel):
    main: str = ""
    english: str = ""

    @field_validator("main", "english")
    @classmethod
    def _unescape(cls, name: str) -> str:
        return html.unescape(name)  # some names arrive as "Heaven&#039;s Feel"


class Image(ApiModel):
    src: str = ""


class Poster(Image):
    optimized: Image = Image()


class Torrent(ApiModel):
    hash: str = ""
    size: int = 0
    type: Value = Value()
    codec: Value = Value()
    quality: Value = Value()
    label: str = ""
    magnet: str = ""
    seeders: int = 0
    leechers: int = 0
    updated_at: str = ""
    completed_times: int = 0


class Release(ApiModel):
    id: int = 0
    alias: str = ""
    name: Name = Name()
    year: int = 0
    description: str = ""
    type: Value = Value()
    mal: Ref = Ref()
    shikimori: Ref = Ref()
    poster: Poster = Poster()
    torrents: list[Torrent] = Field(default_factory=list)  # only in /anime/releases/{id}

    @property
    def mal_id(self) -> int:
        """MyAnimeList ID (Shikimori shares MAL IDs)."""
        return self.mal.id if self.mal.id > 0 else self.shikimori.id

    @property
    def is_movie(self) -> bool:
        return self.type.value == "MOVIE"


@dataclass(frozen=True)
class EpisodePick:
    """Single episode picked out of a multi-episode torrent."""

    episode: int  # TVDB episode number
    files: list[int]  # indices of the episode's files in the torrent
    size: int  # total size of those files


@dataclass(frozen=True)
class Item:
    release: Release
    torrent: Torrent
    episode: EpisodePick | None = None
