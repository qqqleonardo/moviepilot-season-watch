import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from time import time


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY, scope TEXT NOT NULL, kind TEXT NOT NULL,
                    tmdb_id INTEGER NOT NULL, title TEXT NOT NULL, year TEXT NOT NULL,
                    path TEXT NOT NULL, poster TEXT NOT NULL DEFAULT '',
                    present INTEGER NOT NULL DEFAULT 1, has_file INTEGER NOT NULL DEFAULT 0,
                    ignored INTEGER NOT NULL DEFAULT 0, manual_url TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'new',
                    note TEXT NOT NULL DEFAULT '', retry_at REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS cache (
                    key TEXT PRIMARY KEY, data TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            ''')

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.row_factory = sqlite3.Row
            with db:
                yield db
        finally:
            db.close()

    def replace_catalog(self, scope, rows):
        with self.db() as db:
            db.execute('UPDATE items SET present=0 WHERE scope=?', (scope,))
            for r in rows:
                db.execute('''INSERT INTO items(id,scope,kind,tmdb_id,title,year,path,poster,has_file)
                    VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    scope=excluded.scope,title=excluded.title,year=excluded.year,
                    poster=CASE WHEN excluded.poster='' THEN items.poster ELSE excluded.poster END,
                    present=1,has_file=excluded.has_file''',
                    (r['id'], scope, r['kind'], r['tmdb_id'], r['title'], r['year'], r['path'], r['poster'], int(r['exists'])))

    def rows(self, scope):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM items WHERE scope=? AND present=1 ORDER BY title,id', (scope,))]

    def get(self, ident, scope):
        with self.db() as db:
            r = db.execute('SELECT * FROM items WHERE id=? AND scope=? AND present=1', (ident, scope)).fetchone()
            return dict(r) if r else None

    def update(self, ident, **values):
        allowed = {'poster','has_file','ignored','manual_url','url','state','note','retry_at'}
        if not values or not set(values) <= allowed:
            raise ValueError('无效更新字段')
        with self.db() as db:
            db.execute('UPDATE items SET ' + ','.join(k+'=?' for k in values) + ' WHERE id=?', (*values.values(), ident))

    def cached(self, key):
        with self.db() as db:
            r = db.execute('SELECT data FROM cache WHERE key=? AND expires>?', (key, time())).fetchone()
            return json.loads(r['data']) if r else None

    def cache(self, key, value, ttl):
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO cache VALUES(?,?,?)', (key, json.dumps(value), time()+ttl))

    def meta(self, key, value=None):
        with self.db() as db:
            if value is not None:
                db.execute('INSERT OR REPLACE INTO meta VALUES(?,?)', (key, json.dumps(value)))
            r = db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()
            return json.loads(r['value']) if r else None
