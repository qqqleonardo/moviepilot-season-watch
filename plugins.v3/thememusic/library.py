"""Read only explicitly configured local libraries; never follow directory links."""
from __future__ import annotations

import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_NFO = 1024 * 1024
MAX_POSTER = 10 * 1024 * 1024
VIDEO = {'.mkv', '.mp4', '.avi', '.m4v', '.mov', '.ts', '.strm', '.wmv', '.iso'}
AUDIO = {'.mp3', '.m4a', '.flac', '.wav', '.ogg', '.opus', '.aac', '.wma'}
IMAGE = {'.jpg', '.jpeg', '.png', '.webp'}
SKIP_DIRS = {'@eadir', '#recycle', '$recycle.bin', 'system volume information'}
EXTRA_VIDEO_RE = re.compile(r'(?i)(?:^|[._\-\s])(trailer|sample|featurette|behindthescenes|deleted|interview|short)\d*$')
SEASON_DIR_RE = re.compile(r'(?i)^(?:season[\s._-]*\d+|s\d{1,4}|第\s*\d+\s*季|specials)$')


def youtube_url(raw):
    """Accept one public YouTube video only; strip playlists and tracking."""
    raw = str(raw or '').strip()
    if re.fullmatch(r'[\w-]{11}', raw, flags=re.ASCII):
        return 'https://www.youtube.com/watch?v=' + raw
    u = urlsplit(raw)
    if u.scheme not in ('http', 'https') or u.username or u.password or u.port:
        raise ValueError('请填写单个 YouTube 视频链接')
    if u.hostname == 'youtu.be':
        video = u.path.strip('/')
    elif u.hostname in ('youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'):
        if u.path == '/watch':
            video = parse_qs(u.query).get('v', [''])[0]
        elif u.path.startswith(('/embed/', '/shorts/')):
            video = u.path.split('/')[-1]
        else:
            video = ''
    else:
        video = ''
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video):
        raise ValueError('请填写单个 YouTube 视频链接，不支持播放列表或其他站点')
    return 'https://www.youtube.com/watch?v=' + video


def roots_from_config(config):
    result = []
    for key, kind in (('movie_paths', 'movie'), ('tv_paths', 'tv')):
        for line in str(config.get(key) or '').splitlines():
            raw = line.strip()
            if not raw:
                continue
            p = Path(raw)
            if not p.is_absolute() or '..' in p.parts or p == Path('/'):
                raise ValueError('媒体目录必须是容器内绝对路径，不能使用根目录或 ..')
            if p.is_symlink():
                raise ValueError('媒体根目录不能是符号链接')
            p = p.resolve()
            if not p.is_dir() or not os.access(p, os.R_OK | os.X_OK):
                raise ValueError(f'目录不可读：{raw}')
            pair = (kind, p)
            if pair not in result:
                result.append(pair)
    for i, (kind, root) in enumerate(result):
        for other_kind, other in result[i + 1:]:
            if kind != other_kind and (root == other or root in other.parents or other in root.parents):
                raise ValueError('电影目录与电视剧目录不能重叠')
    return result


def scope_key(roots):
    return hashlib.sha256(json.dumps(sorted((k, str(p)) for k, p in roots)).encode()).hexdigest()


def check_directory(path, roots, kind):
    path = Path(path)
    if not path.is_absolute() or path.resolve() != path or not path.is_dir():
        raise ValueError('媒体目录已移动或包含符号链接，请重新扫描')
    if not any(k == kind and (path == r or r in path.parents) and r.resolve() == r
               for k, r in roots):
        raise ValueError('媒体目录不在当前限定范围内')
    return path


def season_dirs(folder):
    folder = Path(folder)
    result = []
    for p in sorted(folder.iterdir()):
        if (not p.name.startswith('.') and p.name.casefold() not in SKIP_DIRS
                and not p.is_symlink() and p.is_dir() and SEASON_DIR_RE.fullmatch(p.name)):
            result.append(p)
    return result


def _themes_in_dir(directory):
    found = []
    for p in sorted(Path(directory).iterdir()):
        if p.stem.casefold() == 'theme' and p.suffix.casefold() in AUDIO:
            found.append(p)
        elif p.name.casefold() == 'theme-music' and not p.is_symlink() and p.is_dir():
            for child in sorted(p.iterdir()):
                if child.suffix.casefold() in AUDIO:
                    found.append(child)
    return found


def existing_themes(folder, kind='movie'):
    # Even a zero-byte or linked theme is treated as existing; never overwrite it.
    folder = Path(folder)
    found = _themes_in_dir(folder)
    if kind == 'tv':
        for sdir in season_dirs(folder):
            found.extend(_themes_in_dir(sdir))
    return found


def existing_theme(folder, kind='movie'):
    found = existing_themes(folder, kind)
    return found[0] if found else None


