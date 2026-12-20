"""Run selected solo dailies by task across the already-open browser tabs.

One foreground lease controls one shared game window. Tab-close glyphs are
observation markers only; every tab click targets the title body.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
from functools import cached_property, lru_cache
from io import BytesIO
import json
import time
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from PIL import Image

import hyol_scheduler as hs
from hyol_daily_tasks import DailyRunner, DailyScheduler, DEFAULT_SOLO_OPTIONS, SOLO_OPTIONS, LABELS, read_json, calendar_task_plan
from hyol_daruma_task import verified as daruma_verified
from hyol_errors import TaskUnavailable
from hyol_vision import separated_peaks
from hyol_opencv import effective_backend
from hyol_team_controls import managed_verified, observation_frames
from hyol_daily_common import (at_leaf, checkpoint, pending as _pending, pending_action_tasks,
                               missing_activity_proof, ranking_verified, skip_closed_activity, task_complete)

TAB_MARKER_CORE = "microclient_tab_close_core.bmp"
TAB_CHROME_ROI = (0, 0, 1800, 39)
TAB_MARKER_THRESHOLD = .98
STALL_RECHECK_SECONDS = 3.0
DEFERRED_RECHECK_SECONDS = 60.0
COMBAT_ROUTES = (
    ('arena', ('arena_', 'daily_arena_')),
    ('ranking', ('ranking_', 'daily_ranking_')),
    ('survival', ('survival_', 'daily_survival_')),
    ('daruma', ('daruma_',)),
    ('puzzle', ('puzzle_', 'daily_weekend_')),
)


@lru_cache(maxsize=2)
def _tab_marker(data):
    with Image.open(BytesIO(data)) as source:
        return np.asarray(source.convert('L'), dtype=np.uint8)


class _TabMarkers(tuple):
    # Offsets and acceptable spacing are measured in logical toolbar pixels.
    # Consumers still see canonical X coordinates, including in run receipts.
    def __new__(cls, values, scale=1.0, zoom=1.0, centers=()):
        result = super().__new__(cls, values)
        result.scale = scale
        result.zoom = zoom
        result.centers = centers
        return result


def _toolbar_zooms(height):
    # A rounded toolbar height can represent two neighboring DPI settings.
    # Search only marker sizes consistent with that measurement, the standard
    # quarter increment (window borders can differ), and unscaled chrome.
    for step in (4, 100, 96):
        nearest = round(height*step/69)
        for unit in (nearest, nearest-1, nearest+1):
            scale = unit/step
            if 1 <= scale <= 4 and round(69*scale) == height:
                yield scale
    yield min(4., max(1., round(height*4/69)/4))
    yield 1.


@lru_cache(maxsize=6)
def _find_markers(pixels, width, marker, threshold, match, height, window_width, backend):
    image = np.frombuffer(pixels, dtype=np.uint8).reshape(-1, width)
    core = _tab_marker(marker)
    layouts, tested = [], set()
    for scale in _toolbar_zooms(height):
        size = tuple(round(n*scale) for n in core.shape[::-1])
        if size in tested:
            continue
        tested.add(size)
        target = core
        if size != core.shape[::-1]:
            target = np.asarray(Image.fromarray(core).resize(size, Image.Resampling.BILINEAR))
        scores = match(image, target, backend=backend, cutoff=threshold)
        peaks = separated_peaks(scores, threshold, (round(7*scale), round(35*scale)), scores.size)
        if peaks:
            # The observed core starts four logical pixels inside the X.
            ratio = 1920 / window_width
            ordered = sorted((x,y) for _,x,y in peaks)
            origins = [x for x,_ in ordered]
            xs = [round((x - 4*scale)*ratio) for x in origins]
            # Round only once, after shifting by the physical title offset.
            centers = tuple(round((x - 38*scale)*ratio) for x in origins)
            midpoints = [(x+size[0]/2, y+size[1]/2) for x,y in ordered]
            quality = min(score for score,_,_ in peaks)
            layouts.append((quality, midpoints, _TabMarkers(xs, scale*ratio, scale, centers)))
    if not layouts:
        return ()
    # At high DPI, adjoining raster sizes can both match the same glyph.
    # Accept the strongest fit only if all of them locate the same set of Xs.
    _, reference, best = max(layouts, key=lambda row: row[0])
    for _, points, _ in layouts:
        hs.pending_if(len(points) != len(reference) or any(
            abs(x-u)>1 or abs(y-v)>1 for (x,y),(u,v) in zip(points,reference)),
            '标签栏存在多个不同的布局，未切换账号')
    return best


def tab_close_positions(frame: Image.Image) -> tuple[int, ...]:
    """Share exact strip matches across captures. Immutable observations keep a per-frame hit."""
    asset = hs.ASSETS / TAB_MARKER_CORE
    cache = getattr(frame, '_hyol_observations', None)
    if cache is not None:
        stat = asset.stat()
        key = ('tab_close_positions', str(asset), stat.st_mtime_ns, stat.st_size, TAB_MARKER_THRESHOLD)
        if key in cache:
            return cache[key]
    native = getattr(frame, '_hyol_native_chrome', None)
    if native is None:
        strip = frame.crop(TAB_CHROME_ROI).convert('L')
        height, window_width = 69, 1920
    else:
        window_width = native.width
        height = native.height
        strip = native.crop((0, 0, round(window_width * 1800/1920),
                             round(native.height * 39/69))).convert('L')
    result = _find_markers(strip.tobytes(), strip.width, asset.read_bytes(), TAB_MARKER_THRESHOLD,
                           hs.ncc_map, height, window_width, effective_backend())
    if cache is not None:
        cache[key] = result
    return result


def active_tab_centers(close_positions: tuple[int, ...]) -> tuple[int, ...]:
    """Click the tab title, at least 30 px to the left of its close glyph."""
    if not close_positions:
        raise hs.PendingError(f"浏览器标签X数量异常：{len(close_positions)}")
    scale = getattr(close_positions, 'scale', 1.)
    hs.pending_if(any(not round(70*scale) <= b-a <= round(200*scale)
                      for a, b in zip(close_positions, close_positions[1:])), "标签X间距异常，未切换账号")
    centers = getattr(close_positions, 'centers', ()) or tuple(round(x-34*scale) for x in close_positions)
    hs.pending_if(any(not 0 <= x < 1800 for x in centers), '标签标题超出可见区域，未切换账号')
    return centers


def observe_ranking_wait(s, account, record, watches):
    """Measure observed frame progress, retaining the existing background policy."""
    key = (record.get('completed', 0), record.get('phase', 'ready'))
    previous = watches.get(account.name)
    if previous is None or previous[0] != key:
        watch = hs.BattleWatchdog.from_config(getattr(s, 'config', {}))
        watches[account.name] = (key, watch)
    else:
        watch = previous[1]
    frame = s.capture()
    hs.check_battle_watchdog(s, watch, account, frame, 'ranking_interleave_wait', mode='ranking')


def set_solo_options(owner, wins, mode, formation, managed, *, pipeline=False):
    if type(wins) is not int or not 1 <= wins <= hs.ARENA_MAX_ATTEMPTS:
        raise ValueError('竞技场辅助胜场数须为1～10' if pipeline else f'竞技场辅助胜场数须在1到{hs.ARENA_MAX_ATTEMPTS}之间')
    if mode not in ('tickets', 'wins'):
        raise ValueError('竞技场结束条件须为战令归零或指定胜场')
    if formation not in ('keep', 'main', 'fast'):
        raise ValueError('阵容或最后托管选项无效' if pipeline else '请选择保持不变、主力或速刷阵容')
    managed_ok = type(managed) is bool if pipeline else isinstance(managed, bool)
    if not managed_ok:
        raise ValueError('阵容或最后托管选项无效' if pipeline else '最后进入托管须为布尔选项')
    owner.arena_wins, owner.arena_target_mode = wins, mode
    owner.formation, owner.managed_enabled = formation, managed


def finish_run_meter(owner, meter, event, detail):
    if meter is not None:
        timings, scopes = meter.snapshot(), meter.scope_snapshot()
        meter.close()
        owner.event(event, timings=timings, scopes=scopes, detail=detail)


def _pending_actions(actions):
    return (key for key, row in actions.items() if isinstance(row, dict) and row.get('status') == 'pending')


def _unresolved(record, *, include_running=False):
    return isinstance(record, dict) and (record.get('status') == 'pending' or record.get('followup_check_due')
                                          or include_running and record.get('status') == 'running')


def _settled(record):
    return (record.get('status') == 'done' and record.get('task_completed')
            and record.get('home_returned') and not record.get('followup_check_due'))


def request_task_complete(task, record, *, final=False):
    """The desktop receipt also checks puzzle claims and every training goal."""
    if task == 'anniversary':
        from hyol_anniversary import request_satisfied
        return request_satisfied(record)
    return task_complete(task, record, final=final)


def _needs_observation(record):
    return (record.get('home_returned') and not record.get('preexisting_complete')
            and (record.get('status') == 'done' or record.get('outcome') == 'quota_exhausted'))


def _return_verified(s, runner, account=None):
    if at_leaf(s, s.capture(), account):
        return True
    runner.return_to_main()
    return at_leaf(s, s.capture(), account)


_pending_survival = hs.pending_survival


_reward_verified = hs.survival_reward_verified


def _survival_complete(s, runner, record, account, *, stamp=True):
    from hyol_task_progress import survival_execution_counts
    record.update(status='done', task_completed=True, home_returned=True, followup_check_due=False)
    if stamp:
        record['finished_at'] = hs.now_iso()
    checkpoint(runner, record, last_error='', **survival_execution_counts(s.state.accounts.get(account.name, {})))


class MultiSoloRunner:
    # These containers are created anew per request and serialized at every stage.
    _progress_sets = ('excluded', 'disconnected', 'manual_deferred', 'initial_unavailable',
                      'startup_returned', 'startup_rechecked')
    _progress_maps = ('stall_checks', 'exclusion_reasons', 'deferred', 'skipped_tasks',
                      'startup_waiting_tasks', 'startup_pending')

    def __init__(self, tasks=DEFAULT_SOLO_OPTIONS, *, config_path=None, account_count=None,
                 arena_wins=5, arena_target_mode='tickets', formation="keep", event_sink=None, managed_enabled=True, run_context=None,
                 execution_day=None):
        chosen = tuple(tasks)
        if not chosen or len(set(chosen)) != len(chosen) or any(task not in SOLO_OPTIONS for task in chosen):
            raise ValueError("请选择不重复的单人日常任务")
        self.requested_tasks = chosen
        self.calendar_plan = calendar_task_plan(self.requested_tasks, execution_day)
        self.tasks = tuple(self.calendar_plan['effective_tasks'])
        if not self.tasks:
            raise ValueError(f"{self.calendar_plan['execution_day']}非周末，达摩和周末活动已按日历跳过；"
                             '没有其他可执行任务，未启动游戏')
        set_solo_options(self, arena_wins, arena_target_mode, formation, managed_enabled)
        self.config_path = Path(config_path or hs.ROOT / "HYOL_Daily.ini")
        config = hs.read_config(self.config_path)
        config.update(AllowMarketPurchase='0', EscortCompletionPolicy='coupon_priority_remaining',
                      HideOtherPlayers='1')
        self.automatic_accounts = config.get('AccountDiscovery', 'automatic') == 'automatic'
        names = hs.parse_csv(config.get("TabAccountNames", ""))
        if self.automatic_accounts:
            names = [f'当前窗口标签{i}' for i in range(1,7)]
            config['AccountMode'] = 'dynamic'
            config['AccountDiscovery'] = 'automatic'
        if account_count is None:
            account_count = len(names)
        if type(account_count) is not int or not 1 <= account_count <= len(names):
            raise ValueError(f"账号数量须在1到{len(names)}之间；通用模式从当前游戏标签自动建立本轮记录")
        missing = [] if self.automatic_accounts else [name for name in names if not (hs.ASSETS / 'accounts' / f'{hs.slug(name)}_identity.bmp').exists()]
        if missing:
            raise ValueError(f"缺少账号身份模板，不能安全自动识别：{', '.join(missing)}")
        config['TabAccountNames'] = ','.join(names)
        # The live X glyphs determine the coordinates before any identity bind.
        # These placeholders satisfy Scheduler construction only.
        config['TabXs'] = ','.join(str(100 + 100*i) for i in range(len(names)))
        from hyol_run_context import RunContext
        self.run_context = run_context or RunContext.create(self.config_path.parent,config)
        with self.run_context.activate():
            self.scheduler = DailyScheduler(config, "multi_solo", False, False, event_sink=event_sink)
        self.scheduler.command_kind = "multi_solo"
        self.scheduler.survival_inline_two_runs = True
        if self.scheduler.account_mode == "current":
            raise ValueError("多账号单人任务需要共享标签账号配置")
        self.requested_account_count = account_count
        self.configured_names = tuple(account.name for account in self.scheduler.accounts)
        for name in self._progress_sets:
            setattr(self, name, set())
        for name in (*self._progress_maps, 'runners', 'last_failed_at', 'deferred_at', 'deferred_probed_at'):
            setattr(self, name, {})
        self.tab_count = 0

    @cached_property
    def arena_rewards_audited(self):
        return set()

    def save_progress(self, stage):
        hs.atomic_json(self.scheduler.shared_state_directory / "multi_solo_latest.json", {
            "updated_at": hs.now_iso(), "stage": stage, "tab_count": self.tab_count,
            "requested_account_count": self.requested_account_count,
            **{name: sorted(getattr(self, name, ())) for name in self._progress_sets},
            **{name: getattr(self, name, {}) for name in self._progress_maps},
            "verified_accounts": sorted(account.name for account in self.scheduler.accounts),
            "arena_requested_wins": self.arena_wins,
            "arena_target_mode": self.arena_target_mode,
            "managed_enabled": getattr(self, 'managed_enabled', True),
            "tasks": list(self.tasks),
            "requested_tasks": list(getattr(self, 'requested_tasks', self.tasks)),
            "effective_tasks": list(self.tasks),
            "calendar_skipped": getattr(self, 'calendar_plan', {}).get('calendar_skipped', {}),
            "execution_day": getattr(self, 'calendar_plan', {}).get('execution_day'),
            "run_id": self.scheduler.diagnostics.identifier,
            "tab_bindings": {str(a.index): a.name for a in self.scheduler.accounts},
            "blocked_tasks": getattr(self, 'blocked_tasks', {}),
            "accounts": {name: {task: runner.record(task).get("status", "new") for task in self.tasks}
                         for name, runner in self.runners.items()},
        })

    def event(self, name, account=None, **fields):
        self.scheduler.event(name, account, **fields)

    def discover_tabs(self):
        s = self.scheduler
        first, second = map(tab_close_positions, observation_frames(s, 2, .3))
        hs.pending_if(first != second, "浏览器标签数量变化，未点击任何标签")
        centers = active_tab_centers(first)
        if len(centers) > len(s.accounts):
            raise hs.PendingError(f"当前有{len(centers)}个标签，配置仅有{len(s.accounts)}个候选身份")
        s.accounts = [hs.Account(account.index, account.name, centers[i] if i < len(centers)
                                 else 1801 + 100*i)
                      for i, account in enumerate(s.accounts)]
        s.by_name = {account.name: account for account in s.accounts}
        self.missing_tab_positions = {account.tab_x for account in s.accounts[len(centers):]}
        self.tab_count = len(centers)
        self.event("multi_solo_tabs_counted", count=self.tab_count,
                   close_markers=list(first), title_centers=list(centers), close_clicks=0)
        return centers

    def _select_accounts(self, centers, unavailable):
        s = self.scheduler
        self.tab_count = len(centers)
        self.initial_unavailable = {f'标签{slot}' for slot in unavailable if slot <= self.requested_account_count}
        s.accounts = sorted((a for a in s.accounts if a.index <= self.requested_account_count), key=lambda a: a.index)
        s.by_name = {a.name: a for a in s.accounts}
        self.configured_names = tuple(s.by_name)
        self.stall_checks = dict.fromkeys(s.by_name, 0)

    def bind_accounts(self):
        s = self.scheduler
        if getattr(self, 'automatic_accounts', False):
            from hyol_accounts import discover_accounts
            centers, _, _, unavailable = discover_accounts(s)
            self._select_accounts(centers, unavailable)
            s.available_account_names = set(s.by_name)
            self.event('multi_solo_accounts_bound',online=sorted(s.by_name),pending=sorted(self.initial_unavailable))
            return
        from hyol_accounts import _observation_scope
        with _observation_scope(s, no_content_clicks=True):
            s.rebind_tabs_by_identity(skip_unavailable=True, verified_only=True,
                                      absent_positions=getattr(self, 'missing_tab_positions', set()))
        requested_count = getattr(self, 'requested_account_count', len(s.accounts))
        if len(s.accounts) > requested_count:
            s.accounts = sorted(s.accounts, key=lambda account: account.tab_x)[:requested_count]
            s.by_name = {account.name: account for account in s.accounts}
            s.available_account_names = {account.name for account in s.accounts}
            s.joint_identity_bound = set(s.available_account_names)
        available = {account.name for account in s.available_accounts()}
        configured_names = getattr(self, 'configured_names', tuple(
            account.name for account in s.accounts))
        self.initial_unavailable = set(configured_names) - available
        self.stall_checks = {account.name: 0 for account in s.accounts}
        self.event("multi_solo_accounts_bound", online=sorted(available),
                   pending=sorted(self.initial_unavailable))

    def runner_for(self, account):
        if account.name in self.runners:
            runner = self.runners[account.name]
            runner.account = account
            return runner
        runner = DailyRunner._bound_runner(
            self.scheduler, account, getattr(self, 'requested_tasks', self.tasks), self.tasks,
            getattr(self, 'calendar_plan', {}), self.formation, self.arena_wins, self.arena_target_mode,
            getattr(self, 'managed_enabled', True), generic_current_window=False)
        self.runners[account.name] = runner
        return runner

    def audit_previous_day(self):
        """Keep yesterday's unfinished actions visible without importing stale daily counters."""
        previous = (date.fromisoformat(self.scheduler.state.day) - timedelta(days=1)).isoformat()
        for account in self.scheduler.accounts:
            base = hs.slug(account.name)
            records = read_json(hs.STATE_DIR / previous / (base + '_multi_solo.json'))
            pending = {task: rec.get('last_error', '') for task, rec in records.items()
                       if _unresolved(rec)}
            old_actions = read_json(hs.STATE_DIR / previous / (base + '.json')).get('actions', {})
            pending_actions = sorted(_pending_actions(old_actions))
            if pending or pending_actions:
                self.event('multi_solo_previous_day_pending', account,
                           day=previous, tasks=pending, actions=pending_actions,
                           detail='历史断点保留；今日次数以实画面重新核实')

    def return_account_to_origin(self, account):
        """Audit the account, then reuse the shared resumable village navigation."""
        import hyol_navigation as navigation
        s = self.scheduler
        frame = s.capture()
        before = s.save_raw_evidence(frame, account, 'multi_solo_start_before_return', 'pending')
        self.event('multi_solo_start_return_before', account, evidence=str(before))
        identity_ok, identity_scores = s.verify_identity(account, frame)
        if not identity_ok:
            raise hs.PendingError(
                f'开场回村前账号身份未确认；证据={before}；scores={identity_scores}')
        if not {'puzzle', 'training_record'}.isdisjoint(getattr(self, 'tasks', ())):
            s.exit_managed_for_market(account)
            frame=s.capture()
        pending = _pending_actions(s.state.accounts.get(account.name, {}).get('actions', {}))
        main = s.main_ready(frame)
        home = main and s.template('leaf_village_name_current.bmp', navigation.LEAF_NAME_ROI, frame, threshold=.92)[0]
        # Load the shared ledger even at home. Only a page change needs a list of blocking actions.
        if not home and (blocked := list(pending)):
            raise hs.PendingError('存在未决操作，先由原任务对账：' + ', '.join(blocked))
        records = self.runner_for(account).records
        unfinished = (task for task, record in records.items() if _unresolved(record)
                      and not (main and self._task_waiting_on_main(account, task, record)))
        if not home and (blocked := list(unfinished)):
            raise hs.PendingError('存在未决任务，先由原任务对账：' + ', '.join(blocked))
        unsafe = any(s._combat_active_visible(task, frame) and not s._combat_ready_visible(task, frame)
                     for task in ('arena', 'survival'))
        unsafe = unsafe or any(hs.visible(s, name, roi, frame) for name, roi in (
            ('arena_loading_anchor.bmp', hs.ARENA_LOADING_ROI),
            ('arena_result_confirm.bmp', (651, 449, 1151, 829)),
            ('ranking_result_confirm.bmp', (860, 640, 1060, 710)),
            ('ranking_battle_anchor.bmp', (1400, 205, 1510, 251)),
            ('survival_result_confirm.bmp', (701, 519, 1151, 819)),
            ('survival_reward_result_confirm.bmp', (701, 569, 1151, 819)),
        ))
        hs.pending_if(unsafe, '当前仍显示战斗、加载或结算，先由原任务核实结果')
        if not main:
            spring = navigation.hot_spring_visible(s, frame)
            prompt = (s.template('hot_spring_leave_prompt_text.bmp',
                                 navigation.SPRING_PROMPT_ROI, frame, threshold=.98)[0]
                      and s.template('hot_spring_leave_confirm.bmp',
                                     navigation.SPRING_PROMPT_ROI, frame, threshold=.98)[0])
            in_home=navigation.home_visible(s,frame)
            if not spring and not prompt and not in_home:
                raise hs.PendingError(f'开场回村前主界面与温泉页面未确认；证据={before}')
        # Shared navigation owns X -> verified dialog text -> village return,
        # hover removal, three-frame proof and the persisted action stages.
        hs.pending_if(navigation.return_to_leaf(s, account) is not True, '共用导航尚未确认木叶村，开场回村保持待处理')
        frame = s.capture()
        identity_ok, identity_scores = s.verify_identity(account, frame)
        if not identity_ok or not at_leaf(s, frame):
            after = s.save_raw_evidence(frame, account, 'multi_solo_start_return_unverified', 'pending')
            proof = dict(before=str(before), after=str(after))
            if not identity_ok:
                self.event('multi_solo_start_return_identity_pending', account, **proof, scores=identity_scores)
                raise hs.PendingError(f'回村后账号身份复核失败；证据={after}；scores={identity_scores}')
            self.event('multi_solo_start_return_page_pending', account, **proof)
            raise hs.PendingError(f'回村后木叶村主界面变化，原点仍待核实；证据={after}')
        after = s.save_raw_evidence(frame, account, 'multi_solo_start_return_origin', 'verified')
        proof = dict(before=str(before), after=str(after))
        if home:
            self.event('multi_solo_start_already_in_leaf', account, **proof)
        outcome = dict(already_home=True, clicked=False) if home else dict(delegated=True)
        self.event('multi_solo_start_return_verified', account, **proof, **outcome)

    def _task_waiting_on_main(self, account, task, record):
        waiting = getattr(self, 'startup_waiting_tasks', {}).get(account.name, {}).get(task)
        return (isinstance(waiting, dict) and task not in self.tasks
                and waiting.get('record') == record)

    def _preserve_unselected_idle_task(self, account, task):
        """An unselected noncombat task may wait only on an audited idle page."""
        if task in self.tasks or task not in ('mail', 'welfare', 'managed'):
            return False
        s = self.scheduler
        actions = s.state.accounts.get(account.name, {}).get('actions', {})
        if any(True for _ in _pending_actions(actions)):
            return False
        record = self.runner_for(account).records.get(task)
        if not isinstance(record, dict):
            return False
        original = deepcopy(record)
        for frame in observation_frames(s):
            if (s.main_ready(frame) is not True or not s.verify_identity(account, frame)[0]
                    or s._combat_active_visible('arena', frame)
                    or s._combat_active_visible('survival', frame)):
                return False
        if self.runner_for(account).records.get(task) != original:
            return False
        evidence = s.save_raw_evidence(frame, account, 'unselected_task_waiting_on_main', 'observed')
        waiting = getattr(self, 'startup_waiting_tasks', {})
        self.startup_waiting_tasks = waiting
        waiting.setdefault(account.name, {})[task] = dict(record=original, evidence=str(evidence),
            observed_at=hs.now_iso(), observations=3, outcome='pending_preserved')
        self.event('multi_solo_unselected_task_preserved', account, task=task, evidence=str(evidence),
                   detail='未选任务保留待续；身份与空闲主界面连续确认，无未决操作')
        return True

    def prepare_account_origins(self):
        for account in tuple(self.scheduler.accounts):
            if account.name in self.startup_returned:
                continue
            treasure = self.runner_for(account).record('treasure')
            if treasure.get('deadline_at') is not None and not treasure.get('home_returned'):
                self.startup_pending[account.name] = '挖宝尚未暂停回村，保留原截止时间'
                continue
            if self.scheduler.check_pause_boundary():
                return False
            pending_task = self.unresolved_combat_task(account)
            if (pending_task == 'training_record' and tuple(self.tasks) == ('training_record',)
                    and getattr(self.scheduler,'training_cooperative_enabled',False)):
                # Its owned child/scan must resume in the shared loop, never
                # recursively run an entire single-account training session.
                self.startup_returned.add(account.name)
                self.event('multi_solo_training_resume_queued',account,task='training_record',
                           detail='原修行录已登记，交给多账号轮转恢复；未执行内容输入')
                continue
            if pending_task and self._preserve_unselected_idle_task(account, pending_task):
                pending_task = self.unresolved_combat_task(account)
            if pending_task:
                self.event('multi_solo_start_reconcile', account, task=pending_task,
                           detail='先恢复原任务，禁止开场强制回村')
                if pending_task not in self.tasks:
                    self._defer_origin(account, f'{pending_task}未决，当前未选择其恢复流程')
                    continue
                try:
                    if pending_task in ('arena', 'survival'):
                        self.scheduler.switch_account_for_combat(account, pending_task, running=True)
                    else:
                        self.scheduler.switch_account(account)
                    runner = self.runner_for(account)
                    if pending_task == 'survival':
                        # An already-started battle must not reopen formation.
                        runner.formation_checked = True
                    if pending_task == 'survival' and runner.record('survival').get('followup_check_due'):
                        self._survival_followup(runner)
                    else:
                        self._run_task(runner, pending_task)
                except hs.AccountOffline as exc:
                    self.skip_disconnected(exc.account, pending_task)
                    continue
                except (hs.PendingError, hs.SafetyError, hs.LeaseBlocked) as exc:
                    self._defer_origin(account, str(exc), pending_task)
                    continue
                if self.unresolved_combat_task(account):
                    self._defer_origin(account, f'{pending_task}结果仍未确认')
                    continue
            self._restore_origin(account)
        return True

    def _defer_origin(self, account, detail, task=None):
        self.startup_pending[account.name] = detail
        if task:
            self.event('multi_solo_start_reconcile_pending', account, task=task, detail=detail)
        self._allow_other_selected_tasks(account, detail)

    def _restore_origin(self, account, *, recheck=False):
        if not self.check_account(account):
            if not recheck:
                self.startup_pending[account.name] = '账号身份或当前页面未核实'
            return False
        s = self.scheduler
        try:
            # A failed startup requires a fresh return, never a reused preparation.
            binding = getattr(getattr(self, 'run_context', None), 'binding', None)
            prepared = not recheck and (binding or {}).get('prepared_accounts', {}).get(account.name)
            frame = s.capture() if prepared else None
            if (prepared and self.run_context.layout_matches(frame)
                    and s.verify_identity(account, frame)[0] and at_leaf(s, frame)):
                self.event('multi_solo_prepared_return_reused', account, evidence=prepared['evidence'],
                           detail='本次检查已回村；当前身份和木叶画面复核通过，直接执行任务')
            else:
                self.return_account_to_origin(account)
        except hs.AccountOffline as exc:
            self.skip_disconnected(exc.account)
            return False
        except (hs.PendingError, hs.SafetyError) as exc:
            self.startup_pending[account.name] = str(exc)
            if recheck:
                self.event('multi_solo_start_recheck_pending', account, detail=str(exc))
                self.save_progress('startup_recheck_pending')
                self._release_after_failure(account, 'startup_return_recheck', exc, '开场复查未安全释放')
                return False
            self.event('multi_solo_start_return_pending', account, detail=str(exc))
            self._release_after_failure(account, 'startup_return', exc, '开场页面未安全释放')
        else:
            self.startup_returned.add(account.name)
            self.startup_pending.pop(account.name, None)
            if recheck:
                self.event('multi_solo_start_recovered_after_stages', account)
                return True
        self.save_progress('startup_return')
        return account.name in self.startup_returned

    def _allow_other_selected_tasks(self, account, reason):
        """Unknown results stay pending; only a verified idle village releases other tasks."""
        s = self.scheduler
        if account.name in self.excluded or s.active != account:
            return False
        frame = s.capture()
        if not at_leaf(s, frame, account):
            return False
        from hyol_task_progress import action_task
        actions = s.state.accounts.get(account.name, {}).get('actions', {})
        blocked = {action_task(key) for key in _pending_actions(actions)}
        if None in blocked:
            return False  # An unclassified action cannot be bypassed.
        blocked.update(task for task, rec in self.runner_for(account).records.items()
                       if _unresolved(rec, include_running=True))
        try:
            self.return_account_to_origin(account)  # Shared navigation requires three idle/identity frames.
        except (hs.PendingError, hs.SafetyError):
            return False
        blocked = sorted(blocked)
        self.__dict__.setdefault('blocked_tasks', {})[account.name] = blocked
        self.startup_returned.add(account.name)
        self._clear_deferred(account.name)
        self.event('multi_solo_other_tasks_released', account, blocked_tasks=list(blocked),
                   detail=reason+'；原未决保留，身份与空闲木叶连续确认后继续其他已选任务')
        self.save_progress('other_tasks_released')
        return True

    def _tab_exists(self, account):
        # The selected tab uses a white background and a hover tooltip covers
        # the lower X pixels. The original whole-marker NCC can miss that one
        # tab, so recheck its high-contrast X core in a narrow read-only ROI.
        try:
            frame = self.scheduler.capture()
        except hs.AccountOffline:
            # The last trusted frame still contains valid tab chrome. Use it
            # to locate the next tab without touching the disconnected content.
            frame = self.scheduler._last_frame
        except hs.SafetyError as exc:
            if 'content surface is ambiguous: 0 visible regions' not in str(exc):
                raise
            frame = self.scheduler._blank_browser_chrome_frame()
        markers = tab_close_positions(frame)
        if markers and any(abs(center-account.tab_x) <= 20 for center in active_tab_centers(markers)):
            return True
        if getattr(frame, '_hyol_native_chrome', None) is not None:
            return False  # No fixed-pixel fallback on a resampled toolbar.
        expected = account.tab_x + 38
        left, right = max(0, expected - 18), min(frame.width, expected + 32)
        search = np.asarray(frame.crop((left, 14, right, 34)).convert("L"), dtype=np.float64)
        core = _tab_marker((hs.ASSETS / TAB_MARKER_CORE).read_bytes()).astype(np.float64)
        scores = hs.ncc_map(search, core)
        return bool(scores.size and np.max(scores) >= .98)

    def note_skipped(self, account, task):
        tasks = self.skipped_tasks.setdefault(account.name, [])
        if task not in tasks:
            tasks.append(task)
        self.event("multi_solo_task_skipped_for_later", account, task=task)

    def skip_disconnected(self, account, task=None):
        name = account.name
        self.excluded.add(name)
        self.disconnected.add(name)
        self.exclusion_reasons[name] = 'offline_prompt'
        self._clear_deferred(name)
        if task:
            runner = self.runner_for(account)
            _pending(runner, runner.record(task), '中央你已掉线弹窗已确认，本轮跳过账号')
        self.event('multi_solo_account_disconnected_skipped', account, task=task,
                   detail='保留全部未决动作和原截止时间，不点击掉线弹窗')
        self.save_progress('account_disconnected')

    def skip_stalled(self, account, task, exc):
        mapping = self.scheduler._saved_tab_mapping()
        if not isinstance(mapping, dict) or mapping.get(account.name) != account.tab_x:
            raise hs.LeaseBlocked('30秒无变化，但标签身份绑定未核实；停止交接') from exc
        self.excluded.add(account.name)
        self.exclusion_reasons[account.name] = 'unchanged_30s'
        self._clear_deferred(account.name)
        self.event('multi_solo_account_stalled', account, task=task, detail=str(exc),
                   evidence=getattr(exc, 'evidence', ''), reason='unchanged_30s')
        self.save_progress('account_stalled')

    def check_account(self, account):
        name = account.name
        if name in self.excluded:
            return False
        now = time.monotonic()
        last = self.last_failed_at.get(name)
        if last is not None and now - last < STALL_RECHECK_SECONDS:
            self.event("multi_solo_stall_recheck_deferred", account,
                       seconds_remaining=round(STALL_RECHECK_SECONDS - (now - last), 2))
            return False
        try:
            hs.pending_if(not getattr(self, 'run_context', None) and not self._tab_exists(account), "浏览器标签缺失")
            try:
                self.scheduler.switch_account(account)
            except hs.PendingError:
                # A background robbery defense may finish after preparation.
                # Escort-only startup can acknowledge its known win/loss UI;
                # owned unfinished tasks still go through their original flow.
                if tuple(getattr(self,'tasks',()))!=('escort',) or self.unresolved_combat_task(account):
                    raise
                from hyol_accounts import _final_result, dismiss_current_final_result
                frame=self.scheduler.capture()
                if (self.scheduler._generic_active_tab_x(frame)!=account.tab_x
                        or _final_result(self.scheduler,frame) is None):
                    raise
                dismiss_current_final_result(self.scheduler,account,frame,allow_reward_confirmation=False)
                self.scheduler.switch_account(account)
            self.stall_checks[name] = 0
            self.last_failed_at.pop(name, None)
            if hasattr(self.scheduler, 'available_account_names'):
                self.scheduler.available_account_names.add(name)
            return True
        except hs.AccountOffline as exc:
            self.skip_disconnected(exc.account)
            return False
        except (hs.PendingError, hs.SafetyError) as exc:
            self._register_stall(account, exc, now)
            self.save_progress("account_check")
            return False

    def _register_stall(self, account, exc, checked_at=None):
        name = account.name
        checks = self.stall_checks.get(name, 0) + 1
        self.stall_checks[name] = checks
        if checked_at is None:
            reason = 'combat_page_unverified'
            detail = '战斗标签两次无法确认健康状态'
            self.event('multi_solo_account_stalled', account, checks=checks, detail=str(exc))
        else:
            self.last_failed_at[name] = checked_at
            reason = self._stall_reason()
            detail = '两次检查未取得可操作身份，本轮不再检查'
            self.event('multi_solo_account_stalled', account, checks=checks, reason=reason, detail=str(exc))
        if checks >= 2:
            self.excluded.add(name)
            self.exclusion_reasons[name] = reason
            if reason == 'offline_prompt':
                self.disconnected.add(name)
            self.event('multi_solo_account_excluded', account, checks=checks, reason=reason, detail=detail)

    def _stall_reason(self):
        s = self.scheduler
        try:
            frame = s.capture()
        except hs.SafetyError as exc:
            if 'content surface is ambiguous: 0 visible regions' not in str(exc):
                raise
            return 'blank_or_unhealthy'
        if frame is None:
            return 'blank_or_unhealthy'
        if hs.visible(s, "offline_login_prompt.bmp", (780, 450, 1140, 660), frame, threshold=.98):
            return 'offline_prompt'
        if not s.healthy(frame):
            return 'blank_or_unhealthy'
        if (s._combat_active_visible("arena", frame) or s._combat_active_visible("survival", frame)
                or hs.visible(s, "survival_reset_confirm_yes.bmp", (701, 469, 1151, 719), frame)):
            return 'activity_occluded_identity'
        return 'identity_unverified'

    def check_combat_account(self, account, mode):
        """An original battle may hide the HUD identity; retain its bound tab."""
        context = getattr(self, 'run_context', None)
        binding = getattr(context, 'binding', None)
        if not isinstance(binding,dict) or not binding.get('resumed_original_binding'):
            return self.check_account(account)
        original_task = self.unresolved_combat_task(account)
        request = self._arena_request(account)
        owned = (original_task == mode or mode == 'arena' and isinstance(request,dict)
                 and request.get('status') in ('running','pending','limited','quota_exhausted'))
        if not owned:
            return self.check_account(account)
        try:
            self.scheduler.switch_account_for_combat(account,mode,original_task == mode)
        except hs.AccountOffline:
            self.skip_disconnected(account,mode)
            return False
        except hs.PendingError as exc:
            self.event('multi_solo_original_combat_pending',account,task=mode,detail=str(exc))
            return False
        self.event('multi_solo_original_combat_observed',account,task=mode,
                   detail='原场当前页面已按原标签绑定核对，继续原动作；未重新发起')
        return True

    def _skip_finished(self, runner, task, rec, *, audit_arena=False):
        if missing_activity_proof(task, rec):
            detail = LABELS[task] + '旧完成记录缺少凭据，保留原进度，不重复执行'
            _pending(runner, rec, detail)
            self.event('multi_solo_task_pending', runner.account, task=task, detail=detail)
        elif (task != 'grocery' and _settled(rec)
              and (not audit_arena or runner.account.name in self.arena_rewards_audited)):
            self.event('multi_solo_task_skip_done', runner.account, task=task)
        else:
            return False
        return True

    def _run_task(self, runner, task):
        s, account = self.scheduler, runner.account
        if task in getattr(self, 'blocked_tasks', {}).get(account.name, ()):
            self.event('multi_solo_task_blocked_original_pending', account, task=task,
                       detail='原任务已优先对账且仍未决，本轮不重复；继续其他已选任务')
            return
        started_at = time.monotonic()
        rec = runner.record(task)
        if self._skip_finished(runner, task, rec, audit_arena=task == 'arena'):
            return
        runner.current = task
        checkpoint(runner, rec, status='running', last_error='')
        self.event("multi_solo_task_started", account, task=task)
        with self._observe_task(runner, task, rec, started_at=started_at):
            if task == 'survival' and rec.get('followup_check_due'):
                rec['status'] = 'pending'
                self._survival_followup(runner)
                return
            if task == 'arena' and rec.get('task_completed'):
                s.recheck_arena_rewards(account)
            if task == 'daruma' and rec.get('task_completed') and not daruma_verified(rec):
                raise hs.PendingError('达摩完成标记缺少奖励归零证据，保留待处理')
            if not rec.get('task_completed') or task == 'grocery':
                if (task == 'survival' and runner.visible(
                        'survival_anchor.bmp', (201,69,601,419))
                        and s.state.action_status(account.name, 'survival_battle_step_1') == 'done'):
                    runner.formation_checked = True
                    self.event('multi_solo_survival_formation_reused', account,
                               detail='同日首场已核实，沿用已检查阵容继续断点')
                getattr(runner, task)()
            hs.require_observation(_return_verified(s, runner), f"{task}结束后未确认木叶村主界面；保留断点")
            if skip_closed_activity(runner, task, rec, home_verified=True):
                return
            rec.update(status="done", task_completed=True, home_returned=True,
                       finished_at=hs.now_iso(), last_error="")
            if task == "survival":
                rec["followup_check_due"] = not (getattr(runner, 'survival_inline_complete', False) is True)
            if task == "arena":
                self.arena_rewards_audited.add(account.name)
                rec["arena_requested_wins"] = self.arena_wins
                request = s.state.global_state.get('arena_requests', {}).get(account.name)
                if isinstance(request, dict):
                    request.update(status='done', completed_at=hs.now_iso())
                    s.state.save_global()
            runner.save()
            self.event("multi_solo_task_complete", account, task=task,
                       completed=rec.get('completed'), home_returned=True,
                       task_completed=True, followup_check_due=rec.get('followup_check_due', False))

    @contextmanager
    def _observe_task(self, runner, task, rec, *, started_at=None):
        """Keep the original account list and release only a verified tab after a failed action."""
        s, account = self.scheduler, runner.account
        followup = started_at is None
        s.navigator = runner
        original_accounts = s.accounts
        observation = s.begin_task_observation(account, task)
        try:
            yield
        except hs.AccountOffline as exc:
            _pending(runner, rec, str(exc) if followup else '中央你已掉线弹窗已确认，本轮跳过账号')
            self.skip_disconnected(account, task)
        except hs.BattleStalled as exc:
            _pending(runner, rec, str(exc))
            self.skip_stalled(account, task, exc)
        except (hs.PendingError, hs.SafetyError) as exc:
            if followup:
                _pending(runner, rec, str(exc))
                self.event('multi_solo_survival_followup_pending', account, detail=str(exc))
                self._release_after_failure(account, task, exc, '生存补跑未安全回村')
            else:
                self._task_failed(runner, task, rec, account, exc)
        finally:
            finished = followup or rec.get('status') == 'done'
            s.end_task_observation(observation, complete=finished and not rec.get('followup_check_due'))
            original_accounts[:] = [s.by_name.get(a.name, a) for a in original_accounts]
            s.accounts = original_accounts
            s.navigator = None
            if not followup:
                self.event('multi_solo_task_elapsed', account, task=task,
                           seconds=round(time.monotonic() - started_at, 3),
                           status=rec.get('status', 'unknown'))

    def _release_after_failure(self, account, task, exc, reason):
        s = self.scheduler
        if s.active == account and not s.ensure_account_main_before_release(account, task):
            raise hs.LeaseBlocked(account.name + reason) from exc

    def _task_failed(self, runner, task, rec, account, exc):
        s = self.scheduler
        if isinstance(exc, TaskUnavailable):
            _pending(runner, rec, str(exc), task_completed=False)
            if not _return_verified(s, runner, account):
                raise hs.LeaseBlocked('当前活动不可执行，关闭活动页后仍未确认本号回村') from exc
            checkpoint(runner, rec, home_returned=True)
            self.event('multi_solo_task_unavailable', account, task=task, detail=str(exc),
                       task_completed=False, home_returned=True)
            return
        _pending(runner, rec, str(exc))
        self.event("multi_solo_task_pending", account, task=task, detail=str(exc))
        mapping = s._saved_tab_mapping()
        if (task in ("arena", "survival") and isinstance(mapping, dict)
                and mapping.get(account.name) == account.tab_x
                and s._combat_active_visible(task, s.capture())):
            self._defer(account, task)
            self.event("multi_solo_combat_deferred", account, task=task,
                       detail="已核实仍在战斗，保留断点并处理其他账号")
            return
        if task == 'ranking' and rec.get('phase', 'ready') == 'ready':
            from hyol_ranking import PAGE, COUNTER, RESULT
            frame = s.capture()
            if (hs.visible(s, 'ranking_page.bmp', PAGE, frame, threshold=.95)
                    and hs.visible(s, 'ranking_counter_label.bmp', COUNTER, frame, threshold=.95)
                    and not hs.visible(s, 'ranking_power_warning.bmp', (790, 505, 1130, 560), frame, threshold=.95)
                    and not hs.visible(s, 'ranking_result_confirm.bmp', RESULT, frame, threshold=.95)):
                if s.click_template(account, 'ranking_close.bmp', (1600, 95, 1670, 160),
                                    17, 17, 'ranking_close_pending_counter',
                                    ['ranking_page.bmp', 'ranking_counter_label.bmp']):
                    s.wait_until_main(8)
        self._release_after_failure(account, task, exc, '未安全回村，不能切换下一账号')
        if task == 'survival' and hasattr(self, 'skipped_tasks'):
            # Backfill only through the original state machine; a pending
            # battle is never cleared or replaced by this scheduling hint.
            self.note_skipped(account, task)

    def _defer(self, account, task):
        self.deferred[account.name] = task
        self.deferred_at[account.name] = time.monotonic()

    def _clear_deferred(self, name):
        self.deferred.pop(name, None)
        self.deferred_at.pop(name, None)

    def probe_deferred(self, account, *, force=False):
        task = self.deferred.get(account.name)
        if not task or account.name in self.excluded:
            return False
        now = time.monotonic()
        probed = getattr(self, 'deferred_probed_at', {})
        last = probed.get(account.name, getattr(self, 'deferred_at', {}).get(account.name))
        if not force and last is not None and now - last < DEFERRED_RECHECK_SECONDS:
            self.event('multi_solo_deferred_probe_throttled', account, task=task,
                       seconds_remaining=round(DEFERRED_RECHECK_SECONDS-(now-last),2))
            return False
        self.deferred_probed_at = probed
        probed[account.name] = now
        try:
            self.scheduler.switch_account_for_combat(account, task, running=True)
            self.stall_checks[account.name] = 0
            self.event("multi_solo_deferred_healthy", account, task=task)
            return True
        except hs.AccountOffline as exc:
            self.skip_disconnected(exc.account, task)
        except (hs.PendingError, hs.SafetyError) as exc:
            self._register_stall(account, exc)
        return False


    def _run_survival_stage(self):
        return self._run_combat_stage('survival')

    def _run_ranking_stage(self):
        return self._run_combat_stage('ranking')

    def _run_arena_stage(self):
        self._run_combat_stage('arena')

    def _run_combat_stage(self, task):
        """Narrow the scheduler to verified candidates for one cooperative stage."""
        s = self.scheduler
        accounts = s.accounts
        fields = {
            'arena': ('arena_eligible_accounts', 'arena_target_mode', 'arena_victory_target', 'arena_attempt_limit'),
            'ranking': ('navigator', '_task_observation'),
            'survival': ('navigator', '_task_observation', '_combat_navigators', 'survival_inline_two_runs'),
        }
        previous = {name: getattr(s, name, None) for name in fields[task]}
        candidates, runners = [], {}
        started = time.monotonic()
        try:
            for configured in tuple(accounts):
                account = s.by_name.get(configured.name, configured)
                runner = self._combat_candidate(account, task)
                if runner is not None:
                    candidates.append(account)
                    runners[account.name] = runner
                    if task != 'arena':
                        self.event('multi_solo_task_started', account, task=task)
            if not candidates:
                reason = {'arena': '没有通过身份与在线检查的竞技场账号',
                          'ranking': '没有需要继续执行的排位赛账号',
                          'survival': '没有需要继续执行的生存演习账号'}
                self.event(f'multi_solo_{task}_no_eligible_accounts', detail=reason[task])
                return True

            s.accounts = candidates
            # Each combat slot has its own watchdog, never reuse another tab's observation.
            if task != 'arena':
                s._task_observation = None
            if task == 'ranking':
                if not self._poll_ranking(candidates):
                    return False
            else:
                self._run_interleaved(task, candidates, runners)
            if task != 'arena':
                self.event(f'multi_solo_{task}_stage_elapsed', seconds=round(time.monotonic() - started, 3),
                           accounts=[a.name for a in candidates])
            return True
        finally:
            s.accounts = accounts
            for name, value in previous.items():
                if value is not None or name in ('navigator', '_task_observation'):
                    setattr(s, name, value)
                elif hasattr(s, name):
                    delattr(s, name)
            if task == 'arena':
                self.event('multi_solo_arena_stage_elapsed', seconds=round(time.monotonic() - started, 3),
                           target_mode=self.arena_target_mode, accounts=[a.name for a in candidates])

    def _combat_blocked(self, account, task):
        name = account.name
        return (name not in self.startup_returned or name in self.manual_deferred
                or name in self.deferred or name in self.excluded or name in self.disconnected
                or task != 'arena' and task in getattr(self, 'blocked_tasks', {}).get(name, ()))

    def _combat_candidate(self, account, task):
        if task == 'arena':
            return self._arena_candidate(account)
        runner = self.runner_for(account)
        if task == 'survival':
            runner.current = task
        record = runner.record(task)
        done = (_settled(record) if task == 'survival' else
                record.get('status') == 'done' and record.get('task_completed') and record.get('home_returned')
                and ranking_verified(record))
        if done:
            self.event('multi_solo_task_skip_done', account, task=task)
            return None
        if self._combat_blocked(account, task) or (task == 'survival' and not self.check_combat_account(account, task)):
            self.note_skipped(account, task)
            return None
        if task == 'ranking':
            return runner

        s = self.scheduler
        s.navigator = runner
        frame = s.capture()
        page = runner.visible('survival_anchor.bmp', (201, 69, 601, 419), frame)
        actions = s.state.accounts.get(account.name, {}).get('actions', {})
        combat = (s._battle_hud_visible(frame)
                  or hs.visible(s, 'survival_result_confirm.bmp', (701, 519, 1151, 819), frame)
                  or hs.visible(s, 'survival_reward_result_confirm.bmp', (701, 569, 1151, 819), frame))
        if (combat or _pending_survival(actions) or page and (record.get('followup_check_due') or any(
                key.startswith('survival_battle_step_') and isinstance(row, dict)
                and row.get('status') in ('pending', 'done') for key, row in actions.items()))):
            # Never change formation on an unresolved battle or result.
            runner.formation_checked = True
        elif not runner.formation_checked:
            try:
                runner.ensure_formation_once()
            except hs.AccountOffline:
                self.skip_disconnected(account, task)
                return None
            except hs.PendingError as exc:
                _pending(runner, record, str(exc), task_completed=False, home_returned=False)
                self._defer(account, task)
                self.event('multi_solo_survival_prepare_pending', account, detail=str(exc))
                return None
        checkpoint(runner, record, status='running', last_error='')
        return runner

    def _arena_request(self, account):
        return self.scheduler.state.global_state.get('arena_requests', {}).get(account.name, {})

    def _same_arena_target(self, account):
        request = self._arena_request(account)
        return (isinstance(request, dict) and request.get('status') == 'done'
                and request.get('target_mode', 'wins') == self.arena_target_mode
                and (self.arena_target_mode == 'tickets' or request.get('requested_wins') == self.arena_wins))

    def _arena_candidate(self, account):
        s = self.scheduler
        binding = getattr(getattr(self, 'run_context', None), 'binding', None)
        if isinstance(binding, dict) and binding.get('resumed_original_binding'):
            old = self.runner_for(account).record('arena')
            if (self._same_arena_target(account) and old.get('status') == 'done' and old.get('task_completed')
                    and old.get('home_returned') and s._account_module_complete(account, 'arena')):
                self.arena_rewards_audited.add(account.name)
        if account.name in self.arena_rewards_audited:
            self.event('multi_solo_task_skip_done', account, task='arena',
                       detail='本轮已核实战令归零和奖励领取，不重复开启')
            return None
        blocked = self._combat_blocked(account, 'arena')
        if blocked or not self.check_combat_account(account, 'arena'):
            self.note_skipped(account, 'arena')
            runner = self.runner_for(account)
            record = runner.record('arena')
            if record.get('status') == 'running':
                reason = '账号本轮暂缓，未执行竞技场' if blocked else '账号身份或在线状态未确认，本轮暂缓竞技场'
                _pending(runner, record, reason, task_completed=False, home_returned=False)
            return None
        runner = self.runner_for(account)
        record = runner.record('arena')
        if not (record.get('task_completed') and self._same_arena_target(account)):
            return runner
        runner.current = 'arena'
        s.recheck_arena_rewards(account)
        frame = s.capture()
        hs.require_observation((s._arena_daily_rewards_complete(account) and at_leaf(s, frame)), '已完成竞技场请求的奖励或回村复查尚未核实；禁止重建目标')
        self.arena_rewards_audited.add(account.name)
        checkpoint(runner, record, status='done', home_returned=True, followup_check_due=False, last_error='')
        self.event('multi_solo_task_skip_done', account, task='arena', detail='持久完成请求已复查奖励及回村，不追加目标')
        return None

    def _prepare_arena(self, candidates, runners):
        s = self.scheduler
        s.arena_target_mode, s.arena_victory_target = self.arena_target_mode, self.arena_wins
        requests = []
        for account in candidates:
            runner = runners[account.name]
            runner.current = 'arena'
            checkpoint(runner, runner.record('arena'), status='running', task_completed=False,
                       home_returned=False, followup_check_due=False, last_error='')
            s.prepare_additional_arena_request(account, self.arena_wins, target_mode=self.arena_target_mode)
            request = self._arena_request(account)
            if isinstance(request, dict):
                requests.append(request)
            if getattr(s, 'arena_calendar_policy_enabled', False):
                detail = ('先逐号发起战斗，按实际战令归零结束' if self.arena_target_mode == 'tickets'
                          else f'先逐号发起战斗，每号目标新增{self.arena_wins}胜')
            else:
                detail = ('先逐号发起战斗，每账号每轮最多3场，战令目标未完成下次继续' if self.arena_target_mode == 'tickets'
                          else f'每号目标新增{self.arena_wins}胜，本轮最多3场，未完成下次继续')
            self.event('multi_solo_task_started', account, task='arena', target_mode=self.arena_target_mode,
                       requested_wins=self.arena_wins, detail=detail)
        if requests:
            s.arena_attempt_limit = max(int(req.get('attempt_limit', hs.ARENA_MAX_ATTEMPTS)) for req in requests)

    def _run_interleaved(self, task, candidates, runners):
        s = self.scheduler
        arena = task == 'arena'
        if arena:
            self._prepare_arena(candidates, runners)
            fallback = '竞技场目标、战令归零或奖励领取尚未全部核实'
        else:
            s._combat_navigators = runners
            s.survival_inline_two_runs = True
            fallback = '生存演习尚有战斗、积分、领奖或重置状态待核实'
            self.event('multi_solo_survival_interleaved_start', accounts=[a.name for a in candidates],
                       detail='每号确认开战后立即切号；战斗中确认x2；结果与积分按账号轮询')
        try:
            s.run_combat_interleaved(task)
        except hs.PendingError as exc:
            # The scheduler quarantines unresolved slots. Settle all other accounts independently.
            fallback = str(exc) or fallback
            self.event(f'multi_solo_{task}_stage_pending', detail=str(exc))

        for account in candidates:
            runner = runners[account.name]
            record = runner.record(task)
            if s._account_module_complete(account, task):
                if arena:
                    record.update(status='done', task_completed=True, home_returned=True,
                                  followup_check_due=False, finished_at=hs.now_iso(), last_error='',
                                  arena_requested_wins=self.arena_wins, arena_target_mode=self.arena_target_mode)
                    self.arena_rewards_audited.add(account.name)
                    runner.save()
                    fields = dict(target_mode=self.arena_target_mode, completed=s._arena_victory_count(account))
                else:
                    runner.survival_inline_complete = True
                    _survival_complete(s, runner, record, account)
                    self._clear_deferred(account.name)
                    fields = dict(followup_check_due=False)
                self.event('multi_solo_task_complete', account, task=task,
                           task_completed=True, home_returned=True, **fields)
                continue

            module = getattr(s.state, 'accounts', {}).get(account.name, {}).get('modules', {}).get(task, {})
            detail = module.get('detail') if isinstance(module, dict) and module.get('status') == 'pending' else ''
            detail = detail or fallback
            if arena:
                from hyol_arena_outcome import exhausted_record
                request = self._arena_request(account)
                limited = isinstance(request, dict) and request.get('status') in ('limited', 'quota_exhausted')
                record.update(status='pending', task_completed=False,
                              home_returned=limited and request.get('home_returned') is True,
                              followup_check_due=False, last_error=detail,
                              arena_requested_wins=self.arena_wins, arena_target_mode=self.arena_target_mode)
                record.update(exhausted_record(s, account) or {})
                runner.save()
                fields = dict(target_mode=self.arena_target_mode)
            else:
                _pending(runner, record, detail, task_completed=False, home_returned=False)
                self._defer(account, task)
                fields = {}
            self.event('multi_solo_task_pending', account, task=task, detail=detail, **fields)

    def _poll_ranking(self, candidates):
        """Yield immediately after a verified end-battle click, polling each account independently."""
        s = self.scheduler
        pending = {a.name: a for a in candidates}
        next_polls, wait_watches = {}, {}
        while pending:
            if s.check_pause_boundary():
                self.save_progress('paused')
                return False
            progressed = False
            for account in tuple(pending.values()):
                s.check_stop()
                if s.check_pause_boundary():
                    self.save_progress('paused')
                    return False
                now = time.monotonic()
                if now < next_polls.get(account.name, 0):
                    continue
                runner = self.runner_for(account)
                runner.current = 'ranking'
                record = runner.record('ranking')
                phase = record.get('phase', 'ready')
                attempt = record.get('completed', 0) + 1
                from hyol_ranking import ATTEMPT_ACTIONS, action_base
                base = action_base(record, attempt)
                has_pending_action = any(s.state.action_status(account.name, base + '_' + suffix) == 'pending'
                                         for suffix in ATTEMPT_ACTIONS)
                running = phase != 'ready' or has_pending_action
                s.navigator = runner
                runner.interleave_after_end = True
                persist_progress = True
                yielded = False
                try:
                    s.switch_account_for_combat(account, 'ranking', running=running)
                    checkpoint(runner, record, status='running', last_error='')
                    result = runner.ranking()
                    if result in ('yield_after_end', 'yield_waiting_result'):
                        if result == 'yield_after_end':
                            record['ranking_interleave_wait_checks'] = 0
                            wait_watches.pop(account.name, None)
                            detail = '结束战斗动作已发送，立即切换账号；结果和剩余次数延后核实'
                            event_name = 'multi_solo_ranking_end_sent_yield'
                            progressed = True
                        else:
                            checks = int(record.get('ranking_interleave_wait_checks', 0)) + 1
                            record['ranking_interleave_wait_checks'] = checks
                            observe_ranking_wait(s, account, record, wait_watches)
                            detail = '排位结果尚未稳定，已让出本轮继续处理其他账号'
                            event_name = 'multi_solo_ranking_wait_yield'
                            persist_progress = checks == 1 or checks % 5 == 0
                        record.update(status='pending', task_completed=False, home_returned=False,
                                      last_error=detail)
                        next_polls[account.name] = time.monotonic() + .4
                        if persist_progress:
                            runner.save()
                            self.event(event_name, account, detail=detail)
                        yielded = True
                    else:
                        hs.require_observation(_return_verified(s, runner), '排位次数归零后未确认木叶村主界面')
                        hs.require_observation(ranking_verified(record), '排位未正向确认剩余次数归零，不能标记完成')
                        record.pop('ranking_interleave_wait_checks', None)
                        checkpoint(runner, record, status='done', task_completed=True, home_returned=True,
                                   finished_at=hs.now_iso(), last_error='')
                        self._clear_deferred(account.name)
                        self.event('multi_solo_task_complete', account, task='ranking',
                                   task_completed=True, home_returned=True, remaining=0)
                except hs.AccountOffline as exc:
                    self.skip_disconnected(account, 'ranking')
                except hs.BattleStalled as exc:
                    _pending(runner, record, str(exc), task_completed=False, home_returned=False)
                    self.skip_stalled(account, 'ranking', exc)
                except (hs.PendingError, hs.SafetyError) as exc:
                    _pending(runner, record, str(exc), task_completed=False, home_returned=False)
                    frame = s.capture()
                    mapping = s._saved_tab_mapping()
                    custody = (getattr(s, 'active', None) == account
                               and isinstance(mapping, dict) and mapping.get(account.name) == account.tab_x
                               and s._generic_active_tab_x(frame) == account.tab_x
                               and s._combat_active_visible('ranking', frame))
                    if not custody and not s.ensure_account_main_before_release(account, 'ranking'):
                        raise hs.LeaseBlocked(f'{account.name}排位异常后无法确认安全交接') from exc
                    # Only an audited idle village can release a missing entry.
                    if custody or not self._allow_other_selected_tasks(account, str(exc)):
                        self._defer(account, 'ranking')
                    self.event('multi_solo_ranking_stage_pending', account, detail=str(exc))
                finally:
                    runner.interleave_after_end = False
                if not yielded:
                    pending.pop(account.name, None)
                    progressed = True
                if persist_progress:
                    self.save_progress('ranking')
            if not progressed:
                s.wait_interruptible(.4)
        return True

    def _survival_followup(self, runner):
        """Revisit survival after the other solo tasks, using the real page state."""
        s, account = self.scheduler, runner.account
        rec = runner.record("survival")
        if not rec.get("followup_check_due") or 'survival' in getattr(self, 'blocked_tasks', {}).get(account.name, ()):
            return
        pending_task = self.unresolved_combat_task(account)
        if (pending_task and pending_task != 'survival') or account.name in getattr(self, 'deferred', {}):
            self.event('multi_solo_survival_followup_blocked', account,
                       task=pending_task or self.deferred[account.name],
                       detail='原战斗未决，保留生存补跑断点，不进入生存页面')
            return
        with self._observe_task(runner, 'survival', rec):
            frame = s.capture()
            original_battle_visible = (s._battle_hud_visible(frame) is True or any(
                runner.visible(name, roi, frame) is True for name, roi in (
                    ('survival_result_confirm.bmp', (701,519,1151,819)),
                    ('survival_reward_result_confirm.bmp', (701,569,1151,819)))))
            if original_battle_visible:
                actions = s.state.accounts.get(account.name, {}).get('actions', {})
                hs.require_observation(_pending_survival(actions), '当前生存战斗缺少原未决凭据，不接管或重新进入活动')
                # A follow-up can be interrupted inside its second run. Resume
                # that exact battle/result before trying to open a village menu.
                runner.formation_checked = True
                s.accounts = [account]
                self.event('multi_solo_survival_original_battle_resumed', account,
                           detail='先核对原战斗和结果，不重新打开活动或切换阵容')
                s.run_combat_interleaved('survival')
                hs.require_observation(s._account_module_complete(account, 'survival'), '原生存战斗、积分或领奖仍未核实，保留补跑断点')
                if not s.main_ready(s.capture()):
                    runner.return_to_main()
                hs.require_observation(s.main_ready(s.capture()), '原生存战斗对账后未确认回村')
                runner.survival_inline_complete = True
                _survival_complete(s, runner, rec, account)
                self.event('multi_solo_survival_second_run_complete', account)
                return
            if not runner.formation_checked:
                if runner.visible("survival_anchor.bmp", (201, 69, 601, 419)):
                    runner.close_page("survival")
                runner.ensure_formation_once()
            runner.enter("survival")
            page = (201, 69, 601, 419)
            score = (751, 769, 1151, 1031)
            score_deadline = time.monotonic() + 12
            while True:
                frame = s.capture()
                points = 0 if runner.visible('survival_score_0.bmp', score, frame) else s._survival_partial_score(frame)
                partial = points in (0, 20, 80, 140, 160, 200)
                full = not partial and s._survival_full_score_visible(frame)
                if partial or full or time.monotonic() >= score_deadline:
                    break
                s.wait_interruptible(.4)
            hs.require_observation(runner.visible("survival_anchor.bmp", page, frame), "生存补跑页面未确认")
            if s.reconcile_survival_partial_reset(account, frame) is True:
                self._queue_survival_second_run(account, '原重置剩余次数1→0及部分积分已核实；不推断战斗次数')

            ledger = s.state.accounts.get(account.name, {})
            second = s.state.action_status(account.name, 'survival_second_run_started') == 'done'
            if partial:
                reset_done = s.state.action_status(account.name, 'survival_reset') == 'done'
                first = rec.get('task_completed') is True and any(
                    type(n) is int and n >= 1 for n in (rec.get('observed_complete_rounds'), rec.get('completed')))
                if points == 20 and not first:
                    # The daily runner clears task_completed when it starts round two.
                    claim = ledger.get('survival_reward_observations', {}).get('run_1')
                    archives = ledger.get('survival_round_archives', {})
                    hs.require_observation(second and reset_done and _reward_verified(claim) and any(
                        isinstance(row, dict) and isinstance(row.get('actions'), dict) and row['actions']
                        and not _pending_survival(row['actions']) for row in archives.values()),
                        '20/220可见，但生存首轮完成记录不足')
                if not second:
                    hs.require_observation(first and (points in (0, 20) or reset_done),
                                           '部分积分已识别，但首轮完成或原重置证据不足；不补记战斗')
                    self._queue_survival_second_run(account, {
                        0:'首轮完成后页面已显示0/220', 20:'首轮后页面已显示20/220，重置后的首场待续'
                    }.get(points, '原重置已核实，部分积分从原下一场续作'))
                    if points == 0:
                        self.event('multi_solo_survival_reset_observed', account)
                if points == 20:
                    self.event('multi_solo_survival_reset_observed', account, score=20)
                elif points:
                    self.event('multi_solo_survival_partial_second_run', account, score=points,
                               detail='积分只描述页面，沿用已核实动作寻找下一场，不补计次数')
            elif full:
                hs.pending_if(_pending_survival(ledger.get('actions', {})), '生存仍有未决开战或结算，禁止领奖、重置或覆盖原动作')
                remaining = s._survival_reset_remaining(frame)
                hs.pending_if(type(remaining) is not int or remaining not in (0, 1) or second and remaining,
                              '生存免费重置次数不明确或与当前轮次冲突，保留原记录')
                hs.require_observation(_reward_verified(s.claim_survival_rewards(account)), '生存最终领奖凭据尚未确认')
                hs.pending_if(s._stable_survival_reset_remaining() != remaining, '生存免费重置次数发生变化，保留原记录')
                if remaining == 0:
                    runner.close_page("survival")
                    _survival_complete(s, runner, rec, account, stamp=False)
                    self.event("multi_solo_survival_no_reset_needed", account)
                    return
                s._ensure_survival_reset(account)
                self._queue_survival_second_run(account, '生存首轮已核实重置，后置补跑')
            else:
                evidence = s.save_raw_evidence(frame, account,
                                               'survival_followup_score_unknown', 'pending')
                if not second:
                    raise hs.PendingError(f"生存积分未知且第二轮重置未核实；画面={evidence}")
                # Resume the existing second run from counters and its audited
                # attempts. Never synthesize a completed battle from this score.
                self.event('multi_solo_survival_partial_second_run', account, evidence=str(evidence))
            runner.survival()
            if not s.main_ready(s.capture()):
                runner.return_to_main()
            _survival_complete(s, runner, rec, account)
            self.event("multi_solo_survival_second_run_complete", account)

    def _queue_survival_second_run(self, account, reason):
        s = self.scheduler
        hs.archive_survival_round(s, account, self.event, reason)
        s.state.set_module(account.name, 'survival', 'new', '第二轮后置补跑')
        self.event('multi_solo_survival_second_run_queued', account, reason=reason)

    def unresolved_combat_task(self, account):
        reconcile = getattr(self.scheduler, 'reconcile_survival_finished_speed_controls', None)
        if callable(reconcile):
            reconcile(account)
        actions = self.scheduler.state.accounts.get(account.name, {}).get('actions', {})
        runner = getattr(self, 'runners', {}).get(account.name)
        records = getattr(runner, 'records', None)
        tasks = getattr(self, 'tasks', ())

        def owner(task):
            parent = records.get('training_record', {}) if isinstance(records, dict) else {}
            return ('training_record' if 'training_record' in tasks and task in parent.get('planned_tasks', ())
                    else task)

        for task in pending_action_tasks(actions, account.name, COMBAT_ROUTES):
            return owner('weekend' if task in ('daruma', 'puzzle') and task not in tasks else task)
        if isinstance(records,dict):
            for task, record in records.items():
                if (_unresolved(record, include_running=True)
                        and not self._task_waiting_on_main(account, task, record)):
                    # A pre-click recognition failure has no pending battle
                    # action, but still needs its original task resumed before
                    # the generic origin gate; otherwise every stage skips it.
                    return owner(task)
        return None

    def run_skipped_tasks(self):
        """Backfill only stages skipped for an unavailable tab, in task order."""
        s = self.scheduler
        for configured in tuple(s.accounts):
            account = s.by_name[configured.name]
            if account.name not in getattr(self, 'startup_returned', {account.name}):
                missing = self.skipped_tasks.get(account.name, [])
                if (not missing or account.name in self.excluded or account.name in self.deferred
                        or account.name in getattr(self, 'manual_deferred', set())
                        or account.name in getattr(self, 'startup_rechecked', set())):
                    continue
                if s.check_pause_boundary():
                    return False
                self.startup_rechecked.add(account.name)
                self.save_progress('startup_recheck')
                if not self._restore_origin(account, recheck=True):
                    continue
            missing = self.skipped_tasks.get(account.name, [])
            if not missing or account.name in self.excluded or account.name in self.deferred:
                continue
            if s.check_pause_boundary():
                return False
            if not self.check_account(account):
                continue
            runner = self.runner_for(account)
            for task in tuple(self.tasks):
                if task not in missing:
                    continue
                s.check_stop()
                if s.check_pause_boundary():
                    return False
                self._run_task(runner, task)
                record = runner.record(task)
                if record.get("status") == "done" and record.get("home_returned"):
                    missing.remove(task)
                if account.name in self.deferred:
                    break
            self.save_progress("skipped_backfill")
        return True

    def finish_managed_accounts(self):
        """Start managed mode last for accounts whose selected tasks settled."""
        from hyol_managed import blocking_tasks
        self.scheduler._performance_task = 'managed'
        if not getattr(self, 'managed_enabled', True):
            self.event('multi_solo_managed_disabled', detail='本轮最后进入托管未勾选')
            return True
        s = self.scheduler
        if 'escort' in self.tasks:
            expected=getattr(self,'requested_account_count',None) or len(s.accounts)
            if (len(s.accounts)!=expected or getattr(self,'initial_unavailable',set())
                    or any(self.runner_for(a).record('escort').get('active') for a in s.accounts)):
                self.event('multi_solo_managed_waiting_for_all_escort',
                    detail='部分账号押镖未决；保留其原路线，逐号为已完成全部任务的账号开启托管')
        for configured in tuple(s.accounts):
            if s.check_pause_boundary():
                return False
            account = s.by_name[configured.name]
            if (account.name not in getattr(self, 'startup_returned', {account.name})
                    or account.name in self.excluded or account.name in self.deferred):
                continue
            runner = self.runners.get(account.name)
            blockers = blocking_tasks(runner, self.tasks) if runner is not None else list(self.tasks)
            if runner is None or blockers:
                self.event('multi_solo_managed_pending', account,
                           detail='最后托管暂未执行，以下任务仍未核实结束或回村：' + '、'.join(LABELS[t] for t in blockers))
                continue
            if not self.check_account(account):
                continue
            observation=None
            try:
                s.navigator = runner
                observation = s.begin_task_observation(account, 'managed')
                runner.finish_solo_managed()
                self.event('multi_solo_managed_complete', account)
            except hs.AccountOffline as exc:
                self.skip_disconnected(exc.account, 'managed')
            except hs.BattleStalled as exc:
                rec = runner.record('managed')
                _pending(runner, rec, str(exc))
                self.skip_stalled(account, 'managed', exc)
            except (hs.PendingError, hs.SafetyError) as exc:
                rec = runner.record('managed')
                _pending(runner, rec, str(exc))
                self.event('multi_solo_managed_pending', account, detail=str(exc))
                self._release_after_failure(account, 'managed', exc, '托管状态未核实，不能切换下一账号')
            finally:
                if observation is not None:
                    s.end_task_observation(observation, complete=runner.record('managed').get('status') == 'done')
                s.navigator = None
            self.save_progress('managed')
        return True

    def _run_group_stage(self, task):
        if task == 'training_record' and getattr(self.scheduler, 'training_cooperative_enabled', False):
            from hyol_training_coordinator import run_multi
        elif task == 'escort':
            from hyol_escort import run_multi
        elif task == 'treasure':
            from hyol_treasure import run_multi
        else:
            return False
        run_multi(self)
        self.save_progress(task)
        return True

    def _run_sequential_stage(self, task):
        s = self.scheduler
        for configured in tuple(s.accounts):
            s.check_stop()
            account = s.by_name[configured.name]
            if account.name not in self.startup_returned or account.name in getattr(self, 'manual_deferred', ()):
                self.note_skipped(account, task)
            elif account.name in self.deferred:
                self.probe_deferred(account)
                self.note_skipped(account, task)
            else:
                runner = self.runner_for(account)
                if self._skip_finished(runner, task, runner.record(task)):
                    continue
                if self.check_account(account):
                    self._run_task(runner, task)
                else:
                    self.note_skipped(account, task)

    def _pause(self):
        self.save_progress('paused')
        return 2

    def run(self, *, manage_lease=True, before_prepare=None):
        if not self.tasks:
            self.event('weekend_calendar_skip', detail='无可执行任务；未识别游戏窗口')
            return 2
        s = self.scheduler
        lease = hs.ForegroundRuntimeLease()
        if manage_lease and not lease.acquire():
            raise hs.PendingError("已有脚本占用游戏窗口")
        outcome = 'interrupted'
        from hyol_performance import PerformanceMeter
        meter = None
        try:
            meter = PerformanceMeter(s)
            self.event('multi_solo_run_started', tasks=list(self.tasks), managed_enabled=getattr(self, 'managed_enabled', True),
                       requested_account_count=getattr(self, 'requested_account_count', None))
            if getattr(self, 'calendar_plan', {}).get('calendar_skipped'):
                self.event('solo_calendar_filtered', **self.calendar_plan,
                           detail='执行日非周末，跳过达摩和周末活动；原请求及旧断点保留')
            context = getattr(self, 'run_context', None)
            if context and manage_lease:
                context.begin()
            s.start_f12_monitor()
            s.bind_window(wait=True, timeout_seconds=60)
            if context and context.binding is not None:
                context.adopt_solo(s)
                self._select_accounts(context.binding['centers'], context.binding['unavailable'])
                if context.binding.get('resumed_original_binding'):
                    self.startup_returned=set(context.binding.get('training_prepared_accounts',())) & set(s.by_name)
                self.event('multi_solo_accounts_bound',online=list(s.by_name),reused=True)
            else:
                if not getattr(self, 'automatic_accounts', False):
                    self.discover_tabs()
                self.bind_accounts()
            if before_prepare is not None:
                before_prepare(self)
                s.check_stop()
            if not s.accounts:
                self.event('multi_solo_no_accounts',detail='本轮没有可执行的账号；请查看账号或队伍原因')
                self.save_progress('no_accounts')
                outcome = 'pending'
                return 2
            self.save_progress("bound")
            if not self.prepare_account_origins():
                return self._pause()
            if getattr(s,'daily_observation_enabled',False) is True:
                from hyol_daily_observation import before_tasks
                for account in tuple(s.accounts):
                    if account.name not in self.startup_returned:continue
                    s.switch_account(account)
                    before_tasks(self.runner_for(account))
            for task in self.tasks:
                if s.check_pause_boundary():
                    return self._pause()
                stage_started = time.monotonic()
                s._performance_task = task
                self.event("multi_solo_stage_started", task=task)
                if self._run_group_stage(task):
                    self.event('multi_solo_stage_finished', task=task,
                               seconds=round(time.monotonic() - stage_started, 3))
                    continue
                if task == 'arena':
                    self._run_arena_stage()
                elif task in ('survival', 'ranking'):
                    stage = self._run_survival_stage if task == 'survival' else self._run_ranking_stage
                    if not stage():
                        return self._pause()
                else:
                    self._run_sequential_stage(task)
                self.event("multi_solo_stage_finished", task=task,
                           excluded=sorted(self.excluded), disconnected=sorted(self.disconnected),
                           seconds=round(time.monotonic() - stage_started, 3))
                self.save_progress(task)
            for name, task in tuple(self.deferred.items()):
                if name in getattr(self, 'manual_deferred', set()):
                    self.event('multi_solo_deferred_until_next_run', s.by_name[name], task=task)
                    continue
                if s.check_pause_boundary():
                    return self._pause()
                account = s.by_name[name]
                if name not in self.startup_returned:
                    continue
                if name not in self.excluded:
                    recent = time.monotonic() - getattr(self, 'deferred_at', {}).get(name, 0) < 60
                    if recent:
                        self.event('multi_solo_deferred_waiting', account, task=task,
                                   detail='刚观察到匹配、加载或战斗；本轮不立即重复进入')
                    # An informational probe may be throttled and leave a
                    # different tab active. A real resume must acquire this
                    # exact account again immediately before task execution.
                    acquired = not recent and self.probe_deferred(account,force=True)
                    if name not in self.excluded and acquired:
                        self._run_task(self.runner_for(account), task)
                        if self.runner_for(account).record(task).get("status") == "done":
                            self._clear_deferred(name)
                self.save_progress("deferred_recheck")
            if not self.run_skipped_tasks():
                return self._pause()
            if "survival" in self.tasks:
                for configured in tuple(s.accounts):
                    if s.check_pause_boundary():
                        return self._pause()
                    account = s.by_name[configured.name]
                    if account.name not in self.startup_returned:
                        continue
                    runner = self.runners.get(account.name)
                    if runner and runner.record("survival").get("followup_check_due") and self.check_account(account):
                        self._survival_followup(runner)
                self.save_progress("survival_followup")
            if getattr(s,'daily_observation_enabled',False) is True:
                from hyol_daily_observation import scan
                for account in tuple(s.accounts):
                    runner=self.runners.get(account.name)
                    if not runner or account.name in self.deferred or account.name in self.disconnected:continue
                    changed = [task for task in self.tasks if _needs_observation(runner.record(task))]
                    if not changed:continue
                    s.switch_account(account)
                    try:scan(runner,changed,force=True)
                    except hs.PendingError as exc:self.event('daily_inspection_unavailable',account,detail=str(exc))
            if not self.finish_managed_accounts():
                return self._pause()
            result = 0 if not self.excluded and not self.startup_pending and all(
                request_task_complete(task, runner.record(task), final=True)
                for runner in map(self.runner_for, s.accounts) for task in self.tasks
            ) and (not getattr(self, 'managed_enabled', False) or all(
                managed_verified(self.runner_for(account).record('managed'))
                for account in s.accounts
            )) else 2
            outcome = 'complete' if result == 0 else 'pending'
            return result
        except BaseException as exc:
            self.event('multi_solo_run_error', detail=str(exc), error_type=type(exc).__name__)
            raise
        finally:
            try:
                self.event('multi_solo_run_end', outcome=outcome)
            finally:
                try:
                    finish_run_meter(self, meter, 'multi_solo_performance',
                                     'seconds为嵌套总时长；仅exclusive_seconds可相加')
                finally:
                    s.stop.set()
                    if manage_lease:
                        lease.release()


