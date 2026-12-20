"""Read-only task snapshots. Never construct a scheduler or merge/write ledgers."""
from __future__ import annotations

import json
import hashlib
import os
import re
import sqlite3
from collections import OrderedDict
from contextlib import suppress
from functools import cached_property
from datetime import datetime, timedelta, timezone
from hyol_daily_common import mail_recovery_pending, pending_mail_action, task_complete
from hyol_arena_outcome import counted_wins, exhausted_evidence, legacy_win, tickets_empty
from hyol_progress_index import ProgressLogIndex, bind_tab, change_time
from pathlib import Path

TASK_LABELS = dict(mail='邮件', welfare='福利', ranking='排位', survival='生存',
                   quiz='测验', arena='竞技场', daruma='达摩', weekend='周末', treasure='挖宝',
                   managed='托管', puzzle='拼图', training_record='修行录', escort='押镖',
                   anniversary='周年庆签到', arena_3v3='竞技场3v3', grocery='杂货屋')
STATUSES = dict(new='未执行', running='执行中', done='已完成', pending='待核实',
                skipped='跳过', unselected='未选择', offline='掉线')
# Preserve the original first matching prefix, including arena before arena_3v3.
_ACTION_PREFIX = re.compile(r'(?:daily_)?(' + '|'.join(map(re.escape, TASK_LABELS)) + r')_')
_BATTLE_STEP = re.compile(r'survival_battle_step_(\d+)')
_ERROR_EVIDENCE = re.compile(r'[A-Za-z]:[\\/][^\n；]+?\.(?:png|jpg|jpeg)')


def mail_cleanup_required(record):
    return (record.get('status') == 'pending'
            and '普通背包已满' in str(record.get('last_error') or ''))


def task_status_text(task, record):
    if task == 'mail' and mail_cleanup_required(record):
        return '背包满需清理'
    if task == 'arena' and record.get('outcome') == 'quota_exhausted':
        return '战令已用尽'
    return STATUSES.get(record.get('status'), '待核实')


def local_day():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


def shared_state(root):
    root = Path(root)
    for name in ('HYOL_Daily.ini', 'DAILY_Client.ini', 'ARENA_Client.ini'):
        path = root / name
        if path.is_file():
            from hyol_app_paths import config_items, configured_state_directory
            for _, key, value in config_items(path):
                if key == 'SharedStateDirectory':
                    return configured_state_directory(value, root)
    return root / 'state'


def action_task(key):
    match = _ACTION_PREFIX.match(key)
    if match:
        return match[1]
    if key == 'start_managed' or key.startswith('start_managed_'):
        return 'managed'
    return None


class _CachedActions(dict):
    """Derived fields live only as long as the matching read-only ledger."""
    @cached_property
    def battles(self):
        return _confirmed_battles(self)

    @cached_property
    def action_index(self):
        grouped = {task: ([], [], []) for task in TASK_LABELS}
        for key, value in self.items():
            status = value.get('status') if isinstance(value, dict) else None
            if key.startswith('mail_') and pending_mail_action(key, value):
                status = 'pending'
            if status not in ('pending', 'done'):
                continue
            task = action_task(key)
            if not task:
                continue
            pending, claims, results = grouped[task]
            if status == 'pending':
                pending.append(key)
                continue
            if 'claim' in key or 'reward' in key:
                claims.append(key)
            if 'victory' in key or 'defeat' in key or 'result_confirm' in key:
                results.append(key)
        return grouped, counted_wins(self, grouped['arena'][2])


_EMPTY_ACTIONS = _CachedActions()


_RECEIPT_TASKS = {'ranking', 'daruma', 'escort', 'puzzle', 'weekend', 'anniversary', 'training_record'}


def complete(task, rec, *, day=None):
    if task == 'managed':
        return (rec.get('status') == 'done' and rec.get('task_completed') is True
                and not rec.get('followup_check_due') and bool(rec.get('evidence')))
    game_day = None
    if task in ('puzzle', 'weekend') and day and day < local_day():
        # Historical views use the receipt's 05:00 boundary. Live runs still use today's gate.
        game_day = day
        if stamp := rec.get('finished_at'):
            from hyol_puzzle import activity_day
            try:
                when = datetime.fromisoformat(stamp)
            except (TypeError, ValueError):
                return False
            if when.date().isoformat() != day:
                return False
            game_day = activity_day(when)
    return task_complete(task, rec, game_day=game_day)


