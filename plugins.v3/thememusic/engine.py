from __future__ import annotations

import re
import threading
from datetime import datetime
from time import time
from zoneinfo import ZoneInfo

from .download import download, runtime_status
from .library import check_directory, delete_themes, existing_poster, existing_theme, scan_library, scope_key, youtube_url
from .provider import lookup
from .store import Store

POSTER_PATH_RE = re.compile(
    r'(?:https://(?:image\.tmdb\.org|media\.themoviedb\.org)/t/p/[A-Za-z0-9]+)?'
    r'(/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp))'
)


def _host_poster(kind, tmdb_id):
    try:
        from app.chain.media import MediaChain
        from app.schemas.types import MediaSource, MediaType

        mtype = MediaType.TV if kind == 'tv' else MediaType.MOVIE
        media = MediaChain().recognize_media(
            mtype=mtype, media_source=MediaSource.TMDB, media_id=str(tmdb_id), cache=True,
        )
        raw = media.get('poster_path') if isinstance(media, dict) else getattr(media, 'poster_path', None)
        match = POSTER_PATH_RE.fullmatch(str(raw or '').strip())
        return match.group(1) if match else ''
    except Exception:
        return ''


class Engine:
    def __init__(self, data_dir, roots, config, guard=None):
        self.store = Store(data_dir / 'themes.sqlite3')
        self.roots, self.config = roots, dict(config)
        self.scope = scope_key(roots)
        self.stop = threading.Event()
        self.lock = guard if guard is not None else threading.Lock()
        self.worker = None
        self.progress = {'busy': False, 'message': '', 'done': 0, 'total': 0}

    def close(self):
        self.stop.set()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=3)

    def start(self, ident=None, auto=False):
        if self.stop.is_set():
            raise ValueError('配置已变更，请刷新页面')
        if not self.roots:
            raise ValueError('请先设置电影或电视剧的容器内目录')
        if ident:
            self._row(ident)
            if self.config['preview']:
                raise ValueError('预览模式不下载，请在设置中关闭预览后再试')
        if not self.lock.acquire(blocking=False):
            raise ValueError('已有任务运行中，请等它完成')
        self.progress = {'busy': True, 'message': '准备中', 'done': 0, 'total': 0}
        self.worker = threading.Thread(target=self._work, args=(ident, auto), daemon=True, name='ThemeMusic')
        try:
            self.worker.start()
        except Exception:
            self.progress['busy'] = False
            self.lock.release()
            raise

    def _work(self, ident, auto):
        try:
            if ident:
                self._download(ident)
            else:
                self.scan(auto)
            self.progress['message'] = '任务完成，请查看每部影视的状态'
        except InterruptedError:
            self.progress['message'] = '任务已停止'
        except Exception as e:
            self.progress['message'] = f'任务未完成：{e}'
        finally:
            self.progress['busy'] = False
            self.store.meta('report:' + self.scope, dict(self.progress, finished_at=datetime.now(ZoneInfo('Asia/Shanghai')).isoformat()))
            self.lock.release()

    def _row(self, ident):
        if self.stop.is_set():
            raise ValueError('配置已变更，请刷新页面')
        row = self.store.get(ident, self.scope)
        if not row:
            raise ValueError('影视已不在当前扫描范围，请刷新列表')
        check_directory(row['path'], self.roots, row['kind'])
        return row

    def select(self, ident, url=None, ignored=None):
        if not self.lock.acquire(blocking=False):
            raise ValueError('任务运行中，完成后再修改选择')
        try:
            row = self._row(ident)
            values = {}
            if url is not None:
                values.update(manual_url=youtube_url(url) if url.strip() else '', retry_at=0,
                              state='matched' if url.strip() or row['url'] else 'new', note='已保存音乐选择；不会立即下载')
            if ignored is not None:
                if type(ignored) is not bool:
                    raise ValueError('忽略状态必须是布尔值')
                values['ignored'] = int(ignored)
            if values:
                self.store.update(ident, **values)
        finally:
            self.lock.release()

    def delete_theme(self, ident):
        if self.config['preview']:
            raise ValueError('预览模式不删除本地音乐，请在设置中关闭预览后再试')
        if not self.lock.acquire(blocking=False):
            raise ValueError('任务运行中，完成后再删除本地音乐')
        try:
            row = self._row(ident)
            removed = delete_themes(row['path'], self.roots, row['kind'])
            next_state = 'matched' if (row['manual_url'] or row['url']) else 'new'
            note = '已删除本地主题音乐，可重新匹配或下载' if removed else '本地已无主题音乐文件'
            self.store.update(ident, has_file=0, retry_at=0, state=next_state, note=note)
            return removed
        finally:
            self.lock.release()

    def scan(self, auto=False):
        self.progress['message'] = '扫描指定目录'
        rows, warnings = scan_library(self.roots, active=lambda: not self.stop.is_set())
        if self.stop.is_set():
            raise InterruptedError()
        self.store.replace_catalog(self.scope, rows)
        self.store.meta('warnings:' + self.scope, {'total': len(warnings), 'items': warnings[:40]})
        rows = self.store.rows(self.scope)
        self.progress['total'] = len(rows)
        attempts = 0
        can_auto = auto and self.config['auto_download'] and not self.config['preview'] and runtime_status()['ready']
        for i, row in enumerate(rows):
            if self.stop.is_set():
                raise InterruptedError()
            self.progress.update(done=i, message='匹配：' + row['title'])
            if row['ignored']:
                continue
            if not row['manual_url']:
                key = f'{row["kind"]}:{row["tmdb_id"]}'
                result = self.store.cached(key)
                if result is None:
                    if self.stop.wait(.3):
                        raise InterruptedError()
                    try:
                        proxy = self.config.get('proxy') or ''
                        result = lookup(row['kind'], row['tmdb_id'], proxy=proxy) if proxy else lookup(row['kind'], row['tmdb_id'])
                    except Exception as e:
                        result = {'url': '', 'poster': '', 'state': 'error', 'note': str(e)}
                    self.store.cache(key, result, 900 if result['state'] == 'error' else 86400)
                poster = result['poster'] or row['poster']
                if not poster and not existing_poster(row['path']):
                    poster = _host_poster(row['kind'], row['tmdb_id'])
                values = dict(url=result['url'], poster=poster)
                # Preserve existing/downloaded status for items that already have local music,
                # and never hide a cooling-down download error during a metadata refresh.
                if not row['has_file'] and not (row['state'] == 'error' and row['retry_at'] > time() and result['url']):
                    values.update(state=result['state'], note=result['note'])
                self.store.update(row['id'], **values)
            if row['has_file']:
                continue
            current = self.store.get(row['id'], self.scope)
            if can_auto and not current['has_file'] and attempts < self.config['max_downloads'] and current['retry_at'] <= time() and (current['url'] or current['manual_url']):
                attempts += 1
                self._download(row['id'])
                if self.stop.wait(5):
                    raise InterruptedError()
        self.progress['done'] = len(rows)

    def _download(self, ident):
        row = self._row(ident)
        if self.config['preview']:
            raise ValueError('预览模式不下载')
        if row['ignored']:
            raise ValueError('这部影视已忽略，请先恢复')
        if existing_theme(row['path'], row['kind']):
            self.store.update(ident, has_file=1, note='已有主题音乐，未覆盖')
            return
        if not (row['manual_url'] or row['url']):
            raise ValueError('尚无音乐链接，请先匹配或手动指定')
        self.progress['message'] = '下载：' + row['title']
        self.store.update(ident, state='downloading', note='正在下载并校验')
        try:
            written = download(row, self.roots, self.config, self.stop)
            self.store.update(ident, has_file=1, state='downloaded', retry_at=0,
                              note='已保存 theme.mp3' if written else '已有主题音乐，未覆盖')
        except InterruptedError:
            self.store.update(ident, state='error', note='任务已停止，下次可手动重试')
            raise
        except Exception as e:
            self.store.update(ident, state='error', retry_at=time()+21600, note=str(e))

    def listing(self, page=1, search='', status='all', kind='all'):
        rows = self.store.rows(self.scope)
        stats = {'total': len(rows), 'movie': 0, 'tv': 0, 'existing': 0, 'downloaded': 0, 'matched': 0, 'missing': 0, 'error': 0, 'ignored': 0, 'new': 0, 'downloading': 0}
        for r in rows:
            if r['kind'] in ('movie', 'tv'):
                stats[r['kind']] += 1
            r['display_state'] = (
                'ignored' if r['ignored']
                else 'downloaded' if r['has_file'] and r['state'] == 'downloaded'
                else 'existing' if r['has_file']
                else 'matched' if r['manual_url'] and r['state'] not in ('error', 'downloading')
                else r['state']
            )
            stats[r['display_state']] = stats.get(r['display_state'], 0) + 1
            r['source'] = '手动选择' if r['manual_url'] else 'ThemerrDB'
            r['play_url'] = r['manual_url'] or r['url']
        kind = kind if kind in ('movie', 'tv') else 'all'
        wanted = [r for r in rows if (not search or search.casefold() in (r['title']+' '+r['year']+' '+str(r['tmdb_id'])).casefold())
                  and (status == 'all' or status == r['display_state'])
                  and (kind == 'all' or kind == r['kind'])]
        pages = max(1, (len(wanted)+11)//12)
        page = max(1, min(int(page), pages))
        page_items = wanted[(page-1)*12:page*12]
        for r in page_items:
            try:
                r['has_local_poster'] = bool(existing_poster(r['path']))
            except OSError:
                r['has_local_poster'] = False
        return {'items': page_items, 'total': len(wanted), 'page': page, 'pages': pages,
                'stats': stats, 'progress': dict(self.progress), 'preview': self.config['preview'],
                'runtime': runtime_status(), 'report': self.store.meta('report:'+self.scope),
                'warnings': self.store.meta('warnings:'+self.scope) or {'total': 0, 'items': []}}
