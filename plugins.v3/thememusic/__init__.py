"""MoviePilot V3 theme music plugin. Author: qqqleonardo."""
from pathlib import Path
from threading import Lock, Timer
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from fastapi import Body, Depends, HTTPException
from fastapi.responses import FileResponse

try:
    from app.sdk.plugin import _PluginBase
except ImportError:
    from app.plugins import _PluginBase
try:
    from app.api.dependencies.auth import get_current_active_superuser
except ImportError:
    from app.api.deps import get_current_active_superuser
try:
    from app.sdk.events import eventmanager
except ImportError:
    try:
        from app.core.event import eventmanager
    except ImportError:
        eventmanager = None
try:
    from app.schemas.types import EventType
except ImportError:
    EventType = None

from .engine import Engine
from .library import MAX_POSTER, existing_poster, existing_theme, roots_from_config

DEFAULTS = {'enabled': False, 'watch_transfer': True, 'preview': True, 'auto_download': False, 'movie_paths': '',
            'tv_paths': '', 'tv_theme_location': 'root', 'cron': '0 */6 * * *', 'max_downloads': 3,
            'cookies_file': '', 'proxy': ''}


def _on_transfer_complete(func):
    if eventmanager is not None and EventType is not None and hasattr(EventType, 'TransferComplete'):
        return eventmanager.register(EventType.TransferComplete)(func)
    return func


