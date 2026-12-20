"""Disposable, disk-backed log index. Original logs and ledgers remain read-only.

Only appended complete JSON records are decoded. SQLite keeps deduplication and
counter history off the Python heap; the live projection retains 100 details per
task. A replaced/truncated log or an out-of-order append rebuilds the projection
by streaming the index, never by materializing the entire history.
"""
from __future__ import annotations

from collections import defaultdict, deque
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

DETAIL_LIMIT = 100
MAX_LINE_BYTES = 8 * 1024 * 1024
MAX_VERIFY_BYTES = 2 * 1024 * 1024
_SKIP_LINE = object()
_ARENA_RESULTS = ('arena_victory_confirmed', 'arena_defeat_confirmed', 'arena_defeat_recovered')
_encode = json.JSONEncoder(ensure_ascii=False).encode
_decode = json.JSONDecoder().decode


def change_time(stat):
    # Windows ctime records creation. Coarse timestamps also cannot prove
    # that same-size data is unchanged. Verify actual bytes in both cases.
    if os.name != 'nt' and stat.st_ctime_ns % 1_000_000_000:
        return stat.st_ctime_ns


def bind_tab(bindings, index, name):
    """A later verified slot supersedes the same account's earlier slot."""
    for old in [key for key, value in bindings.items() if value == name and key != index]:
        del bindings[old]
    bindings[index] = name


def _prefix(handle, length, signature, extended):
    """Resume only after an unchanged prefix ending at a record boundary."""
    digest = hashlib.sha256()
    block = b'\n'
    while length:
        block = handle.read(min(length, 256 * 1024))
        if not block:
            raise OSError('日志在读取期间缩短')
        digest.update(block)
        length -= len(block)
    if digest.digest() == signature and (not extended or block.endswith(b'\n')):
        return digest
    return None