def main():
    parser = argparse.ArgumentParser(description="共享窗口多账号单人日常")
    parser.add_argument("--tasks", nargs="+", choices=SOLO_OPTIONS,
                        default=list(DEFAULT_SOLO_OPTIONS))
    parser.add_argument("--arena-wins", type=int, default=5,
                        help="仅在 --arena-target-mode wins 时生效")
    parser.add_argument("--arena-target-mode", choices=("tickets", "wins"), default="tickets",
                        help="默认耗尽战令；wins 表示按指定新增胜场数停止")
    parser.add_argument("--account-count", type=int, default=None,
                        help="本轮要识别的账号数量；候选账号取配置TabAccountNames前N个")
    parser.add_argument("--formation", choices=("keep", "main", "fast"), default="keep")
    parser.add_argument("--config", type=Path, default=hs.ROOT / "HYOL_Daily.ini")
    args = parser.parse_args()
    runner = MultiSoloRunner(args.tasks, config_path=args.config,
                             account_count=args.account_count,
                             arena_wins=args.arena_wins, arena_target_mode=args.arena_target_mode,
                             formation=args.formation,
                             event_sink=lambda event: print(json.dumps(event, ensure_ascii=False), flush=True)
                             if str(event.get("event", "")).startswith("multi_solo_") else None)
    try:
        result = runner.run()
        print(json.dumps({"result": result, "progress": str(hs.STATE_DIR / "multi_solo_latest.json")},
                         ensure_ascii=False), flush=True)
        return result
    except (hs.PendingError, hs.SafetyError, hs.LeaseBlocked) as exc:
        print(json.dumps({"result": 2, "detail": str(exc)}, ensure_ascii=False), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
