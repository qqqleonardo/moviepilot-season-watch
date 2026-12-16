from __future__ import annotations

import importlib
import importlib.util
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from types import SimpleNamespace

PACKAGE = Path(__file__).resolve().parents[1] / 'plugins.v3' / 'seasonwatch'
spec = importlib.util.spec_from_file_location('seasonwatch_core', PACKAGE / 'core.py')
core = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)

TODAY = date(2026, 12, 8)


def season(number, first_air='2026-12-08', episodes=10):
    return {'season_number': number, 'air_date': first_air, 'episode_count': episodes}


class EngineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'test.db'
        self.store = core.Store(self.path)
        self.data = {123: [season(0), season(1), season(3), season(4)]}
        self.episodes = {}
        self.sent = []
        self.writes = []
        self.next_result = (101, '')
        self.watch = core.parse_watchlist('123 | 4 | auto | 一部剧')
        self.engine = self.make_engine()

    def make_engine(self, cap=5):
        return core.Engine(self.store, self.data.get, lambda t, s: self.episodes.get((t, s), []),
                           self.subscribe, self.notify, max_add=cap)

    def subscribe(self, watch, num):
        self.writes.append((watch.tmdb_id, num))
        if isinstance(self.next_result, Exception):
            raise self.next_result
        return self.next_result

    def notify(self, watch, num, premiere):
        self.sent.append((watch.tmdb_id, num, premiere))

    def scan(self, preview=False, recipient=''):
        return self.engine.scan(self.watch, TODAY, preview=preview, default_mode='auto', recipient=recipient)

    def state(self, season_number):
        row = self.store.get((123, season_number))
        return row['state'] if row else None

    def test_does_not_backfill_or_readd_after_host_completes(self):
        self.scan()
        self.assertEqual(self.writes, [(123, 4)])
        self.assertEqual(self.state(4), 'subscribed')
        self.store = core.Store(self.path)  # restarted; host's active subscription is now gone
        self.engine = self.make_engine()
        self.data[123] += [season(5)]
        self.scan()
        self.assertEqual(self.writes, [(123, 4), (123, 5)])
        self.assertIsNone(self.state(3))
        self.assertIsNone(self.state(0))

    def test_preview_has_no_season_side_effects_or_notifications(self):
        self.watch = core.parse_watchlist('123 | 4 | confirm')
        self.assertIn('预览未建单', self.scan(preview=True, recipient='person')[0])
        self.assertEqual(self.writes, [])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.store.records(), [])

    def test_waits_for_future_unknown_or_placeholder(self):
        self.data[123] = [season(4, '2026-12-09'), season(5, None), season(6, episodes=0)]
        self.scan()
        self.assertEqual(self.writes, [])
        self.episodes[(123, 5)] = [SimpleNamespace(episode_number=1, air_date='2026-12-01')]
        self.scan()
        self.assertEqual(self.writes, [(123, 5)])

    def test_pending_notify_once_and_approve_once(self):
        self.watch = core.parse_watchlist('123 | 4 | confirm')
        self.scan(recipient='app|alice')
        self.scan(recipient='app|alice')
        self.assertEqual(self.sent, [(123, 4, TODAY)])
        self.assertEqual(self.writes, [])
        self.assertEqual(self.state(4), 'pending')
        self.engine.decide(self.watch, TODAY, 'approve', (123, 4), preview=False)
        self.engine.decide(self.watch, TODAY, 'approve', (123, 4), preview=False)
        self.assertEqual(self.writes, [(123, 4)])

    def test_skip_one_season_and_revalidate_delayed_premiere(self):
        self.watch = core.parse_watchlist('123 | 4 | confirm')
        self.scan()
        self.engine.decide(self.watch, TODAY, 'skip', (123, 4), preview=False)
        self.data[123].append(season(5))
        self.scan()
        self.data[123][-1] = season(5, '2027-02-01')
        self.assertIn('仍待确认', self.engine.decide(self.watch, TODAY, 'approve', (123, 5), preview=False))
        self.assertEqual(self.state(4), 'skipped')
        self.assertEqual(self.state(5), 'pending')
        self.assertEqual(self.writes, [])

    def test_temporary_failure_retries_but_unknown_outcome_does_not(self):
        self.next_result = (None, '暂时无法建订阅')
        self.scan()
        self.assertEqual(self.state(4), 'ready')
        self.next_result = RuntimeError('possibly committed')
        self.scan()
        self.assertEqual(self.state(4), 'writing')
        self.next_result = (101, '')
        self.scan()
        self.assertEqual(self.writes, [(123, 4), (123, 4)])

    def test_only_one_concurrent_scan_claims_season(self):
        second = self.make_engine()
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(engine.scan, self.watch, TODAY, preview=False, default_mode='auto')
                for engine in (self.engine, second)
            ]
            for job in jobs:
                job.result(timeout=5)
        self.assertEqual(self.writes, [(123, 4)])
        self.assertEqual(self.state(4), 'subscribed')

    def test_submit_budget_and_host_existing_id(self):
        self.engine = self.make_engine(cap=1)
        self.data[123].append(season(5))
        self.next_result = (19, '订阅已存在')
        self.scan()
        self.assertEqual(self.writes, [(123, 4)])
        self.assertIn('原已存在', self.store.get((123, 4))['note'])
        self.scan()
        self.assertEqual(self.writes, [(123, 4), (123, 5)])

    def test_metadata_failure_isolated_to_one_show(self):
        self.watch = core.parse_watchlist('789 | 2\n123 | 4')
        self.data[789] = [season(2), season(2, '2026-12-01')]
        self.scan()
        self.assertEqual(self.writes, [(123, 4)])

    def test_switch_from_auto_to_confirm_blocks_unapproved_retry(self):
        self.next_result = (None, '稍后')
        self.scan()
        self.watch = core.parse_watchlist('123 | 4 | confirm')
        self.scan()
        self.assertEqual(self.state(4), 'pending')
        self.assertEqual(self.writes, [(123, 4)])

    def test_switch_from_confirm_to_auto_promotes_pending_but_keeps_skipped(self):
        self.data[123].append(season(5))
        self.watch = core.parse_watchlist('123 | 4 | confirm')
        self.scan()
        self.engine.decide(self.watch, TODAY, 'skip', (123, 4), preview=False)
        self.assertEqual(self.state(4), 'skipped')
        self.assertEqual(self.state(5), 'pending')
        self.watch = core.parse_watchlist('123 | 4 | auto')
        self.scan()
        self.assertEqual(self.state(4), 'skipped')
        self.assertEqual(self.state(5), 'subscribed')
        self.assertEqual(self.writes, [(123, 5)])


class WatchListTest(unittest.TestCase):
    def test_input_normalization(self):
        parsed = core.parse_watchlist('# Test\nhttps://www.themoviedb.org/tv/123-show | S04 || 剧名\n1234 | 2 | confirm')
        self.assertEqual(parsed[123], core.Watch(123, 4, 'default', '剧名'))
        self.assertEqual(parsed[1234].mode, 'confirm')

    def test_wrong_input_is_rejected(self):
        for text in ('123 | 0', '123 | 4\n123 | 5', '123 | 4 | typo',
                     'https://example.com/tv/123 | 4', 'https://www.themoviedb.org/movie/123 | 4', '123 alone'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                core.parse_watchlist(text)


if __name__ == '__main__':
    unittest.main()
