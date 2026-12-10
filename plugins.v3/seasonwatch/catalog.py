"""Read-only media inventory candidates and opt-out selection policy."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .core import Watch, _field


TV_TYPES = {'电视剧', 'tv', 'series', 'show', 'tvshow'}
TMDB_IMAGE = re.compile(
    r'(?:https://(?:image\.tmdb\.org|media\.themoviedb\.org)/t/p/(?:original|w[0-9]{2,4}))?'
    r'(/[A-Za-z0-9_-]{1,100}\.(?:jpe?g|png|webp))'
)


def poster_path(value: Any) -> str:
    """Keep public TMDB image identifiers only, never private server URLs or tokens."""
    match = TMDB_IMAGE.fullmatch(value) if isinstance(value, str) else None
    return match[1] if match else ''


def season_poster(seasons: Any) -> str:
    # Prefer the earliest regular season's art if the source has no series poster.
    candidates = [(number, path) for season in (seasons or ())
                  if (number := positive(_field(season, 'season_number')))
                  and (path := poster_path(_field(season, 'poster_path')))]
    return min(candidates)[1] if candidates else ''


def enum_text(value: Any) -> str:
    return str(getattr(value, 'value', value) or '').strip().lower()


def positive(value: Any, digits: int = 4) -> int:
    if type(value) not in (str, int):
        return 0
    text = str(value)
    if re.fullmatch(rf'[0-9]{{1,{digits}}}', text):
        return int(text)
    return 0


def tmdb_identity(item: Any) -> int:
    source = enum_text(_field(item, 'media_source'))
    media_id = _field(item, 'media_id')
    if source in ('tmdb', 'themoviedb'):
        if number := positive(media_id, 12):
            return number
    # Only a field explicitly carrying TMDB identity is a valid fallback.
    return positive(_field(item, 'tmdbid'), 12) or positive(_field(item, 'tmdb_id'), 12)


@dataclass
class Candidate:
    tmdb_id: int
    title: str
    episodes: dict[int, set[int]] = field(default_factory=dict)
    active: int = 0
    history: int = 0
    poster: str = ''

    @property
    def owned(self) -> int:
        return max(self.episodes, default=0)

    @property
    def first(self) -> int:
        # Having subscribed is not having the season in the library. Use
        # subscription history only for shows that have no observed files.
        return (self.owned or max(self.active, self.history)) + 1

    @property
    def owned_count(self) -> int:
        return len(self.episodes.get(self.owned, ()))


class Inventory:
    def __init__(self):
        self.shows: dict[int, Candidate] = {}
        self.issues: set[str] = set()

    def _show(self, tmdb_id: int, title: str) -> Candidate:
        if tmdb_id not in self.shows:
            self.shows[tmdb_id] = Candidate(tmdb_id, title)
        return self.shows[tmdb_id]

    def add_owned(self, tmdb_id: int, title: str, episodes: Any, *, poster: str = '') -> None:
        grouped = {}
        if isinstance(episodes, dict):
            for key, numbers in episodes.items():
                season = positive(key)
                if not season or not isinstance(numbers, (list, tuple, set)):
                    continue
                valid = {number for value in numbers if (number := positive(value))}
                if valid:
                    grouped[season] = valid
        if not tmdb_id or not grouped:
            self.issues.add(f'{title}：没有可靠的 TMDB ID 或正季集号，未导入')
            return
        show = self._show(tmdb_id, title)
        show.poster = poster_path(poster) or show.poster
        for season, numbers in grouped.items():
            show.episodes.setdefault(season, set()).update(numbers)

    def add_subscription(self, item: Any, *, history: bool) -> None:
        if enum_text(_field(item, 'type')) not in TV_TYPES:
            return
        title = str(_field(item, 'name') or _field(item, 'title') or '未命名剧集')[:200]
        identity, season = tmdb_identity(item), positive(_field(item, 'season'))
        if not identity or not season or _field(item, 'episode_group'):
            return  # A group can assign different season numbers than standard TMDB.
        show = self._show(identity, title)
        show.poster = show.poster or poster_path(_field(item, 'poster_path'))
        if history:
            show.history = max(show.history, season)
        else:
            show.active = max(show.active, season)

    def rows(self) -> list[tuple]:
        return [(c.tmdb_id, c.title, c.first, c.owned, c.owned_count, c.active, c.history)
                for c in self.shows.values() if 2 <= c.first <= 9999]

    def display_rows(self) -> list[tuple]:
        return [(c.tmdb_id, ' · '.join(f'S{s:02d} 已入库 {len(episodes)} 集'
                                       for s, episodes in sorted(c.episodes.items())), c.poster)
                for c in self.shows.values() if 2 <= c.first <= 9999]


def watch_selection(manual: dict[int, Watch], rows, config: dict) -> dict[int, Watch]:
    """An explicit review applies to the whole candidate batch, across pages."""
    watches = dict(manual)
    approved = positive(config.get('catalog_approved'), 12)
    if config.get('catalog_enabled') is True and approved:
        for row in rows:
            if (row['seq'] <= approved or config.get('catalog_auto_new') is True) and (
                    row['owned'] or config.get('catalog_subscriptions') is True):
                watches.setdefault(row['tmdb_id'], Watch(row['tmdb_id'], row['first'], 'default', row['title']))
    return {tmdb_id: watch for tmdb_id, watch in watches.items()
            if config.get(f'follow_{tmdb_id}') is not False}
