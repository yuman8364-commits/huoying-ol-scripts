"""Adapters for one unified desktop worker; existing runners own game leases."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
import threading
import traceback

import hyol_scheduler as hs
from hyol_errors import invalid_if
from hyol_grocery import validate_items
from hyol_bond_goals import validate_options, validate_pairs
from hyol_arena_3v3 import TASK as ARENA_3V3, validate_trio, normalize_tasks
from hyol_storage import read_record
from hyol_daily_tasks import DailyRunner, DEFAULT_SOLO_OPTIONS, SOLO_OPTIONS
from hyol_daily_common import configure_scheduler, copy_solo_options, prohibit_purchase, solo_options
from hyol_multi_solo import MultiSoloRunner, request_task_complete
from hyol_current_team import CURRENT_TEAM_TASKS
from hyol_team_pipeline import TeamPipelineRunner, SUPPORTED_TEAM_TASKS as PIPELINE_TEAM_TASKS, detect_leaders
from hyol_team_controls import managed_verified as _managed_verified
from hyol_team_six import TeamRunner, TeamSelection, DEFAULT_TASKS
from hyol_bond import BondRunner, BOND_ACCOUNT, MAX_BATTLES, target_reached
from hyol_diagnostics import manual_pause_status, mark_manual_pause, run_id
from tools.preflight_live import run as preflight_live

from hyol_version import VERSION, RELEASE_DATE

EDITION = '兼容版'
BASELINE_VERSION = '2026.10.25.4-opencv'
# The YOLO fast edition is the same source with a vision-profile package; the
# packaged client INI carries ClientEdition=YOLO极速版 so the UI can display
# the edition without a diverging source tree.  Recognition logic never
# branches on the display edition.
try:
    from hyol_app_paths import read_client_edition as _read_client_edition
    EDITION = _read_client_edition(hs.ROOT) or EDITION
except Exception:
    pass
MODES = ('solo', 'multi', 'team', 'team_then_multi', 'arena', 'bond', 'weekend', 'treasure', 'puzzle', 'training_record', 'anniversary')
INDEPENDENT_MODES = ('arena', 'bond', 'weekend', 'treasure', 'puzzle', 'training_record')

_TEAM_OPTIONS = frozenset(CURRENT_TEAM_TASKS)
CURRENT_TASKS = _TEAM_OPTIONS.union(SOLO_OPTIONS)


def _validate_tasks(tasks, allowed, error, *, allow_empty=False):
    invalid_if((not tasks and not allow_empty) or len(set(tasks)) != len(tasks), error)
    for task in tasks:
        if task not in allowed:
            raise ValueError(error)


def _current_team(request):
    return request.mode == 'solo' and not _TEAM_OPTIONS.isdisjoint(request.tasks)


@dataclass(frozen=True)
class RunRequest:
    mode: str = 'solo'
    tasks: tuple[str, ...] = DEFAULT_SOLO_OPTIONS
    account_count: int = 6
    arena_wins: int = 5
    formation: str = 'keep'
    leader: int = 1
    leaders: tuple[int, ...] = ()
    members: tuple[int, ...] = (2, 3)
    friend_shortcut: bool = False
    team_tasks: tuple[str, ...] = DEFAULT_TASKS
    preformed_duos: bool = False
    preformed_pairs: tuple[tuple[int, int], ...] = ()
    preformed_trio: tuple[int, ...] = ()
    bond_count: int = 5
    bond_stop_mode: str = 'battles'
    bond_target_mode: str = 'battles'
    bond_kill_target: int = 160
    bond_score_target: int = 100
    bond_team_goals: tuple[tuple[int, str, int], ...] = ()
    new_bond_round: bool = False
    final_managed: bool = True
    arena_target_mode: str = 'tickets'
    escort_remaining: int = 0
    escort_prior_settled: bool = False
    team_control: str = 'all_members'
    training_arena_stop_policy: str = 'auto'
    arena_second_skill: bool = False
    grocery_items: tuple[str, ...] = ()

    def __post_init__(self):
        if type(self.friend_shortcut) is not bool or type(self.bond_count) is not int:
            raise ValueError('好友快捷方式须为开关，羁绊次数须为整数')
        if (type(self.account_count) is not int or not 1 <= self.account_count <= 6
                or type(self.arena_wins) is not int or not 1 <= self.arena_wins <= hs.ARENA_MAX_ATTEMPTS):
            raise ValueError('账号数量须为1～6，竞技场辅助胜场数须为1～10')
        invalid_if(type(self.arena_second_skill) is not bool, '竞技场第二技能须为开关')
        if type(self.grocery_items) is not tuple or self.grocery_items:
            object.__setattr__(self, 'grocery_items', validate_items(self.grocery_items))
        invalid_if('grocery' in self.tasks and not self.grocery_items, '请在杂货屋二级设置中选择至少一种商品')
        invalid_if(self.team_control not in ('all_members', 'current_account'), '组队活动控制范围无效')
        invalid_if(self.training_arena_stop_policy not in ('auto', 'final_goal', 'tickets'), '修行录竞技场结束条件无效')

        mode = self.mode
        pipeline = mode == 'team_then_multi'
        current_team = _current_team(self)
        if current_team:
            object.__setattr__(self, 'team_control', 'current_account')
            object.__setattr__(self, 'account_count', 1)
            object.__setattr__(self, 'tasks', normalize_tasks(self.tasks))
            if 'bond' in self.tasks or ARENA_3V3 in self.tasks:
                object.__setattr__(self, 'final_managed', False)
        elif self.team_control == 'current_account' and mode != 'solo':
            raise ValueError('仅当前账号的组队活动请在单人入口执行')
        if ARENA_3V3 in self.team_tasks and pipeline:
            trio = validate_trio(self.preformed_trio)
            invalid_if(self.preformed_duos or self.preformed_pairs or 'bond' in self.team_tasks, '三人3v3不能与二人羁绊或二人队设置混用')
            object.__setattr__(self, 'preformed_trio', trio)
            object.__setattr__(self, 'leaders', (trio[0],))
            object.__setattr__(self, 'team_tasks', normalize_tasks(self.team_tasks))
            object.__setattr__(self, 'formation', 'keep')
        elif self.preformed_trio:
            raise ValueError('三人队标签仅用于已有队伍的竞技场3v3')

        validate_options(self.bond_target_mode, self.bond_kill_target, self.bond_score_target, self.bond_team_goals)
        validate_pairs(self.preformed_pairs, self.leaders)
        invalid_if(self.preformed_pairs and (not self.preformed_duos or not pipeline), '指定配对仅用于已有二人队')
        if ((self.bond_target_mode != 'battles' or self.bond_team_goals) and not pipeline
                and not (current_team and 'bond' in self.tasks and not self.bond_team_goals)):
            raise ValueError('击杀数和掉分目标请在已有队伍的二人羁绊中设置')
        invalid_if(self.leaders and any(row[0] not in self.leaders for row in self.bond_team_goals), '羁绊单队目标须对应本轮选择的队长标签')
        invalid_if(mode not in MODES, '请选择有效任务类型')
        if mode == 'anniversary':
            object.__setattr__(self, 'tasks', ('anniversary',))
            object.__setattr__(self, 'final_managed', False)
            object.__setattr__(self, 'formation', 'keep')
        if self.bond_stop_mode not in ('endless', 'battles', 'wins') or mode != 'bond' and self.bond_stop_mode != 'battles':
            raise ValueError('独立羁绊目标须为一直打、打5次或5场胜利')
        if mode in INDEPENDENT_MODES:
            object.__setattr__(self, 'account_count', 1)
        invalid_if(self.arena_target_mode not in ('tickets', 'wins'), '竞技场结束条件须为战令归零或指定胜场')
        invalid_if(self.formation not in ('keep', 'main', 'fast') or not 1 <= self.bond_count <= MAX_BATTLES, '阵容或羁绊次数无效')
        invalid_if(not isinstance(self.final_managed, bool) or not isinstance(self.new_bond_round, bool), '最后托管选项必须为开启或关闭')
        invalid_if(type(self.preformed_duos) is not bool or self.preformed_duos and not pipeline, '已组好的二人队仅用于已有队伍模式')
        invalid_if(type(self.escort_remaining) is not int or self.escort_remaining not in (0,1,2), '押镖剩余续做次数须为1或2')
        invalid_if(type(self.escort_prior_settled) is not bool, '此前押镖交付确认必须为布尔值')
        if self.escort_remaining and (mode != 'solo' or self.tasks != ('escort',)
                or self.final_managed or not self.escort_prior_settled):
            raise ValueError('剩余押镖续做须仅选择当前账号押镖，确认此前已交付并关闭最后托管')
        invalid_if(not self.escort_remaining and self.escort_prior_settled, '未选择剩余押镖续做时不能使用交付确认')

        if mode in ('solo', 'multi', 'team_then_multi'):
            allowed = CURRENT_TASKS if mode == 'solo' else SOLO_OPTIONS
            _validate_tasks(self.tasks, allowed, '请至少选择一项有效的日常任务', allow_empty=pipeline)
        if mode == 'team':
            _team_selection(self)
        if pipeline:
            if self.preformed_duos and not self.preformed_pairs and any(slot not in (1,3,5) for slot in self.leaders):
                raise ValueError('已组好二人队按标签1+2、3+4、5+6执行，队长须为1、3、5')
            if (len(self.leaders) > 6 or len(set(self.leaders)) != len(self.leaders)
                    or any(type(slot) is not int or not 1 <= slot <= 6 for slot in self.leaders)):
                raise ValueError('队长标签须互不重复；留空可自动识别')
            _validate_tasks(self.team_tasks, PIPELINE_TEAM_TASKS, '已有队伍衔接请勾选副本、通缉、强者或二人羁绊')


def _team_selection(request):
    return TeamSelection(request.leader, () if request.friend_shortcut else request.members,
                         request.friend_shortcut, request.team_tasks)


def _window_ready(check):
    return (check.get('status') == 'ready' and check.get('healthy') is True
            and check.get('content_clicks') == 0)


def shared_directory(root):
    from hyol_accounts import state_directory
    return state_directory(hs.read_config(Path(root)/'HYOL_Daily.ini'), root)


def _battle_count(n):
    return isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= MAX_BATTLES


def validated_bond_finish(record):
    """A saved completed battle request must never fall through to fresh battles."""
    if not record:
        return None
    original = record.get('request')
    hs.pending_if(record.get('status') not in ('pending', 'done') or not isinstance(original, dict),
                  '羁绊收尾断点无法核验，不重复战斗')
    requested, completed = original.get('requested'), original.get('completed')
    hs.pending_if(original.get('status') != 'done' or original.get('phase') != 'ready'
                  or not isinstance(original.get('run_id'), str) or not original['run_id'].strip()
                  or not _battle_count(requested) or not _battle_count(completed) or completed != requested,
                  '羁绊原战斗结果或目标次数无法核验，不重复战斗')
    owner = record.get('owner')
    hs.pending_if(not isinstance(owner, str) or not owner.strip() or original.get('owner') != owner,
                  '羁绊原轮次未绑定同一实名账号，不重复战斗或收尾')
    hs.pending_if(record['status'] == 'done' and not record.get('evidence'), '羁绊收尾记录缺少已确认凭据，保留原票据，不重复战斗')
    return original


def bond_requested_count(root, requested):
    origins = bond_legacy_paths(root)
    for path in origins:
        saved = read_record(path)
        if saved.get('status') not in ('running', 'game_timeout'):
            continue
        if path != origins[0] and path.resolve() != origins[0].resolve():
            raise hs.PendingError('另一个入口有未关联的原羁绊断点，先核实原账号与结果，不开始新战斗：'+str(path))
        requested = saved.get('requested')
        hs.require_observation(_battle_count(requested), '原羁绊目标次数无法核验，不覆盖原请求')
    return requested


def bond_legacy_paths(root):
    root = Path(root)
    paths = [root/'bond_client_state.json', shared_directory(root).parent/'bond_client_state.json']
    if root.name == '火影OL完整客户端':
        paths.append(root.parent/'火影OL羁绊/bond_client_state.json')
    return tuple(dict.fromkeys(paths))


def preserve_activity_notices(request):
    # Escort targets do not use the friend controls covered by optional cards.
    return request.preformed_duos or (request.mode in ('solo','multi') and request.tasks==('escort',))


def make_runner(request, event_sink, root=hs.ROOT, *, run_context=None):
    from contextlib import nullcontext
    if request.mode == 'bond':
        run_context = None  # Independent rounds own a separate journal.
    elif run_context is None:
        from hyol_run_context import RunContext
        run_context = RunContext.create(root)
    with run_context.activate() if run_context else nullcontext():
        return _make_runner(request,event_sink,root,run_context)


def _desktop_options(request, context, *, create=True):
    directory = getattr(context, 'directory', None)
    if not isinstance(directory, Path):
        return
    path = directory / 'desktop_options.json'
    options = solo_options(request)
    previous = read_record(path, missing=None)
    if previous is None:
        if create:
            hs.atomic_json(path, options)
        return
    # Older option files omit this field. Only a checked run cursor can
    # supply a non-default policy for them.
    previous.setdefault('training_arena_stop_policy', getattr(context, 'resumed_arena_policy', 'auto'))
    hs.pending_if(hs.checkpoint_bytes(previous) != hs.checkpoint_bytes(options),
                  '原运行的竞技场策略、第二技能或杂货屋设置不同，请沿用原设置接续')


def _make_runner(request, event_sink, root, run_context):
    """Construct an existing runner, not its GUI and not another worker."""
    root = Path(root)
    _desktop_options(request, run_context)
    common = dict(formation=request.formation, managed_enabled=request.final_managed, event_sink=event_sink)
    daily = dict(common, arena_wins=request.arena_wins, arena_target_mode=request.arena_target_mode)
    if request.mode == 'team_then_multi':
        original = getattr(run_context, 'pipeline_original_request_key', None)
        solo_tasks = tuple(original['tasks']) if isinstance(original, dict) else request.tasks
        runner = TeamPipelineRunner(request.leaders, request.team_tasks, solo_tasks,
                                    **daily, root=root, run_context=run_context, bond_count=request.bond_count,
                                    preformed_duos=request.preformed_duos,
                                    preformed_pairs=request.preformed_pairs,
                                    preformed_trio=request.preformed_trio,
                                    bond_target_mode=request.bond_target_mode, bond_kill_target=request.bond_kill_target,
                                    bond_score_target=request.bond_score_target, bond_team_goals=request.bond_team_goals)
    elif request.mode in ('multi','anniversary'):
        runner = MultiSoloRunner(request.tasks, config_path=root/'HYOL_Daily.ini',
                                 account_count=request.account_count, run_context=run_context, **daily)
    elif request.mode == 'team':
        runner = TeamRunner(_team_selection(request), **common)
    elif request.mode == 'bond':
        runner = BondRunner(request.bond_count, event_sink=event_sink,
                            config_path=root/'HYOL_Daily.ini', require_identity=True,
                            legacy_state_paths=bond_legacy_paths(root), new_round=request.new_bond_round,
                            keep_ready=True, stop_mode=request.bond_stop_mode)
    else:
        tasks = request.tasks if request.mode == 'solo' else (request.mode,)
        from hyol_current_team import CurrentAccountRunner
        runner_class = CurrentAccountRunner if _current_team(request) else DailyRunner
        runner = runner_class('all', selected_tasks=tasks, config_path=root/'DAILY_Client.ini',
                              generic_current_window=True, **daily)
        if isinstance(runner, CurrentAccountRunner):
            runner.desktop_request = request
        if request.mode == 'solo' and request.escort_remaining:
            runner.escort_remaining_only = request.escort_remaining
            runner.escort_prior_settled = request.escort_prior_settled
    copy_solo_options(request, runner)
    configure_scheduler(runner.scheduler, runner)
    if request.mode in INDEPENDENT_MODES:
        runner.scheduler.config['CurrentWindowOnly'] = '1'
    if preserve_activity_notices(request):
        runner.scheduler.config['PreserveActivityNotices']='1'
    return runner


def _account_verified(request, runner, tasks):
    records = runner.records
    for task in tasks:
        row = records.get(task, {})
        current = task in _TEAM_OPTIONS and request.team_control == 'current_account'
        verified = runner.current_task_complete(task, row) if current else request_task_complete(task, row, final=True)
        if not verified:
            return False
    return not request.final_managed or _managed_verified(records.get('managed', {}))


def completion_verified(request, runner, result):
    """Check the original selection. Rebuilding requests loses per-task options."""
    if type(result) is not int or result != 0:
        return False
    if request.escort_remaining:
        from hyol_escort import remaining_verified
        return remaining_verified(runner.records.get('escort_remaining', {}), request.escort_remaining)
    if request.mode == 'team_then_multi':
        return runner.completed()
    if request.mode in ('solo', 'arena', 'weekend', 'treasure', 'puzzle', 'training_record'):
        return _account_verified(request, runner, request.tasks if request.mode == 'solo' else (request.mode,))
    if request.mode in ('multi', 'anniversary'):
        accounts = runner.scheduler.accounts
        if (runner.excluded or runner.startup_pending or len(accounts) != request.account_count
                or len({account.name for account in accounts}) != len(accounts)):
            return False
        return all((local := runner.runners.get(account.name)) is not None
                   and _account_verified(request, local, request.tasks) for account in accounts)
    if request.mode == 'team':
        if runner.team is None or not runner._selected_tasks_complete(runner.team):
            return False
        record = runner._run_record(runner.team)
        return (record.get('phase') == 'done'
                and record.get('source_day') == runner.scheduler.state.day
                and record.get('managed_enabled', True) == request.final_managed
                and runner._dissolve_complete(record.get('dissolve', {}), runner.team.members)
                and (not request.final_managed or all(_managed_verified(record.get('managed', {}).get(name, {}))
                                                      for name in runner.team.members)))
    return False  # Bond needs the separately verified navigation/managed gate.


class RuntimeController:
    def __init__(self, event_sink, root=hs.ROOT):
        self.root = Path(root)
        self.sink = event_sink
        self.worker = None
        self.scheduler = None
        self.runner = None
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.identifier = ''
        self.run_context = None

    @property
    def busy(self):
        return self.worker is not None and self.worker.is_alive()

    def emit(self, event, **fields):
        # Observer exceptions must never break the worker's finally chain;
        # same swallow policy as Scheduler.event.
        try:
            self.sink({'event': event, 'run_id': self.identifier, **fields})
        except Exception:
            pass

    def _launch(self, operation, target):
        with self.lock:
            if self.busy:
                return False
            self.cancel.clear()
            self.identifier = run_id()
            self.worker = threading.Thread(target=target, name='HYOL-Unified-'+operation, daemon=False)
            self.worker.start()
            return True

    def start(self, request):
        return self._launch('run', lambda: self._run(request))

    def check_window(self, scope=None):
        from hyol_preparation import validate_scope
        scope = validate_scope(scope)
        return self._launch('check', lambda: self._check(scope))

    def detect_team_leaders(self):
        return self._launch('leaders',self._detect_leaders)

    def _detect_leaders(self):
        try:
            self._not_cancelled(check_pause=True)
            check = preflight_live()
            hs.require_observation(_window_ready(check), '队长识别前只读窗口预检未通过')
            self._not_cancelled(check_pause=True)
            result = detect_leaders(event_sink=self.sink,stop_event=self.cancel)
            self._not_cancelled(check_pause=True)
            self.emit('unified_leaders_detected',check=result)
        except KeyboardInterrupt:
            mark_manual_pause(self.root,self.identifier,'队长识别被用户停止')
            self.emit('unified_status',detail='识别已停止，原选择和断点保留。')
        except Exception as exc:
            self.emit('unified_status',detail='队长识别待处理：'+str(exc))
        finally:
            self.emit('unified_idle')


    def stop(self):
        if not self.busy:
            return False
        self.cancel.set()
        if self.run_context is not None:
            self.run_context.interrupted = True
            self.run_context.stop.set()
        if self.scheduler is not None:
            self.scheduler.stop.set()
        mark_manual_pause(self.root, self.identifier, '用户点击统一客户端停止')
        self.emit('unified_stop_requested', detail='正在结束本轮运行。')
        return True

    def _not_cancelled(self, *, check_pause=False):
        if self.cancel.is_set() or (self.run_context is not None and self.run_context.interrupted):
            raise KeyboardInterrupt('用户停止')
        if check_pause and manual_pause_status(self.root)['paused']:
            raise KeyboardInterrupt('人工暂停仍在，停止交接并保留断点')

    def _check(self, scope=None):
        try:
            self._not_cancelled()
            from hyol_preparation import validate_scope
            check = preflight_live(prepare_scope=validate_scope(scope),stop_event=self.cancel,
                                   event_sink=self.sink,on_scheduler=lambda s:setattr(self,'scheduler',s))
            self._not_cancelled()
            self.emit('unified_window_check', check=check)
        except BaseException as exc:
            self.emit('unified_error', detail=str(exc))
        finally:
            self.emit('unified_idle')


    def _finish_bond(self, runner, *, managed_enabled=True):
        """A new lease after the battle runner releases; no nested lease or blind exit."""
        request = runner.request
        actions = runner.scheduler.state.accounts[getattr(runner, 'account', BOND_ACCOUNT).name].get('actions', {})
        hs.pending_if(request.get('status') != 'done' or request.get('completed', 0) < request.get('requested', 1)
                      or any(row.get('status') == 'pending' for row in actions.values()),
                      '羁绊战斗结果或原动作未全部确认，不能收尾托管')
        self._not_cancelled(check_pause=True)
        owner = getattr(runner, '_unified_owner', '')
        hs.require_observation(owner, '原羁绊账号未唯一确认；战斗已完成，回村和托管保留待处理，不重开战斗')
        config = hs.read_config(self.root/'DAILY_Client.ini')
        config['AutoForeground'] = '0'
        scheduler = hs.Scheduler(config, 'unified_bond_finish', False, False, event_sink=self.sink)
        self.scheduler = scheduler
        prohibit_purchase(scheduler)
        lease = hs.ForegroundRuntimeLease()
        owned = False
        try:
            hs.pending_if(manual_pause_status(self.root)['paused'], 'F12暂停仍在，羁绊收尾保留待处理')
            owned = lease.acquire()
            hs.require_observation(owned, '窗口仍被占用，羁绊收尾保留待处理')
            self._not_cancelled(check_pause=True)
            scheduler.start_f12_monitor()
            scheduler.bind_window(wait=True, timeout_seconds=15)
            account = scheduler.bind_generic_current_window(require_game_context=False)
            hs.pending_if(account.name != owner, '当前账号与原羁绊结果身份不同，保留原收尾；不点击回村或托管')
            source = read_record(shared_directory(self.root)/'bond'/(hs.slug(owner)+'.json'))
            hs.pending_if(source.get('owner') != owner or source.get('status') != 'done'
                          or source.get('phase') != 'ready'
                          or any(source.get(k) != request.get(k) for k in ('run_id', 'requested', 'completed')),
                          '羁绊收尾与共享原轮次不一致，保留断点，不重复回村或托管')
            from hyol_navigation import return_to_leaf
            # An already completed managed finish is observed in place. Leaving
            # it only to start it again would change a completed request.
            if not managed_enabled or scheduler.managed_active_score() < .70:
                return_to_leaf(scheduler, account)
            self._not_cancelled(check_pause=True)
            if managed_enabled:
                scheduler.run_managed_gate(account)
            evidence = scheduler.save_raw_evidence(scheduler.capture(), account,
                                                  'unified_bond_managed' if managed_enabled else 'unified_bond_home',
                                                  'verified')
            self.emit('unified_final_managed' if managed_enabled else 'unified_home_verified',
                      account=account.name, evidence=str(evidence),
                      detail='羁绊回木叶及最后托管已确认' if managed_enabled else '羁绊回木叶已确认')
            return str(evidence)
        finally:
            scheduler.stop.set()
            if owned:
                lease.release()

    def _run(self, request):
        try:
            self._run_once(request)
        finally:
            self._release_run_resources()
            self.emit('unified_idle')

    def _run_once(self, request):
        if not self.identifier:
            self.identifier = run_id()
        code, complete, detail = 2, False, ''
        bond_kept_ready = False
        exception_type, exception_traceback = '', ''
        self.runner = None
        evidence = ''
        lease = hs.ForegroundRuntimeLease()
        context = None
        pipeline = request.mode == 'team_then_multi'
        bond = request.mode == 'bond'
        try:
            self._not_cancelled()
            hs.require_observation(lease.acquire(), '已有脚本占用游戏窗口')
            from hyol_run_context import RunContext
            from hyol_training_resume import is_training, read_candidate, save_cursor, restore_binding, verify_resume_window
            from hyol_training_policy import local_day
            training = is_training(request)
            prior_arena = candidate = None
            if pipeline:
                from hyol_team_resume import read_candidate, save_cursor
                candidate = read_candidate(shared_directory(self.root), request, execution_day=local_day())
                if candidate and candidate.get('observe_new_scope'):
                    prior_arena, candidate = candidate, None
            elif training:
                candidate = read_candidate(shared_directory(self.root), request)
            if candidate:self.identifier=candidate['run_id']
            run = RunContext.create(self.root,identifier=self.identifier,
                execution_day=candidate['execution_day'] if candidate else local_day() if training or pipeline else None,
                session_token=candidate['session_token'] if candidate else '')
            if candidate:
                run.resumed_arena_policy = candidate['request_key'].get('training_arena_stop_policy', 'auto')
                _desktop_options(request, run, create=False)
            self.run_context = context = run
            current_account = request.mode == 'solo' and request.team_control == 'current_account'
            if current_account:
                context.current_team_request = request
            if pipeline:
                context.pipeline_request = request
                context.pipeline_resume = bool(candidate)
                if prior_arena:context.pipeline_previous_arena_scope=prior_arena
                if candidate:
                    context.pipeline_original_request_key = candidate['request_key']
                    context.pipeline_deferred_tasks = tuple(candidate.get('deferred_tasks', ()))
            context.preserve_activity_notices = preserve_activity_notices(request)
            context.begin()
            if training:save_cursor(context,request,status='preparing',resumable=True)
            self.emit('unified_run_started',state_directory=str(context.directory))
            self.emit('unified_status', detail='检查当前羁绊准备页……' if bond else
                      '检查所选三人队；已在3v3时保留活动页面……' if request.preformed_trio else
                      '检查所选账号并自动回木叶村……')
            with context.activate():
                from hyol_preparation import scope_for_request
                restored = candidate and restore_binding(context, candidate)
                if pipeline and candidate:
                    hs.require_observation(restored, '已有队伍原身份绑定缺失，保留原场，不重新准备或开战')
                    # Original preparation verified home, not the resumed battle.
                    context.binding['prepared_leaf_verified'] = True
                if restored:
                    check=verify_resume_window(self.root,context,self.sink,lambda s:setattr(self,'scheduler',s))
                else:
                    preserve = bond or current_account and ('bond' in request.tasks or ARENA_3V3 in request.tasks)
                    check = preflight_live(prepare_scope=scope_for_request(request), stop_event=context.stop,
                                           event_sink=self.sink, on_scheduler=lambda s:setattr(self,'scheduler',s),
                                           preserve_bond=preserve)
                if training and context.binding and check.get('preparation'):
                    context.binding['training_prepared_accounts']=[row['account'] for row in check.get('accounts',())
                                                                  if row.get('leaf_verified') and row.get('account')]
                if training:save_cursor(context,request,status='running',resumable=True)
                if check.get('preparation') is True:
                    self.emit('unified_preparation_result',check=check)
                    self._not_cancelled(check_pause=True)
                    if check.get('status') == 'stopped':
                        raise KeyboardInterrupt('准备检查已停止')
                    if check.get('status') not in ('ready', 'pending'):
                        raise hs.SafetyError('准备检查已中止：'+str(check.get('reason', check.get('status'))))
                    if not any(row.get('leaf_verified') is True or
                               request.preformed_trio and row.get('activity_ready') == ARENA_3V3
                               for row in check.get('accounts',())):
                        raise hs.PendingError('所选账号尚未确认回木叶村：'+str(check.get('reason','请查看逐号原因')))
                    check = preflight_live(stop_event=context.stop)
            if not _window_ready(check):
                raise hs.PendingError('游戏窗口检查未通过：'+str(check.get('reason', check.get('status'))))
            hs.pending_if(request.escort_remaining and check.get('main_ready') is not True,
                          '剩余押镖开始前未确认主界面，未发送任务操作')
            self._not_cancelled(check_pause=True)
            self.runner = make_runner(request, self.sink, self.root, run_context=context)
            if pipeline:
                save_cursor(context, request, status='running')
            self.scheduler = self.runner.scheduler
            self._not_cancelled(check_pause=True)
            self.emit('unified_status', detail=('当前窗口：匹配、检查自动、结算后下一场；保留队伍，不领取宝箱。'
                      if bond else '执行所选任务；最后逐账号核实木叶回村'
                      +('与托管。' if request.final_managed else '。')))
            bond_path = shared_directory(self.root)/'unified_bond_finish.json' if bond else None
            finish = read_record(bond_path) if bond else {}
            original = validated_bond_finish(finish) if bond else None
            resume_finish = original and (finish['status'] == 'pending' or not request.new_bond_round)
            if resume_finish:
                self.runner.request = dict(original)
                self.runner._unified_owner = finish['owner']
                code = 0
                self.emit('unified_status', detail='原羁绊战斗已完成；仅核实回村和最后托管。'
                          '新一轮须明确选择“开始新一轮羁绊”。')
            else:
                self._not_cancelled(check_pause=True)
                code = self.runner.run()
            bond_done = bond and type(code) is int and code == 0
            keep_ready = False
            if bond_done and not resume_finish:
                rec = self.runner.request
                owner = getattr(self.runner, '_unified_owner', '')
                hs.pending_if(not isinstance(owner, str) or not owner.strip() or rec.get('owner') != owner,
                              '羁绊开战身份与原轮次未关联；战斗结果保留，不能收尾')
                keep_ready = getattr(self.runner, 'keep_ready', False)
                if not keep_ready:
                    finish = {'status': 'pending', 'request': dict(rec), 'owner': owner,
                              'at': hs.now_iso(), 'entry_root': str(self.root)}
                    hs.atomic_json(bond_path, finish)
            self._not_cancelled(check_pause=True)
            if keep_ready:
                evidence = rec.get('ready_evidence', '')
                bond_kept_ready = True
                complete = (rec.get('status') == 'done' and rec.get('phase') == 'ready'
                            and target_reached(rec) and bool(evidence) and Path(evidence).is_file())
                detail = '当前窗口羁绊场次与结算已核实；停留准备页，可开始新一轮。' if complete else '羁绊准备页完成凭据仍待核实。'
            elif bond_done:
                evidence = self._finish_bond(self.runner, managed_enabled=request.final_managed)
                complete = bool(evidence)
                finish.update(status='done', evidence=evidence, managed_enabled=request.final_managed,
                              home_returned=True, finished_at=hs.now_iso())
                hs.atomic_json(bond_path, finish)
            else:
                complete = completion_verified(request, self.runner, code)
                if complete and request.escort_remaining:
                    detail = f'本次剩余{request.escort_remaining}次押镖和回村已核实；此前次数保留原记录。'
            if code == 0 and not complete:
                code = 2
                calendar = getattr(self.runner, 'calendar_plan', None)
                if (isinstance(calendar, dict) and calendar.get('calendar_skipped')
                        and not calendar.get('effective_tasks')):
                    detail = f"执行日{calendar.get('execution_day', '')}：所选活动当前未开放，未执行；不计完成。"
                else:
                    detail = '当前任务、领奖、木叶回村'+('或最后托管' if request.final_managed else '')+'证据未齐全；保留待处理。'
                if request.mode == 'team' and self.runner.team:
                    source_day = self.runner._run_record(self.runner.team).get('source_day')
                    if source_day != self.runner.scheduler.state.day:
                        detail = f'已核实{source_day}原队伍收尾；本日任务尚未实机确认，保留待验。'
        except KeyboardInterrupt:
            code, complete, detail = 130, False, ('羁绊已停止；再次开始继续原轮次，未决场次不重复匹配。'
                if bond else '本轮已停止；再次开始将按当前画面和选择创建新运行。')
            mark_manual_pause(self.root, self.identifier, 'F12或用户停止统一客户端')
        except Exception as exc:
            code, complete, detail = 2, False, str(exc)
            exception_type, exception_traceback = type(exc).__name__, traceback.format_exc()
        finally:
            if context:
                context.stop.set()
            lease.release()
            pipeline_summary = {}
            if pipeline and self.runner is not None:
                try:
                    summary = self.runner.summary()
                    if summary and not isinstance(summary.get('detail'), str):
                        raise ValueError('已有队伍汇总缺少详情')
                    pipeline_summary = summary
                except Exception as exc:
                    # An invalid summary must never confirm a completed round.
                    code, complete = (130 if code == 130 else 2), False
                    detail = (detail + ' ' if detail else '') + '已有队伍汇总失败：' + str(exc)
                    if not exception_type:
                        exception_type, exception_traceback = type(exc).__name__, traceback.format_exc()
            runner_summary = getattr(self.runner, 'last_summary', None)
            if isinstance(runner_summary, dict) and code != 0 and not detail:
                detail = str(runner_summary.get('detail') or '')
            if code != 0 and not detail and not pipeline_summary:
                detail = '本轮任务未完成，请查看对应账号的原因与运行日志。'
            if pipeline_summary:
                detail = (detail+' ' if detail else '') + pipeline_summary['detail']
            receipt = {'version': VERSION, 'run_id': self.identifier, 'request': asdict(request),
                       'state_directory': str(context.directory) if context else '',
                       'error_type': exception_type, 'error_traceback': exception_traceback,
                       'result': code, 'status': 'complete' if complete else 'stopped' if code == 130 else 'pending',
                       'detail': detail, 'final_managed_evidence': evidence if request.final_managed and not bond_kept_ready else '',
                       'home_evidence': evidence if not request.final_managed and not bond_kept_ready else '',
                       'bond_ready_evidence': evidence if bond_kept_ready else '',
                       'bond_kept_ready': bond_kept_ready, 'at': hs.now_iso(),
                       'live_acceptance': '未实测条目须由逐项实机验收记录确认'}
            if context is not None and (training or pipeline):
                try:
                    cursor = save_cursor(context, request, status=receipt['status'])
                    receipt['training_resumable' if training else 'pipeline_resumable'] = cursor['resumable']
                    if code == 130:
                        receipt['detail'] = ('修行录已停止；再次开始会沿原轮次、原动作及数量预算继续。' if training else
                                             '已有队伍本轮已停止；再次开始沿原场次、原通缉与押镖凭据继续。')
                except Exception as exc:
                    label = '修行录' if training else '已有队伍'
                    receipt.update(status='pending', result=2, save_error=str(exc),
                                   detail=label+'原轮次入口保存失败；原任务文件保留，请先核实入口。')
                    if not isinstance(exc, OSError) and not receipt['error_type']:
                        receipt.update(error_type=type(exc).__name__, error_traceback=traceback.format_exc())
            if pipeline_summary:
                receipt['pipeline'] = pipeline_summary
            if isinstance(runner_summary, dict):
                receipt['runner_summary'] = runner_summary
            try:
                hs.atomic_json(self.root/'logs'/('unified_'+self.identifier+'.json'), receipt)
                hs.atomic_json(self.root/'logs/unified_latest.json', receipt)
            except OSError as exc:
                receipt['save_error'] = str(exc)
            self.emit('unified_finished', **receipt)

    def _release_run_resources(self):
        # The receipt owns only plain data. The GUI no longer needs runners or
        # captures; drop even cyclic nested runners after the worker is finished.
        pending = [self.runner, self.scheduler]
        self.runner = self.scheduler = self.run_context = None
        seen = set()
        while pending:
            current = pending.pop()
            if current is None or id(current) in seen:
                continue
            seen.add(id(current))
            values = getattr(current, '__dict__', {})
            pending.extend(values.get(key) for key in ('scheduler', 'solo'))
            runners = values.get('runners')
            if isinstance(runners, dict):
                pending.extend(runners.values())
            if isinstance(current, hs.Scheduler):
                current.release_resources()

