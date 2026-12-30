"""Exercise actual FastAPI endpoints using an authenticated host double."""
import importlib.util
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

HAS_FASTAPI = bool(importlib.util.find_spec('fastapi') and importlib.util.find_spec('httpx'))
if HAS_FASTAPI:
    from fastapi import FastAPI, Header, HTTPException
    from fastapi.testclient import TestClient

PACKAGE = Path(__file__).resolve().parents[1]/'plugins.v3'/'thememusic'


@unittest.skipUnless(HAS_FASTAPI, 'FastAPI HTTP host tests require fastapi and httpx')
class HostTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.lib = self.root/'movies'; self.lib.mkdir()
        outer = self
        class Base:
            def get_data_path(self): return outer.root/'data'
        def auth(authorization: str = Header(default='')):
            if authorization != 'Bearer test-admin': raise HTTPException(403,'管理员权限不足')
        stubs = {}
        for name, attributes in {'app.sdk.plugin':{'_PluginBase':Base},
                                 'app.api.dependencies.auth':{'get_current_active_superuser':auth}}.items():
            stubs[name] = ModuleType(name); stubs[name].__dict__.update(attributes)
        self.module_patch = patch.dict(sys.modules, stubs)
        self.module_patch.start(); self.addCleanup(self.module_patch.stop)
        spec = importlib.util.spec_from_file_location('theme_host',PACKAGE/'__init__.py',submodule_search_locations=[str(PACKAGE)])
        self.module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = self.module; spec.loader.exec_module(self.module)
        self.plugin = self.module.ThemeMusic()
        self.plugin._guard = threading.Lock()
        self.plugin.init_plugin({'movie_paths':str(self.lib)})
        self.addCleanup(self.plugin.stop_service)
        self.app = FastAPI()
        for route in self.plugin.get_api():
            route = dict(route)
            self.assertEqual(route.pop('auth'),'bear')
            self.app.add_api_route('/api/v1/plugin/ThemeMusic'+route.pop('path'), **route)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.headers={'Authorization':'Bearer test-admin'}

    def get(self, route, **kwargs):
        return self.client.get('/api/v1/plugin/ThemeMusic'+route,headers=self.headers,**kwargs)

    def post(self, route, data):
        return self.client.post('/api/v1/plugin/ThemeMusic'+route,json=data,headers=self.headers)

    def test_all_routes_require_admin(self):
        for path, method in [('/state','get'),('/settings','get'),('/scan','post'),('/action','post'),('/audio/foo','get'),('/poster/foo','get')]:
            result=getattr(self.client,method)('/api/v1/plugin/ThemeMusic'+path)
            self.assertEqual(result.status_code,403)

    def test_real_state_settings_and_scan_endpoints(self):
        p=self.lib/'Film';p.mkdir();(p/'movie.nfo').write_text('<movie><title>Test</title><uniqueid type="tmdb">123</uniqueid></movie>')
        self.assertTrue(self.get('/settings').json()['config']['preview'])
        self.assertEqual(self.get('/state').json()['total'],0)
        with patch('theme_host.engine.lookup',return_value={'url':'https://youtu.be/abcdefghijk','poster':'','state':'matched','note':'matched'}):
            response=self.post('/scan',{})
            self.assertEqual(response.status_code,200)
            self.plugin._engine.worker.join(5)
        data=self.get('/state').json()
        self.assertEqual(data['total'],1); self.assertFalse(data['progress']['busy'])
        self.assertEqual(data['stats']['movie'],1); self.assertEqual(data['stats']['tv'],0)
        self.assertEqual(self.get('/state',params={'kind':'movie'}).json()['total'],1)
        self.assertEqual(self.get('/state',params={'kind':'tv'}).json()['total'],0)
        ident=data['items'][0]['id']
        self.assertEqual(self.post('/action',{'id':ident,'action':'download'}).status_code,400)
        self.assertEqual(self.post('/action',{'id':ident,'action':'ignore','ignored':True}).status_code,200)
        self.assertEqual(self.get('/state').json()['items'][0]['display_state'],'ignored')
        self.assertEqual(self.post('/action',{'id':ident,'action':'ignore','ignored':'false'}).status_code,400)
        self.assertEqual(self.post('/action',{'id':ident,'action':'source','url':'file:///etc/passwd'}).status_code,400)
        (p/'theme.mp3').write_bytes(b'local music')
        self.assertEqual(self.get('/audio/'+ident).content,b'local music')
        (p/'theme.mp3').unlink();(p/'theme.mp3').symlink_to(p/'movie.nfo')
        self.assertEqual(self.get('/audio/'+ident).status_code,404)
        (p/'poster.jpg').write_bytes(b'fakejpg')
        self.assertTrue(self.get('/state').json()['items'][0]['has_local_poster'])
        self.assertEqual(self.get('/poster/'+ident).content,b'fakejpg')

    def test_invalid_config_keeps_settings_reachable(self):
        self.plugin.init_plugin({'movie_paths':'/does-not-exist'})
        self.assertFalse(self.plugin.get_state())
        self.assertEqual(self.get('/state').status_code,400)
        self.assertIn('目录不可读',self.get('/settings').json()['error'])

    def test_scheduler_defaults_and_metadata(self):
        self.assertEqual(self.plugin.get_service(),[])
        self.plugin.init_plugin({'enabled':True,'movie_paths':str(self.lib),'preview':False})
        job,=self.plugin.get_service()
        self.assertEqual(str(job['trigger'].timezone),'Asia/Shanghai')
        self.assertFalse(self.plugin._config['auto_download'])
        self.assertEqual(self.plugin.plugin_author,'qqqleonardo')
        self.assertEqual(self.plugin.author_url,'https://github.com/qqqleonardo')
        self.assertEqual(self.plugin.get_render_mode(),('vue','dist/assets'))
        catalog=json.loads((PACKAGE.parents[1]/'package.v3.json').read_text())
        self.assertEqual(catalog['ThemeMusic']['version'],self.plugin.plugin_version)


if __name__ == '__main__': unittest.main()
