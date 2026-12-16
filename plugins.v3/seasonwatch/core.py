"""Season selection and durable decisions; no MoviePilot imports."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Watch:
    tmdb_id: int
    first_season: int
    mode: str
    title: str


@dataclass(frozen=True)
class Season:
    number: int
    air_date: date | None
    episode_count: int


def parse_watchlist(text: str) -> dict[int, Watch]:
    """One line: TMDB ID | first season | auto/confirm | label (optional)."""
    result = {}
    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        fields = [part.strip() for part in line.split('|', 3)]
        if not (2 <= len(fields) <= 4):
            raise ValueError(f'第 {line_no} 行：格式为 TMDB ID | 起追季 | auto/confirm | 剧名')
        media_id, start = fields[:2]
        if not re.fullmatch(r'[1-9][0-9]{0,11}', media_id):
            match = re.fullmatch(r'https://(?:www\.)?themoviedb\.org/tv/([1-9][0-9]{0,11})(?:[-/][^\s]*)?', media_id)
            if not match:
                raise ValueError(f'第 {line_no} 行：请输入有效的 TMDB 电视剧 ID 或 /tv/ 链接')
            media_id = match.group(1)
        if not re.fullmatch(r'[Ss]?[0-9]{1,4}', start) or int(start.lstrip('Ss')) < 1:
            raise ValueError(f'第 {line_no} 行：起追季必须是正整数，例如 4 或 S04')
        tmdb_id = int(media_id)
        if tmdb_id in result:
            raise ValueError(f'第 {line_no} 行：TMDB {tmdb_id} 重复，请保留一行')
        mode = (fields[2].lower() or 'default') if len(fields) >= 3 else 'default'
        if mode not in ('default', 'auto', 'confirm'):
            raise ValueError(f'第 {line_no} 行：模式只能是 auto 或 confirm，留空则用全局默认')
        title = fields[3] if len(fields) == 4 else ''
        result[tmdb_id] = Watch(tmdb_id, int(start.lstrip('Ss')), mode, title or f'TMDB {tmdb_id}')
    return result


def _field(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, dict) else getattr(value, key, None)


def parse_date(value: Any) -> date | None:
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def eligible_seasons(watch: Watch, seasons: list[Any]) -> list[Season]:
    found = {}
    for raw in seasons:
        number = _field(raw, 'season_number')
        if type(number) is not int or not watch.first_season <= number <= 9999:
            continue
        count = _field(raw, 'episode_count')
        candidate = Season(number, parse_date(_field(raw, 'air_date')), max(0, count) if type(count) is int else 0)
        if number in found and found[number] != candidate:
            raise ValueError(f'TMDB 返回冲突的 S{number:02d}，本轮跳过整剧')
        found[number] = candidate
    return [found[number] for number in sorted(found)]


def first_episode_air_date(episodes: list[Any]) -> date | None:
    first = [_field(item, 'air_date') for item in episodes if _field(item, 'episode_number') == 1]
    return parse_date(first[0]) if len(first) == 1 else None


class Store:
    """A UNIQUE season key and a committed claim protect the external write."""

    def __init__(self, path: Path):
        self.path = path
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS season (
                    tmdb_id INTEGER NOT NULL, season INTEGER NOT NULL,
                    state TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                    notified_to TEXT NOT NULL DEFAULT '',
                    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (tmdb_id, season)
                );
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS catalog (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    tmdb_id INTEGER NOT NULL UNIQUE, title TEXT NOT NULL,
                    first INTEGER NOT NULL, owned INTEGER NOT NULL,
                    owned_count INTEGER NOT NULL, active INTEGER NOT NULL, history INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS catalog_display (
                    tmdb_id INTEGER PRIMARY KEY, library TEXT NOT NULL DEFAULT '',
                    poster TEXT NOT NULL DEFAULT '', poster_checked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS catalog_scope_member (tmdb_id INTEGER PRIMARY KEY);
            ''')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(str(self.path), timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def get(self, key: tuple[int, int]):
        with self.db() as db:
            return db.execute('SELECT * FROM season WHERE tmdb_id=? AND season=?', key).fetchone()

    def queue(self, key: tuple[int, int], mode: str) -> None:
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO season (tmdb_id, season, state) VALUES (?, ?, ?)',
                       (*key, 'pending' if mode == 'confirm' else 'ready'))

    def transition(self, key: tuple[int, int], states: tuple[str, ...], state: str, note: str = '') -> bool:
        placeholders = ','.join('?' for _ in states)
        with self.db() as db:
            return db.execute(
                f'''UPDATE season SET state=?, note=?, updated=CURRENT_TIMESTAMP
                    WHERE tmdb_id=? AND season=? AND state IN ({placeholders})''',
                (state, note, *key, *states),
            ).rowcount == 1

    def mark_notified(self, key: tuple[int, int], target: str) -> None:
        with self.db() as db:
            db.execute("UPDATE season SET notified_to=? WHERE tmdb_id=? AND season=? AND state='pending'",
                       (target, *key))

    def records(self, limit: int = 100, *, scope: str | None = None):
        clause, params = self._scope_clause(scope)
        with self.db() as db:
            return db.execute('SELECT * FROM season WHERE 1=1' + clause + '''
                                 ORDER BY CASE state WHEN 'pending' THEN 0 WHEN 'writing' THEN 1
                                      WHEN 'approved' THEN 2 WHEN 'ready' THEN 2 ELSE 3 END, updated DESC, season DESC LIMIT ?''',
                              (*params, limit)).fetchall()

    def save_report(self, value: str, *, scope: str | None = None) -> None:
        self.save_meta('report' if scope is None else f'report:{scope}', value)

    def save_meta(self, key: str, value: str) -> None:
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)', (key, value))

    def report(self, *, scope: str | None = None) -> str:
        if scope is not None and self.meta('catalog_scope') != scope:
            return '此范围还没有执行巡检。'
        return self.meta('report' if scope is None else f'report:{scope}') or '还没有执行巡检。'

    def meta(self, key: str) -> str:
        with self.db() as db:
            row = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
            return row['value'] if row else ''

    def save_catalog(self, rows: list[tuple], *, display_rows=(), scope: str | None = None) -> None:
        with self.db() as db:
            # Preserve the original start season and insertion sequence. A later
            # addition to a library must not advance an existing show's baseline.
            db.executemany('''INSERT INTO catalog
                    (tmdb_id, title, first, owned, owned_count, active, history)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(tmdb_id) DO UPDATE SET
                       title=excluded.title,
                       owned_count=CASE
                           WHEN excluded.owned > 0 THEN excluded.owned_count
                           ELSE catalog.owned_count END,
                       owned=COALESCE(NULLIF(excluded.owned, 0), catalog.owned),
                       active=excluded.active,
                       history=MAX(catalog.history, excluded.history)
                    ''', rows)
            # The latest observed counts are for display only. They can go down
            # without moving the stored baseline or losing a candidate on a partial scan.
            db.executemany('''INSERT INTO catalog_display (tmdb_id, library, poster)
                    VALUES (?, ?, ?) ON CONFLICT(tmdb_id) DO UPDATE SET
                       library=COALESCE(NULLIF(excluded.library, ''), catalog_display.library),
                       poster=COALESCE(NULLIF(excluded.poster, ''), catalog_display.poster)
                    ''', display_rows)
            if scope is not None:
                # A strict local snapshot is replaced atomically, including an
                # empty scan. Old candidates and subscription history stay intact.
                db.execute('DELETE FROM catalog_scope_member')
                if scope:
                    db.executemany('INSERT INTO catalog_scope_member (tmdb_id) VALUES (?)',
                                   ((row[0],) for row in rows if row[3] > 0))
                db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('catalog_scope', ?)", (scope,))

    @staticmethod
    def _scope_clause(scope: str | None) -> tuple[str, tuple]:
        if scope is None:
            return '', ()
        return (''' AND tmdb_id IN (SELECT tmdb_id FROM catalog_scope_member)
                    AND EXISTS (SELECT 1 FROM meta WHERE key='catalog_scope' AND value=?)''', (scope,))

    def catalog(self, *, scope: str | None = None):
        clause, params = self._scope_clause(scope)
        with self.db() as db:
            return db.execute('SELECT * FROM catalog WHERE 1=1' + clause +
                              ' ORDER BY title COLLATE NOCASE, tmdb_id', params).fetchall()

    def repair_catalog_start_seasons(self, *, scope: str | None = None) -> int:
        # One-time correction for older catalogs. Later preview scans must not
        # move start seasons just because someone removed files after setup.
        key = 'library_start_v025' if scope is None else f'library_start_v025:{scope}'
        clause, params = self._scope_clause(scope)
        with self.db() as db:
            if not db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, '1')", (key,)).rowcount:
                return 0
            result = db.execute('UPDATE catalog SET first=owned + 1 WHERE owned > 0 AND first > owned + 1' +
                                clause, params)
            return result.rowcount

    def catalog_display(self):
        with self.db() as db:
            return {r['tmdb_id']: r for r in db.execute('SELECT * FROM catalog_display')}

    def has_catalog_show(self, tmdb_id: int, *, scope: str | None = None) -> bool:
        clause, params = self._scope_clause(scope)
        with self.db() as db:
            return db.execute('SELECT 1 FROM catalog WHERE tmdb_id=?' + clause,
                              (tmdb_id, *params)).fetchone() is not None

    def poster_entry(self, tmdb_id: int):
        with self.db() as db:
            return db.execute('SELECT poster, poster_checked FROM catalog_display WHERE tmdb_id=?',
                              (tmdb_id,)).fetchone()

    def save_poster(self, tmdb_id: int, poster: str, checked: int) -> None:
        self.save_posters([(tmdb_id, poster, checked)])

    def save_posters(self, rows) -> None:
        with self.db() as db:
            db.executemany('''INSERT INTO catalog_display (tmdb_id, poster, poster_checked)
                    VALUES (?, ?, ?) ON CONFLICT(tmdb_id) DO UPDATE SET
                       poster=COALESCE(NULLIF(catalog_display.poster, ''), excluded.poster),
                       poster_checked=excluded.poster_checked
                    ''', rows)

    def reset_legacy_poster_misses(self) -> None:
        with self.db() as db:
            if db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('poster_on_demand_v023', '1')").rowcount:
                db.execute("UPDATE catalog_display SET poster_checked=0 WHERE poster=''")


class Engine:
    def __init__(self, store: Store, seasons, episodes, subscribe, notify, *, max_add: int = 5, is_active=lambda: True):
        self.store = store
        self.seasons = seasons
        self.episodes = episodes
        self.subscribe = subscribe
        self.notify = notify
        self.max_add = max_add
        self.is_active = is_active

    def _premiere(self, watch: Watch, season: Season) -> date | None:
        # For seasons with no published episode count, wait for real episode metadata.
        if season.air_date and season.episode_count > 0:
            return season.air_date
        episodes = self.episodes(watch.tmdb_id, season.number)
        return first_episode_air_date(episodes) or (season.air_date if episodes else None)

    def _submit(self, watch: Watch, season: int) -> str:
        key = (watch.tmdb_id, season)
        if not self.is_active():
            return '插件已暂停'
        row = self.store.get(key)
        previous = row['state'] if row else ''
        if previous not in ('ready', 'approved') or not self.store.transition(key, (previous,), 'writing'):
            return '已被处理，未重复创建'
        try:
            sub_id, message = self.subscribe(watch, season)
        except Exception as error:
            note = f'提交结果未知（{type(error).__name__}），请在 MoviePilot 查看订阅和历史；不会自动重试'
            self.store.transition(key, ('writing',), 'writing', note)
            return note
        if type(sub_id) is int and sub_id > 0:
            note = f'订阅 #{sub_id}' + ('（原已存在）' if '已存在' in str(message) else '')
            self.store.transition(key, ('writing',), 'subscribed', note)
            return note
        note = str(message or '宿主未返回订阅 ID')[:300]
        self.store.transition(key, ('writing',), previous, note)
        return f'未建单，下轮重试：{note}'

    def scan(self, watches: dict[int, Watch], today: date, *, preview: bool, default_mode: str, recipient: str = '') -> list[str]:
        output = []
        attempted = 0
        for watch in watches.values():
            if not self.is_active():
                break
            try:
                raw = self.seasons(watch.tmdb_id)
                if not raw:
                    output.append(f'{watch.title}：TMDB 未返回季资料（ID 或连接待检查）')
                    continue
                candidates = eligible_seasons(watch, raw)
            except Exception as error:
                output.append(f'{watch.title}：读取季资料失败（{type(error).__name__}）')
                continue
            if not candidates:
                output.append(f'{watch.title}：暂无 S{watch.first_season:02d} 或后续季')
            for season in candidates:
                if not self.is_active():
                    break
                key = (watch.tmdb_id, season.number)
                label = f'{watch.title} S{season.number:02d}'
                row = self.store.get(key)
                state = row['state'] if row else None
                if state in ('subscribed', 'skipped', 'writing'):
                    output.append(f'{label}：' + {'subscribed': '已处理', 'skipped': '已跳过', 'writing': '提交结果待人工核对'}[state])
                    continue
                # A future date is sufficient to defer; avoid unnecessary episode lookups.
                premiere = season.air_date
                if not premiere or premiere <= today:
                    try:
                        premiere = self._premiere(watch, season)
                    except Exception as error:
                        output.append(f'{label}：读取首集失败（{type(error).__name__}）')
                        continue
                if premiere is None:
                    output.append(f'{label}：待排期或缺少首集资料')
                elif premiere > today:
                    output.append(f'{label}：待开播（{premiere.isoformat()}）')
                elif preview:
                    output.append(f'{label}：可以追订，预览未建单（{premiere.isoformat()}）')
                else:
                    mode = default_mode if watch.mode == 'default' else watch.mode
                    self.store.queue(key, mode)
                    if mode == 'confirm':
                        self.store.transition(key, ('ready',), 'pending')
                    elif mode == 'auto':
                        self.store.transition(key, ('pending',), 'ready')
                    row = self.store.get(key)
                    if row['state'] == 'pending':
                        output.append(f'{label}：待确认（编号 {key[0]}:{key[1]}）')
                        if recipient and row['notified_to'] != recipient:
                            try:
                                self.notify(watch, season.number, premiere)
                                self.store.mark_notified(key, recipient)
                            except Exception as error:
                                output.append(f'{label}：通知提交失败（{type(error).__name__}）')
                    elif row['state'] in ('ready', 'approved'):
                        if attempted >= self.max_add:
                            output.append(f'{label}：本轮达到建单上限，下轮继续')
                        else:
                            attempted += 1
                            output.append(f'{label}：{self._submit(watch, season.number)}')
        return output

    def decide(self, watches: dict[int, Watch], today: date, action: str, key: tuple[int, int], *, preview: bool) -> str:
        if preview or not self.is_active():
            return '预览模式或插件暂停，未修改订阅。'
        watch = watches.get(key[0])
        if not watch or key[1] < watch.first_season:
            return '这季不在当前追剧名单范围内。'
        row = self.store.get(key)
        if not row or row['state'] != 'pending':
            return '没有对应的待确认记录，未重复操作。'
        if action == 'skip':
            return '已跳过本季，后续季仍会检查。' if self.store.transition(key, ('pending',), 'skipped') else '该季已被处理。'
        if action != 'approve':
            return '未知操作。'
        try:
            current = next((x for x in eligible_seasons(watch, self.seasons(watch.tmdb_id)) if x.number == key[1]), None)
            premiere = self._premiere(watch, current) if current else None
        except Exception:
            return '暂时无法重新核对 TMDB，仍待确认。'
        if premiere is None or premiere > today:
            return '这一季的播出资料尚未就绪，仍待确认。'
        if not self.store.transition(key, ('pending',), 'approved'):
            return '该季已被处理。'
        return self._submit(watch, key[1])
