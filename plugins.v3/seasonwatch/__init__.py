"""MoviePilot V3 integration for the SeasonWatch plugin."""
from __future__ import annotations

import re
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import time
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from app.chain.subscribe import SubscribeChain
from app.chain.tmdb import TmdbChain
from app.schemas.types import EventType, MediaSource, MediaType, MessageType, NotificationChannel

try:
    from app.sdk.plugin import _PluginBase
except ImportError:
    from app.plugins import _PluginBase
try:
    from app.sdk.events import eventmanager
except ImportError:
    from app.core.event import eventmanager
try:
    from app.sdk.logging import logger
except ImportError:
    from app.log import logger

from .core import Engine, Store, _field, parse_watchlist
from .catalog import Inventory, positive, poster_path, season_poster, watch_selection
from .sources import load_library_paths, read_local_library, read_media_servers, read_subscriptions


DEFAULT_TIMEZONE = 'Asia/Shanghai'

DEFAULTS = {
    'enabled': False,
    'watchlist': '',
    'preview': True,
    'default_mode': 'auto',
    'cron': '0 */6 * * *',
    'timezone': DEFAULT_TIMEZONE,
    'max_add': 3,
    'wechat_userid': '',
    'wechat_source': '',
    'catalog_enabled': False,
    'catalog_approved': 0,
    'catalog_auto_new': False,
    'catalog_subscriptions': False,
    'catalog_paths': '',
    'catalog_page': 1,
}

CARDS_PER_PAGE = 12
POSTER_RETRY_SECONDS = 6 * 3600
POSTER_ERROR_RETRY_SECONDS = 60

STATUS = {
    'pending': '待确认', 'ready': '等待创建订阅', 'approved': '已同意，等待创建订阅',
    'writing': '提交结果待核对', 'skipped': '已跳过', 'subscribed': '已处理',
}


