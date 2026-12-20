"""Standalone visual client for repeated Bond battles from the ready page."""
from __future__ import annotations

import json
import hashlib
import threading  # Keep the original module hook for callers substituting the UI worker.
import time
import uuid
from datetime import datetime
from pathlib import Path

import hyol_scheduler as hs
from hyol_team_controls import captain_proof, finished_visible, observation_frames, request_auto, team_result
from hyol_ui_common import StandaloneClient, failure_detail, read_record, BOND_STOPS, tk, ttk


VERSION = '2026.10.31.3'
MAX_BATTLES = 99
ACTIVE_PHASES = ('match_pending', 'running', 'result_confirmed')
BOND_NO_RESPONSE_SECONDS = 30.0
BOND_ACCOUNT = hs.Account(0, "当前羁绊窗口", 0)
BOND_READY_ROI = (1000, 200, 1500, 450)
BOND_MATCH_ROI = (650, 700, 1050, 900)
BOND_RESULT_ROI = hs.TEAM_BATTLE_RESULT_ROI
BOND_STATE_PATH = hs.ROOT / "bond_client_state.json"
BOND_RESULT_PATH = hs.ROOT / "bond_client_result.json"


def prepare_current_window(root, *, stop_event=None, event_sink=None, on_scheduler=None):
    """Explicit Start handoff without closing Bond or touching another tab."""
    from hyol_preparation import handoff_start_window
    from hyol_diagnostics import clear_manual_pause
    config = hs.read_config(Path(root)/'HYOL_Daily.ini')
    config.update(AutoForeground='0', CurrentWindowOnly='1', AllowMarketPurchase='0')
    s = hs.Scheduler(config, 'independent_bond_prepare', False, False, event_sink=event_sink)
    if stop_event is not None:
        s.stop = stop_event
    if on_scheduler is not None:
        on_scheduler(s)
    result = dict(status='pending', healthy=False, content_clicks=0)
    lease = hs.ForegroundRuntimeLease()
    owned = False
    try:
        owned = lease.acquire()
        hs.require_observation(owned, '已有其他脚本占用游戏窗口')
        clear_manual_pause(root, '用户主动开始当前窗口独立羁绊')
        handoff_start_window(s)
        s.bind_window(wait=False)
        frame = s.capture()
        hs.pending_if(not s.healthy(frame) or s.offline_dialog_visible(frame), '当前窗口画面未就绪或已掉线，未开始羁绊')
        result.update(status='ready', healthy=True, main_ready=s.main_ready(frame))
    except Exception as exc:
        result['reason'] = str(exc)
    finally:
        result['content_clicks'] = s.content_click_count
        if owned:
            lease.release()
        if not s.run_context:
            s.stop.set()
        s.release_resources()
    return result


def load_json(path: Path) -> dict:
    return read_record(path) or {}


def page_scope(s, frame, *, preserved=False):
    """Resolve tab and session before binding either current-page entry."""
    from hyol_accounts import game_session_token
    from hyol_multi_solo import active_tab_centers, tab_close_positions
    markers = tab_close_positions(frame)
    centers = active_tab_centers(markers)
    if not preserved:
        s.config['TabXs'] = ','.join(map(str, centers))
    tab_x = s._generic_active_tab_x(frame)
    hs.pending_if(preserved and tab_x not in centers, '当前羁绊浏览器标签未唯一确认')
    session = game_session_token(s)
    key = hashlib.sha256((session+'|'+str(tab_x)).encode()).hexdigest()
    return markers, centers, tab_x, session, key


def lobby_owner(key, rows):
    return 'bond_scope_'+hashlib.sha256((key+json.dumps(rows)).encode()).hexdigest()[:32]


def bind_page_account(s, account, scope=None):
    from hyol_checkpoints import decode_mask
    owner = account.name
    s.state = hs.StateStore([owner], directory=s.shared_state_directory)
    s.accounts = [account]
    s.by_name = {owner: account}
    s.active = s._capture_account = account
    s.current_account_only = owner
    s.generic_current_tab_x = account.tab_x
    s._capture_binding_probe = False
    if scope and scope.get('world_mask'):
        s._verified_current_mask = decode_mask(scope['world_mask'], tuple(scope['world_shape']))
    s.account_logs[owner] = hs.JsonlLogger(hs.LOGS/'accounts'/(hs.slug(owner)+'.jsonl'))


def points_overlay(s, frame):
    from hyol_identity_overlays import inspect_bond_shell
    shell = inspect_bond_shell(s, frame)
    return shell and shell[0] in ('bond_points_result', 'blocked_bond_points')


def ready_controls(s, frame):
    return (s.template('bond_ready_anchor.bmp', BOND_READY_ROI, frame, threshold=.92)[0]
            and s.template('bond_match_battle.bmp', BOND_MATCH_ROI, frame, threshold=.92)[0])


def target_reached(request):
    mode = request.get('stop_mode', 'battles')
    if mode == 'endless':
        return False
    value = request.get('verified_wins', 0) if mode == 'wins' else request.get('completed', 0)
    return value >= request.get('requested', 1)