def existing_poster(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return None
    buckets = ([], [], [], [])
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return None
    for p in entries:
        if p.suffix.casefold() not in IMAGE or p.is_symlink():
            continue
        try:
            if not p.is_file() or not 0 < p.stat().st_size <= MAX_POSTER:
                continue
        except OSError:
            continue
        stem = p.stem.casefold()
        if stem == 'poster':
            buckets[0].append(p)
        elif stem == 'folder':
            buckets[1].append(p)
        elif stem.endswith('-poster'):
            buckets[2].append(p)
        elif stem == 'cover':
            buckets[3].append(p)
    for bucket in buckets:
        if bucket:
            return bucket[0]
    return None


def delete_themes(folder, roots, kind='movie'):
    folder = check_directory(folder, roots, kind)
    removed = 0
    for path in existing_themes(folder, kind):
        check_directory(path.parent, roots, kind)
        if path.is_symlink() or not path.is_file():
            raise ValueError('本地主题音乐为符号链接，已跳过删除')
        path.unlink()
        removed += 1
        if path.parent.name.casefold() == 'theme-music':
            try:
                path.parent.rmdir()
            except OSError:
                pass
    return removed


def read_nfo(path, kind):
    if path.is_symlink() or path.stat().st_size > MAX_NFO:
        raise ValueError('NFO 为链接或超过 1MB')
    with path.open('rb') as stream:
        raw = stream.read(MAX_NFO + 1)
    if len(raw) > MAX_NFO or re.search(br'<!\s*(DOCTYPE|ENTITY)', raw.replace(b'\x00', b''), re.I):
        raise ValueError('NFO 含不支持的 XML 声明')
    doc = ET.fromstring(raw)
    if doc.tag.lower() != ('tvshow' if kind == 'tv' else 'movie'):
        raise ValueError('NFO 类型与目录类型不符')
    ids = [str(n.text or '').strip() for n in doc.findall('uniqueid')
           if str(n.get('type', '')).casefold() in ('tmdb', 'themoviedb')]
    ids += [str(doc.findtext('tmdbid') or '').strip()]
    ident = next((x for x in ids if re.fullmatch(r'[1-9][0-9]{0,11}', x)), '')
    if not ident:
        raise ValueError('NFO 缺少 TMDB ID')
    poster = ''
    for n in doc.findall('thumb'):
        text = (n.text or '').strip()
        match = re.fullmatch(
            r'https://(?:image\.tmdb\.org|media\.themoviedb\.org)/t/p/[A-Za-z0-9]+/([A-Za-z0-9_-]+\.(?:jpe?g|png|webp))',
            text,
        )
        if match:
            poster = '/' + match.group(1)
            break
    return {'tmdb_id': int(ident), 'title': doc.findtext('title') or path.parent.name,
            'year': doc.findtext('year') or '', 'poster': poster}


def scan_library(roots, active=lambda: True):
    rows, warnings, seen = [], [], set()
    def fail(error):
        raise OSError('扫描期间目录不可读，本次保留旧名单') from error
    for kind, root in roots:
        if not root.is_dir() or root.resolve() != root:
            raise ValueError('媒体根目录发生变化，请重新保存设置')
        for folder, dirs, files in os.walk(root, followlinks=False, onerror=fail):
            if not active():
                raise InterruptedError('任务已停止')
            p = Path(folder)
            dirs[:] = sorted(
                d for d in dirs
                if not d.startswith('.') and d.casefold() not in SKIP_DIRS and not (p / d).is_symlink()
            )
            if len(p.relative_to(root).parts) > 12:
                dirs[:] = []
                warnings.append(f'{p.name}：目录层级超过 12，已跳过')
                continue
            names = {f.casefold(): f for f in files}
            if kind == 'tv':
                nfos = [p / names['tvshow.nfo']] if 'tvshow.nfo' in names else []
            else:
                if 'tvshow.nfo' in names:
                    dirs[:] = []
                    continue
                nfos = [p / f for f in files if Path(f).suffix.lower() == '.nfo' and not f.startswith('.')]
                # Do not assign one theme to a flat folder containing several movies,
                # while ignoring trailers/samples that commonly live beside a movie.
                media = [
                    f for f in files
                    if Path(f).suffix.lower() in VIDEO and not EXTRA_VIDEO_RE.search(Path(f).stem)
                ]
                if len(media) > 1 and nfos:
                    warnings.append(f'{p.name}：一个目录含多部视频，需每部电影独立目录')
                    dirs[:] = []
                    continue
                if 'movie.nfo' in names:
                    nfos = [p / names['movie.nfo']]
                elif len(nfos) > 1:
                    warnings.append(f'{p.name}：多个 NFO，无法确定对应电影')
                    continue
            if not nfos:
                continue
            if kind == 'tv':
                dirs[:] = []
            if str(p) in seen:
                continue
            try:
                info = read_nfo(nfos[0], kind)
                check_directory(p, roots, kind)
                ident = hashlib.sha256(f'{kind}:{p}:{info["tmdb_id"]}'.encode()).hexdigest()[:24]
                theme = existing_theme(p, kind)
                rows.append(dict(info, id=ident, kind=kind, path=str(p), exists=bool(theme)))
                seen.add(str(p))
            except (ValueError, OSError, ET.ParseError) as e:
                warnings.append(f'{p.name}：{e}')
    return rows, warnings
