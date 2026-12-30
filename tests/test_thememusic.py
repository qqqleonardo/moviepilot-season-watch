import errno
import importlib
import errno
import importlib.util
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1] / 'plugins.v3' / 'thememusic'
namespace = ModuleType('theme_core')
namespace.__path__ = [str(PACKAGE)]
sys.modules['theme_core'] = namespace
library = importlib.import_module('theme_core.library')
provider = importlib.import_module('theme_core.provider')
downloads = importlib.import_module('theme_core.download')
engine_module = importlib.import_module('theme_core.engine')
Store = importlib.import_module('theme_core.store').Store
NFO = '<{tag}><title>{title}</title><year>2025</year><uniqueid type="tmdb">{id}</uniqueid></{tag}>'


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.movies, self.tv = self.root/'movies', self.root/'tv'
        self.movies.mkdir(); self.tv.mkdir()
        self.roots = [('movie', self.movies), ('tv', self.tv)]

    def media(self, name='Film', kind='movie', ident=123):
        p = (self.tv if kind == 'tv' else self.movies)/name
        p.mkdir()
        tag = 'tvshow' if kind == 'tv' else 'movie'
        (p/(tag+'.nfo')).write_text(NFO.format(tag=tag, title=name, id=ident))
        return p

    def test_types_nfo_and_scope(self):
        self.media(); self.media('Show', 'tv')
        rows, warnings = library.scan_library(self.roots)
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]['id'], rows[1]['id'])
        self.assertEqual({r['kind'] for r in rows}, {'tv', 'movie'})
        self.assertEqual(warnings, [])
        narrow, _ = library.scan_library([('tv', self.tv)])
        self.assertEqual([r['title'] for r in narrow], ['Show'])

    def test_no_season_duplicates(self):
        p = self.media(kind='tv')
        (p/'Season 01').mkdir()
        (p/'Season 01'/'tvshow.nfo').write_text(NFO.format(tag='tvshow',title='wrong',id=456))
        self.assertEqual(len(library.scan_library(self.roots)[0]), 1)

    def test_symlink_directory_and_nfo_excluded(self):
        p = self.media()
        (self.movies/'linked').symlink_to(p, target_is_directory=True)
        self.assertEqual(len(library.scan_library(self.roots)[0]), 1)
        q = self.movies/'Other'; q.mkdir(); (q/'movie.nfo').symlink_to(p/'movie.nfo')
        rows, warnings = library.scan_library(self.roots)
        self.assertEqual(len(rows), 1); self.assertTrue(warnings)

    def test_nfo_without_id_not_guessed_from_title(self):
        p = self.media(); (p/'movie.nfo').write_text('<movie><title>Film</title></movie>')
        rows, warnings = library.scan_library(self.roots)
        self.assertEqual(rows, []); self.assertIn('TMDB', warnings[0])

    def test_xml_entities_and_oversized_nfo_rejected(self):
        p = self.media()/'movie.nfo'
        for raw in ['<!DOCTYPE movie [<!ENTITY x "abc">]><movie/>', 'x' * (library.MAX_NFO + 1)]:
            p.write_text(raw)
            with self.assertRaises(ValueError): library.read_nfo(p, 'movie')
        p.write_bytes('<!DOCTYPE movie [<!ENTITY x "abc">]><movie/>'.encode('utf-16'))
        with self.assertRaises(ValueError): library.read_nfo(p, 'movie')

    def test_movie_flat_folder_ambiguous_skip(self):
        p = self.media(); (p/'one.mp4').touch(); (p/'two.mkv').touch()
        rows, warnings = library.scan_library(self.roots)
        self.assertFalse(rows); self.assertIn('独立目录', warnings[0])

    def test_movie_ignores_trailer_and_nas_system_dirs(self):
        p = self.media('Solo'); (p/'Solo.mkv').touch(); (p/'Solo-trailer.mp4').touch()
        ea = self.movies/'@eaDir'; ea.mkdir()
        (ea/'movie.nfo').write_text('<movie><title>Junk</title><uniqueid type="tmdb">999</uniqueid></movie>')
        rows, warnings = library.scan_library(self.roots)
        self.assertEqual([r['title'] for r in rows], ['Solo'])
        self.assertEqual(warnings, [])

    def test_bad_and_overlapping_roots(self):
        for config in [{'movie_paths': '/'}, {'movie_paths': 'relative'}, {'movie_paths': '/does-not-exist'},
                       {'movie_paths': str(self.movies), 'tv_paths': str(self.movies)}]:
            with self.assertRaises(ValueError): library.roots_from_config(config)
        self.assertEqual(library.roots_from_config({}), [])

    def test_directory_recheck_blocks_escape_and_link_swap(self):
        p = self.media()
        with self.assertRaises(ValueError): library.check_directory(self.root, self.roots, 'movie')
        moved = self.root/'moved'; p.rename(moved); p.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(ValueError): library.check_directory(p, self.roots, 'movie')

    def test_existing_audio_even_zero_bytes_is_preserved(self):
        p = self.media(); f = p/'Theme.M4A'; f.touch()
        self.assertEqual(library.existing_theme(p), f)

    def test_tv_existing_theme_detects_season_and_theme_music_dirs(self):
        show = self.media('VisionQuest', 'tv', 777)
        s1 = show / 'Season 1'; s1.mkdir()
        theme = s1 / 'theme.mp3'; theme.write_bytes(b'season theme')
        self.assertEqual(library.existing_theme(show, 'tv'), theme)
        rows, _ = library.scan_library(self.roots)
        self.assertTrue(rows[0]['exists'])

        show2 = self.media('ThemeSubdir', 'tv', 778)
        tm = show2 / 'theme-music'; tm.mkdir()
        song = tm / 'ost.mp3'; song.write_bytes(b'ost')
        self.assertEqual(library.existing_theme(show2, 'tv'), song)

    def test_existing_poster_prioritizes_standard_files_and_skips_symlinks(self):
        film = self.media('F1', 'movie', 911430)
        self.assertIsNone(library.existing_poster(film))
        named = film / 'F1-poster.jpg'; named.write_bytes(b'img1')
        self.assertEqual(library.existing_poster(film), named)
        folder = film / 'folder.png'; folder.write_bytes(b'img2')
        self.assertEqual(library.existing_poster(film), folder)
        poster = film / 'poster.jpg'; poster.write_bytes(b'img3')
        self.assertEqual(library.existing_poster(film), poster)
        poster.unlink()
        poster.symlink_to(folder)
        self.assertEqual(library.existing_poster(film), folder)

    def test_cancel_scan(self):
        self.media()
        with self.assertRaises(InterruptedError): library.scan_library(self.roots, active=lambda: False)


