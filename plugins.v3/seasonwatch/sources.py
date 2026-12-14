"""Read-only MoviePilot host and optional local media-library adapters."""
from __future__ import annotations

import os
import re
from pathlib import Path
from xml.etree import ElementTree

from .catalog import Inventory, TV_TYPES, enum_text, positive, poster_path, tmdb_identity
from .core import _field

VIDEO = {'.mkv', '.mp4', '.avi', '.mov', '.m4v', '.ts', '.m2ts', '.webm', '.wmv', '.strm'}
EPISODE = re.compile(r'(?i)(?<![a-z0-9])S(\d{1,4})[ ._-]*E(\d{1,4})(?!\d)')
MAX_NFO_BYTES = 1_048_576


class _NfoRejected(ValueError):
    """NFO rejected with a short, user-facing reason."""


class _NfoTreeBuilder(ElementTree.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Reject DTDs without rejecting ordinary comments, CDATA or UTF-16.
        raise _NfoRejected('不支持 DTD')


def load_library_paths(value: str) -> list[Path]:
    paths = []
    for raw in value.splitlines():
        name = raw.strip()
        if not name or name.startswith('#'):
            continue
        path = Path(os.path.normpath(name))
        if not path.is_absolute() or not path.name:
            raise ValueError('本地媒体库请填写容器里的绝对目录，不能是根目录 /')
        paths.append(path)
    return list(dict.fromkeys(paths))


def read_subscriptions(inventory: Inventory, *, only_ids: set[int] | None = None) -> None:
    # Query through host contracts, never use the host's ORM tables directly.
    if only_ids is not None and not only_ids:
        return
    from app.chain.subscribe import SubscribeChain
    from app.schemas.types import MediaType

    def add(row, *, history):
        if only_ids is None or tmdb_identity(row) in only_ids:
            inventory.add_subscription(row, history=history)

    try:
        chain = SubscribeChain()
        repo = getattr(chain, 'subscription_repository', None) or chain.subscribeoper
        for row in repo.list() or []:
            add(row, history=False)
    except Exception as error:
        inventory.issues.add(f'现有订阅读取失败：{type(error).__name__}')
    try:
        from app.db.oper.subscribehistory import SubscribeHistoryOper
        from app.schemas.query import QueryPageRequest, SubscriptionHistoryFilter

        history = SubscribeHistoryOper()
        filters = SubscriptionHistoryFilter(media_types=[MediaType.TV])
        page = 1
        while True:
            rows, total = history.query(filters, QueryPageRequest(page=page, count=200))
            for row in rows:
                add(row, history=True)
            if not rows or page * 200 >= total:
                break
            page += 1
    except Exception as error:
        inventory.issues.add(f'订阅历史读取失败：{type(error).__name__}')


def read_media_servers(inventory: Inventory, *, active) -> None:
    from app.sdk.services import MediaServerHelper

    services = MediaServerHelper().get_services() or {}
    connected = 0
    for name, service in services.items():
        if not active():
            return
        instance = getattr(service, 'instance', None)
        if not instance:
            continue
        try:
            inactive = getattr(instance, 'is_inactive', None)
            if callable(inactive) and inactive():
                inventory.issues.add(f'{name}：媒体服务器未连接')
                continue
            connected += 1
            libraries = instance.get_librarys() or []
            for library in libraries:
                library_id = _field(library, 'id')
                if not library_id:
                    continue
                label = str(_field(library, 'name') or library_id)
                try:
                    for item in instance.get_items(str(library_id)) or []:
                        if not active():
                            return
                        if enum_text(_field(item, 'item_type') or _field(item, 'type')) not in TV_TYPES:
                            continue
                        title = str(_field(item, 'title') or _field(item, 'original_title') or '未命名剧集')[:200]
                        tmdb_id, item_id = tmdb_identity(item), _field(item, 'item_id')
                        if not tmdb_id or not item_id:
                            inventory.issues.add(f'{title}：媒体库未提供 TMDB ID，未导入')
                            continue
                        try:
                            result = instance.get_tv_episodes(item_id=str(item_id))
                            if not isinstance(result, tuple) or len(result) < 2 or not result[0]:
                                raise ValueError('season data missing')
                            inventory.add_owned(tmdb_id, title, result[1], poster=(
                                poster_path(_field(item, 'poster_path')) or poster_path(_field(item, 'poster'))
                            ))
                        except Exception as error:
                            inventory.issues.add(f'{title}：读取季集失败（{type(error).__name__}），未导入')
                except Exception as error:
                    inventory.issues.add(f'{name} / {label}：读取媒体库失败（{type(error).__name__}）')
        except Exception as error:
            inventory.issues.add(f'{name}：获取媒体库失败（{type(error).__name__}）')
    if not connected:
        inventory.issues.add('未发现已连接的媒体服务器；纯本地片库可填写容器内目录')


def read_local_library(inventory: Inventory, paths: list[Path], *, active) -> None:
    for path in paths:
        if not active():
            return
        try:
            readable = path.is_dir()
            is_root = readable and path.resolve() == Path('/')
        except (OSError, RuntimeError):
            readable, is_root = False, False
        if not readable:
            inventory.issues.add(f'{path}：容器内目录不存在或不可读')
            continue
        if is_root:
            inventory.issues.add(f'{path}：解析后指向根目录，已跳过')
            continue
        errors = []
        found_nfo = False
        for parent, dirs, files in os.walk(path, followlinks=False, onerror=errors.append):
            if not active():
                return
            if 'tvshow.nfo' not in files:
                continue
            found_nfo = True
            # Descend into this show only in _read_local_show; don't rescan each season.
            dirs.clear()
            try:
                _read_local_show(inventory, Path(parent), active=active)
            except _NfoRejected as error:
                inventory.issues.add(f'{Path(parent).name}：无法读取 tvshow.nfo（{error}）')
            except (ValueError, LookupError, ElementTree.ParseError):
                inventory.issues.add(f'{Path(parent).name}：无法读取 tvshow.nfo（XML 格式或编码不受支持）')
            except OSError as error:
                inventory.issues.add(f'{Path(parent).name}：无法读取 tvshow.nfo（{type(error).__name__}）')
        if errors:
            inventory.issues.add(f'{path}：部分子目录无法读取（{len(errors)} 个）')
        if not found_nfo and not errors:
            inventory.issues.add(f'{path}：没有找到 tvshow.nfo，未按目录名猜测剧集')


def _read_local_show(inventory: Inventory, path: Path, *, active) -> None:
    nfo = path / 'tvshow.nfo'
    if nfo.is_symlink():
        return
    with nfo.open('rb') as source:
        raw = source.read(MAX_NFO_BYTES + 1)
    if len(raw) > MAX_NFO_BYTES:
        raise _NfoRejected('文件超过 1 MiB')
    root = ElementTree.fromstring(raw, parser=ElementTree.XMLParser(target=_NfoTreeBuilder()))
    if root.tag.lower() != 'tvshow':
        return
    ids = {positive((node.text or '').strip(), 12) for node in root.findall('./uniqueid')
           if node.get('type', '').strip().lower() == 'tmdb'}
    ids.update(positive((node.text or '').strip(), 12) for node in root.findall('./tmdbid'))
    ids.discard(0)
    title = (root.findtext('./title') or path.name)[:200]
    grouped: dict[int, set[int]] = {}
    if len(ids) == 1:
        for parent, dirs, files in os.walk(path, followlinks=False):
            if not active():
                return
            if Path(parent) != path and 'tvshow.nfo' in files:
                dirs.clear()
                continue
            for name in files:
                video = Path(name)
                if video.suffix.lower() not in VIDEO or (Path(parent) / name).is_symlink():
                    continue
                for season, episode in EPISODE.findall(video.stem):
                    grouped.setdefault(int(season), set()).add(int(episode))
    poster = next((image for node in root.findall('./thumb')
                   if node.get('aspect', 'poster').lower() == 'poster'
                   and (image := poster_path(node.text))), '')
    inventory.add_owned(next(iter(ids)) if len(ids) == 1 else 0, title, grouped, poster=poster)
