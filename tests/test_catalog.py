from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1] / 'plugins.v3' / 'seasonwatch'
namespace = ModuleType('seasonwatch_catalog_test')
namespace.__path__ = [str(PACKAGE)]
sys.modules[namespace.__name__] = namespace
catalog = importlib.import_module(namespace.__name__ + '.catalog')
core = importlib.import_module(namespace.__name__ + '.core')
sources = importlib.import_module(namespace.__name__ + '.sources')


class CatalogTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = core.Store(self.root / 'state.sqlite3')
        self.inv = catalog.Inventory()

    def test_inventory_prefers_owned_seasons_over_subscriptions_and_unions_episodes(self):
        self.inv.add_owned(123, '剧名', {'2': [1, 2], '0': [1, 2]})
        self.inv.add_owned(123, '剧名', {2: [2, 3]})
        self.inv.add_subscription({'media_source': 'themoviedb', 'media_id': '123', 'type': '电视剧', 'season': 3}, history=False)
        self.inv.add_subscription({'media_source': 'themoviedb', 'media_id': '123', 'type': '电视剧', 'season': 8, 'episode_group': 'other-order'}, history=True)
        self.assertEqual(self.inv.rows(), [(123, '剧名', 3, 2, 3, 3, 0)])

    def test_unknown_identity_or_specials_are_not_imported(self):
        self.inv.add_owned(0, '没有 ID', {1: [1]})
        self.inv.add_owned(12, '仅特别篇', {0: [1]})
        self.inv.add_owned(13, '空季', {4: [0, None, 'garbage']})
        self.assertEqual(self.inv.rows(), [])
        self.assertEqual(len(self.inv.issues), 3)
        self.assertEqual(catalog.tmdb_identity({'media_source': 'tvdb', 'media_id': '123'}), 0)

    def test_snapshot_and_bookmark_optout(self):
        self.inv.add_owned(123, '剧一', {2: [1, 2]})
        self.inv.add_owned(456, '剧二', {1: [1]})
        self.store.save_catalog(self.inv.rows())
        config = {'catalog_enabled': True}
        self.assertEqual(catalog.watch_selection({}, self.store.catalog(), config), {})
        config['catalog_approved'] = max(row['seq'] for row in self.store.catalog())
        config['follow_456'] = False
        self.inv.add_owned(789, '后来加入', {1: [1]})
        self.store.save_catalog(self.inv.rows())
        self.assertEqual(set(catalog.watch_selection({}, self.store.catalog(), config)), {123})
        config['catalog_auto_new'] = True
        self.assertEqual(set(catalog.watch_selection({}, self.store.catalog(), config)), {123, 789})
        config['follow_456'] = True
        self.assertEqual(set(catalog.watch_selection({}, self.store.catalog(), config)), {123, 456, 789})

    def test_restarts_preserve_original_start_and_allow_manual_override(self):
        self.inv.add_owned(123, '剧一', {1: [1]})
        self.store.save_catalog(self.inv.rows())
        first = self.store.catalog()[0]['seq']
        self.inv.add_owned(123, '剧一', {2: [1]})
        self.store = core.Store(self.root / 'state.sqlite3')
        self.store.save_catalog(self.inv.rows())
        row, = self.store.catalog()
        self.assertEqual((row['seq'], row['first'], row['owned']), (first, 2, 2))
        manual = core.parse_watchlist('123 | 3 | confirm')
        config = {'catalog_enabled': True, 'catalog_approved': first}
        self.assertEqual(catalog.watch_selection(manual, [row], config)[123], manual[123])
        config['follow_123'] = False
        self.assertEqual(catalog.watch_selection(manual, [row], config), {})

    def test_subscription_only_candidates_need_explicit_opt_in(self):
        self.inv.add_subscription({'type': '电视剧', 'tmdbid': '1', 'season': 2, 'name': '剧一'}, history=True)
        self.store.save_catalog(self.inv.rows())
        configuration = {'catalog_enabled': True, 'catalog_approved': 1}
        self.assertEqual(catalog.watch_selection({}, self.store.catalog(), configuration), {})
        configuration['catalog_subscriptions'] = True
        self.assertEqual(catalog.watch_selection({}, self.store.catalog(), configuration)[1].first_season, 3)

    def test_local_library_reads_only_identified_series_and_named_video_files(self):
        show = self.root / 'Show'; directory = show / 'Season 02'; directory.mkdir(parents=True)
        (show / 'tvshow.nfo').write_text('<tvshow><title>Show</title><uniqueid type="tmdb">123</uniqueid></tvshow>')
        (directory / 'Show.S02E01.mkv').touch()
        (directory / 'Show.S02E02.mkv').touch()
        (directory / 'Show.S03E01.srt').touch()
        (directory / 'Show.S04E01.mkv').symlink_to(directory / 'Show.S02E01.mkv')
        sources.read_local_library(self.inv, [self.root], active=lambda: True)
        self.assertEqual(self.inv.rows(), [(123, 'Show', 3, 2, 2, 0, 0)])

    def test_local_library_accepts_nfo_comments_cdata_and_utf16(self):
        for tmdb_id, encoding in ((123, 'UTF-8'), (456, 'UTF-16')):
            show = self.root / str(tmdb_id)
            show.mkdir()
            xml = (f'<?xml version="1.0" encoding="{encoding}"?>\n'
                   '<!-- Generated by a media manager -->'
                   '<tvshow><title><![CDATA[Title & subtitle]]></title>'
                   f'<uniqueid type="tmdb"> {tmdb_id} </uniqueid></tvshow>')
            (show / 'tvshow.nfo').write_bytes(xml.encode(encoding))
            (show / 'Show.S01E01.mkv').touch()
        sources.read_local_library(self.inv, [self.root], active=lambda: True)
        self.assertEqual(sorted(self.inv.rows()), [
            (123, 'Title & subtitle', 2, 1, 1, 0, 0),
            (456, 'Title & subtitle', 2, 1, 1, 0, 0),
        ])
        self.assertEqual(self.inv.issues, set())

    def test_local_library_still_rejects_dtd_and_oversized_nfo(self):
        for directory, xml in (('DTD', b'<!DOCTYPE tvshow><tvshow><tmdbid>123</tmdbid></tvshow>'),
                               ('Too large', b' ' * (sources.MAX_NFO_BYTES + 1))):
            show = self.root / directory
            show.mkdir()
            (show / 'tvshow.nfo').write_bytes(xml)
            (show / 'Show.S01E01.mkv').touch()
        sources.read_local_library(self.inv, [self.root], active=lambda: True)
        self.assertEqual(self.inv.rows(), [])
        self.assertEqual(self.inv.issues, {
            'DTD：无法读取 tvshow.nfo（不支持 DTD）',
            'Too large：无法读取 tvshow.nfo（文件超过 1 MiB）',
        })

    def test_1883_counts_come_from_library_files_not_metadata(self):
        show = self.root / '1883'
        show.mkdir()
        (show / 'tvshow.nfo').write_text(
            '<tvshow><title>1883</title><tmdbid>118357</tmdbid>'
            '<thumb aspect="poster">https://image.tmdb.org/t/p/original/cover.jpg</thumb></tvshow>'
        )
        for ep in range(1, 11):
            (show / f'1883.S01E{ep:02d}.mkv').touch()
        (show / '1883.S02E01.srt').touch()
        sources.read_local_library(self.inv, [self.root], active=lambda: True)
        self.store.save_catalog(self.inv.rows(), display_rows=self.inv.display_rows())
        row, = self.store.catalog()
        media = self.store.catalog_display()[118357]
        self.assertEqual((row['first'], media['library'], media['poster']), (2, 'S01 已入库 10 集', '/cover.jpg'))

        # Later scans may observe fewer files without changing the monitoring baseline.
        refreshed = catalog.Inventory()
        refreshed.add_owned(118357, '1883', {1: [1, 2], 2: [1]})
        self.store.save_catalog(refreshed.rows(), display_rows=refreshed.display_rows())
        row, = self.store.catalog()
        self.assertEqual(row['first'], 2)
        self.assertEqual(self.store.catalog_display()[118357]['library'], 'S01 已入库 2 集 · S02 已入库 1 集')
        sources_inventory = catalog.Inventory()
        self.store.save_catalog(sources_inventory.rows(), display_rows=sources_inventory.display_rows())
        self.assertEqual(self.store.catalog_display()[118357]['poster'], '/cover.jpg')

    def test_latest_positive_library_observation_can_drop_an_old_season(self):
        self.store.save_catalog([(123, 'Dexter', 3, 2, 2, 0, 0)])
        self.inv.add_owned(123, 'Dexter', {1: [1, 2, 3]})
        self.store.save_catalog(self.inv.rows(), display_rows=self.inv.display_rows())
        row, = self.store.catalog()
        self.assertEqual((row['first'], row['owned'], row['owned_count']), (3, 1, 3))
        self.assertEqual(self.store.repair_catalog_start_seasons(), 1)
        self.assertEqual(self.store.catalog()[0]['first'], 2)
        self.assertEqual(self.store.repair_catalog_start_seasons(), 0)

    def test_poster_allowlist_and_regular_season_fallback(self):
        for private in ('http://media.local/abc.jpg', '/api/poster.jpg', '/abc.jpg?token=XYZ',
                        'https://image.tmdb.org.evil/t/p/w185/a.jpg', 'https://image.tmdb.org/t/p/w185/a.jpg?api_key=XYZ'):
            self.assertEqual(catalog.poster_path(private), '')
        self.assertEqual(catalog.season_poster([
            {'season_number': 0, 'poster_path': '/special.jpg'},
            {'season_number': 2, 'poster_path': '/later.jpg'},
            {'season_number': 1, 'poster_path': 'https://image.tmdb.org/t/p/w500/first.jpg'},
        ]), '/first.jpg')

    def test_media_server_adapter_only_reads_tv_and_groups_duplicate_sources(self):
        class Server:
            def get_librarys(self):
                return [SimpleNamespace(id='1', name='Shows')]
            def get_items(self, library_id):
                assert library_id == '1'
                return [SimpleNamespace(item_type='Movie', item_id='2', media_id='567', media_source='themoviedb'),
                        SimpleNamespace(item_type='电视剧', item_id='3', media_id='123', media_source='themoviedb', title='Show')]
            def get_tv_episodes(self, item_id):
                assert item_id == '3'
                return item_id, {2: [1]}
        services = ModuleType('app.sdk.services')
        services.MediaServerHelper = lambda: SimpleNamespace(get_services=lambda: {'one': SimpleNamespace(instance=Server())})
        with patch.dict(sys.modules, {'app.sdk.services': services}):
            sources.read_media_servers(self.inv, active=lambda: True)
        self.assertEqual(self.inv.rows(), [(123, 'Show', 3, 2, 1, 0, 0)])