def prepare_request(saved: dict, requested: int, now: str, *, preserve_target=False, new_round=True, stop_mode='battles') -> dict:
    """Create, resume or resize one repeatable battle request."""
    if not isinstance(requested, int) or isinstance(requested, bool) or not 1 <= requested <= MAX_BATTLES:
        raise ValueError(f"battle count must be 1..{MAX_BATTLES}")
    if stop_mode not in ('endless', 'battles', 'wins'):
        raise ValueError('invalid Bond stop mode')
    if saved:
        target, completed = saved.get('requested'), saved.get('completed')
        mode = saved.get('stop_mode', 'battles')
        wins = saved.get('verified_wins', 0)
        if (saved.get('status') not in {'running', 'game_timeout', 'done'}
                or not isinstance(saved.get('run_id'), str) or not saved['run_id'].strip()
                or not isinstance(target, int) or isinstance(target, bool) or not 1 <= target <= MAX_BATTLES
                or mode not in ('endless', 'battles', 'wins')
                or not isinstance(completed, int) or isinstance(completed, bool) or completed < 0
                or mode == 'battles' and completed > target
                or type(wins) is not int or not 0 <= wins <= completed
                or saved.get('phase') not in ('ready', *ACTIVE_PHASES)
                or saved.get('status') == 'done' and (not target_reached(saved) or saved.get('phase') != 'ready')):
            raise hs.PendingError('羁绊原断点格式或阶段无法核验，保留原请求，不重复开战')
        if saved.get('status') == 'done' and not new_round:
            return dict(saved)
    restart_endless = (new_round and saved.get('stop_mode') == 'endless'
                       and saved.get('phase') == 'ready' and saved.get('last_error') == 'F12 emergency stop')
    if saved.get("status") not in {"running", "game_timeout"} or restart_endless:
        run_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")+'_'+uuid.uuid4().hex[:8]
        saved = dict(run_id=run_id, requested=requested, completed=0, phase="ready",
                     stop_mode=stop_mode, verified_wins=0, created_at=now)
    return dict(saved, status="running", requested=saved['requested'] if preserve_target else requested,
                updated_at=now, last_error="")


def explain_failure(detail: object) -> str:
    return failure_detail(detail, (
        ("bond ready page", "当前不是图一所示的羁绊准备页，或“匹配战斗”按钮不可见。"),
        ("匹配战斗按钮", "羁绊准备页存在，但“匹配战斗”按钮没有稳定显示。"),
        ("returned without", "战斗返回后没有确认到结算结果，本场不计数。"),
        ("result confirmation", "羁绊结算确认没有完成，本场保留待处理。"),
        ("game timeout", "游戏超时：长时间停在匹配、玩家加载或战斗过渡页，脚本已停止。"),
        ("位置或尺寸不符", "游戏窗口位置或尺寸不符合要求，请恢复到左上角1920×1032。"),
        ("expected one healthy game window", "未找到唯一可用的火影OL窗口。"),
        ("another scheduler owns", "已有其他脚本正在运行，请等它结束后重试。"),
        ("F12", "已按F12紧急停止，本轮尚未完成。"),
    ))


def loading_timed_out(loading_since: float | None, now: float) -> bool:
    return loading_since is not None and now - loading_since >= BOND_NO_RESPONSE_SECONDS


