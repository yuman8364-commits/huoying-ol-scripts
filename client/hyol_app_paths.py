"""Locate normal installations and materialize the clean single-file edition."""
from __future__ import annotations

from functools import cache
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import time


CONFIG_FILES = frozenset(('HYOL_Daily.ini', 'DAILY_Client.ini', 'TEAM_Client.ini',
                          'ARENA_Client.ini', 'assets/puzzle_backend/uservar.ini'))


def materialize_bundle(bundle, destination):
    """Verify every source before replacing any installed resource. Keep user INIs."""
    bundle, destination = Path(bundle).resolve(), Path(destination).resolve()
    manifest = json.loads((bundle/'manifest.json').read_text(encoding='utf-8'))
    if not isinstance(manifest, dict) or manifest.get('format') != 1 or not isinstance(manifest.get('files'), list):
        raise ValueError('单文件客户端资源清单无效')

    @cache
    def folder(root, name):
        path = (root/name).resolve()
        if not path.is_relative_to(root):
            raise ValueError('单文件客户端资源超出目录')
        return path

    def checked_file(root, parent, leaf):
        path = folder(root, parent) / leaf
        try:
            info = path.lstat()
        except FileNotFoundError:
            return path, None
        if not stat.S_ISREG(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            path = path.resolve()
            if not path.is_relative_to(root):
                raise ValueError('单文件客户端资源超出目录')
            return path, path.stat() if path.is_file() else None
        return path, info

    seen, changes = set(), {}
    for row in manifest['files']:
        name = row.get('path') if isinstance(row, dict) else None
        if (not isinstance(name, str) or '\\' in name or ':' in name or name in seen
                or any(part in ('', '.', '..') for part in name.split('/'))):
            raise ValueError('单文件客户端资源路径无效')
        seen.add(name)
        parent, _, leaf = name.rpartition('/')
        source, _ = checked_file(bundle, parent, leaf)
        target, info = checked_file(destination, parent, leaf)
        if target != destination/name:
            raise ValueError('安装文件被重定向，保留用户数据：'+name)
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != row.get('sha256'):
            raise ValueError('单文件客户端资源校验失败：'+name)
        if info is not None and (name in CONFIG_FILES or info.st_size == len(content) and target.read_bytes() == content):
            continue
        changes[target] = content

    for target, content in changes.items():
        atomic_bytes(target, content)
    return destination


def atomic_bytes(path: Path, payload: bytes, *, durable=False):
    """Replace one whole file. A locked checkpoint retries only the rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name+'.' if durable else '.hyol-', suffix='.tmp', dir=path.parent)
    temp = Path(temporary)
    try:
        try:
            with os.fdopen(fd, 'wb', closefd=False) as handle:
                handle.write(payload)
                if durable:
                    handle.flush()
                    os.fsync(fd)
        finally:
            os.close(fd)
        retries = 10 if durable else 0
        for attempt in range(retries + 1):
            try:
                os.replace(temp, path)
                return
            except PermissionError:
                if attempt == retries:
                    raise
                time.sleep(.1)
    finally:
        temp.unlink(missing_ok=True)


def local_data_directory(environ=None):
    env = os.environ if environ is None else environ
    if env.get('LOCALAPPDATA'):
        return Path(env['LOCALAPPDATA'])
    if sys.platform == 'win32':
        return Path.home()/'AppData'/'Local'
    if sys.platform == 'darwin':
        return Path.home()/'Library'/'Application Support'
    return Path(env.get('XDG_STATE_HOME') or Path.home()/'.local/state')


def configured_state_directory(value, root, environ=None):
    """Interpret the same section-less Windows INI across all readers and hosts."""
    env = os.environ if environ is None else environ
    def expand(match):
        key = match.group(1)
        if key.upper() == 'LOCALAPPDATA':
            return str(local_data_directory(env))
        if not env.get(key):
            raise ValueError('无法解析共享状态目录环境变量：' + key)
        return env[key]
    value = value.strip()
    if not value:
        raise ValueError('SharedStateDirectory 不能为空')
    if os.name != 'nt':
        value = value.replace('\\', '/')
        if re.match('^[A-Za-z]:/', value):
            raise ValueError('请将 Windows 盘符改成本机可用的共享状态目录')
    value = re.sub(r'%([A-Za-z_][A-Za-z0-9_]*)%', expand, os.path.expandvars(value) if '$' in value else value)
    return (Path(root)/Path(value).expanduser()).resolve()


def config_lines(path):
    raw = path.read_bytes()
    try:
        return raw.decode('utf-8-sig').splitlines()
    except UnicodeDecodeError:
        if raw.startswith(b'\xef\xbb\xbf'):
            raise
        return raw.decode('gb18030').splitlines()


def config_items(path):
    """Preserve duplicates and source line numbers for shared-state diagnostics."""
    for number, raw in enumerate(config_lines(path), 1):
        line = raw.strip()
        if not line.startswith(('#', ';')) and '=' in line:
            key, value = line.split('=', 1)
            yield number, key.strip(), value.strip()


_portable_root = None


def activate_portable(bundle):
    """Use per-user writable resources before any runtime modules are imported."""
    global _portable_root
    _portable_root = materialize_bundle(bundle, local_data_directory()/'HYOLPortableClient'/'client')
    return _portable_root


def application_root():
    if _portable_root is not None:
        return _portable_root
    if not getattr(sys, 'frozen', False):
        return Path(__file__).resolve().parent
    extracted = getattr(sys, '_MEIPASS', None)
    bundle = Path(extracted)/'hyol_bundle' if extracted else None
    if bundle is not None and (bundle/'manifest.json').is_file():
        local = local_data_directory()
        return materialize_bundle(bundle, local/'HYOLShareClient'/'client')
    return Path(sys.executable).resolve().parent


_EDITION_CACHE = None


def read_client_edition(root=None):
    """Display-only edition override from the packaged client INI (cached).

    The client INIs are section-less ``key=value`` files, so this is a plain
    line scan.  Returns '' when unset or unreadable; callers must treat
    recognition behavior as independent of this value.
    """
    global _EDITION_CACHE
    if _EDITION_CACHE is not None:
        return _EDITION_CACHE
    value = ''
    try:
        if root is None:
            root = application_root()
        for line in config_lines(root/'DAILY_Client.ini'):
            stripped = line.strip()
            if stripped.startswith('ClientEdition='):
                value = stripped.split('=', 1)[1].strip()
                break
    except OSError:
        value = ''
    _EDITION_CACHE = value
    return value