class Projection:
    def __init__(self, tasks, action_task):
        self.tasks, self.action_task = tasks, action_task
        self.runs, self.bindings, self.health, self.health_status = {}, {}, {}, {}
        self.cells = defaultdict(lambda: dict(events=deque(maxlen=DETAIL_LIMIT), evidence_paths=deque(maxlen=DETAIL_LIMIT)))
        self.ended_runs, self.last_events, self.active_tasks = set(), {}, {}
        self.run_battles, self.run_wins = {}, {}
        self.has_archives = False
        self.count, self.centers, self.started, self.last_key = 0, [], None, ('', '', -1)

    def consume(self, event, source=..., ordinal=..., *, order=...):
        # Single-log callers pass an order. The disk index breaks time ties by source and line.
        if order is not ...:
            if source is not ... or ordinal is not ...:
                raise TypeError('order conflicts with source and ordinal')
            source = order
        if source is ...:
            raise TypeError('missing order or source')
        ts = str(event.get('ts', ''))
        self.last_key = (ts, source) if ordinal is ... else (ts, source, ordinal)
        kind, name, identifier = event.get('event', ''), event.get('account'), event.get('run_id')
        if not isinstance(kind, str) or isinstance(event.get('tab_index'), bool):
            raise ValueError('日志中的事件名称或标签序号无效')
        self.last_events[identifier] = {'ts': event.get('ts'), 'event': kind}
        if kind in ('multi_solo_run_started', 'daily_task_started',
                    'generic_current_window_bound', 'combat_interleaved_start') and identifier:
            self.runs.setdefault(identifier, self.last_key[0])
        if kind in ('multi_solo_run_started','daily_task_started','multi_solo_task_started',
                    'combat_interleaved_start','unified_run_started') and identifier:
            self.ended_runs.discard(identifier)
        if kind in ('multi_solo_run_end', 'daily_summary', 'emergency_stop', 'scheduler_stopped'):
            self.ended_runs.add(identifier)
        if kind == 'multi_solo_tabs_counted':
            self.count = int(event.get('count') or self.count)
            self.centers = event.get('title_centers', [])
        if kind == 'multi_solo_run_started':
            self.started = {key: event[key] for key in ('tasks', 'managed_enabled') if key in event}
        index = event.get('tab_index')
        if isinstance(index, int) and 1 <= index <= 6 and isinstance(name, str) and not name.startswith('当前窗口标签'):
            bind_tab(self.bindings, index, name)
        if kind == 'survival_first_run_archived':
            self.has_archives = True
        if not name:
            return
        # A rebuild replaces the projection. Ordinary appends only invalidate
        # the affected account's log-only counters, never day ledger values.
        if kind in ('survival_first_run_archived', 'irreversible_committed'):
            self.run_battles.pop(name, None)
        elif kind in _ARENA_RESULTS:
            self.run_wins.pop(name, None)
        if kind in ('account_offline', 'combat_account_offline_skipped',
                    'multi_solo_account_disconnected', 'multi_solo_account_disconnected_skipped',
                    'combat_watchdog_timeout', 'multi_solo_account_stalled'):
            stalled = kind in ('combat_watchdog_timeout','multi_solo_account_stalled')
            self.health[name] = event.get('detail') or ('页面30秒无变化，结果待核实' if stalled else '已掉线：提示确认')
            self.health_status[name] = 'pending' if stalled else 'offline'
        elif kind in ('account_verified', 'identity_bound', 'account_bound', 'combat_account_bound', 'multi_solo_start_return_verified'):
            self.health.pop(name, None)
            self.health_status.pop(name, None)
        task = event.get('task') or event.get('mode')
        if task in self.tasks and kind in ('multi_solo_task_started', 'daily_task_started'):
            self.active_tasks[name] = task
        if kind in ('multi_solo_managed_complete', 'multi_solo_managed_pending'):
            task = 'managed'
        if kind.startswith('multi_solo_survival_'):
            task = 'survival'
        if task not in self.tasks:
            task = self.action_task(str(event.get('target') or event.get('action') or '')) or self.action_task(kind)
        if task not in self.tasks and kind in ('return_leaf_verified', 'navigation_pending'):
            task = self.active_tasks.get(name)
        if task not in self.tasks:
            return
        rec = self.cells[name, task]
        # Large archive action maps belong in the disk index, not UI details.
        detail = event.copy()
        detail.pop('actions', None)
        rec['events'].append(detail)
        for field in ('completed', 'remaining', 'score', 'result', 'claims', 'home_returned',
                      'followup_check_due', 'task_completed', 'finished_at'):
            if field in event:
                rec[field] = event[field]
        if kind in ('multi_solo_task_complete', 'daily_task_complete', 'multi_solo_managed_complete',
                    'multi_solo_task_skip_done', 'multi_solo_survival_second_run_complete',
                    'multi_solo_survival_no_reset_needed'):
            rec['status'], rec['task_completed'] = 'done', True
        elif kind in ('multi_solo_task_started', 'daily_task_started'):
            rec['status'] = 'running'
        elif 'pending' in kind or 'blocked' in kind:
            rec.update(status='pending', last_error=event.get('detail', ''))
        elif kind == 'multi_solo_task_skipped_for_later' and rec.get('status') != 'done':
            rec['status'] = 'skipped'
        if event.get('evidence'):
            rec['evidence_paths'].append(str(event['evidence']))
        if kind in ('return_leaf_verified', 'multi_solo_task_complete', 'daily_task_complete'):
            rec['home_returned'] = True

    def cell_records(self):
        return {key: {**value, 'events': list(value['events']),
                      'evidence_paths': list(value['evidence_paths'])} for key, value in self.cells.items()}