def _attr(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def _extract_target_path(event):
    data = getattr(event, 'event_data', None)
    if data is None and isinstance(event, dict):
        data = event
    if not isinstance(data, dict):
        return ''
    info = data.get('transferinfo')
    for candidate in (
        _attr(_attr(info, 'target_diritem'), 'path') if info is not None else None,
        _attr(_attr(info, 'target_item'), 'path') if info is not None else None,
        _attr(info, 'target_path') if info is not None else None,
        data.get('target_path'),
        data.get('path'),
    ):
        if isinstance(candidate, (str, Path)) and str(candidate).strip():
            return str(candidate).strip()
    return ''


def _path_in_roots(raw_path, roots):
    try:
        target = Path(raw_path)
        candidates = [target]
        if target.exists():
            candidates.append(target.resolve())
    except OSError:
        return False
    for _, root in roots:
        for cand in candidates:
            if cand == root or root in cand.parents:
                return True
    return False


class ThemeMusic(_PluginBase):
    plugin_name = '影视主题音乐'
    plugin_desc = '按 TMDB ID 匹配 ThemerrDB 标志性配乐，试听、手动指定及下载到媒体目录。'
    plugin_icon = ''
    plugin_version = '0.1.5'
    plugin_author = 'qqqleonardo'
    author_url = 'https://github.com/qqqleonardo'
    plugin_config_prefix = 'thememusic_'
    plugin_order = 41
    auth_level = 1
    _engine = None
    _guard = Lock()
    _event_lock = Lock()
    _transfer_timer = None
    _transfer_delay = 30.0
    _transfer_max_retries = 5

    def init_plugin(self, config=None):
        self.stop_service()
        self._config = {k: (config or {}).get(k, v) for k, v in DEFAULTS.items()}
        self._error = ''
        self._trigger = None
        self._engine = None
        try:
            for k in ('enabled', 'auto_download'):
                self._config[k] = self._config[k] is True
            for k in ('preview', 'watch_transfer'):
                self._config[k] = self._config[k] is not False
            self._config['max_downloads'] = int(self._config['max_downloads'])
            if not 1 <= self._config['max_downloads'] <= 20:
                raise ValueError('每轮下载数必须在 1–20 之间')
            self._trigger = CronTrigger.from_crontab(str(self._config['cron']), timezone=ZoneInfo('Asia/Shanghai'))
            proxy = str(self._config['proxy'] or '').strip()
            if proxy and (urlsplit(proxy).scheme not in ('http','https','socks5','socks5h') or not urlsplit(proxy).hostname):
                raise ValueError('代理地址格式无效，只支持 HTTP/HTTPS/SOCKS5')
            self._config['proxy'] = proxy
            tv_loc = str(self._config.get('tv_theme_location') or 'root').strip()
            if tv_loc not in ('root', 'season'):
                raise ValueError('电视剧保存位置只能是 root 或 season')
            self._config['tv_theme_location'] = tv_loc
            roots = roots_from_config(self._config)
            self._engine = Engine(self.get_data_path(), roots, self._config, self._guard)
        except (ValueError, OSError, TypeError) as e:
            self._error = str(e)

    def _cancel_transfer_timer(self):
        with self._event_lock:
            timer = self._transfer_timer
            self._transfer_timer = None
        if timer is not None:
            timer.cancel()

    def stop_service(self):
        self._cancel_transfer_timer()
        if self._engine:
            self._engine.close()

    def get_state(self):
        return bool(self._engine and not self._engine.stop.is_set() and self._config['enabled'])

    def get_service(self):
        if not self.get_state() or not self._engine.roots:
            return []
        return [{'id': 'ThemeMusicScan', 'name': '影视主题音乐 · 匹配与补充',
                 'trigger': self._trigger, 'func': self.scheduled_scan, 'kwargs': {}}]

    def scheduled_scan(self):
        if self.get_state():
            try:
                self._engine.start(auto=True)
            except ValueError:
                pass  # An existing job owns the only worker; don't queue duplicates.

    def _schedule_transfer_scan(self, engine, retries_left):
        def fire():
            with self._event_lock:
                self._transfer_timer = None
            if not self.get_state() or not self._config.get('watch_transfer') or self._engine is not engine:
                return
            try:
                engine.start(auto=True)
            except ValueError:
                if retries_left > 0 and engine.progress.get('busy'):
                    self._schedule_transfer_scan(engine, retries_left - 1)

        with self._event_lock:
            if self._transfer_timer is not None:
                self._transfer_timer.cancel()
            timer = Timer(self._transfer_delay, fire)
            timer.daemon = True
            self._transfer_timer = timer
            timer.start()

    @_on_transfer_complete
    def on_transfer_complete(self, event):
        if not self.get_state() or not self._config.get('watch_transfer') or not self._engine.roots:
            return
        target = _extract_target_path(event)
        if target and not _path_in_roots(target, self._engine.roots):
            return
        self._schedule_transfer_scan(self._engine, self._transfer_max_retries)

    def get_render_mode(self):
        return ('vue', 'dist/assets') if (Path(__file__).parent/'dist/assets/remoteEntry.js').is_file() else ('vuetify', None)

    def get_form(self):
        fields = []
        for key, label, component in [
            ('enabled','定时检查','VSwitch'),('watch_transfer','入库自动匹配','VSwitch'),
            ('preview','预览模式','VSwitch'),('auto_download','自动下载已匹配音乐','VSwitch'),
            ('movie_paths','电影目录（容器内路径，每行一个）','VTextarea'),
            ('tv_paths','电视剧目录（容器内路径，每行一个）','VTextarea'),
            ('tv_theme_location','电视剧音乐保存位置（root 或 season）','VTextField'),
            ('cron','计划（Asia/Shanghai）','VTextField'),
            ('max_downloads','每轮最多下载数','VTextField'),
            ('cookies_file','Cookies 文件路径（可选，不要粘贴内容）','VTextField'),
            ('proxy','下载代理地址（可选）','VTextField')]:
            fields.append({'component': component, 'props': {'model': key, 'label': label, **({'rows': 4} if component == 'VTextarea' else {})}})
        return fields, dict(DEFAULTS)

    def get_page(self):
        message = self._error or '请保留插件 dist/assets 文件，以使用海报列表和下载操作。'
        return [{'component': 'p', 'text': message}]

    def get_api(self):
        def require_engine():
            if self._error or not self._engine:
                raise HTTPException(400, self._error or '插件尚未初始化')
            return self._engine

        def state(page: int = 1, search: str = '', status: str = 'all', kind: str = 'all'):
            return require_engine().listing(page, search[:200], status, kind)

        def settings():
            return {'config': dict(self._config), 'error': self._error}

        def scan():
            try:
                # The UI refresh is always read-only, regardless of auto_download.
                require_engine().start(auto=False)
            except ValueError as e:
                raise HTTPException(409, str(e))
            return {'accepted': True}

        def action(body: dict = Body(...)):
            engine = require_engine()
            ident = body.get('id')
            if not isinstance(ident, str) or len(ident) != 24:
                raise HTTPException(400, '无效影视 ID')
            try:
                if body.get('action') == 'download':
                    engine.start(ident=ident)
                elif body.get('action') == 'ignore':
                    if type(body.get('ignored')) is not bool:
                        raise ValueError('忽略状态必须是布尔值')
                    engine.select(ident, ignored=body.get('ignored'))
                elif body.get('action') == 'source':
                    url = body.get('url')
                    if not isinstance(url, str) or len(url) > 2048:
                        raise ValueError('音乐链接无效')
                    engine.select(ident, url=url)
                elif body.get('action') == 'delete':
                    engine.delete_theme(ident)
                else:
                    raise ValueError('未知操作')
            except ValueError as e:
                raise HTTPException(400, str(e))
            return {'accepted': True}

        def audio(ident: str):
            try:
                row = require_engine()._row(ident)
                path = existing_theme(row['path'], row['kind'])
                if not path or path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 50*1024*1024:
                    raise ValueError('没有可试听的本地音频，或文件超过 50MB')
                return FileResponse(path, headers={'Cache-Control': 'private, no-store'})
            except ValueError as e:
                raise HTTPException(404, str(e))

        def poster_file(ident: str):
            try:
                row = require_engine()._row(ident)
                path = existing_poster(row['path'])
                if not path or path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_POSTER:
                    raise ValueError('没有可用的本地海报')
                return FileResponse(path, headers={'Cache-Control': 'private, max-age=300'})
            except ValueError as e:
                raise HTTPException(404, str(e))

        return [{'path': path, 'endpoint': endpoint, 'methods': methods, 'auth': 'bear',
                 'dependencies': [Depends(get_current_active_superuser)], 'summary': label}
                for path, endpoint, methods, label in [
                    ('/state', state, ['GET'], '主题音乐列表'),
                    ('/settings', settings, ['GET'], '主题音乐设置'),
                    ('/scan', scan, ['POST'], '只扫描与匹配，不下载'),
                    ('/action', action, ['POST'], '音乐选择与下载'),
                    ('/audio/{ident}', audio, ['GET'], '试听本地音频'),
                    ('/poster/{ident}', poster_file, ['GET'], '本地海报图片'),
                ]]