class ProviderTest(unittest.TestCase):
    def test_url_allowlist(self):
        canonical = 'https://www.youtube.com/watch?v=abcdefghijk'
        for raw in ['abcdefghijk', 'https://youtu.be/abcdefghijk?t=3', canonical+'&list=abc']:
            self.assertEqual(library.youtube_url(raw), canonical)
        for raw in ['http://127.0.0.1/private','file:///tmp/audio', 'https://youtube.com.evil.test/watch?v=abcdefghijk',
                    'https://www.youtube.com/playlist?list=123', '--exec rm', 'https://user@youtube.com/watch?v=abcdefghijk']:
            with self.assertRaises(ValueError): library.youtube_url(raw)

    def call(self, data, kind='tv', ident=123):
        with patch.object(provider.urllib.request, 'urlopen', return_value=io.BytesIO(json.dumps(data).encode())) as get:
            result = provider.lookup(kind, ident)
            return result, get.call_args.args[0].full_url

    def test_exact_type_and_id(self):
        result, url = self.call({'id':123,'youtube_theme_url':'https://youtu.be/abcdefghijk'})
        self.assertIn('/tv_shows/themoviedb/123.json', url)
        self.assertEqual(result['state'], 'matched')
        _, url = self.call({'id':123}, 'movie')
        self.assertIn('/movies/themoviedb/123.json', url)
        with self.assertRaises(ValueError): self.call({'id':456})

    def test_not_found_is_different_from_network_error(self):
        for code in [404, 429, 500]:
            error = urllib.error.HTTPError('https://example.test', code, '', {}, None)
            with patch.object(provider.urllib.request, 'urlopen', side_effect=error):
                if code == 404: self.assertEqual(provider.lookup('tv',123)['state'], 'missing')
                else:
                    with self.assertRaises(RuntimeError): provider.lookup('tv',123)

    def test_invalid_json_and_redirect_url_rejected(self):
        with patch.object(provider.urllib.request,'urlopen',return_value=io.BytesIO(b'<html>error</html>')):
            with self.assertRaises(ValueError): provider.lookup('tv',123)
        with self.assertRaises(ValueError): self.call({'id':123,'youtube_theme_url':'http://localhost/'})

    def test_poster_and_availability(self):
        r, _ = self.call({'id':123, 'poster_path':'/../../etc/passwd', 'youtube_theme_url':'abcdefghijk',
                         'youtube_theme_availability':{'status':'unavailable'}})
        self.assertEqual(r['poster'], ''); self.assertFalse(r['url'])

    def test_lookup_uses_configured_http_proxy(self):
        fake = io.BytesIO(json.dumps({'id': 123, 'youtube_theme_url': 'abcdefghijk'}).encode())
        with patch.object(provider.urllib.request, 'build_opener') as build:
            build.return_value.open.return_value = fake
            result = provider.lookup('tv', 123, proxy='http://127.0.0.1:7890')
        self.assertEqual(result['state'], 'matched')
        build.assert_called_once()