class ProgressLogIndex:
    def __init__(self, tasks, action_task):
        self.tasks, self.action_task = tasks, action_task
        self.temporary = tempfile.TemporaryDirectory(prefix='hyol-progress-')
        # WebView dispatches successive API calls on different threads. The
        # owning DesktopBridge lock serializes reads and close; SQLite must
        # permit that serialized connection ownership to follow those calls.
        self.connection = sqlite3.connect(str(Path(self.temporary.name) / 'index.sqlite'),
                                          check_same_thread=False)
        self.connection.executescript('''
            PRAGMA cache_size=-2048;
            PRAGMA temp_store=FILE;
            PRAGMA journal_mode=TRUNCATE;
            CREATE TABLE sources(path TEXT PRIMARY KEY, identity TEXT, offset, ordinal, signature, size, modified, invalid);
            CREATE TABLE shadow(key TEXT, source TEXT, ordinal INTEGER, ts TEXT, kind TEXT, account TEXT, data TEXT,
                                PRIMARY KEY(source,key)) WITHOUT ROWID;
            CREATE TABLE events(key TEXT PRIMARY KEY, source TEXT, ordinal INTEGER,
                                ts TEXT, kind TEXT, account TEXT, data TEXT);
            CREATE INDEX event_order ON events(ts);
            CREATE INDEX event_counters ON events(account, kind);
        ''')
        self.scope = None
        self.summary = Projection(tasks, action_task)
        self.bytes_read = self.records_decoded = self.rebuilds = 0
        self.closed = self._uncommitted = False

    def close(self):
        if not self.closed:
            self.closed = True
            self.connection.close()
            self.temporary.cleanup()
            self.summary = Projection(self.tasks, self.action_task)

    def __del__(self):
        with suppress(Exception):
            self.close()

    def _drop_sources(self, names):
        # Only cross-file duplicates need a backup. Replacements restart at byte zero.
        db = self.connection
        db.executemany('DELETE FROM sources WHERE path=?', ((name,) for name in names))
        db.execute('DELETE FROM shadow WHERE source NOT IN (SELECT path FROM sources)')
        if db.execute('DELETE FROM events WHERE source NOT IN (SELECT path FROM sources)').rowcount:
            db.execute('INSERT OR IGNORE INTO events SELECT * FROM shadow ORDER BY source DESC')

    def sync(self, paths, scope, warnings, content_digest=None):
        db = self.connection
        if scope != self.scope:
            db.executescript('DELETE FROM shadow; DELETE FROM events; DELETE FROM sources;')
            self.scope, self.summary = scope, Projection(self.tasks, self.action_task)
        names = {str(Path(path).resolve()) for path in paths}
        cursors = {path: cursor for path, *cursor in db.execute('SELECT * FROM sources')}
        # SQLite rolls back failed appends, but the in-memory view may have consumed a prefix.
        rebuild, self._uncommitted = self._uncommitted, True
        with db:
            if removed := cursors.keys() - names:
                self._drop_sources(removed)
                rebuild = True
            for name in sorted(names):
                rebuild = self._sync_file(name, cursors.get(name), warnings, rebuild, content_digest)
            if rebuild:
                # Publish the rebuilt projection only after every row has been consumed.
                rebuilt = Projection(self.tasks, self.action_task)
                for source, ordinal, data in db.execute('SELECT source,ordinal,data FROM events ORDER BY ts,source,ordinal'):
                    rebuilt.consume(_decode(data), source, ordinal)
                self.summary = rebuilt
                self.rebuilds += 1
        self._uncommitted = False
        return self.summary

    def _sync_file(self, name, old, warnings, rebuild, content_digest=None):
        path = Path(name)
        with path.open('rb') as handle:
            stat = os.fstat(handle.fileno())
            # Windows file indices can exceed a signed SQLite integer.
            identity = f"{stat.st_dev}/{stat.st_ino}/{getattr(stat, 'st_birthtime_ns', 0)}"
            change = change_time(stat)
            modified = f"{stat.st_mtime_ns}/{change}"
            digest = None
            offset = ordinal = 0
            invalid = False
            if old:
                prior, offset, ordinal, signature, size, mtime, invalid = old
                same = prior == identity and stat.st_size == size == offset and modified == mtime
                if same and change is None and content_digest and offset <= MAX_VERIFY_BYTES:
                    # The cursor covers this whole file. An append or unfinished
                    # line still needs the streaming prefix and boundary checks.
                    raw = handle.read(offset)
                    if len(raw) != offset:
                        raise OSError('日志在读取期间缩短')
                    same = content_digest(path, raw) == signature
                elif not same or change is None:
                    # An in-place replacement can grow and still have the
                    # previous first and last bytes. Compare the whole prefix.
                    digest = (_prefix(handle, offset, signature, stat.st_size > offset)
                              if prior == identity and stat.st_size >= offset else None)
                    same = same and digest is not None
                if not same and digest is None:
                    self._drop_sources((name,))
                    rebuild, offset, ordinal, invalid = True, 0, 0, False
                    handle.seek(0)
                if invalid:
                    warnings.append('日志行无法解析：' + path.name)
                if same:
                    return rebuild
            db = self.connection.cursor()
            digest = digest or hashlib.sha256()
            while line := handle.readline(MAX_LINE_BYTES + 1):
                self.bytes_read += len(line)
                if len(line) > MAX_LINE_BYTES:
                    raise ValueError('日志单行过大，保留原记录等待核验')
                # JSON null advances the ordinal. Blank and malformed lines do not.
                event = _SKIP_LINE
                try:
                    if line.strip():
                        event = _decode(line.removeprefix(b'\xef\xbb\xbf').decode('utf-8'))
                except ValueError:
                    if not line.endswith(b'\n'):
                        warnings.append('日志末行写入中：' + path.name)
                        break
                    if not invalid:
                        warnings.append('日志行无法解析：' + path.name)
                        invalid = True
                digest.update(line)
                offset += len(line)
                if event is _SKIP_LINE:
                    continue
                ordinal += 1
                self.records_decoded += 1
                if not isinstance(event, dict) or (self.scope[1] and event.get('run_id') != self.scope[1]):
                    continue
                get = event.get
                key = _encode((get('run_id'), get('ts'), get('event'), get('account'), get('target'), get('task')))
                ts, data = str(get('ts', '')), _encode(event)
                row = key, name, ordinal, ts, get('event', ''), get('account'), data
                if not db.execute('INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?)', row).rowcount:
                    source, line_no, previous = db.execute(
                        'SELECT source,ordinal,data FROM events WHERE key=?', (key,)).fetchone()
                    if source > name:
                        db.execute('REPLACE INTO shadow VALUES(?,?,?,?,?,?,?)', row)
                        continue
                    if source != name:
                        db.execute('REPLACE INTO shadow SELECT * FROM events WHERE key=?', (key,))
                    # Moving an identical event past a tied event changes the display order.
                    if not rebuild and (previous != data or db.execute('''SELECT 1 FROM events WHERE ts=?
                            AND (source,ordinal) > (?,?) AND (source,ordinal) < (?,?) LIMIT 1''',
                            (ts, source, line_no, name, ordinal)).fetchone()):
                        rebuild = True
                    db.execute('REPLACE INTO events VALUES(?,?,?,?,?,?,?)', row)
                    self.summary.last_key = max(self.summary.last_key, (ts, name, ordinal))
                elif (ts, name, ordinal) < self.summary.last_key:
                    rebuild = True
                elif not rebuild:
                    self.summary.consume(event, name, ordinal)
        db.execute('INSERT OR REPLACE INTO sources VALUES(?,?,?,?,?,?,?,?)',
                   (name, identity, offset, ordinal, digest.digest(), stat.st_size, modified, invalid))
        return rebuild

    def survival_events(self, account, *, archives_only=False):
        # Daily counts use the ledger, while a run counts its own committed steps.
        if archives_only and not self.summary.has_archives:
            return
        kind = None if archives_only else 'irreversible_committed'
        for data, in self.connection.execute('''SELECT data FROM events WHERE account=?
            AND kind IN (?, 'survival_first_run_archived') ORDER BY ts,source,ordinal''', (account, kind)):
            yield _decode(data)

    def arena_wins(self, account):
        return self.connection.execute('''SELECT COUNT(win) FROM (
            SELECT CASE
            WHEN json_type(data,'$.index')='integer' AND json_extract(data,'$.index')>0
                THEN 'round:' || json_extract(data,'$.index')
            WHEN json_type(data,'$.target')='text' AND length(json_extract(data,'$.target'))>0
                THEN 'action:' || json_extract(data,'$.target')
            ELSE NULL END AS win
            FROM events WHERE account=?1 AND kind='arena_victory_confirmed'
            EXCEPT SELECT 'round:' || json_extract(data,'$.index')
            FROM events WHERE account=?1 AND kind IN ('arena_defeat_confirmed','arena_defeat_recovered')
                AND json_type(data,'$.index')='integer'
            )''', (account,)).fetchone()[0]
