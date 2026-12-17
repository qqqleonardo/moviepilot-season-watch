"""Isolated yt-dlp subprocess; no browser, shell, plugins, or in-place replacement."""
from __future__ import annotations

import errno
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .library import check_directory, existing_theme, season_dirs, youtube_url

LIMIT = 50 * 1024 * 1024


def runtime_status():
    ready_python = sys.version_info >= (3, 11)
    flags = {
        'Python ≥ 3.11': ready_python,
        'yt-dlp': importlib.util.find_spec('yt_dlp') is not None,
        'yt-dlp-ejs': importlib.util.find_spec('yt_dlp_ejs') is not None,
        'FFmpeg': bool(shutil.which('ffmpeg')),
        'FFprobe': bool(shutil.which('ffprobe')),
        'Deno 或 Node': bool(shutil.which('deno') or shutil.which('node')),
    }
    return {'ready': all(flags.values()), 'checks': flags}


def run(command, stopped, timeout=600, max_dir=None):
    """Limit runtime, output bytes, and process descendants; don't log cookies/URLs."""
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=os.name != 'nt')
        start = time.monotonic()
        try:
            while proc.poll() is None:
                if stopped.is_set():
                    raise InterruptedError('任务已停止')
                if time.monotonic() - start > timeout:
                    raise RuntimeError('下载超时，可稍后重试')
                if log.tell() > 2 * 1024 * 1024:
                    raise RuntimeError('下载器异常输出过多，任务已停止')
                if max_dir and sum(p.stat().st_size for p in Path(max_dir).iterdir() if p.is_file()) > LIMIT * 3:
                    raise RuntimeError('音频临时文件超过限制')
                stopped.wait(.2)
        finally:
            if proc.poll() is None:
                try:
                    if os.name == 'nt':
                        proc.kill()
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        log.seek(0, 2)
        log.seek(max(0, log.tell() - 8192))
        output = log.read().decode('utf-8', errors='replace')
        if proc.returncode:
            text = output.lower()
            if any(s in text for s in ('sign in', 'bot', 'cookies', '403', 'po token')):
                raise RuntimeError('来源要求登录或限制下载；请检查网络或在设置里指定自己的 Cookies 文件')
            if '429' in text:
                raise RuntimeError('来源限流，请稍后重试')
            if 'ffmpeg' in text or 'ffprobe' in text:
                raise RuntimeError('FFmpeg/FFprobe 处理失败，请检查运行环境')
            raise RuntimeError('下载失败：视频不可用、网络失败或下载器不兼容；不会写入媒体目录')
        return output


def validate_audio(path, stopped):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or not 1024 <= path.stat().st_size <= LIMIT:
        raise ValueError('输出音频不存在、为空或超过 50MB')
    raw = run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration:stream=codec_type',
               '-of', 'json', str(path)], stopped, timeout=30)
    try:
        data = json.loads(raw)
        duration = float(data['format']['duration'])
        if not any(s.get('codec_type') == 'audio' for s in data.get('streams', [])) or not 10 <= duration <= 900:
            raise ValueError()
    except (ValueError, KeyError, TypeError):
        raise ValueError('输出音频无效或时长不在 10 秒至 15 分钟内')


def _write_one(source, dest_dir):
    target = dest_dir / 'theme.mp3'
    try:
        os.link(source, target, follow_symlinks=False)
        return target
    except FileExistsError:
        return None
    except OSError as e:
        if e.errno not in (errno.EPERM, errno.ENOTSUP, getattr(errno, 'EOPNOTSUPP', errno.ENOTSUP), errno.EXDEV, errno.EINVAL):
            raise RuntimeError('无法原子保存音频，请检查目录写权限及文件系统支持') from e
    # Fallback for SMB/CIFS/WebDAV/exFAT/FUSE mounts that reject hard links:
    # O_CREAT | O_EXCL still guarantees atomic no-clobber creation.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
    try:
        fd = os.open(target, flags, 0o644)
    except FileExistsError:
        return None
    except OSError as e:
        raise RuntimeError('无法保存音频，请检查目录写权限') from e
    try:
        with os.fdopen(fd, 'wb') as dst, Path(source).open('rb') as src:
            shutil.copyfileobj(src, dst)
    except Exception as e:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise RuntimeError('写入音频失败，请检查目录写权限或剩余空间') from e
    return target


def publish(source, folder, roots, kind, stopped, tv_location='root'):
    """Create theme.mp3 atomically without overwrite; supports TV root or Season folders."""
    folder = check_directory(folder, roots, kind)
    if stopped.is_set():
        raise InterruptedError('任务已停止')
    if existing_theme(folder, kind):
        return False
    targets = season_dirs(folder) if (kind == 'tv' and tv_location == 'season') else []
    if not targets:
        targets = [folder]
    created = []
    try:
        for dest_dir in targets:
            check_directory(dest_dir, roots, kind)
            if stopped.is_set():
                raise InterruptedError('任务已停止')
            written = _write_one(source, dest_dir)
            if written is not None:
                created.append(written)
    except Exception:
        for path in created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return bool(created)


def download(row, roots, config, stopped):
    status = runtime_status()
    if not status['ready']:
        raise RuntimeError('缺少下载依赖：' + '、'.join(k for k, ok in status['checks'].items() if not ok))
    folder = check_directory(row['path'], roots, row['kind'])
    if existing_theme(folder, row['kind']):
        return False
    url = youtube_url(row['manual_url'] or row['url'])
    with tempfile.TemporaryDirectory(prefix='.thememusic-', dir=folder) as tmp:
        command = [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-plugin-dirs',
                   '--no-cache-dir', '--no-remote-components', '--no-update', '--no-playlist',
                   '--no-progress', '--no-colors', '--socket-timeout', '20', '--retries', '2',
                   '--fragment-retries', '2', '--concurrent-fragments', '1', '--max-filesize', '50M',
                   '--match-filters', 'duration >= 10 & duration <= 900 & !is_live',
                   '--js-runtimes', 'deno' if shutil.which('deno') else 'node',
                   '-f', 'bestaudio', '-x', '--audio-format', 'mp3', '--audio-quality', '192K',
                   '-o', str(Path(tmp) / 'theme.%(ext)s')]
        cookies = str(config.get('cookies_file') or '').strip()
        if cookies:
            src = Path(cookies)
            if not src.is_absolute() or not src.is_file() or src.stat().st_size > 2 * 1024 * 1024:
                raise ValueError('Cookies 文件必须是容器内可读文件且不超过 2MB')
            target = Path(tmp) / 'cookies.txt'
            shutil.copyfile(src, target)
            target.chmod(0o600)
            command += ['--cookies', str(target)]
        # Respect configured administrator proxy; no untrusted extractor arguments.
        if config.get('proxy'):
            command += ['--proxy', config['proxy']]
        run([*command, url], stopped, max_dir=tmp)
        output = Path(tmp) / 'theme.mp3'
        validate_audio(output, stopped)
        return publish(output, folder, roots, row['kind'], stopped,
                       tv_location=config.get('tv_theme_location', 'root'))