def _confirmed_battles(records):
    """Require a result, start and confirmation for the same battle."""
    result = {}
    for key, value in records.items():
        match = _BATTLE_STEP.fullmatch(key)
        if not match or not isinstance(value, dict) or value.get('status') != 'done':
            continue
        evidence = records.get(key + '_start'), records.get('survival_result_confirm_' + match[1])
        if all(isinstance(row, dict) and row.get('status') == 'done' for row in evidence):
            result[key] = value
    return result


def _verified_battles(records, day=None):
    battles = records.battles if isinstance(records, _CachedActions) else _confirmed_battles(records)
    if day is None:
        return battles
    return {key: row for key, row in battles.items()
            if not row.get('updated_at') or str(row['updated_at']).startswith(day)}


def survival_battle_counts(events, account, day, actions=None):
    """Count result/start/confirmation records; scores never imply battles."""
    first, seen, observed = 0, set(), set()
    current = _verified_battles(actions, day) if actions is not None else None
    for event in events:
        if event.get('account') != account:
            continue
        if event.get('event') == 'irreversible_committed' and _BATTLE_STEP.fullmatch(str(event.get('target', ''))):
            observed.add(event['target'])
        if event.get('event') != 'survival_first_run_archived':
            continue
        records = _verified_battles(event.get('actions', {}), day)
        signature = json.dumps(records, sort_keys=True, ensure_ascii=False)
        if signature in seen:
            continue
        seen.add(signature)
        if current is None:
            first += len(observed)
            observed.clear()
        else:
            first += len(records)
            # The archive can precede clearing the same first-round actions.
            if actions.get('survival_second_run_started', {}).get('status') != 'done':
                for key, row in records.items():
                    if key in current and current[key].get('operation_id') == row.get('operation_id'):
                        del current[key]
    count = len(observed if current is None else current)
    return dict(verified_battles=first + count, verified_first_round_battles=first,
                verified_current_round_battles=count)


def survival_execution_counts(ledger):
    """Separate this run's audited work from already-settled game state."""
    observations = ledger.get('survival_reward_observations', {})
    actions = ledger.get('actions', {})
    second = actions.get('survival_second_run_started', {}).get('status') == 'done'
    counts = {2 if second else 1: len(_verified_battles(actions))}
    for row in ledger.get('survival_round_archives', {}).values():
        if isinstance(row, dict):
            counts[1] = max(counts.get(1, 0), len(_verified_battles(row.get('actions', {}))))
    claimed = {int(key.removeprefix('run_')):row for key,row in observations.items()
               if key in ('run_1','run_2') and isinstance(row,dict) and row.get('claimed') is True}
    return dict(completed=sum(counts.get(index,0)>0 for index in claimed),
                verified_battles=sum(counts.values()),
                actual_reward_claims=sum(row.get('origin')=='actual' for row in claimed.values()),
                reconciled_reward_claims=sum(row.get('origin')=='reconciled' for row in claimed.values()),
                preexisting_reward_rounds=sum(row.get('origin')=='preexisting' for row in claimed.values()),
                observed_complete_rounds=len(claimed))


def discover_log_roots(root, state=None):
    """Every logs directory this installation may read; creates no index.

    Pure directory discovery so scheduler back-tracking can locate evidence
    folders without building a temporary SQLite index or a progress reader.
    """
    root = Path(root)
    state = shared_state(root) if state is None else Path(state)
    roots = [root / 'logs', state.parent / 'logs']
    desktop = Path(os.environ.get('USERPROFILE', str(Path.home()))) / 'Desktop' / '可用脚本'
    if desktop.is_dir():
        for package in desktop.iterdir():
            if package.is_dir() and any((package / name).is_file() for name in
                                       ('HYOL_Daily.ini', 'DAILY_Client.ini', 'ARENA_Client.ini')):
                if shared_state(package).resolve() == state.resolve():
                    roots.append(package / 'logs')
    return list(dict.fromkeys(roots))


