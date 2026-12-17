"""ThemerrDB JSON only: exact media type + TMDB id; no fuzzy auto-download."""
import json
import re
import urllib.error
import urllib.request

from .library import youtube_url

BASE = 'https://themerr.lizardbyte.dev/ThemerrDB'


def _open(req, proxy=''):
    proxy = str(proxy or '').strip()
    if not proxy:
        return urllib.request.urlopen(req, timeout=20)
    if proxy.startswith(('http://', 'https://')):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
        return opener.open(req, timeout=20)
    return urllib.request.urlopen(req, timeout=20)


def lookup(kind, tmdb_id, proxy=''):
    if kind not in ('movie', 'tv') or not str(tmdb_id).isdigit() or int(tmdb_id) <= 0:
        raise ValueError('无效影视类型或 TMDB ID')
    category = 'movies' if kind == 'movie' else 'tv_shows'
    url = f'{BASE}/{category}/themoviedb/{int(tmdb_id)}.json'
    req = urllib.request.Request(url, headers={'User-Agent': 'MoviePilot-ThemeMusic/0.1.0', 'Accept': 'application/json'})
    try:
        with _open(req, proxy=proxy) as response:
            raw = response.read(1024 * 1024 + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {'url': '', 'poster': '', 'state': 'missing', 'note': 'ThemerrDB 暂未收录'}
        raise RuntimeError(f'ThemerrDB 请求失败（HTTP {e.code}），不是未收录') from e
    except OSError as e:
        raise RuntimeError('ThemerrDB 网络连接失败，可稍后重试') from e
    if len(raw) > 1024 * 1024:
        raise ValueError('ThemerrDB 返回内容过大')
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError) as e:
        raise ValueError('ThemerrDB 返回的不是有效 JSON') from e
    if not isinstance(data, dict) or str(data.get('id')) != str(tmdb_id):
        raise ValueError('ThemerrDB 返回的影视 ID 不匹配')
    poster = str(data.get('poster_path') or '')
    if not re.fullmatch(r'/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)', poster):
        poster = ''
    availability = data.get('youtube_theme_availability') or {}
    if isinstance(availability, dict) and availability.get('status') in ('unavailable', 'private', 'deleted'):
        return {'url': '', 'poster': poster, 'state': 'missing', 'note': '数据库记录的音乐已不可用，可手动指定链接'}
    if not data.get('youtube_theme_url'):
        return {'url': '', 'poster': poster, 'state': 'missing', 'note': '暂无主题音乐链接'}
    return {'url': youtube_url(data['youtube_theme_url']), 'poster': poster,
            'state': 'matched', 'note': '按 TMDB ID 匹配；可试听，不能保证一定是你偏好的配乐'}
