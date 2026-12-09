"""Exercise MoviePilot callbacks against minimal doubles of verified V3 interfaces."""
from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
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
        self.interval = MagicMock()
        self.media_lookup = MagicMock(return_value=None)
        self.subscribe_chain = MagicMock(return_value=SimpleNamespace(add=self.create))
        self.tmdb_chain = MagicMock(return_value=SimpleNamespace(tmdb_seasons=self.season_lookup, tmdb_episodes=self.episode_lookup))
        sdk = {
            'apscheduler.triggers.cron': {'CronTrigger': self.cron},
            'apscheduler.triggers.interval': {'IntervalTrigger': self.interval},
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

    def test_paginated_1883_card_separates_files_check_range_and_bookmark(self):
        self.configure(watchlist='', catalog_enabled=True)
        module = sys.modules[type(self.plugin).__module__]
        inventory = module.Inventory()
        inventory.add_owned(118357, '1883', {1: list(range(1, 11))}, poster='/public.jpg')
        for number in range(1, 7):
            inventory.add_owned(number, f'示例 {number}', {1: [1]})
        self.plugin._store.save_catalog(inventory.rows(), display_rows=inventory.display_rows())
        form, defaults = self.plugin.get_form()
        self.season_lookup.assert_not_called()  # Opening the settings makes no metadata requests.
        pagination, = components(form, 'VPagination')
        window, = components(form, 'VWindow')
        self.assertEqual(pagination['props']['model'], window['props']['model'])
        first, second = window['content']
        self.assertEqual(pagination['props']['length'], 2)
        self.assertEqual([len(list(components([page], 'VCard'))) for page in (first, second)], [6, 1])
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
        self.assertIn('暂无海报', str(second))
        bookmark, = components([card], 'VCheckbox')
        self.assertEqual((bookmark['props']['label'], bookmark['props']['model']), ('监控新季', 'follow_118357'))
        self.assertEqual(bookmark['slots']['label']['props']['class'], 'text-caption')
        self.assertTrue(defaults['follow_118357'])
        self.assertTrue(defaults['follow_6'])
        self.assertIn('不删除已有文件', str(form))
        self.assertNotIn(118357, self.plugin._current_watches())

        self.configure(watchlist='', catalog_enabled=True, catalog_approved=7, follow_118357=False, catalog_page=2)
        self.assertNotIn(118357, self.plugin._current_watches())
        self.assertIn(6, self.plugin._current_watches())
        self.assertEqual(self.plugin._store.catalog_display()[118357]['library'], 'S01 已入库 10 集')
        self.create.assert_not_called()

    def test_scan_reuses_tmdb_season_lookup_for_optional_poster(self):
        self.configure()
        self.season_lookup.return_value[0].poster_path = '/art.jpg'
        self.plugin.scan()
        self.season_lookup.assert_called_once_with(tmdbid=123)
        self.assertEqual(self.plugin._store.catalog_display()[123]['poster'], '/art.jpg')
        self.create.assert_not_called()

    def test_poster_job_retries_old_misses_and_ignores_monitoring_bookmark(self):
        self.configure(watchlist='123 | 4', follow_123=False, catalog_enabled=True)
        module = sys.modules[type(self.plugin).__module__]
        self.plugin._store.save_poster(123, '', int(module.time()))
        with self.plugin._store.db() as db:
            db.execute("DELETE FROM meta WHERE key='poster_retry_v022'")
        self.configure(watchlist='123 | 4', follow_123=False, catalog_enabled=True)
        self.media_lookup.return_value = SimpleNamespace(poster_path='https://image.tmdb.org/t/p/original/poster.jpg')
        job = self.plugin.get_service()[1]
        self.assertEqual(job['id'], 'SeasonWatchPosters')
        job['func']()
        self.media_lookup.assert_called_once_with(mtype='tv', media_source='themoviedb', media_id='123', cache=True)
        self.season_lookup.assert_not_called()
        self.assertEqual(self.plugin._store.catalog_display()[123]['poster'], '/poster.jpg')
        self.create.assert_not_called()

    def test_poster_job_limits_requests_and_prioritizes_unchecked_candidates(self):
        self.configure(watchlist='', catalog_enabled=True)
        module = sys.modules[type(self.plugin).__module__]
        inventory = module.Inventory()
        for tmdb_id in range(1, 10):
            inventory.add_owned(tmdb_id, str(tmdb_id), {1: [1]})
        self.plugin._store.save_catalog(inventory.rows(), display_rows=inventory.display_rows())
        self.plugin._store.save_poster(1, '', int(module.time()) - module.POSTER_RETRY_SECONDS - 1)
        self.media_lookup.return_value = SimpleNamespace(poster_path='https://private.example/hello.jpg')
        self.season_lookup.return_value[0].poster_path = '/regular.jpg'
        self.plugin.refresh_posters()
        self.assertEqual(self.media_lookup.call_count, module.POSTER_BATCH)
        self.assertEqual(self.media_lookup.call_args_list[0].kwargs['media_id'], '2')
        self.assertEqual(self.plugin._store.catalog_display()[2]['poster'], '/regular.jpg')
        self.assertEqual(self.plugin._store.catalog_display()[1]['poster'], '')
        self.assertEqual(self.create.call_count, 0)


if __name__ == '__main__':
    unittest.main()