class BondRunner:
    keep_ready = False
    result_prefix = 'team_'

    def __init__(self, requested: int, event_sink=None, *, config_path=None, require_identity=True,
                 legacy_state_paths=(), new_round=False, keep_ready=False, stop_mode='battles') -> None:
        self.requested = requested
        self.require_identity = require_identity
        self.new_round = new_round
        self.keep_ready = keep_ready
        self.stop_mode = stop_mode
        self.legacy_state_paths = tuple(dict.fromkeys((BOND_STATE_PATH, *map(Path, legacy_state_paths))))
        self.request_path = BOND_STATE_PATH
        self._account = BOND_ACCOUNT
        self.scheduler = hs.Scheduler(
            hs.read_config(config_path or hs.CONFIG_PATH),
            "bond_client",
            False,
            False,
            event_sink=event_sink,
        )
        if keep_ready:
            self.scheduler.config.update(CurrentWindowOnly='1', PreserveActivityNotices='1')
            # Repeated starts must recognize the same role, even in a portable
            # installation whose other tasks deliberately use fresh run IDs.
            self.scheduler._portable_identity_directory = self.scheduler.shared_state_directory/'bond'
        # The standalone client is page-bound instead of account-bound. Give
        # its synthetic audit identity a normal per-day action file and log
        # without changing the six configured game accounts.
        state = self.scheduler.state
        state.account_paths[BOND_ACCOUNT.name] = (
            hs.STATE_DIR / state.day / f"{hs.slug(BOND_ACCOUNT.name)}.json"
        )
        state.accounts[BOND_ACCOUNT.name] = hs.StateStore._load(
            state.account_paths[BOND_ACCOUNT.name],
            {"date": state.day, "account": BOND_ACCOUNT.name, "modules": {}, "pending": []},
        )
        self.scheduler.account_logs[BOND_ACCOUNT.name] = hs.JsonlLogger(
            hs.LOGS / "accounts" / f"{hs.slug(BOND_ACCOUNT.name)}.jsonl"
        )
        self.request: dict = {}

    @property
    def account(self):
        return getattr(self, '_account', BOND_ACCOUNT)

    def bind_identity_request(self):
        """Bind before any game action and keep one named request across entries."""
        if self.keep_ready:
            return self.bind_repeatable_request()
        from hyol_checkpoints import read_checkpoint
        s = self.scheduler
        shared = s.shared_state_directory
        # Anonymous historical actions cannot be attributed from a new tab
        # number, even if the current player's name is now visible.
        directories = {Path(directory).resolve() for directory in
                       (shared, hs.STATE_DIR, *(path.parent/'state' for path in self.legacy_state_paths))}
        for directory in directories:
            for path in directory.glob('????-??-??/'+hs.slug(BOND_ACCOUNT.name)+'.json'):
                old = read_checkpoint(path)
                if any(isinstance(row, dict) and row.get('status') == 'pending'
                       for row in old.get('actions', {}).values()):
                    raise hs.PendingError(f'旧羁绊匿名动作仍未决，须核实原身份和结果：{path}')
        account = s.bind_generic_current_window(require_game_context=False)
        if account.name.startswith('当前窗口标签'):
            self.wait_for_named_identity(account)
            account = s.bind_generic_current_window(require_game_context=False)
            hs.pending_if(account.name.startswith('当前窗口标签'), '羁绊开战前账号未唯一确认；保留原请求，不点击匹配')
        self._account = account
        self._unified_owner = account.name
        self.request_path = shared/'bond'/(hs.slug(account.name)+'.json')
        canonical = read_checkpoint(self.request_path)
        hs.pending_if(canonical and canonical.get('owner') != account.name, '羁绊共享断点身份冲突，保留原文件')
        saved = canonical
        canonical_path = self.request_path.resolve()
        for path in self.legacy_state_paths:
            if path.resolve() == canonical_path:
                continue
            legacy = read_checkpoint(path)
            if not legacy:
                continue
            prepare_request(legacy, self.requested, hs.now_iso(), preserve_target=True, new_round=False)
            if legacy.get('owner') != account.name:
                if legacy.get('status') != 'done' or not self.new_round:
                    raise hs.PendingError(f'另一个入口的羁绊断点未关联当前账号，保留原请求：{path}')
                continue
            if saved:
                if saved.get('run_id') != legacy.get('run_id'):
                    hs.pending_if(legacy.get('status') != 'done', '跨入口羁绊有不同未决轮次，不开始新战斗')
                    continue
                if (legacy.get('completed', -1) > saved.get('completed', -1)
                        or legacy.get('requested') != saved.get('requested')):
                    raise hs.PendingError('跨入口羁绊进度冲突，保留所有原请求')
            else:
                saved = legacy
        self.request = prepare_request(saved, self.requested, hs.now_iso(),
                                       preserve_target=True, new_round=self.new_round)
        self.request['owner'] = account.name
        if saved:
            self.request.setdefault('checkpoint_sources', [str(self.request_path),
                                                         *map(str, self.legacy_state_paths)])
        return saved

    def bind_repeatable_request(self):
        """Bind one current tab; preserve inactive anonymous history separately."""
        from hyol_checkpoints import read_checkpoint
        from hyol_accounts import game_session_token
        from hyol_history import archive_bytes, inactive, prove_idle_identity, session_started_at
        from hyol_bond_goals import lobby_identity
        from hyol_team_pipeline import daily_page_present
        s = self.scheduler
        frame = s.capture()
        markers, centers, tab_x, session, scope_key = page_scope(s, frame)
        self.scope_path = s.shared_state_directory/'bond/scopes'/(scope_key+'.json')
        scope = read_checkpoint(self.scope_path)
        if scope and not s.main_ready(frame):
            if (scope.get('session') != session or scope.get('tab_x') != tab_x
                    or scope.get('markers') != list(markers) or not scope.get('owner')):
                raise hs.PendingError('羁绊原当前窗口或标签布局改变，未匹配')
            owner = scope['owner']
            original = read_checkpoint(s.shared_state_directory/'bond'/(hs.slug(owner)+'.json'))
            hs.pending_if(original.get('run_id') != scope.get('run_id') or original.get('owner') != owner, '羁绊当前窗口未关联原轮次，不重复匹配')
            if self.ready_visible(frame):
                for frame in observation_frames(s, 3, .2):
                    if (not self.ready_visible(frame) or not scope.get('lobby_rows')
                            or lobby_identity(frame, s.templates) != scope['lobby_rows']):
                        raise hs.PendingError('当前羁绊队长与原窗口凭据不一致，不新开战斗')
                s.check_stop()
            elif (original.get('phase') not in ACTIVE_PHASES
                    and not (original.get('phase') == 'ready' and original.get('navigation_started_at')
                             and daily_page_present(s, frame))):
                raise hs.PendingError('羁绊当前页面不是原轮次准备页或已发送的战斗')
        else:
            rows = lobby_identity(frame, s.templates) if self.ready_visible(frame) else None
            hs.require_observation(rows, '请先手动进入当前队长的羁绊准备页，再开始独立羁绊')
            samples = []
            for current in observation_frames(s, 3, .2):
                if (not self.ready_visible(current) or lobby_identity(current, s.templates) != rows
                        or s._generic_active_tab_x(current) != tab_x or game_session_token(s) != session):
                    raise hs.PendingError('当前羁绊队长姓名、准备页或窗口未连续确认')
                samples.append(str(s.save_raw_evidence(current, BOND_ACCOUNT, 'manual_bond_current_page', 'verified')))
            s.check_stop()
            owner = lobby_owner(scope_key, rows)
            scope = dict(owner=owner, session=session, tab_x=tab_x, markers=list(markers),
                         lobby_rows=rows, page_bound=True, samples=samples,
                         idle_proof=dict(session_token=session, session_started_at=session_started_at(session),
                             observations=3, evidence=samples[-1], content_clicks=0, identity='current_bond_captain_page'))
        account = hs.Account(centers.index(tab_x)+1, scope['owner'], tab_x)
        bind_page_account(s, account, scope)
        s.event('current_identity_checkpoint_bound', account, session=session, observations=3,
                detail='仅关联当前羁绊窗口的队长姓名凭据，未切换账号')
        self._account = account
        self._unified_owner = account.name
        self.scope = scope
        self.request_path = s.shared_state_directory/'bond'/(hs.slug(account.name)+'.json')
        saved = read_checkpoint(self.request_path)
        hs.pending_if(saved and saved.get('owner') != account.name, '独立羁绊原轮次身份不一致')
        sources = list(saved.get('isolated_legacy', ()))
        for row in sources:
            path = Path(row['path'])
            hs.pending_if(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() != row['sha256'], '隔离的历史羁绊记录发生变化，保留所有原结果')
        known = {str(Path(row['path']).resolve()) for row in sources}
        paths = list(self.legacy_state_paths)
        for directory in {s.shared_state_directory, hs.STATE_DIR, *(p.parent/'state' for p in self.legacy_state_paths)}:
            paths.extend(directory.glob('????-??-??/'+hs.slug(BOND_ACCOUNT.name)+'.json'))
        known.add(str(self.request_path.resolve()))
        idle_proof = None
        for path in dict.fromkeys(paths):
            if str(path.resolve()) in known:
                continue
            old = read_checkpoint(path)
            pending = (old.get('status') in ('running', 'game_timeout') or any(
                isinstance(row, dict) and row.get('status') == 'pending' for row in old.get('actions', {}).values()))
            if not pending:
                continue
            if old.get('owner') == account.name:
                hs.pending_if(saved and saved.get('run_id') != old.get('run_id'), '当前账号存在另一个未决羁绊轮次')
                saved = old
                continue
            if (s.config.get('HistoricalPendingPolicy') != 'isolate_inactive'
                    or not inactive(old, path, s.state.day, session_started_at(session))):
                raise hs.PendingError('存在当前或无法核实日期的旧羁绊未决记录，不开始新匹配：'+str(path))
            idle_proof = idle_proof or scope.get('idle_proof') or prove_idle_identity(s, account)
            archived = archive_bytes(path, s.shared_state_directory/'bond')
            sources.append(dict(archived, outcome='historical_unknown', proof=idle_proof))
        self.request = prepare_request(saved, self.requested, hs.now_iso(), preserve_target=True,
                                       new_round=self.new_round, stop_mode=getattr(self, 'stop_mode', 'battles'))
        if saved and self.request['run_id'] != saved.get('run_id') and self.request_path.is_file():
            self.request['previous_round'] = dict(archive_bytes(self.request_path, s.shared_state_directory/'bond'),
                run_id=saved['run_id'], status='complete' if saved.get('status') == 'done' else 'stopped',
                completed=saved['completed'], verified_wins=saved.get('verified_wins', 0))
        self.request.update(owner=account.name, isolated_legacy=sources)
        self.save_request()
        self.save_scope()
        return saved

    def save_scope(self):
        self.scope.update(run_id=self.request['run_id'], updated_at=hs.now_iso())
        hs.atomic_json(self.scope_path, self.scope)

    def enter_current_ready(self):
        """The user enters Bond; this task only operates the current ready page."""
        from hyol_bond_goals import lobby_identity
        s = self.scheduler
        frame = s.capture()
        hs.require_observation(self.ready_visible(frame), '请先手动进入羁绊准备页；独立脚本不自动进入活动')
        hs.require_observation(self.ready_visible_stable(), '当前窗口羁绊准备页未稳定确认')
        rows = lobby_identity(s.capture(), s.templates)
        hs.require_observation(rows, '当前羁绊队长姓名未确认，未匹配')
        hs.pending_if(self.scope.get('lobby_rows') and rows != self.scope['lobby_rows'], '当前羁绊队长姓名与原轮次不同')
        self.scope['lobby_rows'] = rows
        self.save_scope()

    def wait_for_named_identity(self, anonymous):
        """Observe an occluded identity without attributing or clicking a battle."""
        from hyol_checkpoints import match_identity, read_checkpoint
        s = self.scheduler
        identities = read_checkpoint(s.shared_state_directory/'account_identities.json')
        watchdog = hs.BattleWatchdog(mode='bond')
        s.event('bond_identity_wait', anonymous, detail='身份暂时遮挡；观察原画面，不重复开战')
        while True:
            s.check_stop()
            frame = s.capture()
            if match_identity(frame, identities)[0]:
                return
            hs.check_battle_watchdog(s, watchdog, anonymous, frame, 'bond_identity', mode='bond')
            s.wait_interruptible(3)

    def save_request(self) -> None:
        self.request["updated_at"] = hs.now_iso()
        hs.atomic_json(getattr(self, 'request_path', BOND_STATE_PATH), self.request)

    def event(self, name: str, **fields: object) -> None:
        if name == 'bond_command_summary':
            self.last_summary = dict(fields)
        self.scheduler.event(name, self.account, **fields)

    def ready_visible(self, frame=None) -> bool:
        frame = frame or self.scheduler.capture()
        return not (self.keep_ready and points_overlay(self.scheduler, frame)) and ready_controls(self.scheduler, frame)

    def ready_visible_stable(self, seconds: float = 1.5, samples: int = 3) -> bool:
        """Reject the one-frame ready page exposed between result overlays."""
        interval = seconds / max(1, samples - 1)
        s = self.scheduler
        return all(not s._team_result_template(frame) and not s._team_reward_result_visible(frame)
                   and self.ready_visible(frame) for frame in observation_frames(s, samples, interval))

    def click_once_and_wait_absent(
        self,
        template: str,
        roi: tuple[int, int, int, int],
        dx: int,
        dy: int,
        action: str,
        seconds: float,
    ) -> None:
        status = self.scheduler.state.action_status(self.account.name, action)
        hs.pending_if(status == "pending", f"{action} prior outcome is unknown; refusing duplicate")
        if status == "done":
            if self.scheduler.template(template, roi, threshold=0.90)[0]:
                raise hs.PendingError(f"{action} completed control reappeared; refusing duplicate")
            return
        hs.require_dismissal(self.scheduler, self.account, template, roi, dx, dy, action, [template],
                             irreversible=True, threshold=.90, anchor_threshold=.90,
                             missing=f"{template} disappeared before click", seconds=seconds, stuck=f"{template} remained after click")
        self.scheduler.commit_action(self.account, action, f"{template} disappeared after guarded click")

    def battle_label(self, battle_no):
        return f"bond_{self.request['run_id']}_battle_{battle_no}"

    def save_phase(self, phase, **fields):
        self.request.update(phase=phase, **fields)
        self.save_request()

    def start_battle(self, battle_no: int) -> None:
        frame = self.scheduler.capture()
        hs.require_observation(self.ready_visible(frame), "bond ready page or 匹配战斗按钮 is not positively visible")
        if self.keep_ready:
            from hyol_bond_goals import lobby_identity
            rows = self.scope.get('lobby_rows')
            hs.pending_if(not rows or lobby_identity(frame, self.scheduler.templates) != rows, '匹配前当前羁绊队长姓名发生变化，未发送新匹配')
        action = self.battle_label(battle_no) + '_match'
        self.request.update(phase="match_pending", battle=battle_no)
        self.request.pop('match_wait_started_at', None)
        self.request.pop('match_found_wait_started_at', None)
        self.save_request()
        self.click_once_and_wait_absent("bond_match_battle.bmp", BOND_MATCH_ROI, 90, 30, action, 12)
        self.save_phase('running')
        self.event("bond_battle_started", battle=battle_no, requested=self.request["requested"])

    def observe_result(self, frame, battle_no, template):
        # Persist the actual result before clicking its confirmation. F12 may
        # interrupt between the input and the after-frame/commit.
        evidence = self.scheduler.save_raw_evidence(frame, self.account,
                                                   f"bond_battle_{battle_no}_result_observed", "verified")
        observation = {'run_id': self.request['run_id'], 'battle': battle_no,
            'owner': self.account.name, 'template': template, 'evidence': str(evidence)}
        if self.keep_ready:
            win = hs.visible(self.scheduler, 'arena_victory_banner.bmp',(780,300,1150,650),frame,threshold=.98)
            loss = (hs.visible(self.scheduler, 'arena_defeat_banner.bmp',(780,300,1150,650),frame,threshold=.98)
                    or hs.visible(self.scheduler, 'bond_defeat_header_20261031.bmp',(750,260,1170,430),frame,threshold=.98))
            outcome = 'win' if win and not loss else 'loss' if loss and not win else 'unknown'
            previous = self.request.get('result_observation', {})
            if previous.get('battle') == battle_no and previous.get('run_id') == self.request['run_id']:
                if outcome == 'unknown':
                    outcome = previous.get('outcome', 'unknown')
                elif previous.get('outcome') in ('win', 'loss') and previous['outcome'] != outcome:
                    raise hs.PendingError('同一场羁绊胜负凭据冲突，不累计胜利')
            observation['outcome'] = outcome
            observation['outcome_evidence'] = (previous.get('outcome_evidence', previous.get('evidence'))
                if not win and not loss and previous.get('battle') == battle_no else str(evidence))
        self.request['result_observation'] = observation
        self.save_request()

    def _result_owner(self, name):
        return name == self.account.name

    def result_was_observed(self, battle_no):
        observation = self.request.get('result_observation', {})
        return (isinstance(observation, dict) and observation.get('run_id') == self.request['run_id']
                and observation.get('battle') == battle_no and self._result_owner(observation.get('owner'))
                and observation.get('template') in {'team_result_confirm.bmp', 'arena_result_confirm.bmp',
                                                   hs.TEAM_REWARD_RESULT_TEMPLATE, 'bond_points_result'}
                and isinstance(observation.get('evidence'), str)
                and Path(observation['evidence']).is_file())

    def reconcile_battle_actions(self, battle_no):
        prefix = self.battle_label(battle_no) + '_'
        for suffix in ('match', 'leader_start', 'final_start', 'result', 'reward_result'):
            action = prefix+suffix
            if self.scheduler.state.action_status(self.account.name, action) == 'pending':
                self.scheduler.commit_action(self.account, action,
                    '同一实名原轮次的该场结果及三帧准备页已确认，核实原点击结果；未重复点击')

    def match_poll_delay(self, frame, battle_no, *, missing, timeout):
        """Only a verified, owned match may wait outside the combat watchdog."""
        def visible(header, hint):
            return (hs.visible(self.scheduler, header, (750, 420, 1150, 540), frame, threshold=.98)
                    and hs.visible(self.scheduler, hint, (780, 580, 1120, 680), frame, threshold=.98))

        waiting = visible('bond_wait_battle_header_20261030.bmp', 'bond_wait_battle_hint_20261030.bmp')
        searching = visible('bond_search_opponent_header_20261030.bmp', 'bond_search_opponent_hint_20261030.bmp')
        if not (waiting or searching):
            return None
        action = self.battle_label(battle_no) + '_match'
        hs.pending_if(self.scheduler.state.action_status(self.account.name, action) not in ('pending', 'done'), missing)
        started = self.request.setdefault('match_wait_started_at', time.time())
        found = self.request.setdefault('match_found_wait_started_at', time.time()) if waiting else None
        self.save_request()
        hs.pending_if(time.time() - started > 600 or found is not None and time.time() - found > 120, timeout)
        return 3 if waiting else 10

    def confirm_points(self, frame, battle_no, missing, *, resume=False):
        if not resume or not self.result_was_observed(battle_no):
            action = self.battle_label(battle_no) + '_match'
            hs.pending_if(self.scheduler.state.action_status(self.account.name, action) not in ('pending', 'done'), missing)
            self.observe_result(frame, battle_no, 'bond_points_result')
        self.save_phase('result_confirmed')

    def _confirm_result(self, result, asset, battle, suffix):
        point = (55, 18) if result and asset.startswith(self.result_prefix) else (64, 19)
        self.click_once_and_wait_absent(asset, BOND_RESULT_ROI if result else hs.TEAM_REWARD_RESULT_ROI,
                                        *point, self.battle_label(battle) + '_' + suffix, 8)

    def confirm_round(self, frame, battle_no, result, asset):
        """Durable observation always precedes input. An interruption leaves the original round open."""
        suffix = 'result' if result else 'reward_result'
        self.observe_result(frame, battle_no, asset)
        self._confirm_result(result, asset, battle_no, suffix)
        self.save_phase('result_confirmed')
        return suffix

    def advance_start(self, frame, battle, leader_visible, *, final_timeout):
        if leader_visible:
            self.click_once_and_wait_absent(hs.TEAM_BATTLE_START_TEMPLATE, hs.TEAM_BATTLE_START_ROI,
                                            65, 23, battle + '_leader_start', 12)
        else:
            final, roi = 'team_leader_final_start.bmp', (650,400,1250,850)
            if not self.scheduler.template(final, roi, frame, threshold=.90)[0]:
                return False
            self.click_once_and_wait_absent(final, roi, 55, 18, battle + '_final_start', final_timeout)
        return True

    def poll_battle(self, battle_no: int) -> None:
        battle = self.battle_label(battle_no)
        result_seen = self.request.get("phase") == "result_confirmed" or self.result_was_observed(battle_no)
        watchdog = hs.BattleWatchdog.from_config(self.scheduler.config, started_at=time.monotonic())
        while True:
            self.scheduler.check_stop()
            frame = self.scheduler.capture()
            if self.keep_ready:
                from hyol_identity_overlays import inspect_bond_shell, dismiss_identity_overlays
                shell = inspect_bond_shell(self.scheduler, frame)
                if shell and shell[0] == 'bond_points_result':
                    self.confirm_points(frame, battle_no, '羁绊积分结算没有本轮原匹配凭据，不补记场次')
                    dismiss_identity_overlays(self.scheduler, self.account, frame, only_kind='bond_points_result')
                    result_seen = True
                    continue
                delay = self.match_poll_delay(frame, battle_no, missing='当前等待页没有原匹配凭据，不重复匹配',
                                              timeout='羁绊原匹配仍在等待；保留原请求，不取消或重发')
                if delay is not None:
                    self.scheduler.wait_interruptible(delay)
                    watchdog = hs.BattleWatchdog.from_config(self.scheduler.config)
                    continue
            # The watchdog and transition handlers inspect the same immutable
            # frame. A new capture starts a fresh set of observations.
            result, asset = team_result(self.scheduler, frame, probe_both=False)
            ready = not asset and self.ready_visible(frame)
            if not (asset or ready):
                hs.check_battle_watchdog(self.scheduler, watchdog, self.account, frame, battle, mode='bond')

            if self.scheduler.template("arena_loading_anchor.bmp", hs.ARENA_LOADING_ROI, frame, threshold=0.90)[0]:
                self.scheduler.wait_interruptible(.35)
                continue

            if self.advance_start(frame, battle, self.scheduler._team_battle_start_visible(frame), final_timeout=8):
                continue

            if self.keep_ready and self.scheduler._battle_auto_on_visible(frame):
                control = self.request.setdefault('auto_controls', {}).setdefault(str(battle_no), {})
                if control.get('auto_on') is not True:
                    control.update(auto_on=True, scope='current_window', evidence=str(self.scheduler.save_raw_evidence(
                        frame, self.account, f'bond_{battle_no}_current_auto_on', 'verified')))
                    self.save_request()
                    self.event('bond_current_auto_verified', battle=battle_no, evidence=control['evidence'],
                               detail='当前账号自动已开启；仅等待本场结束，不切换其他窗口')

            if hs.visible(self.scheduler, "battle_auto_off.bmp", hs.BATTLE_AUTO_ROI, frame):
                auto_action = battle + '_auto'
                status = self.scheduler.state.action_status(self.account.name, auto_action)
                hs.pending_if(self.keep_ready and status != 'new', '本场自动开启已有原动作，但当前仍显示关闭；不重复切换')
                if status != "done":
                    hs.require_observation(request_auto(self.scheduler, self.account, auto_action, irreversible=self.keep_ready),
                                           "bond auto-battle control disappeared")
                    if not self.scheduler._wait_battle_auto_on(5):
                        if self.keep_ready:
                            if finished_visible(self.scheduler, self.scheduler.capture(), 'bond'):
                                self.request.setdefault('auto_controls', {})[str(battle_no)] = dict(
                                    auto_on=None, enable_requested=True, battle_ended=True)
                                self.save_request()
                                continue
                        raise hs.PendingError("bond auto-battle was not positively enabled")
                    self.scheduler.state.set_action(self.account.name, auto_action, "done", "auto battle visibly enabled")
                    self.event("bond_auto_enabled", battle=battle_no)
                self.scheduler.wait_interruptible(.35)
                continue

            if asset:
                hs.pending_if(not result and self.keep_ready, '当前出现奖励领取弹窗；独立羁绊保留原结算，未领取奖励')
                suffix = self.confirm_round(frame, battle_no, result, asset)
                result_seen = True
                self.event(f'bond_{suffix}_confirmed', battle=battle_no, **({'template': asset} if result else {}))
                continue

            if ready:
                hs.require_observation(result_seen, "bond returned without a positively confirmed result")
                if not self.ready_visible_stable():
                    hs.check_battle_watchdog(self.scheduler, watchdog, self.account, frame,
                                            battle, mode='bond')
                    self.scheduler.wait_interruptible(0.35)
                    continue
                self.reconcile_battle_actions(battle_no)
                self.request["phase"] = "ready"
                self.request["completed"] = battle_no
                result = self.request.get('result_observation', {})
                if self.keep_ready:
                    result = dict(result)
                    result['ready_evidence'] = captain_proof(self, self.scheduler.capture(), f'bond_{battle_no}_ready')
                    self.request.setdefault('battle_results', {})[str(battle_no)] = result
                    self.request['verified_wins'] = sum(row.get('outcome') == 'win'
                        for row in self.request['battle_results'].values())
                self.save_request()
                self.event('bond_battle_completed', battle=battle_no, completed=self.request['completed'],
                           requested=self.request['requested'], verified_wins=self.request.get('verified_wins', 0))
                if self.request.get('stop_mode') == 'wins' and result.get('outcome') not in ('win', 'loss'):
                    raise hs.PendingError('原羁绊本场结算已确认但胜负未知，保留结果，不补记胜利或新匹配')
                return

            # Active, matching and unknown frames share the image-change rule.
            self.scheduler.wait_interruptible(0.35)

    def _summary(self, status, result, detail, **fields):
        self.event('bond_command_summary', status=status, result=result,
                   requested=self.request.get('requested', self.requested), completed=self.request.get('completed', 0),
                   **fields, clicks=self.scheduler.click_count, content_clicks=self.scheduler.content_click_count, detail=detail)

    def run(self) -> int:
        lease = hs.ForegroundRuntimeLease()
        try:
            hs.require_observation(lease.acquire(), "another scheduler owns the shared-window runtime lease")
            from hyol_diagnostics import manual_pause_status
            if manual_pause_status(hs.ROOT)['paused']:
                raise KeyboardInterrupt('F12暂停仍在，保留羁绊原请求')
            self.scheduler.start_f12_monitor()
            self.scheduler.bind_window(wait=True, timeout_seconds=15)
            if getattr(self, 'require_identity', False):
                saved = self.bind_identity_request()
            else:
                from hyol_checkpoints import read_checkpoint
                saved = read_checkpoint(BOND_STATE_PATH)
                self.request = prepare_request(saved, self.requested, hs.now_iso())
                self.scheduler.current_account_only = self.account.name
                self.scheduler.active = self.account
            frame = self.scheduler.capture()
            self.scheduler._connection_tab_x = self.scheduler._generic_active_tab_x(frame)
            self.scheduler.generic_current_tab_x = self.scheduler._connection_tab_x
            self.scheduler._capture_account = self.account
            self.scheduler.check_offline_frame(frame)
            self.scheduler.ensure_assets([
                'bond_ready_anchor.bmp', 'bond_match_battle.bmp', 'arena_loading_anchor.bmp',
                hs.TEAM_BATTLE_START_TEMPLATE, 'team_leader_final_start.bmp', *hs.AUTO_ASSETS,
                'team_result_confirm.bmp', 'arena_result_confirm.bmp', hs.TEAM_REWARD_RESULT_TEMPLATE,
            ])
            frame = self.scheduler.capture()
            resumable = saved.get('status') in ('running', 'game_timeout') and self.request.get('phase') in ACTIVE_PHASES
            if self.keep_ready and self.request.get('status') != 'done' and not resumable:
                self.enter_current_ready()
                frame = self.scheduler.capture()
            if self.request.get('status') != 'done' and not self.ready_visible(frame) and not resumable:
                evidence = self.scheduler.save_raw_evidence(frame, self.account, "bond_ready_missing", "pending")
                raise hs.PendingError(f"bond ready page or 匹配战斗按钮 is not positively visible; evidence={evidence}")
            self.save_request()
            self.event(
                "bond_request_ready",
                requested=self.request["requested"],
                completed=self.request["completed"],
                remaining=None if self.request.get('stop_mode') == 'endless' else max(0, self.request["requested"] - (
                    self.request.get('verified_wins', 0) if self.request.get('stop_mode') == 'wins' else self.request["completed"])),
                stop_mode=self.request.get('stop_mode', 'battles'),
                verified_wins=self.request.get('verified_wins', 0),
            )
            if self.request.get('stop_mode') == 'wins' and any(
                    row.get('outcome') not in ('win', 'loss') for row in self.request.get('battle_results', {}).values()):
                raise hs.PendingError('羁绊原场次胜负仍未知，不补记胜利或新匹配')
            while not target_reached(self.request):
                battle_no = int(self.request["completed"]) + 1
                phase = str(self.request.get("phase", "ready"))
                if phase == "ready":
                    self.start_battle(battle_no)
                self.poll_battle(battle_no)
            self.request.update(status="done", phase="ready", completed_at=hs.now_iso(), last_error="")
            if self.keep_ready:
                hs.require_observation(self.ready_visible_stable(), '全部场次已核实，当前羁绊准备页仍待复核；不重开战斗')
                self.request['ready_evidence'] = captain_proof(self, self.scheduler.capture(), 'independent_bond_round_complete')
            self.save_request()
            self._summary('complete', 0, '', verified_wins=self.request.get('verified_wins', 0),
                          stop_mode=self.request.get('stop_mode', 'battles'))
            return 0
        except (hs.PendingError, hs.SafetyError, hs.LeaseBlocked) as exc:
            timed_out = "game timeout" in str(exc)
            # A binding/format failure never writes a replacement for the
            # unreadable or anonymous old request.
            if self.request:
                self.request.update(last_error=str(exc))
                if self.request.get('status') != 'done':
                    self.request['status'] = "game_timeout" if timed_out else "running"
                self.save_request()
            self._summary('game_timeout' if timed_out else 'pending', 2, str(exc))
            return 2
        except KeyboardInterrupt:
            if self.request:
                self.request.update(status="running", last_error="F12 emergency stop")
                self.save_request()
            self.event("bond_command_summary", status="stopped", result=130, detail="F12 emergency stop")
            return 130
        except Exception as exc:
            self.event("bond_command_summary", status="error", result=3,
                       detail=f"{type(exc).__name__}: {exc}", completed=self.request.get("completed", 0))
            return 3
        finally:
            self.scheduler.stop.set()
            lease.release()


