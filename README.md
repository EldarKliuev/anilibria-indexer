# AniLibria Indexer

Torznab-индексатор для [AniLibria / AniLiberty](https://anilibria.top/): подключает раздачи к Prowlarr, Sonarr и Radarr. Написан на Python и FastAPI.

> Неофициальный проект, не связан с AniLibria / AniLiberty.

## Возможности

- Torznab API: `search`, `tvsearch`, `movie`, лента новых раздач, поиск по `tvdbid`.
- Сезоны и номера серий по TheTVDB. AniLiberty публикует каждый сезон отдельным релизом, часто без номера в названии. Индексатор находит сезон по MAL ID в списке [Fribb/anime-lists](https://github.com/Fribb/anime-lists): `Kimetsu no Yaiba: Yuukaku-hen` попадает в Sonarr как S03, а не S01. Если релиза в списке нет, сезон определяется по названию.
- Поиск одной серии: сезонная раздача отдаётся как запрошенная серия с размером её файла.
- Переименование в qBittorrent, чтобы Sonarr и Radarr могли импортировать скачанное: серии `[01]` → `S02E01`, к фильмам добавляется год.
- Настраиваемые шаблоны названий, прокси HTTP/SOCKS5, защита ключом API.

## Запуск

### Docker

Скачайте `docker-compose.yml` и `.env.example`, затем:

```bash
cp .env.example .env
docker compose up -d
```

Собрать образ из исходников вместо скачивания:

```bash
docker compose up -d --build
```

### Без Docker

Нужен [uv](https://docs.astral.sh/uv/):

```bash
cp .env.example .env
uv run --env-file .env anilibria-indexer
```

Индексатор хранит состояние в памяти, поэтому запускайте один процесс.

## Подключение к Prowlarr

**Settings** → **Indexers** → **Add Indexer** → **Generic Torznab**:

- **URL**: `http://<адрес>:3649`
- **API Path**: `/api`
- **API Key**: значение `API_KEY` или пусто, если ключ не задан

Нажмите **Test**, затем **Save**.

### Сериалы с типом Anime

Для них в Sonarr у индексатора должна быть включена опция **Anime Standard Format Search**. Без неё Sonarr ищет серии только по сквозному номеру и находит одни сезонные раздачи, которые для отдельной серии отклоняет. Для типа **Standard** она не нужна.

- **Через Prowlarr**: опция включается сама при синхронизации. Если этого не произошло, включите **Sync Anime Standard Format Search** в Prowlarr: **Settings** → **Apps** → **Sonarr**.
- **Напрямую в Sonarr**: включите её в настройках индексатора.

## Переменные окружения

| Переменная | По умолчанию | Описание |
| --- | --- | --- |
| `HOST` | `0.0.0.0` | Адрес, на котором слушает сервер |
| `PORT` | `3649` | Порт сервера |
| `API_KEY` | _(пусто)_ | Ключ для клиентов. Без него доступ открыт всем |
| `ANILIBERTY_API` | `https://anilibria.top/api/v1` | Адрес API AniLiberty |
| `ANILIBERTY_SITE` | `https://anilibria.top` | Адрес сайта для ссылок на релизы |
| `UPSTREAM_PROXY` | _(пусто)_ | HTTP- или SOCKS5-прокси для запросов к AniLiberty, например `socks5://127.0.0.1:1080` |
| `TORRENT_TITLE_TEMPLATE` | см. ниже | Шаблон названия сериала |
| `TORRENT_MOVIE_TITLE_TEMPLATE` | см. ниже | Шаблон названия фильма |
| `PROXY_DOWNLOADS` | `false` | Отдавать все `.torrent` через `/download/{hash}` |
| `BASE_URL` | _(из запроса)_ | Публичный адрес индексатора для ссылок на скачивание |
| `SEASON_MAPPING` | `true` | Определять сезоны по TheTVDB |
| `MAPPING_URL` | Fribb/anime-lists | Адрес списка соответствий MAL → TVDB |
| `MAPPING_REFRESH_HOURS` | `24` | Как часто обновлять список соответствий, в часах |
| `CATALOG_REFRESH_HOURS` | `6` | Как часто обходить каталог AniLiberty для поиска по `tvdbid`, в часах |
| `DATA_DIR` | `data` (`/data` в Docker) | Каталог кэша. Пустое значение отключает запись на диск |
| `QBIT_URL` | _(пусто)_ | Адрес WebUI qBittorrent. Включает интеграцию |
| `QBIT_USERNAME`, `QBIT_PASSWORD` | _(пусто)_ | Логин и пароль WebUI. Не нужны, если авторизация для индексатора отключена |
| `QBIT_CATEGORY` | _(пусто)_ | Проверять только торренты этой категории. Если Sonarr и Radarr используют разные категории, оставьте пустым |
| `QBIT_RENAME_INTERVAL` | `60` | Как часто проверять торренты, в секундах |

## Шаблоны названий

По умолчанию:

```env
TORRENT_TITLE_TEMPLATE="[AniLiberty] {title_latin_clean} - S{season} [RUS][{type} {quality} {codec}] ({year})"
TORRENT_MOVIE_TITLE_TEMPLATE="[AniLiberty] {title_latin_clean} ({year}) [RUS][{type} {quality} {codec}]"
```

| Плейсхолдер | Пример |
| --- | --- |
| `{title_latin_clean}` | `Monogatari Series` |
| `{title_latin}` | `Monogatari Series: Second Season` |
| `{title_ru}` | `Цикл Историй: Второй Сезон` |
| `{season}` | `2` |
| `{episodes}` | `E01-E23`, `E01` или пусто |
| `{season_episodes}` | `S02E01-E23`, `S02E01` или `S02` |
| `{year}` | `2013` |
| `{type}` | `WEBRip` |
| `{quality}` | `1080p` |
| `{codec}` | `x264` |

Пустые скобки удаляются автоматически. Для одной серии `S{season}` заменяется на `{season_episodes}`, иначе Sonarr принял бы её за весь сезон.

## Интеграция с qBittorrent

Файлы AniLiberty пронумерованы с начала релиза (`..._[01]_...mkv`), и Sonarr читает `[01]` как S01E01. Если задан `QBIT_URL`, индексатор переименовывает такие файлы в `..._S02E01_...`. Infohash не меняется, раздача продолжается. В названии торрента и его папки `Part 2` заменяется на `Part_2`: иначе Sonarr принимает номер части за номер серии и не импортирует файл.

Торрентам с фильмами AniLiberty не указывает год, а без него Radarr не импортирует фильм. Поэтому индексатор даёт такому торренту название из поиска, например `[AniLiberty] Suzume no Tojimari (2023) [RUS]...`. Сами файлы не переименовываются. Без `QBIT_URL` фильмы придётся импортировать вручную.

Затрагиваются только раздачи AniLiberty: в имени или трекере должно быть её название, а infohash должен найтись в API. Фильмы и первые сезоны без сдвига нумерации не переименовываются.

Когда Sonarr берёт одну серию из сезонной раздачи, остальным файлам ставится приоритет «Не загружать». Ограничения:

- Без `QBIT_URL` раздача скачается целиком, но Sonarr импортирует только запрошенную серию.
- Вторую серию из раздачи, которая уже есть в qBittorrent, Sonarr пометит как неудачную загрузку. Файл всё равно скачается, импортировать его нужно вручную: **Wanted** → **Manual Import**. Для нескольких серий лучше брать сезон целиком.

## API

| Эндпоинт | Описание |
| --- | --- |
| `GET /health` | Проверка работоспособности, ключ не нужен |
| `GET /api` | Torznab. Параметры: `t`, `q`, `cat`, `season`, `ep`, `tvdbid`, `limit` (до 50), `offset`. Алиасы: `/torznab`, `/torznab/api` |
| `GET /download/{hash}` | Скачивание `.torrent` через индексатор |

Ключ передаётся в параметре `apikey`, заголовке `X-Api-Key` или `Authorization: Bearer <ключ>`.

## Разработка

```bash
uv run pytest
```

При пуше тега `v*` GitHub Actions публикует образ в `ghcr.io`.

## Лицензия

MIT, см. [LICENSE](LICENSE).