class SeasonWatch(_PluginBase):
    plugin_name = '剧集新季追订'
    plugin_desc = '按 TMDB 巡检整剧名单，开播时自动按季追订，或通过企业微信文字确认。'
    plugin_icon = ''
    plugin_version = '0.2.11'
    plugin_author = 'qqqleonardo'
    author_url = 'https://github.com/qqqleonardo'
    plugin_config_prefix = 'seasonwatch_'
    plugin_order = 40
    auth_level = 1

    _scan_lock = Lock()
    _poster_slots = BoundedSemaphore(3)
    _poster_locks = tuple(Lock() for _ in range(64))
    _enabled = False
    _error = ''
    _store = None
    _engine = None
    _scan_posters = None

    def init_plugin(self, config=None):
        self.stop_service()
        self._config = {**DEFAULTS, **(config or {})}
        # A malformed or partial configuration must never opt in to a live write.
        self._config['enabled'] = self._config['enabled'] is True
        self._config['preview'] = self._config['preview'] is not False
        self._error = ''
        self._watches = {}
        self._manual_watches = {}
        self._catalog_paths = []
        raw_catalog_paths = str(self._config['catalog_paths'] or '')
        self._catalog_scope = 'invalid' if raw_catalog_paths.strip() else None
        self._store = None
        self._engine = None
        try:
            self._store = Store(self.get_data_path() / 'seasonwatch.sqlite3')
            self._store.reset_legacy_poster_misses()
            self._catalog_paths = load_library_paths(raw_catalog_paths)
            path_set = '\n'.join(sorted(str(path) for path in self._catalog_paths))
            self._catalog_scope = 'local:' + sha256(path_set.encode()).hexdigest() if path_set else None
            self._manual_watches = parse_watchlist(str(self._config['watchlist'] or ''))
            tz_name = str(self._config['timezone'] or '').strip()
            if not tz_name or tz_name.casefold() == DEFAULT_TIMEZONE.casefold():
                tz_name = DEFAULT_TIMEZONE
            self._timezone = ZoneInfo(tz_name)
            self._trigger = CronTrigger.from_crontab(str(self._config['cron']).strip(), timezone=self._timezone)
            default_mode = self._config['default_mode']
            if default_mode not in ('auto', 'confirm'):
                raise ValueError('默认模式只能是 auto 或 confirm')
            max_add = int(self._config['max_add'])
            if not 1 <= max_add <= 20:
                raise ValueError('每次最多建订阅数必须在 1–20 之间')
            self._recipient = str(self._config['wechat_userid'] or '').strip()
            self._source = str(self._config['wechat_source'] or '').strip()
            if self._recipient and not re.fullmatch(r'[A-Za-z0-9_.@-]{1,128}', self._recipient):
                raise ValueError('企业微信成员 UserID 只能填一位成员，不能填 @all 或多人列表')
            if self._recipient.lower() == '@all':
                raise ValueError('不能使用 @all，请填写一个企业微信成员 UserID')
            self._watches = self._current_watches()
            if self._config['enabled'] and not self._config['preview'] and not self._recipient:
                catalog_confirm = (self._config['catalog_enabled'] is True and
                                   positive(self._config['catalog_approved'], 12) and default_mode == 'confirm')
                if catalog_confirm or any(w.mode == 'confirm' or (w.mode == 'default' and default_mode == 'confirm') for w in self._watches.values()):
                    raise ValueError('使用确认模式时，请先填写企业微信成员 UserID，或继续使用预览模式')
            self._enabled = bool(self._config['enabled'])
            active_config = self._config
            self._engine = Engine(
                self._store,
                self._lookup_seasons,
                lambda tmdb_id, season: TmdbChain().tmdb_episodes(tmdbid=tmdb_id, season=season),
                self._subscribe,
                self._notify,
                max_add=max_add,
                is_active=lambda: self._enabled and self._config is active_config,
            )
        except Exception as error:
            self._enabled = False
            self._error = f'{type(error).__name__}: {error}'
            logger.error('剧集新季追订未启动：{}', self._error)

    def get_state(self):
        return self._enabled

    def stop_service(self):
        self._enabled = False

    def get_api(self):
        try:
            from app.adapters.web.security.access import verify_resource_token
            from fastapi import Depends, HTTPException, Response
            from fastapi.responses import RedirectResponse
        except ImportError:
            # Older hosts without resource-cookie auth must not expose an
            # unauthenticated image route. Existing stored posters still work.
            return []

        def poster_resource(tmdb_id: int, proxy: bool = False, principal=Depends(verify_resource_token)):
            if getattr(principal, 'super_user', None) is not True:
                raise HTTPException(status_code=403, detail='管理员权限不足')
            result = self._poster_for_request(tmdb_id)
            if not result:
                return Response(status_code=404, headers={'Cache-Control': 'private, no-store'})
            # Both destinations are constructed from an allowlisted TMDB path,
            # not from a caller-supplied URL.
            target = self._poster_proxy_url(result) if proxy else self._poster_direct_url(result)
            return RedirectResponse(target, status_code=307,
                                    headers={'Cache-Control': 'private, no-store'})

        return [{
            'path': '/posters/{tmdb_id}', 'endpoint': poster_resource, 'methods': ['GET'],
            # Skip the host's API-key default. The handler instead requires a
            # verified MoviePilot resource cookie and a superuser.
            'allow_anonymous': True, 'include_in_schema': False, 'summary': '追订卡片海报',
        }]

    def get_service(self):
        if not self._enabled or not (self._watches or self._config['catalog_enabled'] is True):
            return []
        return [{
            'id': 'SeasonWatchScan', 'name': '剧集新季追订 · 扫描 TMDB',
            'trigger': self._trigger, 'func': self.scan, 'kwargs': {},
        }]

    def _catalog_rows(self):
        return self._store.catalog(scope=self._catalog_scope)

    def _scoped_manual_watches(self, rows):
        if self._catalog_scope is None:
            return self._manual_watches
        ids = {row['tmdb_id'] for row in rows}
        return {tmdb_id: watch for tmdb_id, watch in self._manual_watches.items() if tmdb_id in ids}

    def _current_watches(self):
        rows = self._catalog_rows()
        return watch_selection(self._scoped_manual_watches(rows), rows, self._config)

    def _refresh_catalog(self):
        if self._config['catalog_enabled'] is not True or not self._enabled:
            return
        # Do not enumerate a large library on every 1-minute preview scan.
        active_config, scope, paths = self._config, self._catalog_scope, self._catalog_paths
        signature = f'library-v026:{scope or "automatic"}'
        config_changed = signature != self._store.meta('catalog_signature')
        last = self._store.meta('catalog_refreshed') or '0'
        last_attempt = self._store.meta('catalog_attempted') or '0'
        now = int(time())
        if not config_changed and (now - int(last) < 86400 or now - int(last_attempt) < 900):
            return
        if config_changed:
            # If a scan is interrupted, the old scope's success timestamp must
            # not cause requests for the new scope to wait an entire day.
            self._store.save_meta('catalog_refreshed', '0')
        self._store.save_meta('catalog_attempted', str(now))
        self._store.save_meta('catalog_signature', signature)
        inventory = Inventory()
        active = lambda: self._enabled and self._config is active_config
        if scope is not None:
            read_local_library(inventory, paths, active=active)
        else:
            try:
                read_media_servers(inventory, active=active)
            except Exception as error:
                inventory.issues.add(f'媒体服务器接口不可用（{type(error).__name__}）')
        if not active():
            return
        if scope is not None:
            # Existing subscriptions can annotate matching shows but must not
            # introduce candidates outside the confirmed local directories.
            read_subscriptions(inventory, only_ids=set(inventory.shows))
        else:
            read_subscriptions(inventory)
        if not active():
            return
        rows = inventory.rows()
        self._store.save_catalog(rows, display_rows=inventory.display_rows(), scope=scope or '')
        self._store.save_meta('catalog_refreshed', str(now) if any(row[3] for row in rows) else '0')
        self._store.save_meta(
            'catalog_report',
            ('扫描范围：仅指定本地目录\n' if scope is not None else '')
            + f'本次找到 {sum(bool(row[3]) for row in rows)} 部库内剧集，'
            + (f'{sum(not row[3] for row in rows)} 部仅在订阅或历史；' if scope is None else '')
            + f'{len(inventory.issues)} 条提示。'
            + ('\n' + '\n'.join(sorted(inventory.issues)[:24]) if inventory.issues else ''),
        )

    def _lookup_seasons(self, tmdb_id):
        seasons = TmdbChain().tmdb_seasons(tmdbid=tmdb_id)
        if self._scan_posters is not None and isinstance(seasons, (list, tuple)):
            try:
                if image := season_poster(seasons):
                    self._scan_posters[tmdb_id] = image
            except Exception:
                pass  # Artwork should never affect subscription decisions.
        return seasons

    @staticmethod
    def _lookup_poster(tmdb_id):
        # Use MoviePilot's TMDB identity lookup so its metadata configuration and
        # cache are reused. Only public TMDB image paths are accepted.
        media = None
        try:
            from app.chain.media import MediaChain
            media = MediaChain().recognize_media(
                mtype=MediaType.TV, media_source=MediaSource.TMDB, media_id=str(tmdb_id), cache=True,
            )
            if image := poster_path(_field(media, 'poster_path')):
                return image
        except Exception:
            pass
        seasons = TmdbChain().tmdb_seasons(tmdbid=tmdb_id)
        if not media and not seasons:
            raise RuntimeError('No metadata returned')
        return season_poster(seasons)

    def _poster_for_request(self, tmdb_id):
        store = self._store
        if not store or not positive(tmdb_id, 12):
            return ''
        scope = self._catalog_scope
        if not store.has_catalog_show(tmdb_id, scope=scope) and (
                scope is not None or tmdb_id not in self._manual_watches):
            return ''

        def cached():
            row = store.poster_entry(tmdb_id)
            path = poster_path(row['poster']) if row else ''
            if path:
                return True, path
            return bool(row and time() - row['poster_checked'] < POSTER_RETRY_SECONDS), ''

        hit, path = cached()
        if hit:
            return path
        # Deduplicate concurrent requests for a card then limit metadata I/O
        # across cards. Requests for cached posters never wait on these locks.
        lock = self._poster_locks[tmdb_id % len(self._poster_locks)]
        if not lock.acquire(timeout=20):
            return ''
        try:
            hit, path = cached()
            if hit:
                return path
            if not self._poster_slots.acquire(timeout=20):
                return ''
            try:
                try:
                    path = poster_path(self._lookup_poster(tmdb_id))
                except Exception:
                    # A temporary failure shouldn't make a card blank for hours.
                    store.save_poster(tmdb_id, '', int(time()) - POSTER_RETRY_SECONDS + POSTER_ERROR_RETRY_SECONDS)
                    return ''
                store.save_poster(tmdb_id, path, int(time()))
                return poster_path(store.poster_entry(tmdb_id)['poster'])
            finally:
                self._poster_slots.release()
        finally:
            lock.release()

    @staticmethod
    def _subscribe(watch, season):
        # Explicit TMDB identity is authoritative. The label is only for display/logs.
        return SubscribeChain().add(
            title=watch.title, year='', mtype=MediaType.TV,
            season=season, media_source=MediaSource.TMDB, media_id=str(watch.tmdb_id),
            exist_ok=True, message=False, username='SeasonWatch',
        )

    def scan(self):
        if not self._enabled or self._engine is None:
            return '插件未启用。'
        if not self._scan_lock.acquire(blocking=False):
            return '已有巡检或确认正在执行，请稍后再试。'
        try:
            active_config = self._config
            self._scan_posters = {}
            preview = active_config['preview']
            self._refresh_catalog()
            if not self._enabled or self._config is not active_config:
                return '配置已变更，本轮巡检已停止。'
            repaired = 0
            if (preview and active_config['catalog_enabled'] is True
                    and positive(self._store.meta('catalog_refreshed'), 12)):
                repaired = self._store.repair_catalog_start_seasons(scope=self._catalog_scope)
            self._watches = self._current_watches()
            now = datetime.now(self._timezone)
            lines = self._engine.scan(
                self._watches, now.date(), preview=preview,
                default_mode=self._config['default_mode'],
                recipient=f'{self._source}|{self._recipient}' if self._recipient else '',
            )
            if not self._enabled or self._config is not active_config:
                return '配置已变更，本轮巡检已停止。'
            notes = [f'按入库记录下调了 {repaired} 部剧的起追季。关闭预览前请核对待追订项。'] if repaired else []
            report = f'{now.isoformat(timespec="seconds")} · {"预览" if preview else "正式"}\n' + '\n'.join(
                notes + (lines or ['没有要检查的剧集。']))
            self._store.save_report(report, scope=self._catalog_scope)
            try:
                self._store.save_posters((tmdb_id, image, int(time()))
                                        for tmdb_id, image in self._scan_posters.items())
            except Exception:
                logger.warning('剧集新季追订海报缓存刷新失败，使用已有海报或占位。')
            logger.info('剧集新季追订巡检结束：{} 部剧，{} 条记录（预览={}）', len(self._watches), len(lines), preview)
            return f'巡检完成（{"预览" if preview else "正式"}），{len(lines)} 条结果；详见 MoviePilot 插件详情。'
        except Exception as error:
            logger.exception('剧集新季追订巡检失败')
            return f'巡检失败（{type(error).__name__}），请查看 MoviePilot 日志。'
        finally:
            self._scan_posters = None
            self._scan_lock.release()

    def _notify(self, watch, season, premiere):
        key = f'{watch.tmdb_id}:{season}'
        self.post_message(
            channel=NotificationChannel.Wechat, source=self._source or None,
            userid=self._recipient, mtype=MessageType.Plugin, private_delivery=True,
            title=f'{watch.title} S{season:02d} 已开播，是否订阅？',
            text=(f'首播 {premiere.isoformat()}\n\n'
                  f'/seasonwatch approve {key}\n/seasonwatch skip {key}\n\n'
                  '不回复不会创建订阅。'),
        )

    @staticmethod
    def get_command():
        return [{
            'cmd': '/seasonwatch', 'event': EventType.PluginAction,
            'desc': '剧集新季追订', 'category': '订阅',
            'data': {'action': 'seasonwatch_command'},
        }]

    @eventmanager.register(EventType.PluginAction)
    def on_command(self, event):
        data = getattr(event, 'event_data', None)
        if not isinstance(data, dict) or data.get('action') != 'seasonwatch_command':
            return
        # Host command routing also requires admin permission. Restrict additionally
        # to a single configured corporate-WeChat member and optionally one app.
        channel = data.get('channel')
        if not self._enabled or not self._recipient or channel not in (NotificationChannel.Wechat, NotificationChannel.Wechat.value):
            return
        if str(data.get('user') or '') != self._recipient or (self._source and data.get('source') != self._source):
            return
        command = str(data.get('arg_str') or '').strip()
        if command == 'scan':
            result = self.scan()
        elif command == 'list':
            pending = [row for row in self._store.records(scope=self._catalog_scope) if row['state'] == 'pending' and
                       row['tmdb_id'] in self._watches and row['season'] >= self._watches[row['tmdb_id']].first_season]
            lines = [f"{self._watches[r['tmdb_id']].title} S{r['season']:02d} · {r['tmdb_id']}:{r['season']}" for r in pending[:12]]
            result = '\n'.join(lines) if lines else '暂无待确认新季。'
            if len(pending) > 12:
                result += '\n更多记录请查看插件详情。'
        else:
            match = re.fullmatch(r'(approve|skip) ([1-9][0-9]{0,11}):([1-9][0-9]{0,3})', command)
            if not match:
                result = ('/seasonwatch list 查看待确认\n/seasonwatch scan 立即巡检\n'
                          '/seasonwatch approve <TMDB ID>:<季号> 同意\n'
                          '/seasonwatch skip <TMDB ID>:<季号> 跳过')
            elif not self._scan_lock.acquire(blocking=False):
                result = '巡检正在执行，请稍后重发。'
            else:
                try:
                    result = self._engine.decide(
                        self._watches, datetime.now(self._timezone).date(), match[1],
                        (int(match[2]), int(match[3])), preview=self._config['preview'],
                    )
                finally:
                    self._scan_lock.release()
        self.post_message(
            channel=NotificationChannel.Wechat, source=data.get('source') or None,
            userid=self._recipient, title='剧集新季追订', text=result,
            delivery_kind='reply', private_delivery=True,
        )

    @staticmethod
    def _component(tag, model, label, **props):
        return {'component': tag, 'props': {'model': model, 'label': label, **props}}

    @staticmethod
    def _text(text, **props):
        return {'component': 'p', 'props': {'style': 'white-space: pre-wrap; overflow-wrap: anywhere;', **props}, 'text': text}

    @staticmethod
    def _layout(items):
        return [{'component': 'VRow', 'content': [
            {'component': 'VCol', 'props': {'cols': 12}, 'content': [item]} for item in items
        ]}]

    def _switch_group(self, *switches):
        return {'component': 'VRow', 'props': {'dense': True, 'class': 'ma-0'},
                'content': [
                    {'component': 'VCol', 'props': {'cols': 6 if len(switches) > 1 else 12},
                     'content': [self._component('VSwitch', model, label, density='compact', hideDetails=True)]}
                    for model, label in switches
                ]}

    def _info(self, title, text):
        return {'component': 'details', 'props': {'class': 'text-caption text-medium-emphasis'}, 'content': [
            {'component': 'summary', 'props': {'style': 'cursor: pointer;'}, 'text': f'ⓘ {title}'},
            self._text(text, **{'class': 'mt-1'}),
        ]}

    def _catalog_form(self, defaults):
        prefix = [self._text(f'配置错误：{self._error}', **{'class': 'sw-error text-error'})] if self._error else []
        if self._store is None:
            return [*prefix, self._text('保存配置后，媒体库候选会在首次巡检生成。')]
        rows = self._catalog_rows()
        saved = positive(getattr(self, '_config', {}).get('catalog_approved'), 12)
        latest = max((row['seq'] for row in rows), default=0)
        manual = self._scoped_manual_watches(rows)
        if not rows and not manual:
            return [*prefix, self._text('还没有候选。启用定时巡检和媒体库候选，保存后等一轮，再重新打开配置。')]
        fields = [*prefix, {'component': 'h3', 'props': {'class': 'text-subtitle-2'}, 'text': '剧集监控名单'}]
        config = self._config
        auto_new = bool(saved and config.get('catalog_auto_new') is True)
        if config.get('catalog_enabled') is True:
            if latest > saved and not auto_new:
                # Reuse the stored snapshot boundary. Unchecking before saving
                # keeps the previous confirmation, even if new rows exist.
                fields.append(self._component(
                    'VCheckbox', 'catalog_approved', '确认并纳入当前候选（勾选后保存）',
                    trueValue=latest, falseValue=saved, density='compact', hideDetails=True, color='primary',
                ))
            elif rows:
                fields.append(self._text(f'当前监控 {len(self._current_watches())} 部剧',
                                         **{'class': 'text-caption text-medium-emphasis'}))
        cards = []
        display = self._store.catalog_display()
        represented = set()
        for row in rows:
            tmdb_id = row['tmdb_id']
            represented.add(tmdb_id)
            override = manual.get(tmdb_id)
            media = display.get(tmdb_id)
            library = media['library'] if media else ''
            if not library and row['owned']:
                library = f"S{row['owned']:02d} 已入库 {row['owned_count']} 集"
            labels = ['手填起点优先'] if override else []
            if row['active']:
                labels.append(f"已有订阅 S{row['active']:02d}")
            if row['history']:
                labels.append(f"订阅历史 S{row['history']:02d}")
            if not row['owned'] and not override:
                labels.append('仅订阅／历史候选，须开启纳入选项')
            cards.append(self._show_card(
                defaults, tmdb_id, row['title'], override.first_season if override else row['first'],
                library, ' · '.join(labels), media['poster'] if media else '',
            ))
        for tmdb_id, watch in manual.items():
            if tmdb_id not in represented:
                media = display.get(tmdb_id)
                cards.append(self._show_card(defaults, tmdb_id, watch.title, watch.first_season,
                                             '', '手填名单', media['poster'] if media else ''))
        fields.extend(self._catalog_pages(defaults, cards))
        fields.append(self._info('名单说明',
            '「起追」是检查起点，不代表该季已入库。取消书签并保存，只停止以后追新，不删除已有文件或订阅。\n'
            '确认名单对所有页面生效。未确认的新候选不参加巡检，除非已开启新入库的剧自动加入。',
        ))
        return fields

    def _catalog_pages(self, defaults, cards):
        pages = [cards[i:i + CARDS_PER_PAGE] for i in range(0, len(cards), CARDS_PER_PAGE)]
        grids = [{'component': 'VRow', 'props': {'dense': True, 'class': 'ma-0'}, 'content': page}
                 for page in pages]
        page_model = 'catalog_page'
        if self._catalog_scope is not None:
            # A saved page number from the old, wider list can be out of
            # range after narrowing the directory scope.
            page_model = f'catalog_page_{self._catalog_scope[6:18]}_{len(grids)}'
        defaults[page_model] = 1
        count = self._text(f'共 {len(cards)} 部' + (f' · 每页 {CARDS_PER_PAGE} 部' if len(grids) > 1 else ''),
                           **{'class': 'text-caption text-medium-emphasis text-center'})
        if len(grids) == 1:
            return [grids[0], count]
        # The host renderer binds both components to the same form model, so
        # bookmarks on another page stay in that model until the dialog is saved.
        return [
            {'component': 'VWindow', 'props': {'model': page_model, 'touch': False, 'mandatory': 'force'},
             'content': [{'component': 'VWindowItem', 'props': {'value': i, 'transition': False, 'reverseTransition': False},
                          'content': [grid]} for i, grid in enumerate(grids, 1)]},
            {'component': 'div', 'props': {'class': 'd-flex flex-column align-center ga-1 mt-1'},
             'content': [
                 {'component': 'VPagination', 'props': {
                     'model': page_model, 'length': len(grids), 'totalVisible': 3,
                     'density': 'compact', 'aria-label': '剧集监控名单分页',
                     'previousAriaLabel': '上一页', 'nextAriaLabel': '下一页',
                     'pageAriaLabel': '第 {0} 页', 'currentPageAriaLabel': '当前第 {0} 页',
                 }},
                 count,
             ]},
        ]

    @staticmethod
    def _api_prefix():
        try:
            from app.sdk.config import settings
            configured = str(settings.API_V1_STR).rstrip('/')
            if re.fullmatch(r'(?:/[A-Za-z0-9_-]+)+', configured):
                return configured
        except (ImportError, AttributeError):
            pass
        return '/api/v1'

    @classmethod
    def _poster_proxy_url(cls, path):
        direct = cls._poster_direct_url(path)
        return f'{cls._api_prefix()}/system/img/1?{urlencode({"imgurl": direct, "cache": "true"})}'

    @staticmethod
    def _poster_direct_url(path):
        return f'https://image.tmdb.org/t/p/w185{path}'

    def _poster(self, title, image, tmdb_id):
        def placeholder(label):
            return {'component': 'div', 'props': {
                'class': 'd-flex flex-column align-center justify-center bg-surface-variant rounded',
                'style': 'width: 64px; height: 96px; gap: 3px; font-size: 11px;',
            }, 'content': [
                {'component': 'VIcon', 'props': {'icon': 'mdi-image-outline', 'size': 18, 'aria-hidden': 'true'}},
                {'component': 'span', 'text': label},
            ]}

        props = {
            'alt': f'{title} 海报',
            'width': 64, 'height': 96, 'aspectRatio': 2 / 3, 'cover': True,
            'class': 'rounded', 'referrerpolicy': 'no-referrer', 'eager': False,
        }
        path = poster_path(image)
        if not path:
            plugin_id = quote(type(self).__name__, safe='')
            url = f'{self._api_prefix()}/plugin/{plugin_id}/posters/{tmdb_id}'
            return {'component': 'VImg', 'props': {**props, 'src': url}, 'slots': {
                'placeholder': placeholder('加载中'),
                'error': {'component': 'VImg', 'props': {**props, 'src': f'{url}?proxy=true'}, 'slots': {
                    'placeholder': placeholder('加载中'), 'error': placeholder('暂无海报'),
                }},
            }}
        direct = self._poster_direct_url(path)
        proxy = self._poster_proxy_url(path)
        return {'component': 'VImg', 'props': {**props, 'src': direct}, 'slots': {
            'placeholder': placeholder('加载中'),
            'error': {'component': 'VImg', 'props': {**props, 'src': proxy}, 'slots': {
                'placeholder': placeholder('加载中'), 'error': placeholder('加载失败'),
            }},
        }}

    def _show_card(self, defaults, tmdb_id, title, first, library, detail, image):
        key = f'follow_{tmdb_id}'
        defaults.setdefault(key, True)
        bookmark = self._component('VCheckbox', key, '监控新季', color='primary',
                                   trueIcon='mdi-bookmark', falseIcon='mdi-bookmark-outline',
                                   density='compact', hideDetails=True,
                                   **{'aria-label': f'{title}：监控新季'})
        bookmark['slots'] = {'label': {'component': 'span', 'props': {'class': 'text-caption'}, 'text': '监控新季'}}
        return {'component': 'VCol', 'props': {'cols': 12, 'sm': 6, 'lg': 4}, 'content': [
            {'component': 'VCard', 'props': {'variant': 'outlined', 'class': 'h-100 pa-2 d-flex ga-2'}, 'content': [
                {'component': 'div', 'props': {'class': 'flex-shrink-0'}, 'content': [self._poster(title, image, tmdb_id)]},
                {'component': 'div', 'props': {'style': 'min-width: 0; flex: 1;'}, 'content': [
                    {'component': 'h4', 'props': {'class': 'text-subtitle-2 font-weight-bold mb-1', 'style': 'overflow-wrap: anywhere;'}, 'text': title},
                    self._text(f'媒体库 · {library or "未读取到入库季集"}', **{'class': 'text-caption text-medium-emphasis'}),
                    self._text(f'起追 · 从 S{first:02d} 检查', **{'class': 'text-caption text-primary'}),
                    *([self._text(detail, **{'class': 'text-caption text-medium-emphasis'})] if detail else []),
                    bookmark,
                ]},
            ]},
        ]}

    @staticmethod
    def get_render_mode():
        # Keep the native form usable in development or if only Python files
        # were copied to a local repository.
        bundled = Path(__file__).parent / 'dist' / 'assets' / 'remoteEntry.js'
        return ('vue', 'dist/assets') if bundled.is_file() else ('vuetify', None)

    def get_form(self):
        field = self._component
        defaults = dict(DEFAULTS)
        defaults.update({key: value for key, value in getattr(self, '_config', {}).items()
                         if re.fullmatch(r'follow_[1-9][0-9]{0,11}', key) and type(value) is bool})
        catalog = self._catalog_form(defaults)
        setup = [
            *([self._text(f'配置错误：{self._error}', **{'class': 'sw-error text-error'})] if self._error else []),
            self._switch_group(('enabled', '启用定时巡检'), ('preview', '预览模式')),
            self._switch_group(('catalog_enabled', '从媒体库生成追剧候选'),
                               ('catalog_subscriptions', '纳入仅有订阅／历史的剧（目录留空时）')),
            self._switch_group(('catalog_auto_new', '确认首批后，新入库的剧自动加入（可选）')),
            self._info('使用说明',
                       '预览模式仍会检查已监控的剧，但不会建订阅或发确认消息。\n'
                       '本地电视剧目录填容器内路径，每行一个。填写后只监控这些目录内的剧；留空则读取已连接的媒体服务器。'),
            field('VTextarea', 'catalog_paths', '限定本地电视剧目录（容器内路径，每行一个）', rows=4),
        ]
        form = self._layout([*setup, *catalog,
            field('VTextarea', 'watchlist', '手填追剧名单（可选）', rows=3, placeholder='123456 | 4 | auto | 剧名',
                  hint='每行：TMDB 剧集 ID | 起追季 | auto 或 confirm（可省略） | 剧名（可省略）。手填起追季优先。'),
            field('VSelect', 'default_mode', '未指定时的追订方式', items=[
                {'title': '自动追订', 'value': 'auto'}, {'title': '企业微信文字确认', 'value': 'confirm'},
            ]),
            field('VTextField', 'cron', '计划（5 段 Cron）', hint='默认 0 */6 * * *；临时测试可用 * * * * *'),
            field('VTextField', 'timezone', '时区（留空用 Asia/Shanghai）', placeholder=DEFAULT_TIMEZONE),
            field('VTextField', 'max_add', '每轮最多尝试创建订阅数（1–20）', type='number'),
            field('VTextField', 'wechat_userid', '企业微信成员 UserID（仅文字确认需要）',
                  placeholder='例如 zhangsan', hint='企业微信管理后台 → 通讯录 → 你的成员资料 → 账号 / UserID，不是姓名'),
            field('VTextField', 'wechat_source', 'MoviePilot 企微渠道实例名称（单实例留空）',
                  placeholder='例如 家庭通知', hint='多实例时填 MoviePilot 通知设置给该企微渠道起的名称，不是 AgentId'),
        ])
        # The native renderer ignores this metadata. The Vue dialogs use it
        # to split the same form definition without duplicating its rules.
        for col in form[0]['content'][len(setup):len(setup) + len(catalog)]:
            col['section'] = 'monitoring'
        return form, defaults

    def get_page(self):
        items = [self._text(f'状态：{"已启用" if self._enabled else "已停用"} · {len(getattr(self, "_watches", {}))} 部剧')]
        if self._error:
            items.append(self._text(f'配置错误：{self._error}'))
        if self._store is not None:
            rows = self._catalog_rows()
            if getattr(self, '_config', {}).get('catalog_enabled') is True:
                scope = self._catalog_scope
                if scope is not None and self._store.meta('catalog_scope') != scope:
                    report = '指定目录尚未扫描，暂不监控任何剧。'
                else:
                    report = self._store.meta('catalog_report') or '还没有扫描媒体库。'
                display = self._store.catalog_display()
                ready = sum(bool(poster_path(display[row['tmdb_id']]['poster']))
                            for row in rows if row['tmdb_id'] in display)
                items.append(self._text(f'媒体库候选 · {len(rows)} 部\n{report}\n海报地址已找到：{ready}/{len(rows)}'))
            items.append(self._text(f'最近巡检\n{self._store.report(scope=self._catalog_scope)}'))
            lines = []
            titles = {row['tmdb_id']: row['title'] for row in rows}
            titles.update({tmdb_id: watch.title for tmdb_id, watch in self._manual_watches.items()})
            for row in self._store.records(60, scope=self._catalog_scope):
                key = f"{row['tmdb_id']}:{row['season']}"
                status = STATUS.get(row['state'], row['state'])
                watch = self._watches.get(row['tmdb_id'])
                title = watch.title if watch else titles.get(row['tmdb_id'], f"TMDB {row['tmdb_id']}")
                if not watch or row['season'] < watch.first_season:
                    title += '（当前不在监控范围）'
                note = f" · {row['note']}" if row['note'] else ''
                lines.append(f"{title} S{row['season']:02d} · {key} · {status}{note}")
            items.append(self._text('持久记录（最多 60 条）\n' + ('\n'.join(lines) or '暂无')))
            if lines:
                items.append(self._info('状态说明',
                    '当前不在监控范围：这是保留的旧记录。可能是取消了书签、变更了名单或起追季；不会删除已有订阅或文件。\n'
                    '等待创建订阅：符合追订条件，但 MoviePilot 还没返回创建成功。可能达到本轮上限，或上次创建失败。'
                    '仍符合条件且预览关闭时，后续巡检会再尝试；失败原因看记录末尾。'))
        return self._layout(items)