class ProgressReader:
    def __init__(self, root, *, log_roots=None):
        self.root = Path(root)
        self.state = shared_state(self.root)
        self.log_roots = ([Path(p) for p in log_roots] if log_roots is not None
                          else discover_log_roots(self.root, self.state))
        self.cache = OrderedDict()
        self._verified = {}
        self.max_cache_entries = 32
        self.max_cache_bytes = 8 * 1024 * 1024
        # The disk index is disposable: constructing it lazily keeps a locked or
        # unwritable TEMP from ever breaking the client itself.
        self.index = None
        self._last_good = None
        self._scope = None
        self.warnings = []

    def _discard_index(self):
        index, self.index = self.index, None
        if index is not None:
            with suppress(Exception):
                index.close()

    def close(self):
        self._discard_index()
        self._clear_cache()

    def _clear_cache(self):
        self.cache.clear()
        self._verified.clear()

    @property
    def cache_bytes(self):
        return (sum(signature[1] for signature, _ in self.cache.values()) +
                sum(len(raw) for raw, _ in self._verified.values()))

    def _limit_cache(self):
        # Parsed ledgers take priority. The optional byte copies share the
        # existing budget and can always be discarded without losing receipts.
        while self.cache or self._verified:
            if (len(self.cache) + len(self._verified) <= self.max_cache_entries
                    and self.cache_bytes <= self.max_cache_bytes):
                break
            if self._verified:
                self._verified.popitem()
            else:
                self.cache.popitem(last=False)

    def _content_digest(self, path, raw):
        """Compare every byte again where ctime cannot prove a file is unchanged."""
        previous = self._verified.get(path)
        if previous and previous[0] == raw:
            return previous[1]
        digest = hashlib.sha256(raw).digest()
        self._verified[path] = raw, digest
        self._limit_cache()
        return digest

    def __del__(self):
        with suppress(Exception):
            self.close()

    def _read(self, path):
        """Small ledger cache only; JSONL history is indexed separately."""
        if not isinstance(path, Path):
            path = Path(path)
        try:
            stat = path.stat()
            changed = change_time(stat)
            raw = path.read_bytes() if changed is None else None
            signature = (stat.st_mtime_ns, stat.st_size, stat.st_ino,
                         changed if raw is None else self._content_digest(path, raw))
            previous = self.cache.get(path)
            if previous and previous[0] == signature:
                self.cache.move_to_end(path)
                return previous[1]
            value = json.loads((raw if raw is not None else path.read_bytes()).decode('utf-8-sig'))
            if not isinstance(value, dict):
                raise ValueError('expected object')
            if 'actions' in value:
                if not isinstance(value['actions'], dict):
                    raise ValueError('动作记录格式异常')
                value['actions'] = _CachedActions(value['actions'])
            self.cache.pop(path, None)
            if stat.st_size <= self.max_cache_bytes:
                self.cache[path] = (signature, value)
            self._limit_cache()
            return value
        except FileNotFoundError:
            self.cache.pop(path, None)
            self._verified.pop(path, None)
            return {}
        except (OSError, ValueError) as exc:
            self.warnings.append('待刷新：' + path.name + ' ' + str(exc))
            previous = self.cache.get(path)
            return previous[1] if previous else {}

    def days(self):
        found = {local_day()}
        if self.state.is_dir():
            found.update(p.name for p in self.state.iterdir()
                         if p.is_dir() and re.fullmatch(r'\d{4}-\d{2}-\d{2}', p.name))
        return sorted(found, reverse=True)

    def load(self, day=None, run_id=None):
        day = day or local_day()
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            raise ValueError('日期须为YYYY-MM-DD')
        view = (self.state / 'runs' / run_id).resolve() if run_id else self.state
        if run_id and not view.is_relative_to((self.state / 'runs').resolve()):
            raise ValueError('本轮状态目录无效')
        self.warnings = []
        scope = (day, run_id)
        if scope != self._scope:
            self._clear_cache()
            self._scope = scope
            self._last_good = None  # The previous snapshot belongs to another view.
        else:
            self._limit_cache()
        if self.index is None:
            try:
                self.index = ProgressLogIndex(TASK_LABELS, action_task)
            except (OSError, sqlite3.Error) as exc:
                self.warnings.append('进度索引不可用，待刷新：' + str(exc))
                return self._degraded(day, run_id)
        try:
            snapshot = self._load_with_index(self.index, scope, day, run_id, view)
        except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, AttributeError) as exc:
            # Malformed JSON can replace a nested mapping with a scalar or a list.
            if isinstance(exc, AttributeError) and exc.name not in ('get', 'items', 'values'):
                raise
            # A failed index transaction must never surface partial counts.
            # Drop the broken index (a fresh one is rebuilt on the next refresh)
            # and keep the last verified snapshot for this scope.
            self.warnings.append('进度索引读取失败，保留上次快照：' + str(exc))
            self._discard_index()
            return self._degraded(day, run_id)
        self._last_good = snapshot
        return snapshot

    def _degraded(self, day, run_id):
        # Missing data is unknown state, never completion: without a verified
        # snapshot for this scope the panel simply shows an empty unknown view.
        warnings = list(dict.fromkeys(self.warnings))
        if self._last_good is not None:
            return dict(self._last_good, warnings=warnings)
        return dict(day=day, run_id=run_id, updated_at='', rows=[], runs=[], warnings=warnings)

    def _load_with_index(self, progress_index, scope, day, run_id, view):
        pattern = ('HYOL_Scheduler_' + run_id + '.jsonl' if run_id else
                   'HYOL_Scheduler_' + day.replace('-', '') + '_*.jsonl')
        paths = [path for root in self.log_roots for path in root.glob(pattern)]
        observed_summary = progress_index.sync(paths, scope, self.warnings, self._content_digest)
        runs = observed_summary.runs
        global_state = self._read(view / (day + '.json'))
        latest = self._read(self.state / 'multi_solo_latest.json') if not run_id else {}
        if not str(latest.get('updated_at', '')).startswith(day):
            latest = {}
        accounts = {}
        if not run_id:
            for path in (self.state / day).glob('account_*.json'):
                if path.name.endswith('_tasks.json'):
                    continue
                ledger = self._read(path)
                name = ledger.get('account')
                if name:
                    accounts[name] = (ledger, self._read(path.with_name(path.stem + '_tasks.json')))
        bindings = {}
        count = int(latest.get('tab_count') or (6 if not run_id and day == local_day() else 0))
        if not run_id:
            mapping = global_state.get('verified_solo_tab_map', global_state.get('tab_map', {}))
            for name, x in mapping.items():
                matches = [i+1 for i, center in enumerate(observed_summary.centers) if abs(center-x) <= 20]
                if len(matches) == 1:
                    bindings[matches[0]] = name
        for index, name in observed_summary.bindings.items():
            bind_tab(bindings, index, name)
        count = max(observed_summary.count or count, max(bindings, default=0))
        if count > 6:
            raise ValueError('任务进度超过六个账号，保留上次核实结果')
        health, cells = observed_summary.health, observed_summary.cells
        ended_runs, last_events = observed_summary.ended_runs, observed_summary.last_events
        selected = None
        if observed_summary.started is not None:
            selected = set(observed_summary.started.get('tasks', []))
            if observed_summary.started.get('managed_enabled', latest.get('managed_enabled', True)):
                selected.add('managed')
        # A verified binding identifies a resumed task even if the companion
        # action ledger has not yet been written in this day or run.
        names = (bindings[i] for i in sorted(bindings)) if run_id else set(bindings.values())
        for name in names:
            if name in accounts or (run_id and not name):
                continue
            stems = ['account_' + hashlib.sha256(name.encode('utf-8')).hexdigest()[:10]]
            if re.fullmatch(r'account_[0-9a-f]{32}', name):
                stems.insert(0, name)
            for stem in stems:
                records = self._read(view / day / (stem + '_tasks.json'))
                if records:
                    accounts[name] = (self._read(view / day / (stem + '.json')), records)
                    break
        rows = []
        updated = '' if run_id else str(global_state.get('updated_at', ''))
        for index in range(1, count + 1):
            name = bindings.get(index)
            ledger, records = accounts.get(name, ({}, {}))
            actions = ledger.get('actions', _EMPTY_ACTIONS)
            grouped, arena_wins = actions.action_index
            request = global_state.get('arena_requests', {}).get(name, {})
            task_rows = {}
            for task in TASK_LABELS:
                # Only bound cells reach the panel. Keep mutable lists private
                # to this refresh even when the action index is unchanged.
                observed = cells.get((name, task))
                events = list(observed['events']) if observed else []
                paths = list(observed['evidence_paths']) if observed else []
                rec = dict(observed or {}) if run_id else dict(records.get(task, {}))
                if run_id and (task in records or task == 'puzzle'):
                    saved = records.get(task, {})
                    if rec.get('task_completed') and saved.get('status') == 'pending':
                        rec['task_completed'] = False
                    rec.update(saved)
                    if task == 'puzzle' and not rec.get('puzzle'):
                        rec['puzzle'] = records.get('weekend', {}).get('puzzle', {})
                if task == 'arena':
                    if known := exhausted_evidence(day, request, ledger):
                        rec.update(known)
                    elif rec.get('status') == request.get('status') == 'done':
                        # Use the cumulative ledger. This run's log excludes earlier wins.
                        mode, target = request.get('target_mode'), request.get('target')
                        if (mode == 'tickets' and not tickets_empty(request)
                                or mode == 'wins' and 'actions' in ledger and type(target) is int
                                and arena_wins < target and not (target == 1 and legacy_win(actions))):
                            rec.update(status='pending', task_completed=False, last_error='竞技场目标与原回执不符，待核实')
                if events:
                    updated = max(updated, str(events[-1].get('ts', '')))
                error = ''
                if rec:
                    if rec.get('daily_observation',{}).get('evidence'):
                        paths.append(rec['daily_observation']['evidence'])
                    if task == 'escort':
                        for leg in (*rec.get('legs',[]), rec.get('active',{})):
                            if isinstance(leg,dict):
                                paths.extend(leg[key] for key in ('before_evidence','completion_evidence') if isinstance(leg.get(key),str))
                    for key, value in rec.items():
                        if isinstance(value, str) and ('evidence' in key or key.endswith('_path')):
                            paths.append(value)
                    error = str(rec.get('last_error') or '')
                    if error:
                        paths.extend(_ERROR_EVIDENCE.findall(error))
                pending_actions, claims, results = grouped[task]
                status = rec.get('status', 'new')
                if task == 'mail' and mail_recovery_pending(ledger):
                    status = 'pending'
                    rec['task_completed'] = False
                elif pending_actions or (not run_id and rec.get('followup_check_due')):
                    status = 'pending'
                elif (status == 'done' and (not run_id or task in records or task in _RECEIPT_TASKS)
                      and not complete(task, rec, day=day)):
                    status = 'pending'
                    if task not in records or task == 'managed' or rec.get('home_returned') is True:
                        rec['task_completed'] = False
                if status == 'new' and selected is not None and task not in selected:
                    status = 'unselected'
                if status == 'running':
                    owner = events[-1].get('run_id') if events else latest.get('run_id')
                    last = last_events.get(owner, {})
                    try:
                        age = (datetime.now(timezone.utc)-datetime.fromisoformat(last.get('ts',''))).total_seconds()
                    except ValueError:
                        age = float('inf')
                    if owner in ended_runs or age > 30:
                        status = 'pending'
                        error = error or '运行已停止，完成条件尚未核实'
                if name in health and status in ('new', 'running', 'skipped', 'pending'):
                    status = observed_summary.health_status.get(name,'pending')
                rec.update(events=events, status=status, pending_actions=pending_actions.copy(),
                           evidence_paths=list(dict.fromkeys(paths)) if paths else paths, last_error=error)
                if pending_actions:
                    rec['task_completed'] = False
                rec['verified_claims'], rec['verified_results'] = claims.copy(), results.copy()
                if task == 'survival':
                    if run_id:
                        cached = observed_summary.run_battles
                        if name not in cached:
                            cached[name] = survival_battle_counts(progress_index.survival_events(name), name, day)
                        rec.update(cached[name])
                    else:
                        archives = progress_index.survival_events(name, archives_only=True)
                        rec.update(survival_battle_counts(archives, name, day, actions))
                    if 'survival_reward_observations' in ledger:
                        rec.update(survival_execution_counts(ledger))
                if task == 'arena' and not run_id:
                    rec['verified_wins'] = max(0, arena_wins - request.get('base_wins', 0))
                    rec['requested_wins'] = request.get('requested_wins')
                if run_id and task == 'arena' and rec.get('outcome') != 'quota_exhausted':
                    wins = observed_summary.run_wins
                    if name not in wins:
                        wins[name] = progress_index.arena_wins(name)
                    rec['verified_wins'] = wins[name]
                task_rows[task] = rec
            rows.append(dict(label=f'标签{index}', index=index, account=name,
                             health=health.get(name, '已绑定' if name else '身份待核实'), tasks=task_rows))
        return dict(day=day, run_id=run_id, updated_at=updated, rows=rows,
                    runs=sorted(runs.items(), key=lambda row: row[1], reverse=True),
                    warnings=list(dict.fromkeys(self.warnings)))