class EngineTest(LibraryTest):
    def setUp(self):
        super().setUp()
        self.config = {'preview':True, 'auto_download':False, 'max_downloads':3}
        self.engine = engine_module.Engine(self.root/'data', self.roots, self.config)
        self.addCleanup(self.engine.close)
        self.lookup = patch.object(engine_module,'lookup', return_value={'url':'https://www.youtube.com/watch?v=abcdefghijk',
            'poster':'/abc.jpg', 'state':'matched','note':'匹配成功'}).start()
        self.addCleanup(patch.stopall)
        self.download = patch.object(engine_module, 'download', return_value=True).start()
        patch.object(engine_module,'runtime_status',return_value={'ready':True,'checks':{}}).start()

    def test_preview_never_downloads(self):
        self.media(); self.engine.config['auto_download'] = True
        self.engine.scan(auto=True)
        self.download.assert_not_called()
        row = self.engine.listing()['items'][0]
        self.assertEqual(row['display_state'], 'matched')
        with self.assertRaises(ValueError): self.engine.start(ident=row['id'])

    def test_readonly_scan_never_downloads_even_if_auto(self):
        self.media(); self.engine.config.update(preview=False,auto_download=True)
        self.engine.scan(auto=False); self.download.assert_not_called()

    def test_automatic_download_limit(self):
        for i in range(5): self.media(f'Film {i}', ident=100+i)
        self.engine.config.update(preview=False, auto_download=True, max_downloads=2)
        with patch.object(self.engine.stop, 'wait', return_value=False):
            self.engine.scan(auto=True)
        self.assertEqual(self.download.call_count, 2)

    def test_missing_is_cached_and_cancelled_publish_does_not_write(self):
        self.media()
        self.lookup.return_value={'url':'','poster':'','state':'missing','note':'未收录'}
        self.engine.scan(); self.engine.scan()
        self.lookup.assert_called_once()
        self.assertEqual(self.engine.listing()['items'][0]['display_state'],'missing')
        stop=threading.Event();stop.set()
        p=self.movies/'Film';source=p/'.source';source.write_bytes(b'audio')
        with self.assertRaises(InterruptedError): downloads.publish(source,p,self.roots,'movie',stop)
        self.assertFalse((p/'theme.mp3').exists())

    def test_manual_choice_survives_rescan(self):
        self.media(); self.engine.scan(); row = self.engine.listing()['items'][0]
        self.engine.select(row['id'],url='https://youtu.be/zyxwvutsrqp')
        self.engine.scan(); row = self.engine.listing()['items'][0]
        self.assertIn('zyxwvutsrqp', row['play_url']); self.assertEqual(row['source'],'手动选择')
        self.lookup.assert_called_once()

    def test_ignore_and_existing_preserved(self):
        p = self.media(); self.engine.scan(); row = self.engine.listing()['items'][0]
        self.engine.select(row['id'],ignored=True)
        self.engine.config.update(preview=False,auto_download=True)
        self.engine.scan(auto=True); self.download.assert_not_called()
        self.engine.select(row['id'],ignored=False)
        (p/'theme.mp3').write_bytes(b'existing')
        self.engine.scan(auto=True); self.download.assert_not_called()
        self.assertEqual(self.engine.listing()['items'][0]['display_state'], 'existing')

    def test_scope_change_hides_and_blocks_old_ids(self):
        self.media(); self.engine.scan(); row=self.engine.listing()['items'][0]
        new = engine_module.Engine(self.root/'data', [('tv',self.tv)], self.config)
        self.addCleanup(new.close)
        self.assertEqual(new.listing()['total'],0)
        with self.assertRaises(ValueError): new.select(row['id'],ignored=True)

    def test_failed_scan_retains_previous_rows(self):
        self.media(); self.engine.scan()
        with patch.object(engine_module,'scan_library',side_effect=OSError('unreadable')):
            with self.assertRaises(OSError): self.engine.scan()
        self.assertEqual(self.engine.listing()['total'],1)

    def test_download_failure_is_visible_and_cooldown_set(self):
        self.media(); self.engine.scan(); row=self.engine.listing()['items'][0]
        self.engine.config['preview']=False
        self.download.side_effect=RuntimeError('来源限制下载')
        self.engine._download(row['id'])
        updated=self.engine.listing()['items'][0]
        self.assertEqual(updated['display_state'],'error'); self.assertGreater(updated['retry_at'],0)
        self.assertIn('来源限制', updated['note'])
        self.engine.scan()
        self.assertEqual(self.engine.listing()['items'][0]['display_state'], 'error')

    def test_single_worker_and_disabled_after_close(self):
        self.media()
        self.engine.lock.acquire()
        try:
            with self.assertRaises(ValueError): self.engine.start()
        finally: self.engine.lock.release()
        self.engine.close()
        with self.assertRaises(ValueError): self.engine.start()

    def test_pagination_and_cross_page_search(self):
        for i in range(14): self.media(f'Movie {i:02d}', ident=100+i)
        self.engine.scan()
        self.assertEqual(len(self.engine.listing()['items']),12)
        self.assertEqual(len(self.engine.listing(page=2)['items']),2)
        self.assertEqual(self.engine.listing(search='Movie 13')['total'],1)
        self.assertEqual(self.engine.listing(status='missing')['total'],0)

    def test_kind_filter_and_counts(self):
        self.media('Inception', 'movie', 27205)
        self.media('Interstellar', 'movie', 157336)
        show = self.media('Breaking Bad', 'tv', 1396)
        (show / 'theme.mp3').write_bytes(b'existing')
        self.engine.scan()

        all_res = self.engine.listing()
        self.assertEqual(all_res['total'], 3)
        self.assertEqual(all_res['stats']['movie'], 2)
        self.assertEqual(all_res['stats']['tv'], 1)

        movies = self.engine.listing(kind='movie')
        self.assertEqual(movies['total'], 2)
        self.assertEqual({r['kind'] for r in movies['items']}, {'movie'})
        self.assertEqual(movies['stats']['total'], 3)

        tv = self.engine.listing(kind='tv', status='existing')
        self.assertEqual(tv['total'], 1)
        self.assertEqual(tv['items'][0]['title'], 'Breaking Bad')

        self.assertEqual(self.engine.listing(kind='tv', status='matched')['total'], 0)
        self.assertEqual(self.engine.listing(kind='invalid')['total'], 3)

    def test_atomic_no_clobber(self):
        p = self.media(); source=p/'.download';source.write_bytes(b'new music')
        self.assertTrue(downloads.publish(source,p,self.roots,'movie',threading.Event()))
        source.unlink()
        # Existing file untouched by the publishing step (use independent source).
        other=p/'.other';other.write_bytes(b'other')
        self.assertFalse(downloads.publish(other,p,self.roots,'movie',threading.Event()))
        self.assertEqual((p/'theme.mp3').read_bytes(),b'new music')

    def test_publish_falls_back_to_exclusive_copy_without_hardlinks(self):
        p = self.media(); source = p/'.download'; source.write_bytes(b'smb audio')
        with patch.object(downloads.os, 'link', side_effect=OSError(errno.EPERM, 'no hardlink')):
            self.assertTrue(downloads.publish(source, p, self.roots, 'movie', threading.Event()))
            self.assertEqual((p/'theme.mp3').read_bytes(), b'smb audio')
            other = p/'.other'; other.write_bytes(b'should not clobber')
            self.assertFalse(downloads.publish(other, p, self.roots, 'movie', threading.Event()))
            self.assertEqual((p/'theme.mp3').read_bytes(), b'smb audio')

    def test_downloaded_state_is_filterable_and_runtime_unready_skips_auto_errors(self):
        self.media('Alpha', ident=101)
        self.engine.config.update(preview=False, auto_download=True)
        with patch.object(engine_module, 'runtime_status', return_value={'ready': False, 'checks': {'FFmpeg': False}}):
            self.engine.scan(auto=True)
        self.download.assert_not_called()
        self.assertEqual(self.engine.listing()['items'][0]['display_state'], 'matched')
        with patch.object(self.engine.stop, 'wait', return_value=False):
            self.engine.scan(auto=True)
        listed = self.engine.listing(status='downloaded')
        self.assertEqual(listed['total'], 1)
        self.assertEqual(listed['items'][0]['display_state'], 'downloaded')
        self.assertEqual(listed['stats']['downloaded'], 1)

    def test_tv_season_publish_links_all_seasons_and_falls_back_to_root(self):
        show = self.media('MultiSeason', 'tv', 801)
        s1 = show / 'Season 1'; s2 = show / 'Season 2'
        s1.mkdir(); s2.mkdir()
        src = show / '.src'; src.write_bytes(b'season audio')
        self.assertTrue(downloads.publish(src, show, self.roots, 'tv', threading.Event(), tv_location='season'))
        self.assertTrue((s1 / 'theme.mp3').is_file())
        self.assertTrue((s2 / 'theme.mp3').is_file())
        self.assertEqual((s1 / 'theme.mp3').stat().st_ino, (s2 / 'theme.mp3').stat().st_ino)
        self.assertFalse((show / 'theme.mp3').exists())
        # Already has theme in Season -> never overwrite.
        self.assertFalse(downloads.publish(src, show, self.roots, 'tv', threading.Event(), tv_location='season'))

        flat_show = self.media('NoSeasonDir', 'tv', 802)
        src2 = flat_show / '.src'; src2.write_bytes(b'fallback audio')
        self.assertTrue(downloads.publish(src2, flat_show, self.roots, 'tv', threading.Event(), tv_location='season'))
        self.assertTrue((flat_show / 'theme.mp3').is_file())

    def test_delete_theme_respects_preview_and_removes_season_and_theme_music_files(self):
        show = self.media('Removable', 'tv', 901)
        s1 = show / 'Season 1'; s1.mkdir()
        (s1 / 'theme.mp3').write_bytes(b'old theme')
        tm = show / 'theme-music'; tm.mkdir()
        (tm / 'alt.mp3').write_bytes(b'alt theme')
        (s1 / 'Removable.S01E01.mkv').write_bytes(b'video')
        self.engine.scan()
        row = self.engine.listing()['items'][0]
        self.assertEqual(row['display_state'], 'existing')
        self.assertIn('youtube.com/watch?v=abcdefghijk', row['play_url'])
        with self.assertRaises(ValueError):
            self.engine.delete_theme(row['id'])
        self.assertTrue((s1 / 'theme.mp3').exists())

        self.engine.config['preview'] = False
        removed = self.engine.delete_theme(row['id'])
        self.assertEqual(removed, 2)
        self.assertFalse((s1 / 'theme.mp3').exists())
        self.assertFalse(tm.exists())
        self.assertTrue((s1 / 'Removable.S01E01.mkv').exists())
        self.assertTrue((show / 'tvshow.nfo').exists())
        updated = self.engine.listing()['items'][0]
        self.assertEqual(updated['has_file'], 0)
        self.assertEqual(updated['display_state'], 'matched')

    def test_download_command_and_mp3_validation(self):
        p=self.media(); commands=[]
        def fake(command, stopped, **kwargs):
            commands.append(command)
            if command[0]=='ffprobe': return json.dumps({'format':{'duration':'120'},'streams':[{'codec_type':'audio'}]})
            output=Path(command[command.index('-o')+1].replace('%(ext)s','mp3'))
            output.write_bytes(b'a'*2048)
            return ''
        with patch.object(downloads,'runtime_status',return_value={'ready':True}), patch.object(downloads,'run',side_effect=fake):
            row={'path':str(p),'kind':'movie','manual_url':'abcdefghijk','url':''}
            self.assertTrue(downloads.download(row,self.roots,{},threading.Event()))
        self.assertTrue((p/'theme.mp3').is_file())
        for arg in ['--ignore-config','--no-plugin-dirs','--no-remote-components','--no-playlist','--max-filesize']:
            self.assertIn(arg, commands[0])
        self.assertEqual(commands[1][0],'ffprobe')


class TransferEventTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.movies = self.root / 'movies'
        self.other = self.root / 'other'
        self.movies.mkdir()
        self.other.mkdir()
        self.registered = []

        outer = self

        class Base:
            def get_data_path(self):
                return outer.root / 'data'

        def register(event_type):
            def wrap(fn):
                outer.registered.append((event_type, fn.__name__))
                return fn
            return wrap

        stubs = {
            'apscheduler.triggers.cron': {'CronTrigger': type('C', (), {'from_crontab': staticmethod(lambda *a, **k: object())})},
            'fastapi': {'Body': lambda *a, **k: None, 'Depends': lambda *a, **k: None, 'HTTPException': RuntimeError},
            'fastapi.responses': {'FileResponse': object},
            'app.sdk.plugin': {'_PluginBase': Base},
            'app.api.dependencies.auth': {'get_current_active_superuser': lambda: None},
            'app.sdk.events': {'eventmanager': type('E', (), {'register': staticmethod(register)})()},
            'app.schemas.types': {'EventType': type('T', (), {'TransferComplete': 'transfer.complete'})},
        }
        modules = {}
        for name, attrs in stubs.items():
            m = ModuleType(name)
            m.__dict__.update(attrs)
            modules[name] = m
        patcher = patch.dict(sys.modules, modules)
        patcher.start()
        self.addCleanup(patcher.stop)

        spec = importlib.util.spec_from_file_location('theme_event_test', PACKAGE / '__init__.py',
                                                      submodule_search_locations=[str(PACKAGE)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        self.plugin = module.ThemeMusic()
        self.plugin._guard = threading.Lock()
        self.plugin._event_lock = threading.Lock()
        self.plugin._transfer_delay = 0.04
        self.plugin._transfer_max_retries = 2
        self.addCleanup(self.plugin.stop_service)

    def _event(self, target_path):
        dir_item = type('Item', (), {'path': str(target_path)})()
        transfer_info = type('Info', (), {'target_diritem': dir_item})()
        return type('Evt', (), {'event_data': {'transferinfo': transfer_info}})()

    def test_registers_event_coalesces_burst_and_filters_scope(self):
        self.assertIn(('transfer.complete', 'on_transfer_complete'), self.registered)
        self.plugin.init_plugin({'enabled': True, 'watch_transfer': True, 'movie_paths': str(self.movies)})
        fired = threading.Event()
        calls = []

        def fake_start(auto=False, **_):
            calls.append(auto)
            fired.set()

        self.plugin._engine.start = fake_start
        # Out-of-scope transfer must be ignored.
        self.plugin.on_transfer_complete(self._event(self.other / 'Nope'))
        self.assertFalse(fired.wait(0.1))
        self.assertEqual(calls, [])

        # Multiple in-scope transfers coalesce into one debounced scan.
        for name in ('A', 'B', 'C'):
            self.plugin.on_transfer_complete(self._event(self.movies / name))
        self.assertTrue(fired.wait(1.0))
        self.assertEqual(calls, [True])

    def test_disabled_or_watch_off_or_stopped_never_fires(self):
        self.plugin.init_plugin({'enabled': True, 'watch_transfer': False, 'movie_paths': str(self.movies)})
        fired = threading.Event()
        self.plugin._engine.start = lambda **_: fired.set()
        self.plugin.on_transfer_complete(self._event(self.movies / 'Film'))
        self.assertFalse(fired.wait(0.1))

        self.plugin.init_plugin({'enabled': True, 'watch_transfer': True, 'movie_paths': str(self.movies)})
        self.plugin._engine.start = lambda **_: fired.set()
        self.plugin.on_transfer_complete(self._event(self.movies / 'Film'))
        self.plugin.stop_service()
        self.assertFalse(fired.wait(0.1))

    def test_busy_worker_retries_after_delay(self):
        self.plugin.init_plugin({'enabled': True, 'watch_transfer': True, 'movie_paths': str(self.movies)})
        fired = threading.Event()
        attempts = []

        def flaky_start(auto=False, **_):
            attempts.append(auto)
            if len(attempts) == 1:
                self.plugin._engine.progress['busy'] = True
                raise ValueError('busy')
            self.plugin._engine.progress['busy'] = False
            fired.set()

        self.plugin._engine.start = flaky_start
        self.plugin.on_transfer_complete(self._event(self.movies / 'Film'))
        self.assertTrue(fired.wait(1.0))
        self.assertEqual(attempts, [True, True])


if __name__ == '__main__':
    unittest.main()
