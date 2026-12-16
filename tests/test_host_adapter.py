"""Exercise MoviePilot callbacks against minimal doubles of verified V3 interfaces."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from pathlib import Path
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

PACKAGE = Path(__file__).resolve().parents[1] / 'plugins.v3' / 'seasonwatch'


def components(items, tag):
    for node in items:
        if node['component'] == tag:
            yield node
        yield from components(node.get('content', []), tag)


class Base:
    def get_data_path(self):
        return self.data_path

    def post_message(self, **kwargs):
        self.sent.append(kwargs)


class Channel(Enum):
    Wechat = '微信'
    Telegram = 'Telegram'


class AdapterTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.season_lookup = MagicMock(return_value=[SimpleNamespace(season_number=4, episode_count=8, air_date='2026-01-01')])
        self.episode_lookup = MagicMock(return_value=[])
        self.create = MagicMock(return_value=(17, ''))
        self.cron = MagicMock()
        self.media_lookup = MagicMock(return_value=None)
        self.subscribe_chain = MagicMock(return_value=SimpleNamespace(add=self.create))
        self.tmdb_chain = MagicMock(return_value=SimpleNamespace(tmdb_seasons=self.season_lookup, tmdb_episodes=self.episode_lookup))
        sdk = {
            'apscheduler.triggers.cron': {'CronTrigger': self.cron},
            'app.chain.media': {'MediaChain': lambda: SimpleNamespace(recognize_media=self.media_lookup)},
            'app.chain.subscribe': {'SubscribeChain': self.subscribe_chain},
            'app.chain.tmdb': {'TmdbChain': self.tmdb_chain},
            'app.schemas.types': {
                'EventType': SimpleNamespace(PluginAction='plugin.action'),
                'MediaSource': SimpleNamespace(TMDB='themoviedb'),
                'MediaType': SimpleNamespace(TV='tv'),
                'MessageType': SimpleNamespace(Plugin='插件'),
                'NotificationChannel': Channel,
            },
            'app.sdk.events': {'eventmanager': SimpleNamespace(register=lambda event: lambda f: f)},
            'app.sdk.plugin': {'_PluginBase': Base},
            'app.sdk.logging': {'logger': MagicMock()},
        }
        modules = {}
        for name, data in sdk.items():
            m = ModuleType(name)
            m.__dict__.update(data)
            modules[name] = m
        runner_patch = patch.dict(sys.modules, modules)
        runner_patch.start()
        self.addCleanup(runner_patch.stop)
        spec = importlib.util.spec_from_file_location('seasonwatch_adapter', PACKAGE / '__init__.py',
                                                      submodule_search_locations=[str(PACKAGE)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.plugin = module.SeasonWatch()
        self.plugin.data_path = Path(folder.name)
        self.plugin.sent = []

    def configure(self, **kwargs):
        self.plugin.init_plugin({'enabled': True, 'watchlist': '123 | 4 | | 剧名', 'timezone': 'UTC', **kwargs})

    def command(self, text, user='alice', source='myapp', channel=Channel.Wechat):
        self.plugin.on_command(SimpleNamespace(event_data={
            'action': 'seasonwatch_command', 'arg_str': text, 'user': user, 'source': source, 'channel': channel,
        }))

    def test_scheduler_and_subscribe_chain_parameters(self):
        self.configure(preview=False)
        job = self.plugin.get_service()[0]
        self.assertEqual(job['id'], 'SeasonWatchScan')
        self.assertEqual(len(self.plugin.get_service()), 1)
        job['func'](**job['kwargs'])
        self.season_lookup.assert_called_once_with(tmdbid=123)
        self.create.assert_called_once_with(title='剧名', year='', mtype='tv', season=4,
            media_source='themoviedb', media_id='123', message=False, exist_ok=True, username='SeasonWatch')
        self.assertIn('订阅 #17', self.plugin._store.report())

    def test_preview_default_and_stop(self):
        self.configure()
        self.plugin.scan()
        self.assertIn('预览未建单', self.plugin._store.report())
        self.plugin.stop_service()
        self.assertEqual(self.plugin.get_service(), [])
        self.create.assert_not_called()

    def test_wecom_approval_requires_configured_channel_source_and_member(self):
        self.configure(preview=False, default_mode='confirm', wechat_userid='alice', wechat_source='myapp')
        self.plugin.scan()
        prompt, = self.plugin.sent
        self.assertEqual(prompt['userid'], 'alice')
        self.assertTrue(prompt['private_delivery'])
        self.assertIn('/seasonwatch approve 123:4', prompt['text'])
        self.command('approve 123:4', user='eve')
        self.command('approve 123:4', source='otherapp')
        self.command('approve 123:4', channel=Channel.Telegram)
        self.create.assert_not_called()
        self.command('list')
        self.assertIn('123:4', self.plugin.sent[-1]['text'])
        self.command('approve 123:4')
        self.assertIn('订阅 #17', self.plugin.sent[-1]['text'])
        self.command('approve 123:4')
        self.assertEqual(self.create.call_count, 1)

    def test_confirm_requires_recipient_for_live_mode(self):
        self.configure(preview=False, default_mode='confirm')
        self.assertFalse(self.plugin.get_state())
        self.assertIn('UserID', self.plugin._error)

    def test_invalid_config_preserves_catalog_and_surfaces_error_in_form(self):
        self.configure(watchlist='', catalog_enabled=True)
        self.plugin._store.save_catalog([(123, '保留的剧', 2, 1, 8, 0, 0)])
        self.configure(watchlist='', catalog_enabled=True, max_add=99)
        self.assertFalse(self.plugin.get_state())
        form, _ = self.plugin.get_form()
        cols = form[0]['content']
        monitoring = [col for col in cols if col.get('section') == 'monitoring']
        settings = [col for col in cols if col.get('section') != 'monitoring']
        self.assertIn('配置错误：', str(monitoring))
        self.assertIn('保留的剧', str(monitoring))
        self.assertIn('配置错误：', str(settings))

        self.configure(watchlist='', catalog_enabled=True, catalog_paths='relative/path')
        self.assertFalse(self.plugin.get_state())
        form, _ = self.plugin.get_form()
        cols = form[0]['content']
        monitoring = [col for col in cols if col.get('section') == 'monitoring']
        self.assertIn('配置错误：', str(monitoring))
        self.assertNotIn('保留的剧', str(monitoring))

    def test_library_preview_creates_bookmark_cards_but_no_subscriptions(self):
        self.configure(preview=False, watchlist='', catalog_enabled=True)
        self.assertTrue(self.plugin.get_service())
        module = sys.modules[type(self.plugin).__module__]
        with patch.object(module, 'read_media_servers', side_effect=lambda inv, **_: (
            inv.add_owned(123, '剧名', {3: [1, 2]}),
            inv.add_owned(456, '不想追的剧', {1: [1]}),
        )), patch.object(module, 'read_subscriptions'):
            self.plugin.scan()
        self.create.assert_not_called()
        cards, model = self.plugin.get_form()
        self.assertTrue(model['follow_123'])
        self.assertTrue(model['follow_456'])
        self.assertIn('mdi-bookmark', str(cards))
        last = max(row['seq'] for row in self.plugin._store.catalog())
        self.configure(preview=False, watchlist='', catalog_enabled=True,
                       catalog_approved=last, follow_456=False)
        self.plugin.scan()
        self.create.assert_called_once()
        self.assertEqual(self.create.call_args.kwargs['media_id'], '123')
        self.assertEqual(self.create.call_args.kwargs['season'], 4)

    def test_upgrading_nfo_parser_refreshes_catalog_once_without_waiting_a_day(self):
        path = str(self.plugin.data_path)
        self.configure(watchlist='', catalog_enabled=True, catalog_paths=path)
        module = sys.modules[type(self.plugin).__module__]
        self.plugin._store.save_meta('catalog_signature', path)  # 0.2.4 format
        self.plugin._store.save_meta('catalog_refreshed', str(int(module.time())))
        self.plugin._store.save_meta('catalog_attempted', str(int(module.time())))
        with patch.object(module, 'read_media_servers'), patch.object(module, 'read_subscriptions'), \
                patch.object(module, 'read_local_library', side_effect=lambda inv, *_a, **_k:
                             inv.add_owned(123, '剧名', {1: [1]})) as local:
            self.plugin.scan()
            self.plugin.scan()
        local.assert_called_once()
        self.assertEqual(self.plugin._store.catalog_display()[123]['library'], 'S01 已入库 1 集')
        self.create.assert_not_called()

    def test_old_dexter_catalog_repairs_skipped_season_only_in_preview(self):
        settings = {'watchlist': '', 'catalog_enabled': True, 'catalog_approved': 1}
        self.configure(preview=False, **settings)
        module = sys.modules[type(self.plugin).__module__]
        self.plugin._store.save_catalog([(259909, '嗜血法医：杀魔复生', 3, 1, 10, 0, 2)])
        self.season_lookup.return_value = [
            SimpleNamespace(season_number=2, episode_count=8, air_date='2026-01-01')
        ]
        with patch.object(module, 'read_media_servers', side_effect=lambda inv, **_:
                          inv.add_owned(259909, '嗜血法医：杀魔复生', {1: list(range(1, 11))})), \
                patch.object(module, 'read_subscriptions'):
            self.plugin.scan()
            self.assertIn('暂无 S03 或后续季', self.plugin._store.report())
            self.configure(preview=True, **settings)
            self.plugin.scan()
        report = self.plugin._store.report()
        self.assertIn('下调了 1 部剧的起追季', report)
        self.assertIn('嗜血法医：杀魔复生 S02：可以追订，预览未建单', report)
        self.assertEqual(self.plugin._current_watches()[259909].first_season, 2)
        self.create.assert_not_called()

    def test_local_directory_filters_old_media_server_manual_and_history_candidates(self):
        path = self.plugin.data_path / 'TV'
        show = path / 'Local'
        show.mkdir(parents=True)
        (show / 'tvshow.nfo').write_text('<tvshow><title>Local Show</title><tmdbid>123</tmdbid></tvshow>')
        (show / 'Local.S01E01.mkv').touch()
        self.configure(watchlist='888 | 2 | | Outside Manual',
                       catalog_enabled=True, catalog_approved=100, catalog_subscriptions=True,
                       catalog_paths=str(path), follow_777=False)
        module = sys.modules[type(self.plugin).__module__]
        self.plugin._store.save_catalog([
            (777, 'Outside Cached', 2, 1, 1, 0, 0), (999, 'Outside History', 3, 0, 0, 0, 2),
        ])
        self.plugin._store.queue((777, 2), 'auto')
        self.plugin._store.save_report('Outside previous scan')
        self.assertEqual(self.plugin._current_watches(), {})
        with patch.object(module, 'read_media_servers') as servers, \
                patch.object(module, 'read_subscriptions') as subscriptions:
            self.plugin.scan()
        servers.assert_not_called()
        self.assertEqual(subscriptions.call_args.kwargs['only_ids'], {123})
        self.season_lookup.assert_called_once_with(tmdbid=123)
        self.assertEqual(set(self.plugin._current_watches()), {123})
        form, model = self.plugin.get_form()
        self.assertIn('Local Show', str(form))
        self.assertNotIn('Outside', str(form))
        status = str(self.plugin.get_page())
        self.assertNotIn('Outside', status)
        self.assertNotIn('777:2', status)
        self.assertIn('扫描范围：仅指定本地目录', status)
        self.assertFalse(model['follow_777'])
        self.assertEqual(self.plugin._poster_for_request(888), '')
        self.assertEqual(self.plugin._poster_for_request(777), '')
        self.media_lookup.assert_not_called()
        self.assertIsNotNone(self.plugin._store.get((777, 2)))

    def test_changing_or_empty_local_scope_never_reuses_old_candidates(self):
        module = sys.modules[type(self.plugin).__module__]
        a = self.plugin.data_path / 'A'
        b = self.plugin.data_path / 'B'
        settings = {'watchlist': '', 'catalog_enabled': True, 'catalog_approved': 100}
        self.configure(catalog_paths=str(a), **settings)

        def local(inventory, paths, **_):
            tmdb_id = 123 if paths == [a] else 456
            inventory.add_owned(tmdb_id, str(tmdb_id), {1: [1]})

        with patch.object(module, 'read_local_library', side_effect=local), patch.object(module, 'read_subscriptions'):
            self.plugin.scan()
            self.assertEqual(set(self.plugin._current_watches()), {123})
            self.configure(catalog_paths=str(b), **settings)
            self.assertEqual(self.plugin._current_watches(), {})
            self.assertIn('指定目录尚未扫描', str(self.plugin.get_page()))
            self.plugin.scan()
            self.assertEqual(set(self.plugin._current_watches()), {456})

        self.plugin._store.save_meta('catalog_refreshed', '0')
        self.plugin._store.save_meta('catalog_attempted', '0')
        with patch.object(module, 'read_subscriptions'):
            self.plugin.scan()  # B does not exist; clear current strict membership.
        self.assertEqual(self.plugin._current_watches(), {})
        self.assertEqual({row['tmdb_id'] for row in self.plugin._store.catalog()}, {123, 456})
        self.assertIn('目录不存在或不可读', str(self.plugin.get_page()))

    def test_paginated_1883_card_separates_files_check_range_and_bookmark(self):
        self.configure(watchlist='', catalog_enabled=True)
        module = sys.modules[type(self.plugin).__module__]
        inventory = module.Inventory()
        inventory.add_owned(118357, '1883', {1: list(range(1, 11))}, poster='/public.jpg')
        for number in range(1, 13):
            inventory.add_owned(number, f'示例 {number:02d}', {1: [1]})
        self.plugin._store.save_catalog(inventory.rows(), display_rows=inventory.display_rows())
        form, defaults = self.plugin.get_form()
        self.season_lookup.assert_not_called()  # Opening the settings makes no metadata requests.
        pagination, = components(form, 'VPagination')
        window, = components(form, 'VWindow')
        self.assertEqual(pagination['props']['model'], window['props']['model'])
        first, second = window['content']
        self.assertEqual(pagination['props']['length'], 2)
        self.assertEqual([len(list(components([page], 'VCard'))) for page in (first, second)], [12, 1])
        catalog = [node for col in form[0]['content'] for node in col['content']]
        footer = next(node for node in catalog if pagination in node.get('content', []))
        self.assertEqual(catalog.index(footer), catalog.index(window) + 1)
        notes = next(node for node in catalog if node['component'] == 'details' and '名单说明' in str(node))
        self.assertEqual(catalog.index(notes), catalog.index(footer) + 1)
        self.assertIn('取消书签并保存', str(notes))
        self.assertIn('每页 12 部', str(footer))
        card = next(components([first], 'VCard'))
        self.assertIn('媒体库 · S01 已入库 10 集', str(card))
        self.assertIn('起追 · 从 S02 检查', str(card))
        self.assertNotIn('S02 已入库', str(card))
        poster, = components([card], 'VImg')
        self.assertEqual(poster['props']['src'], 'https://image.tmdb.org/t/p/w185/public.jpg')
        proxy = poster['slots']['error']
        query = urlsplit(proxy['props']['src'])
        self.assertEqual(query.path, '/api/v1/system/img/1')
        self.assertEqual(parse_qs(query.query)['imgurl'], [poster['props']['src']])
        self.assertIn('加载失败', str(proxy['slots']['error']))
        self.assertEqual(poster['props']['width'], 64)
        unseen, = components([second], 'VImg')
        self.assertEqual(unseen['props']['src'], '/api/v1/plugin/SeasonWatch/posters/12')
        self.assertFalse(unseen['props']['eager'])
        self.assertIn('暂无海报', str(unseen['slots']['error']))
        bookmark, = components([card], 'VCheckbox')
        self.assertEqual((bookmark['props']['label'], bookmark['props']['model']), ('监控新季', 'follow_118357'))
        self.assertEqual(bookmark['slots']['label']['props']['class'], 'text-caption')
        self.assertTrue(defaults['follow_118357'])
        self.assertTrue(defaults['follow_12'])
        self.assertIn('不删除已有文件', str(form))
        self.assertNotIn(118357, self.plugin._current_watches())

        self.configure(watchlist='', catalog_enabled=True, catalog_approved=13, follow_118357=False, catalog_page=2)
        self.assertNotIn(118357, self.plugin._current_watches())
        self.assertIn(12, self.plugin._current_watches())
        self.assertEqual(self.plugin._store.catalog_display()[118357]['library'], 'S01 已入库 10 集')
        self.create.assert_not_called()

    def test_settings_switches_share_rows_in_pairs(self):
        self.configure()
        form, defaults = self.plugin.get_form()
        rows = [col['content'][0] for col in form[0]['content'][:3]]
        self.assertTrue(all(row['component'] == 'VRow' for row in rows))
        self.assertEqual([[switch['props']['model'] for switch in components([row], 'VSwitch')] for row in rows],
                         [['enabled', 'preview'], ['catalog_enabled', 'catalog_subscriptions'], ['catalog_auto_new']])
        self.assertEqual([[col['props']['cols'] for col in row['content']] for row in rows],
                         [[6, 6], [6, 6], [12]])
        self.assertTrue(defaults['preview'])
        (preview,) = (switch for switch in components(form, 'VSwitch') if switch['props']['model'] == 'preview')
        self.assertEqual(preview['props']['label'], '预览模式')
        info = next(node for node in components(form, 'details') if '使用说明' in str(node))
        self.assertNotIn('open', info['props'])
        self.assertIn('不会建订阅或发确认消息', str(info))

    def test_vue_ui_uses_dist_with_native_fallback_and_separate_monitoring_section(self):
        self.configure()
        with patch.object(Path, 'is_file', return_value=True):
            self.assertEqual(self.plugin.get_render_mode(), ('vue', 'dist/assets'))
        with patch.object(Path, 'is_file', return_value=False):
            self.assertEqual(self.plugin.get_render_mode(), ('vuetify', None))
        form, _ = self.plugin.get_form()
        cols = form[0]['content']
        monitoring = [col for col in cols if col.get('section') == 'monitoring']
        settings = [col for col in cols if col.get('section') != 'monitoring']
        self.assertIn('follow_123', str(monitoring))
        self.assertNotIn('catalog_paths', str(monitoring))
        self.assertIn('catalog_paths', str(settings))
        self.assertNotIn('follow_123', str(settings))

    def test_confirmation_only_appears_for_unreviewed_candidates(self):
        self.configure(watchlist='', catalog_enabled=True, catalog_approved=1)
        self.plugin._store.save_catalog([
            (10, 'Old Show', 2, 1, 1, 0, 0),
            (20, 'New Show', 2, 1, 1, 0, 0),
        ])
        form, _ = self.plugin.get_form()
        self.assertNotIn('只预览媒体库', str(form))
        self.assertNotIn('批次', str(form))
        (confirmation,) = (node for node in components(form, 'VCheckbox')
                           if node['props']['model'] == 'catalog_approved')
        self.assertEqual((confirmation['props']['trueValue'], confirmation['props']['falseValue']), (2, 1))
        self.assertEqual(set(self.plugin._current_watches()), {10})
        self.configure(watchlist='', catalog_enabled=True, catalog_approved=2)
        form, _ = self.plugin.get_form()
        self.assertNotIn('确认并纳入当前候选', str(form))
        self.assertIn('当前监控 2 部剧', str(form))

    def test_record_display_distinguishes_scope_and_waiting_to_create(self):
        self.configure(watchlist='123 | 3 | | Current Show', catalog_enabled=True)
        self.plugin._store.queue((123, 2), 'auto')
        self.plugin._store.save_catalog([(456, 'Old Show', 2, 1, 1, 0, 0)])
        self.plugin._store.queue((456, 2), 'auto')
        page = str(self.plugin.get_page())
        self.assertIn('Current Show（当前不在监控范围） S02', page)
        self.assertIn('Old Show（当前不在监控范围） S02', page)
        self.assertIn('等待创建订阅', page)
        self.assertIn('状态说明', page)

    def test_scan_reuses_tmdb_season_lookup_for_optional_poster(self):
        self.configure()
        self.season_lookup.return_value[0].poster_path = '/art.jpg'
        self.plugin.scan()
        self.season_lookup.assert_called_once_with(tmdbid=123)
        self.assertEqual(self.plugin._store.catalog_display()[123]['poster'], '/art.jpg')
        self.create.assert_not_called()

    def test_default_timezone_and_explicit_override(self):
        module = sys.modules[type(self.plugin).__module__]
        for config in ({}, {'timezone': ''}, {'timezone': 'ASIA/SHANGHAI'}):
            self.plugin.init_plugin(config)
            self.assertEqual(self.plugin._timezone.key, 'Asia/Shanghai')
        self.assertEqual(module.DEFAULTS['timezone'], 'Asia/Shanghai')
        self.plugin.init_plugin({'timezone': 'America/New_York'})
        self.assertEqual(self.plugin._timezone.key, 'America/New_York')

    def test_on_demand_retries_old_miss_and_caches_only_requested_card(self):
        self.configure(watchlist='123 | 4\n456 | 2', follow_123=False)
        module = sys.modules[type(self.plugin).__module__]
        self.plugin._store.save_poster(123, '', int(module.time()))
        with self.plugin._store.db() as db:
            db.execute("DELETE FROM meta WHERE key='poster_on_demand_v023'")
        self.configure(watchlist='123 | 4\n456 | 2', follow_123=False)
        self.media_lookup.return_value = SimpleNamespace(poster_path='https://image.tmdb.org/t/p/original/poster.jpg')
        self.plugin.get_form()
        self.media_lookup.assert_not_called()
        self.assertEqual(self.plugin._poster_for_request(123), '/poster.jpg')
        self.assertEqual(self.plugin._poster_for_request(123), '/poster.jpg')
        self.assertEqual(self.plugin._poster_for_request(111), '')
        self.media_lookup.assert_called_once_with(mtype='tv', media_source='themoviedb', media_id='123', cache=True)
        self.season_lookup.assert_not_called()
        self.assertEqual(self.plugin._store.catalog_display()[123]['poster'], '/poster.jpg')
        self.assertNotIn(456, self.plugin._store.catalog_display())
        self.create.assert_not_called()

    def test_on_demand_concurrent_requests_reuse_one_lookup_and_fallback(self):
        self.configure(watchlist='', catalog_enabled=True)
        module = sys.modules[type(self.plugin).__module__]
        inventory = module.Inventory()
        inventory.add_owned(1, '剧名', {1: [1]})
        self.plugin._store.save_catalog(inventory.rows(), display_rows=inventory.display_rows())
        self.media_lookup.return_value = SimpleNamespace(poster_path='https://private.example/hello.jpg')
        self.season_lookup.return_value[0].poster_path = '/regular.jpg'
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.plugin._poster_for_request, [1, 1, 1, 1]))
        self.assertEqual(results, ['/regular.jpg'] * 4)
        self.media_lookup.assert_called_once()
        self.season_lookup.assert_called_once_with(tmdbid=1)
        self.create.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec('fastapi') and importlib.util.find_spec('httpx'),
                         'FastAPI HTTP smoke test requires fastapi and httpx')
    def test_poster_http_route_requires_admin_resource_cookie(self):
        from fastapi import Cookie, FastAPI, HTTPException
        from fastapi.testclient import TestClient

        def verify_resource_token(resource: str = Cookie(default='')):
            if not resource:
                raise HTTPException(status_code=401)
            return SimpleNamespace(super_user=(resource == 'admin'))

        access = ModuleType('app.adapters.web.security.access')
        access.verify_resource_token = verify_resource_token
        self.configure()
        self.media_lookup.return_value = SimpleNamespace(poster_path='/direct.jpg')
        with patch.dict(sys.modules, {access.__name__: access}):
            route, = self.plugin.get_api()
        app = FastAPI()
        route.pop('allow_anonymous')  # Consumed by MoviePilot, not FastAPI.
        route['path'] = '/api/v1/plugin/SeasonWatch' + route['path']
        app.add_api_route(**route)
        path = '/api/v1/plugin/SeasonWatch/posters/123'
        with TestClient(app, follow_redirects=False) as client:
            self.assertEqual(client.get(path).status_code, 401)
            client.cookies.set('resource', 'viewer')
            self.assertEqual(client.get(path).status_code, 403)
            self.media_lookup.assert_not_called()
            client.cookies.set('resource', 'admin')
            self.assertEqual(client.get(path.replace('123', '555')).status_code, 404)
            self.media_lookup.assert_not_called()
            result = client.get(path)
            self.assertEqual(result.status_code, 307)
            self.assertEqual(result.headers['location'], 'https://image.tmdb.org/t/p/w185/direct.jpg')
            result = client.get(path + '?proxy=true')
            self.assertEqual(result.status_code, 307)
            self.assertEqual(urlsplit(result.headers['location']).path, '/api/v1/system/img/1')
            self.assertEqual(parse_qs(urlsplit(result.headers['location']).query)['imgurl'],
                             ['https://image.tmdb.org/t/p/w185/direct.jpg'])
            self.media_lookup.assert_called_once()
            self.create.assert_not_called()


if __name__ == '__main__':
    unittest.main()