class BondClient(StandaloneClient):
    task_name = "羁绊"
    version = VERSION
    thread_name = "GenericBond"
    event_prefix = "bond_"
    count_state = "readonly"
    heading = "羁绊 · 连续作战"
    intro = "仅支持当前一个游戏窗口。请手动进入羁绊准备页；脚本匹配、检查自动、结算后继续下一场，不领取宝箱。"
    hint = "每场结算并返回羁绊准备页后自动开始下一场，直到达到所选次数。"
    initial_message = "请先手动进入羁绊准备页；脚本仅操作当前窗口，匹配后检查自动并连续作战。"
    invalid_target = "请选择一直打、打5次或5场胜利。"
    running_status = "正在执行，请勿切换游戏标签"
    running_message = "正在核对羁绊准备页；只有每场结算并返回后才计数。"
    start_message = "你点击了开始；本轮目标5场。"
    failed_status = "未完成，请按原因处理后重试"
    labels = {
        "bond_request_ready": lambda e: f"任务已建立：目标{e.get('requested')}场，剩余{e.get('remaining')}场",
        "bond_battle_started": lambda e: f"第{e.get('battle')}场已点击匹配并进入流程",
        "bond_auto_enabled": lambda e: f"第{e.get('battle')}场自动战斗已开启",
        "bond_result_confirmed": lambda e: f"第{e.get('battle')}场结算已确认",
        "bond_reward_result_confirmed": lambda e: f"第{e.get('battle')}场奖励结算已确认",
        "bond_battle_completed": lambda e: f"第{e.get('battle')}场完成，已返回羁绊准备页",
    }

    def result_path(self):
        return BOND_RESULT_PATH

    def previous_result(self):
        return load_json(BOND_RESULT_PATH) or None

    def init_target(self):
        self.count_value = tk.IntVar(value=5)
        self.stop_mode_value = tk.StringVar(value='打5次')
        self.new_round = tk.BooleanVar(value=False)

    def target_control(self, parent):
        ttk.Label(parent, text="目标：").pack(side="left")
        return ttk.Combobox(parent, values=tuple(BOND_STOPS), width=12,
                            state='readonly', textvariable=self.stop_mode_value)

    def read_target(self):
        return BOND_STOPS[self.stop_mode_value.get()]

    def prepare_worker(self, mode):
        new_round = self.new_round.get()
        self.new_round.set(False)

        def run():
            runner = BondRunner(5, self.events.put, new_round=new_round, keep_ready=True, stop_mode=mode)
            self.last_scheduler = runner.scheduler
            prepared = prepare_current_window(hs.ROOT)
            if prepared.get('status') != 'ready':
                raise hs.PendingError(prepared.get('reason', '当前窗口尚未就绪'))
            return runner.run()
        return run

    def result_message(self, ok):
        return (f"本轮完成：{self.summary.get('completed', self.count_value.get())}场均已确认结算并返回羁绊准备页。\n开始/继续沿用原轮次；另开一轮须勾选开始新一轮。"
                if ok else "本轮未完成：" + explain_failure(self.summary.get("detail")))


if __name__ == "__main__":
    BondClient().mainloop()
