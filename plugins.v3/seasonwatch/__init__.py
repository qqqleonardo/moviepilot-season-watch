"""MoviePilot V3 integration for the SeasonWatch plugin."""
from __future__ import annotations

import os
import re
from datetime import datetime
from threading import Lock
from time import time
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

from .core import Engine, Store, parse_watchlist
from .catalog import Inventory, positive, poster_path, season_poster, watch_selection
from .sources import load_library_paths, read_local_library, read_media_servers, read_subscriptions


DEFAULTS = {
    'enabled': False,
    'watchlist': '',
    'preview': True,
    'default_mode': 'auto',
    'cron': '0 */6 * * *',
    'timezone': '',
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

CARDS_PER_PAGE = 6
POSTER_RETRY_SECONDS = 7 * 86400

STATUS = {
    'pending': '待确认', 'ready': '待建订阅', 'approved': '已同意，待建订阅',
    'writing': '提交结果待核对', 'skipped': '已跳过', 'subscribed': '已处理',
}


class SeasonWatch(_PluginBase):
    plugin_name = '剧集新季追订'
    plugin_desc = '按 TMDB 巡检整剧名单，开播时自动按季追订，或通过企业微信文字确认。'
    plugin_icon = ''
    plugin_version = '0.2.1'
    plugin_author = 'SeasonWatch'
    author_url = ''
    plugin_config_prefix = 'seasonwatch_'
    plugin_order = 40
    auth_level = 1

    _scan_lock = Lock()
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
        self._store = None
        self._engine = None
        try:
            self._manual_watches = parse_watchlist(str(self._config['watchlist'] or ''))
            self._catalog_paths = load_library_paths(str(self._config['catalog_paths'] or ''))
            self._timezone = ZoneInfo(str(self._config['timezone']).strip() or os.getenv('TZ') or 'UTC')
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
            self._store = Store(self.get_data_path() / 'seasonwatch.sqlite3')
            self._watches = self._current_watches()
            if self._config['enabled'] and not self._config['preview'] and not self._recipient:
                catalog_confirm = (self._config['catalog_enabled'] is True and
                                   positive(self._config['catalog_approved'], 12) and default_mode == 'confirm')
                if catalog_confirm or any(w.mode == 'confirm' or (w.mode == 'default' and default_mode == 'confirm') for w in self._watches.values()):
                    raise ValueError('使用确认模式时，请先填写企业微信成员 UserID，或继续使用预览模式')
            self._enabled = bool(self._config['enabled'])
            self._engine = Engine(
                self._store,
                self._lookup_seasons,
                lambda tmdb_id, season: TmdbChain().tmdb_episodes(tmdbid=tmdb_id, season=season),
                self._subscribe,
                self._notify,
                max_add=max_add,
                is_active=lambda: self._enabled,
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
        return []  # No custom webhook or unauthenticated write endpoint.

    def get_service(self):
        if not self._enabled or not (self._watches or self._config['catalog_enabled'] is True):
            return []
        return [{
            'id': 'SeasonWatchScan', 'name': '剧集新季追订 · 扫描 TMDB',
            'trigger': self._trigger, 'func': self.scan, 'kwargs': {},
        }]

    def _current_watches(self):
        return watch_selection(self._manual_watches, self._store.catalog(), self._config)

    def _refresh_catalog(self):
        if self._config['catalog_enabled'] is not True or not self._enabled:
            return
        # Do not enumerate a large library on every 1-minute preview scan.
        signature = '\n'.join(str(path) for path in self._catalog_paths)
        config_changed = signature != self._store.meta('catalog_signature')
        last = self._store.meta('catalog_refreshed') or '0'
        last_attempt = self._store.meta('catalog_attempted') or '0'
        now = int(time())
        if not config_changed and (now - int(last) < 86400 or now - int(last_attempt) < 900):
            return
        self._store.save_meta('catalog_attempted', str(now))
        self._store.save_meta('catalog_signature', signature)
        inventory = Inventory()
        active = lambda: self._enabled
        try:
            read_media_servers(inventory, active=active)
        except Exception as error:
            inventory.issues.add(f'媒体服务器接口不可用（{type(error).__name__}）')
        if self._catalog_paths:
            read_local_library(inventory, self._catalog_paths, active=active)
        if not active():
            return
        read_subscriptions(inventory)
        if not active():
            return
        rows = inventory.rows()
        self._store.save_catalog(rows, display_rows=inventory.display_rows())
        self._store.save_meta('catalog_refreshed', str(now) if any(row[3] for row in rows) else '0')
        self._store.save_meta(
            'catalog_report',
            f'本次找到 {sum(bool(row[3]) for row in rows)} 部库内剧集，'
            f'{sum(not row[3] for row in rows)} 部仅在订阅或历史；'
            f'{len(inventory.issues)} 条提示。'
            + ('\n' + '\n'.join(sorted(inventory.issues)[:24]) if inventory.issues else ''),
        )

    def _lookup_seasons(self, tmdb_id):
        if self._scan_posters is not None:
            self._scan_posters[tmdb_id] = ''
        seasons = TmdbChain().tmdb_seasons(tmdbid=tmdb_id)
        if self._scan_posters is not None and isinstance(seasons, (list, tuple)):
            try:
                self._scan_posters[tmdb_id] = season_poster(seasons)
            except Exception:
                pass  # Artwork should never affect subscription decisions.
        return seasons

    def _refresh_missing_posters(self):
        # Best effort, outside monitoring decisions and never on opening the form.
        now = int(time())
        if now - int(self._store.meta('poster_attempted') or '0') < 900:
            return
        display = self._store.catalog_display()
        ids = dict.fromkeys([*(row['tmdb_id'] for row in self._store.catalog()), *self._manual_watches])
        due = [tmdb_id for tmdb_id in ids if self._config.get(f'follow_{tmdb_id}') is not False
               and (tmdb_id not in display or (
            not poster_path(display[tmdb_id]['poster'])
            and now - display[tmdb_id]['poster_checked'] >= POSTER_RETRY_SECONDS
        ))]
        if not due:
            return
        self._store.save_meta('poster_attempted', str(now))
        extra_lookups = 0
        for tmdb_id in due[:4]:
            if not self._enabled:
                return
            if tmdb_id in self._scan_posters:
                image = self._scan_posters[tmdb_id]
            elif tmdb_id not in self._watches and extra_lookups < 2:
                extra_lookups += 1
                try:
                    image = season_poster(TmdbChain().tmdb_seasons(tmdbid=tmdb_id))
                except Exception:
                    image = ''
            else:
                continue
            self._store.save_poster(tmdb_id, image, now)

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
            self._scan_posters = {}
            preview = self._config['preview']
            self._refresh_catalog()
            self._watches = self._current_watches()
            now = datetime.now(self._timezone)
            lines = self._engine.scan(
                self._watches, now.date(), preview=preview,
                default_mode=self._config['default_mode'],
                recipient=f'{self._source}|{self._recipient}' if self._recipient else '',
            )
            report = f'{now.isoformat(timespec="seconds")} · {"预览" if preview else "正式"}\n' + '\n'.join(lines or ['没有要检查的剧集。'])
            self._store.save_report(report)
            try:
                self._refresh_missing_posters()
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
            pending = [row for row in self._store.records() if row['state'] == 'pending' and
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

    def _catalog_form(self, defaults):
        if self._store is None:
            return [self._text('保存配置后，媒体库候选会在首次巡检生成。')]
        rows = self._store.catalog()
        saved = positive(getattr(self, '_config', {}).get('catalog_approved'), 12)
        latest = max((row['seq'] for row in rows), default=0)
        options = [{'title': '只预览媒体库 · 不追订候选', 'value': 0}]
        if saved and saved != latest:
            options.append({'title': f'保留上次确认名单（批次 {saved}）', 'value': saved})
        if latest:
            options.append({'title': f'确认当前整份候选名单（批次 {latest}）', 'value': latest})
        fields = [self._component('VSelect', 'catalog_approved', '媒体库名单生效范围', items=options)]
        manual = getattr(self, '_manual_watches', {})
        if not rows and not manual:
            return fields + [self._text('还没有候选。启用定时巡检和媒体库候选，保存后等一轮，再重新打开配置。')]
        fields += [
            {'component': 'h3', 'props': {'class': 'text-h6'}, 'text': '剧集监控名单'},
            self._text('媒体库显示最近读取到的实有季集，不是完整度或实时状态；插件检查范围只表示从哪一季起检查，不代表该季已入库。'),
            self._text('书签是监控开关，取消后要保存。关闭只停止插件以后追新，不删除已有文件、订阅或下载任务。'),
            self._text('确认名单适用于所有分页。媒体库候选须先确认一批；之后可选择自动加入未来新入库的剧。'),
        ]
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
        return fields

    def _catalog_pages(self, defaults, cards):
        pages = [cards[i:i + CARDS_PER_PAGE] for i in range(0, len(cards), CARDS_PER_PAGE)]
        grids = [{'component': 'VRow', 'props': {'dense': True, 'class': 'ma-0'}, 'content': page}
                 for page in pages]
        defaults['catalog_page'] = 1  # Keep presentation state independent of candidate approval.
        if len(grids) == 1:
            return [self._text(f'共 {len(cards)} 部'), grids[0]]
        # The host renderer binds both components to the same form model, so
        # bookmarks on another page stay in that model until the dialog is saved.
        return [
            self._text(f'共 {len(cards)} 部 · 每页 {CARDS_PER_PAGE} 部'),
            {'component': 'VPagination', 'props': {
                'model': 'catalog_page', 'length': len(grids), 'totalVisible': 3,
                'density': 'compact', 'aria-label': '剧集监控名单分页',
                'previousAriaLabel': '上一页', 'nextAriaLabel': '下一页',
                'pageAriaLabel': '第 {0} 页', 'currentPageAriaLabel': '当前第 {0} 页',
            }},
            {'component': 'VWindow', 'props': {'model': 'catalog_page', 'touch': False, 'mandatory': 'force'},
             'content': [{'component': 'VWindowItem', 'props': {'value': i, 'transition': False, 'reverseTransition': False},
                          'content': [grid]} for i, grid in enumerate(grids, 1)]},
        ]

    def _poster(self, title, image):
        placeholder = {'component': 'div', 'props': {
            'class': 'd-flex flex-column align-center justify-center bg-surface-variant text-caption rounded',
            'style': 'width: 78px; height: 117px; gap: 4px;',
        }, 'content': [
            {'component': 'VIcon', 'props': {'icon': 'mdi-image-outline', 'aria-hidden': 'true'}},
            {'component': 'span', 'text': '暂无海报'},
        ]}
        path = poster_path(image)
        if not path:
            return placeholder
        return {'component': 'VImg', 'props': {
            'src': f'https://image.tmdb.org/t/p/w185{path}', 'alt': f'{title} 海报',
            'width': 78, 'height': 117, 'aspectRatio': 2 / 3, 'cover': True,
            'class': 'rounded', 'referrerpolicy': 'no-referrer',
        }, 'slots': {'placeholder': placeholder, 'error': placeholder}}

    def _show_card(self, defaults, tmdb_id, title, first, library, detail, image):
        key = f'follow_{tmdb_id}'
        defaults[key] = True
        return {'component': 'VCol', 'props': {'cols': 12, 'sm': 6}, 'content': [
            {'component': 'VCard', 'props': {'variant': 'outlined', 'class': 'h-100 pa-3 d-flex ga-3'}, 'content': [
                {'component': 'div', 'props': {'class': 'flex-shrink-0'}, 'content': [self._poster(title, image)]},
                {'component': 'div', 'props': {'style': 'min-width: 0; flex: 1;'}, 'content': [
                    {'component': 'h4', 'props': {'class': 'font-weight-bold mb-2', 'style': 'overflow-wrap: anywhere;'}, 'text': title},
                    self._text(f'媒体库 · {library or "未读取到入库季集"}', **{'class': 'text-body-2 mb-1'}),
                    self._text(f'插件检查范围 · 从 S{first:02d} 起检查', **{'class': 'text-body-2 text-primary mb-1'}),
                    *([self._text(detail, **{'class': 'text-caption mb-1'})] if detail else []),
                    self._component('VCheckbox', key, '监控新季', color='primary',
                                    trueIcon='mdi-bookmark', falseIcon='mdi-bookmark-outline',
                                    density='compact', hideDetails=True,
                                    **{'aria-label': f'{title}：监控新季'}),
                ]},
            ]},
        ]}

    def get_form(self):
        field = self._component
        defaults = dict(DEFAULTS)
        catalog = self._catalog_form(defaults)
        return self._layout([
            field('VSwitch', 'enabled', '启用定时巡检'),
            field('VSwitch', 'preview', '预览模式：不建订阅、不发确认消息'),
            field('VSwitch', 'catalog_enabled', '从媒体库生成追剧候选'),
            field('VSwitch', 'catalog_subscriptions', '也纳入仅在 MoviePilot 订阅／历史里的剧'),
            field('VSwitch', 'catalog_auto_new', '确认首批后，未来新入库的剧也默认加入（可选）'),
            field('VTextarea', 'catalog_paths', '本地电视剧库目录（可选，填容器内路径，每行一个）', rows=2,
                  hint='已连接 Emby/Jellyfin/Plex 可留空。本地扫描需要 tvshow.nfo 的 TMDB ID 和标准 SxxEyy 文件名。'),
            *catalog,
            self._text('可选：每行 TMDB电视剧ID | 起追季 | auto或confirm（可留空） | 剧名（可留空）。手填起追季优先。'),
            field('VTextarea', 'watchlist', '手填追剧名单（兼容原配置，可留空）', rows=3, placeholder='123456 | 4 | auto | 剧名'),
            field('VSelect', 'default_mode', '未指定时的追订方式', items=[
                {'title': '自动追订', 'value': 'auto'}, {'title': '企业微信文字确认', 'value': 'confirm'},
            ]),
            field('VTextField', 'cron', '计划（5 段 Cron）', hint='默认 0 */6 * * *；临时测试可用 * * * * *'),
            field('VTextField', 'timezone', '时区（IANA，留空沿用容器 TZ 或 UTC）', placeholder='Asia/Shanghai'),
            field('VTextField', 'max_add', '每轮最多尝试创建订阅数（1–20）', type='number'),
            field('VTextField', 'wechat_userid', '企业微信成员 UserID（自动模式可不填）'),
            field('VTextField', 'wechat_source', 'MoviePilot 企微渠道实例名称（单实例可留空）'),
        ]), defaults

    def get_page(self):
        items = [self._text(f'状态：{"已启用" if self._enabled else "已停用"} · {len(getattr(self, "_watches", {}))} 部剧')]
        if self._error:
            items.append(self._text(f'配置错误：{self._error}'))
        if self._store is not None:
            if getattr(self, '_config', {}).get('catalog_enabled') is True:
                rows = self._store.catalog()
                report = self._store.meta('catalog_report') or '还没有扫描媒体库。'
                items.append(self._text(f'媒体库候选 · {len(rows)} 部\n{report}'))
            items.append(self._text(f'最近巡检\n{self._store.report()}'))
            lines = []
            for row in self._store.records(60):
                key = f"{row['tmdb_id']}:{row['season']}"
                status = STATUS.get(row['state'], row['state'])
                watch = self._watches.get(row['tmdb_id'])
                title = watch.title if watch else f"TMDB {row['tmdb_id']}（已不在名单）"
                note = f" · {row['note']}" if row['note'] else ''
                lines.append(f"{title} S{row['season']:02d} · {key} · {status}{note}")
            items.append(self._text('持久记录（最多 60 条）\n' + ('\n'.join(lines) or '暂无')))
        return self._layout(items)
