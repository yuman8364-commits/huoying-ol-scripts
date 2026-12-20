"""Discover account identities from the current game, without shipped account data."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import os
from pathlib import Path
import uuid
import ctypes
import time
import hashlib
import itertools

import numpy as np


def state_directory(config, root, *, environ=None):
    """Explicit installation settings win; clean installations share per-user state."""
    environ = os.environ if environ is None else environ
    value = config.get('SharedStateDirectory', '').strip()
    if value:
        from hyol_app_paths import configured_state_directory
        return configured_state_directory(value, root, environ)
    legacy = Path(root)/'state'
    # An upgrade keeps its existing ledgers. Empty folders in a clean package
    # do not take precedence over the common per-user directory.
    if legacy.is_dir() and any(legacy.rglob('*.json')):
        return legacy.resolve()
    local = environ.get('LOCALAPPDATA')
    return (Path(local)/'HYOLClient'/'state' if local else Path(root)/'state').resolve()


def _diagnostic_id(scheduler):
    return getattr(getattr(scheduler, 'diagnostics', None), 'identifier', None) or uuid.uuid4().hex


def identity_registry_path(scheduler):
    """Portable runs own their observations; never open a machine's role library."""
    if not getattr(scheduler, 'portable_accounts', False):
        return getattr(scheduler, 'identity_directory', scheduler.shared_state_directory)/'account_identities.json'
    context = getattr(scheduler, 'run_context', None)
    if context is not None:
        return context.directory/'account_identities.json'
    directory = getattr(scheduler, '_portable_identity_directory', None)
    if directory is None:
        directory = Path(scheduler.shared_state_directory)/'runs'/_diagnostic_id(scheduler)
        scheduler._portable_identity_directory = directory
    return Path(directory)/'account_identities.json'


def game_session_token(scheduler):
    import hyol_scheduler as hs
    pid = hs.Win32.pid(scheduler.hwnd)
    handle = hs.Win32.kernel32.OpenProcess(hs.Win32.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    hs.require_observation(handle, '无法核实游戏会话起点')
    try:
        creation, end, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
        if not hs.Win32.kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(end),
                                               ctypes.byref(kernel), ctypes.byref(user)):
            raise hs.PendingError('无法读取游戏会话起点')
    finally:
        hs.Win32.kernel32.CloseHandle(handle)
    return f'{pid}:{scheduler.hwnd}:{creation.value:x}'


def session_is_alive(token):
    """A reused PID or HWND is a different session; unverifiable input fails closed.

    True strictly means "no reuse evidence was found" — never "verified same
    session". Callers must not treat True as an authorization signal; the only
    current caller (history archiving) uses True to keep unknown results
    pending, which is the conservative direction.
    """
    import hyol_scheduler as hs
    try:
        pid_text, hwnd_text, creation = token.split(':')
        pid, hwnd = int(pid_text), int(hwnd_text)
    except (AttributeError, ValueError):
        return True
    if not hs.Win32.user32.IsWindow(hwnd) or hs.Win32.pid(hwnd) != pid:
        return False
    try:
        from types import SimpleNamespace
        return game_session_token(SimpleNamespace(hwnd=hwnd)) == token
    except hs.PendingError:
        return True


def _same_mask(first, mask):
    return mask is first or mask.dtype == first.dtype and np.array_equal(first, mask)


def _stable(masks):
    import hyol_scheduler as hs
    if len(masks) < 3:
        return False
    first = masks[0]
    if first.dtype.kind in 'bui' and all(_same_mask(first, mask) for mask in masks[1:]):
        return int(first.sum()) >= 50  # All three glyphs coincide, so every pair scores 1.
    return (min(int(mask.sum()) for mask in masks) >= 50
            and all(hs.mask_f1(a, b) >= .92 for a, b in itertools.combinations(masks, 2)))


def _resolver(observations, identities, id_factory=None):
    """Each subset has its own enrollments and shares only pure comparisons."""
    import hyol_scheduler as hs
    from hyol_checkpoints import encode_mask, identity_scorer, assign_identity_scores
    from functools import cache

    score = identity_scorer()
    id_factory = id_factory or (lambda: 'account_'+uuid.uuid4().hex)

    def compare(masks, refs):
        first, *later = masks
        initial = score(first, refs)
        return [initial] + [initial if _same_mask(first, mask) else score(mask, refs) for mask in later]

    @cache
    def original(slot):
        masks = observations[slot]
        if _stable(masks):
            return compare(masks, identities)

    def unresolved(rows):
        return {key for row in rows for key, value in row.items()
                if value >= .80 and identities.get(key, {}).get('has_unresolved_work')}

    def resolve(slots):
        refs = dict(identities)

        def enroll(slot):
            key = id_factory()
            hs.pending_if(key in refs, '新账号标识重复，保留原身份资料')
            mask = observations[slot][0]
            refs[key] = dict(mask=encode_mask(mask), shape=list(mask.shape), account_id=key,
                             display_label=f'账号{len(refs)+1}', origin='automatic_three_frame_observation')

        def rows(slot):
            initial = original(slot)
            if initial is None:
                raise hs.PendingError(f'第{slot}个标签的身份特征未连续三帧确认')
            return initial if len(refs) == len(identities) else compare(observations[slot], refs)

        for slot in slots:
            scores = rows(slot)
            if all(max(row.values(), default=0) < .92 for row in scores):
                if unresolved(scores):
                    raise hs.PendingError(f'第{slot}个标签与历史未决身份相似，先核实原身份')
                enroll(slot)

        def matrices():
            # Identical score matrices have identical winners and assignments.
            # All three observations still participate in stability and scoring.
            samples = list(zip(*(rows(s)[:3] for s in slots)))
            return [dict(zip(slots, row)) for i, row in enumerate(samples) if not i or row != samples[0]]

        # Only add a lookalike if all three frames place each existing match
        # uniquely on a different tab. Never let new candidates influence peers.
        frames = matrices()
        matches = {slot: {key for frame in frames for key, value in frame[slot].items() if value >= .92}
                   for slot in slots}
        owners = {}
        for key in set.union(*matches.values()):
            rankings = [sorted(((row[key], slot) for slot, row in matrix.items()), reverse=True)
                        for matrix in frames]
            winner = rankings[0][0][1]
            if all(best[0] >= .92 and best[1] == winner and (not rest or best[0] > rest[0][0])
                   for best, *rest in rankings):
                owners[key] = winner
        before = len(refs)
        for slot, names in matches.items():
            nearby = unresolved(frame[slot] for frame in frames) if names else set()
            if names and all(owners.get(key, slot) != slot for key in names | nearby):
                enroll(slot)
        if len(refs) != before:
            frames = matrices()
        mapping = assign_identity_scores(frames[0], refs)[0]
        if not mapping or any(assign_identity_scores(frame, refs)[0] != mapping for frame in frames[1:]):
            raise hs.PendingError('账号身份重复或存在歧义，未关联历史断点')
        return mapping, refs

    return resolve


def resolve_observations(observations, identities, *, id_factory=None):
    """Enroll stable glyphs only after three unambiguous one-to-one checks."""
    refs = deepcopy(identities)
    if not observations:
        return {}, refs
    resolve = _resolver(observations, refs, id_factory)
    return resolve(tuple(observations))


def resolve_available_observations(observations, identities):
    """Require the same owner across every largest valid subset of tabs."""
    import hyol_scheduler as hs
    slots = tuple(observations)
    resolve = _resolver(observations, deepcopy(identities))
    common = None
    for size in range(len(slots) - 1, 0, -1):
        for chosen in itertools.combinations(slots, size):
            try:
                mapping, _ = resolve(chosen)
            except hs.PendingError:
                continue
            owners = {(slot, key if key in identities else None) for slot, key in mapping.items()}
            common = owners if common is None else common & owners
        if common is not None:
            break
    hs.require_observation(common, '账号身份重复或存在歧义，没有可独立确认的账号')
    survivors = dict(common)
    mapping, refs = resolve(tuple(s for s in slots if s in survivors))
    return mapping, refs, {s:'账号身份重复或存在歧义，保留本号原断点' for s in slots if s not in mapping}


def _has_unresolved_work(directory, key):
    import hyol_scheduler as hs
    from hyol_checkpoints import read_checkpoint
    stem = hs.slug(key)
    for path in Path(directory).glob('????-??-??/'+stem+'*.json'):
        record = read_checkpoint(path)
        if any(isinstance(row, dict) and row.get('status') == 'pending'
               for ledger in (record.get('actions', {}), record) for row in ledger.values()):
            return True
    return False


def collect_current_identity(scheduler, account, frame=None):
    """Only observe: caller owns the foreground lease and tab selection."""
    import hyol_scheduler as hs
    from hyol_checkpoints import current_identity_mask
    from hyol_team_controls import observation_frames
    masks, badges = [], []
    for frame in observation_frames(scheduler, 5, first=frame if frame is not None else ..., check_stop=True):
        hs.pending_if(getattr(frame, '_hyol_chrome_only', False), '当前标签没有可用游戏内容区域；原始浏览器帧不能登记身份')
        if scheduler.offline_dialog_visible(frame):
            raise hs.AccountOffline(account, '当前标签显示掉线弹窗')
        hs.pending_if(scheduler._generic_active_tab_x(frame) != account.tab_x, '采集身份时当前标签变化，未注册账号')
        masks.append(current_identity_mask(frame, scheduler.templates))
        badges.append(is_captain(scheduler, frame))
        if _stable(masks[-3:]):
            masks, badges = masks[-3:], badges[-3:]
            break
    else:
        if hs.any_visible(scheduler, frame, (
                ('team_result_confirm.bmp',hs.TEAM_BATTLE_RESULT_ROI),
                ('arena_result_confirm.bmp',(651,449,1151,829)),
                ('survival_result_confirm.bmp',(701,519,1151,819)),
                (hs.TEAM_BATTLE_START_TEMPLATE,hs.TEAM_BATTLE_START_ROI)), threshold=.98):
            raise hs.PendingError(f'第{account.index}个标签仍在战斗或结算，姓名不可见；先结束原战斗并回到主界面，保留原记录')
        raise hs.PendingError(f'第{account.index}个标签身份被遮挡或变化')
    observed = getattr(scheduler, '_observed_captain_tabs', {})
    observed[account.tab_x] = all(badges)
    scheduler._observed_captain_tabs = observed
    return masks, frame


def is_captain(scheduler, frame):
    import hyol_scheduler as hs
    from hyol_arena_3v3 import page_visible, captain
    if page_visible(frame,scheduler.templates):return captain(frame,scheduler.templates)
    return any(hs.visible(scheduler, asset, (0,69,45,149), frame, threshold=.95) for asset in (
        'team_personal_leader_core.bmp','team_personal_leader_white_core.bmp',
        'team_personal_leader_text_core_current.bmp'))


def _final_result(scheduler, frame):
    """Require both the finished-battle scroll and its acknowledgement control."""
    import hyol_scheduler as hs
    results = ('team_result_confirm.bmp', 'arena_result_confirm.bmp', 'ranking_result_confirm.bmp')
    for header, roi, cutoff, buttons, controls in (
            ('team_reward_result_header_current.bmp', (700,300,1200,500), .98,
             (hs.TEAM_REWARD_RESULT_TEMPLATE,), hs.TEAM_REWARD_RESULT_ROI),
            ('arena_rankdown_banner.bmp', (700,220,1250,430), .98,
             ('arena_rankdown_confirm.bmp', 'arena_rankdown_confirm_idle_current.bmp'), (800,600,1150,760)),
            ('arena_victory_banner.bmp', hs.ARENA_VICTORY_ROI, .95, results, hs.TEAM_BATTLE_RESULT_ROI),
            ('arena_defeat_banner.bmp', (780,300,1150,650), .95, results, hs.TEAM_BATTLE_RESULT_ROI)):
        found, _, x, y = hs.locate_template(scheduler, header, roi, frame, cutoff)
        if not found:
            continue
        for name in buttons:
            ok, _, bx, by = hs.locate_template(scheduler, name, controls, frame, .98)
            if ok:
                return name, bx, by, (header, x, y)
        if buttons is results:
            break  # The first visible victory/defeat banner owns the shared controls.
    return None


def _tab_title_mask(frame, tab_x):
    # Browser hover changes the pale tab fill when the pointer leaves for the
    # result button. Only title glyphs, never that fill, identify the tab.
    return (np.asarray(frame.crop((tab_x-48,5,tab_x+24,30)).convert('L')) < 105).astype(np.uint8)


def _same_tab_title(left, right):
    import hyol_scheduler as hs
    # Native tab tooltips start at y=28 and add a dark border to this
    # 5..30 crop. Keep every title glyph through y=25 and ignore that edge.
    # Preserve the mask shape and receipt hashes; only comparison is trimmed.
    return np.array_equal(left, right) or hs.mask_f1(left[:21], right[:21]) >= .95


def _result_frames(scheduler, first=...):
    for i in range(3):
        if i:
            scheduler.wait_interruptible(.35)
        scheduler.check_stop()
        scheduler.ensure_window()
        yield first if not i and first is not ... else scheduler.capture()


def _reconcile_result_cleanup(scheduler, account, frame):
    """A restart on the home page closes only matching UI receipts, with no input."""
    import hyol_scheduler as hs
    from hyol_checkpoints import read_checkpoint
    from PIL import Image
    path = scheduler.shared_state_directory/'normal_result_cleanup.json'
    if not path.is_file() or not scheduler.main_ready(frame):
        return frame
    rows = read_checkpoint(path)
    token = game_session_token(scheduler)
    candidates = []
    title = _tab_title_mask(frame,account.tab_x)
    for identifier,row in rows.items():
        before = Path(row.get('before_evidence',''))
        if (row.get('status') != 'pending' or row.get('operation') != 'dismiss_final_result'
                or row.get('session') != token or row.get('tab_x') != account.tab_x
                or not before.is_file()):
            continue
        with Image.open(before) as original:
            if _same_tab_title(_tab_title_mask(original,account.tab_x),title):
                candidates.append(identifier)
    if not candidates:
        return frame
    for frame in _result_frames(scheduler):
        if (scheduler._generic_active_tab_x(frame) != account.tab_x
                or not _same_tab_title(title,_tab_title_mask(frame,account.tab_x))
                or scheduler.offline_dialog_visible(frame) or not scheduler.main_ready(frame)
                or _final_result(scheduler,frame) is not None):
            raise hs.PendingError('原结算关闭后主界面变化，未补记关闭完成')
    after = str(scheduler.save_raw_evidence(frame,account,'normal_member_result','verified'))
    latest = read_checkpoint(path)
    for identifier in candidates:
        hs.pending_if(latest.get(identifier) != rows[identifier], '结算关闭凭据被更新，请重新核实')
        latest[identifier] = dict(rows[identifier],status='done',home_returned=True,
                                 evidence=after,finished_at=hs.now_iso(),reconciled_without_input=True)
    hs.atomic_json(path,latest)
    scheduler.event('normal_member_result_reconciled',account,receipts=candidates,
                    evidence=after,observations=3,content_clicks=0,battle_credit=False,task_credit=False)
    return frame


def dismiss_current_final_result(scheduler, account, frame=None, *, _layers=0,
                                 allow_reward_confirmation=True):
    """Close a normal member result before its hidden name can be identified.

    This is only a UI acknowledgement. Its separate receipt never credits a
    battle, reward, task or account identity, including on a resumed old batch.
    Read-only identity probes retain their zero-content-input contract.
    """
    import hyol_scheduler as hs
    from hyol_checkpoints import read_checkpoint
    read_only = scheduler.no_content_clicks or getattr(scheduler, '_identity_observation_only', False)
    frame = frame if frame is not None else scheduler.capture()
    if read_only:
        return frame
    expected = _final_result(scheduler, frame)
    if expected is None:
        return _reconcile_result_cleanup(scheduler,account,frame)
    if not allow_reward_confirmation and expected[3][0] not in (
            'arena_victory_banner.bmp', 'arena_defeat_banner.bmp'):
        raise hs.PendingError('检查仅可关闭明确的胜负提示，领奖或其他结算保留给原任务核实')
    hs.pending_if(_layers >= 3, '已确认的结算层数超过安全上限，未继续确认')
    title = _tab_title_mask(frame,account.tab_x)

    def require_result(current):
        result = _final_result(scheduler,current)
        if (scheduler.offline_dialog_visible(current)
                or scheduler._generic_active_tab_x(current) != account.tab_x
                or not _same_tab_title(_tab_title_mask(current,account.tab_x),title)
                or result is None or result[0] != expected[0] or result[3][0] != expected[3][0]):
            raise hs.PendingError('队员结算或当前标签变化，未点击确认')

    for frame in _result_frames(scheduler, frame):
        require_result(frame)

    path = scheduler.shared_state_directory/'normal_result_cleanup.json'
    receipts = read_checkpoint(path)
    identifier = uuid.uuid4().hex
    token = game_session_token(scheduler)
    before = str(scheduler.save_raw_evidence(frame, account, 'normal_member_result', 'before'))
    row = dict(status='pending', operation='dismiss_final_result', session=token,
               tab_x=account.tab_x, title_hash=hashlib.sha256(title.tobytes()).hexdigest(), template=expected[0],
               banner=expected[3][0], before_evidence=before, started_at=hs.now_iso(),
               battle_credit=False, task_credit=False, identity='unconfirmed')
    receipts[identifier] = row
    hs.atomic_json(path, receipts)
    scheduler.event('normal_member_result_observed', account, receipt=identifier,
                    evidence=before, observations=3, battle_credit=False)

    # Only the observed tab's finished scroll gets a temporary UI lease.
    with _observed_close(scheduler, account, require_result, '结算确认仅允许当前已观察标签'):
        dx, dy = (62,15) if expected[3][0] == 'arena_rankdown_banner.bmp' else (55,18)
        hs.require_click(scheduler, account, expected[0], hs.TEAM_BATTLE_RESULT_ROI, dx, dy,
                         'normal_member_result_confirm_'+identifier, [expected[0]], threshold=.98,
                         anchor_threshold=.98, missing='队员结算确认按钮已变化')

    deadline = time.monotonic()+12
    stable = 0
    while time.monotonic() < deadline:
        scheduler.check_stop()
        frame = scheduler.capture()
        if (scheduler._generic_active_tab_x(frame) != account.tab_x
                or not _same_tab_title(_tab_title_mask(frame,account.tab_x),title)
                or scheduler.offline_dialog_visible(frame)):
            raise hs.PendingError('队员结算确认后标签或在线状态变化，凭据保留')
        from hyol_identity_overlays import dismiss_identity_overlays
        frame = dismiss_identity_overlays(scheduler,account,frame,only_kind='arena_trial_notice')
        following = _final_result(scheduler,frame)
        if following and following[3][0] != expected[3][0]:
            # Arena defeat and strong loot can each paint a second known
            # acknowledgement. Every layer has its own UI receipt, no credit.
            frame = dismiss_current_final_result(scheduler,account,frame,_layers=_layers+1,
                        allow_reward_confirmation=allow_reward_confirmation)
            # The nested reward acknowledgement has its own bounded wait.
            # Give this outer receipt fresh time to observe the returned page.
            deadline = time.monotonic()+12
            stable = 0
        if following is None:
            # Some acknowledgements return to a known lobby first. Closing
            # that verified parent gives neither battle nor reward credit.
            rankdown = (expected[3][0] == 'arena_rankdown_banner.bmp'
                        and not hs.visible(scheduler, 'arena_rankdown_banner.bmp', (700,220,1250,430), frame, threshold=.95))
            if rankdown or expected[0] == 'ranking_result_confirm.bmp':
                from hyol_identity_overlays import inspect
                target = 'arena_lobby' if rankdown else 'preparation_panel_ranking_page'
                parent = inspect(scheduler, frame)
                if parent is not None and parent[0] == target:
                    options = {} if rankdown else {'only_kind': target}
                    frame = dismiss_identity_overlays(scheduler, account, frame, **options)
                    deadline = time.monotonic()+12
                    stable = 0
        if scheduler.main_ready(frame) and _final_result(scheduler, frame) is None:
            stable += 1
            if stable == 3:
                after = str(scheduler.save_raw_evidence(frame, account, 'normal_member_result', 'verified'))
                receipts = read_checkpoint(path)
                hs.pending_if(receipts.get(identifier) != row, '结算关闭凭据被并发更新，请重新核实')
                receipts[identifier] = dict(row, status='done', home_returned=True,
                                             evidence=after, finished_at=hs.now_iso())
                hs.atomic_json(path, receipts)
                scheduler.event('normal_member_result_closed', account, receipt=identifier,
                                evidence=after, observations=3, battle_credit=False, task_credit=False)
                return frame
        else:
            stable = 0
        scheduler.wait_interruptible(.35)
    raise hs.PendingError('队员结算确认已发送，主界面尚未连续确认；保留关闭凭据')


@contextmanager
def _observation_scope(scheduler, **updates):
    missing = object()
    prior = {}
    # Restoring a bound method onto the instance would hide the class guard.
    if 'content_guard' in updates:
        prior['content_guard'] = scheduler.__dict__.get('content_guard', missing)
    for name in updates:
        if name != 'content_guard':
            prior[name] = scheduler.no_content_clicks if name == 'no_content_clicks' else getattr(scheduler, name, missing)
    try:
        for name, value in updates.items():
            setattr(scheduler, name, value)
        yield
    finally:
        for name, value in prior.items():
            if value is missing:
                scheduler.__dict__.pop(name, None)
            else:
                setattr(scheduler, name, value)


def _observed_close(scheduler, account, verify, mismatch):
    """Scope a single confirmed dialog close, including the fresh dispatch guard."""
    import hyol_scheduler as hs
    original_guard = scheduler.content_guard

    def guard(selected, page_anchors=(), anchor_threshold=None):
        if selected != account:
            raise hs.SafetyError(mismatch)
        current = original_guard(selected, page_anchors, anchor_threshold=anchor_threshold)
        verify(current)
        return current

    return _observation_scope(scheduler, active=account, generic_current_tab_x=account.tab_x,
                              current_account_only=account.name, _verified_current_mask=None, content_guard=guard)


def observe_accounts(scheduler):
    """Read all visible tabs before registering or binding any content action."""
    with _observation_scope(scheduler, _capture_binding_probe=True):
        return _observe_accounts(scheduler)


def _capture_observed_account(scheduler):
    capture = getattr(scheduler, 'capture_account_observation', None)
    with _observation_scope(scheduler, no_content_clicks=True):
        return capture() if callable(capture) else scheduler.capture()


def _select_observed_account(scheduler, account):
    with _observation_scope(scheduler, no_content_clicks=True):
        scheduler.chrome_click(account.tab_x, 10, f'observe_account:{account.index}', account)


def _selected(scheduler, frame, x):
    import hyol_scheduler as hs
    try:
        return scheduler._generic_active_tab_x(frame) == x
    except hs.PendingError:
        return False


def wait_observed_tab(scheduler, account, frame, expected_markers):
    """Wait for a stable selected title before collecting any role pixels."""
    import hyol_scheduler as hs
    from hyol_multi_solo import tab_close_positions
    deadline = time.monotonic() + 3
    stable = 0
    while True:
        scheduler.check_stop()
        hs.pending_if(tab_close_positions(frame) != expected_markers, '身份采集前标签布局改变；未注册账号或点击内容')
        stable = stable + 1 if _selected(scheduler, frame, account.tab_x) else 0
        if stable >= 2:
            return frame
        hs.pending_if(time.monotonic() >= deadline, '切号后标签高亮未稳定，未采集或注册账号')
        scheduler.wait_interruptible(.2)
        frame = _capture_observed_account(scheduler)


def _observe_accounts(scheduler):
    import hyol_scheduler as hs
    from hyol_multi_solo import tab_close_positions, active_tab_centers
    first = tab_close_positions(_capture_observed_account(scheduler))
    scheduler.wait_interruptible(.3)
    hs.pending_if(first != tab_close_positions(_capture_observed_account(scheduler)), '游戏标签位置变化，未注册账号')
    centers = active_tab_centers(first)
    hs.require_observation(1 <= len(centers) <= 6, '当前支持1～6个稳定游戏标签')
    scheduler.config['TabXs'] = ','.join(map(str, centers))
    scheduler._observed_captain_tabs = {}
    scheduler.event('account_scan_started', count=len(centers))
    observations, frames, unavailable = {}, {}, {}
    for slot, x in enumerate(centers, 1):
        scheduler.check_stop()
        account = hs.Account(slot, f'当前窗口标签{slot}', x)
        if slot in getattr(scheduler, '_explicitly_deferred_slots', ()):
            unavailable[slot] = 'user_deferred: 用户要求保留待完成，未切换或操作内容'
            scheduler.event('account_user_deferred', account, content_clicks=0)
            continue
        frame = _capture_observed_account(scheduler)
        if not _selected(scheduler, frame, x):
            _select_observed_account(scheduler, account)
            scheduler.wait_interruptible(.35)
            frame = _capture_observed_account(scheduler)
        try:
            frame = wait_observed_tab(scheduler, account, frame, first)
            if getattr(frame, '_hyol_chrome_only', False):
                raise hs.PendingError('content_surface_unavailable: 当前标签没有游戏内容区域，保留原断点')
            if (scheduler.offline_dialog_visible(frame)
                    or hs.visible(scheduler, 'offline_login_prompt.bmp', (780,450,1140,660), frame, threshold=.98)):
                raise hs.AccountOffline(account, '当前标签显示掉线弹窗')
            from hyol_identity_overlays import dismiss_identity_overlays
            for repaint in range(4):
                clicks_before = scheduler.content_click_count
                try:
                    if not (scheduler.no_content_clicks
                            or getattr(scheduler, '_identity_observation_only', False)):
                        frame = dismiss_identity_overlays(scheduler,account,frame,only_kind='arena_trial_notice')
                        frame = dismiss_current_final_result(scheduler, account, frame)
                        frame = dismiss_identity_overlays(scheduler, account, frame)
                    observations[slot], frames[slot] = collect_current_identity(scheduler, account, frame)
                    break
                except hs.PendingError:
                    fresh = scheduler.capture()
                    # Server broadcasts briefly cover the victory banner. Wait
                    # on this same tab for its positive banner/button pair;
                    # never repeat a receipt after any content input was sent.
                    if (repaint == 3 or scheduler.content_click_count != clicks_before
                            or scheduler._generic_active_tab_x(fresh) != x
                            or scheduler.offline_dialog_visible(fresh)
                            or not any(hs.visible(scheduler, asset, hs.TEAM_BATTLE_RESULT_ROI, fresh, threshold=.98)
                                       for asset in ('team_result_confirm.bmp','arena_result_confirm.bmp'))):
                        raise
                    scheduler.event('account_result_repaint_wait',account,attempt=repaint+1,content_clicks=0)
                    scheduler.wait_interruptible(.75)
                    frame = scheduler.capture()
        except hs.AccountOffline:
            unavailable[slot] = 'offline_prompt'
            scheduler.event('account_disconnected_skipped', account, identity='unconfirmed')
        except hs.PendingError as exc:
            unavailable[slot] = str(exc)
            save = getattr(scheduler,'save_raw_evidence',None)
            evidence = str(save(frame,account,'account_identity_unavailable','pending')) if callable(save) else ''
            scheduler.event('account_identity_pending', account, detail=str(exc),evidence=evidence)
    scheduler._account_observation_frames = frames
    return centers, observations, frames, unavailable


def register_observations(scheduler, observations):
    from hyol_checkpoints import read_checkpoint
    import hyol_scheduler as hs
    path = identity_registry_path(scheduler)
    original = read_checkpoint(path)
    refs = deepcopy(original)
    portable = getattr(scheduler, 'portable_accounts', False)
    context = getattr(scheduler, 'run_context', None)
    # An explicitly continued old run may already carry its own binding.
    # New Start has no binding and always enrolls from this run's live frames.
    if portable and not refs and context is not None and context.binding is not None:
        refs = deepcopy(context.binding['refs'])
    for key, row in refs.items():
        row['has_unresolved_work'] = (False if context is not None or portable
                                      else _has_unresolved_work(scheduler.shared_state_directory, key))
    rejected = {}
    try:
        mapping, refs = resolve_observations(observations, refs)
    except hs.PendingError as exc:
        try:
            mapping, accepted_refs, rejected = resolve_available_observations(observations, refs)
        except hs.PendingError:
            mapping = None
        from hyol_checkpoints import encode_mask, identity_scorer
        scores = identity_scorer()
        save = getattr(scheduler, 'save_raw_evidence', None)
        evidence = {str(slot): str(save(frame, hs.Account(slot, f'当前窗口标签{slot}', 0),
                    'identity_registration', 'pending'))
                    for slot, frame in getattr(scheduler, '_account_observation_frames', {}).items()}
        report = hs.LOGS/f'identity_registration_{_diagnostic_id(scheduler)}.json'
        hs.atomic_json(report, dict(detail=str(exc), evidence=evidence,
            observations={str(slot): [dict(mask=encode_mask(mask), shape=list(mask.shape),
                scores=scores(mask, refs)) for mask in masks]
                for slot, masks in observations.items()}, content_clicks=scheduler.content_click_count))
        scheduler.event('identity_registration_partial' if mapping else 'identity_registration_pending',
                        detail=str(exc), report=str(report), evidence=evidence, unavailable=rejected)
        if mapping is None:
            raise
        refs = accepted_refs
    scheduler._identity_unavailable_reasons = rejected
    for row in refs.values():
        row.pop('has_unresolved_work', None)
    if portable:
        for slot,key in mapping.items():
            refs[key]['display_label'] = f'标签{slot}'
            refs[key]['scope'] = 'current_run'
    # Recheck before merging so an unrelated updater cannot be overwritten.
    hs.pending_if(read_checkpoint(path) != original, '账号注册资料被另一入口更新，请重新观察')
    if refs != original and not scheduler.no_content_clicks:
        hs.atomic_json(path, refs)
    scheduler._dynamic_identity_materials = refs
    return mapping, refs


def discover_accounts(scheduler):
    """Bind current accounts directly to durable identities, including a clean install."""
    import hyol_scheduler as hs
    centers, observations, frames, unavailable = observe_accounts(scheduler)
    mapping, refs = register_observations(scheduler, observations)
    unavailable.update(getattr(scheduler, '_identity_unavailable_reasons', {}))
    accounts = [hs.Account(slot, key, centers[slot-1]) for slot,key in sorted(mapping.items())]
    scheduler.accounts = accounts
    scheduler.by_name = {account.name:account for account in accounts}
    scheduler.identity_candidates = tuple(hs.Account(i+1,key,0) for i,key in enumerate(refs))
    scheduler.state = hs.StateStore([a.name for a in accounts], directory=scheduler.shared_state_directory,
                                    restore_history=getattr(scheduler, 'run_context', None) is None)
    scheduler.available_account_names = {a.name for a in accounts}
    scheduler.joint_identity_bound = set(scheduler.available_account_names)
    scheduler._dynamic_identity_materials = refs
    scheduler._dynamic_identity_masks = {slot:masks[-1] for slot,masks in observations.items() if slot in mapping}
    scheduler._dynamic_identity_names = mapping
    if getattr(scheduler, 'run_context', None):
        scheduler.run_context.remember(centers,mapping,observations,frames,refs,unavailable)
    scheduler._unavailable_reasons = unavailable
    scheduler.config['TabAccountNames'] = ','.join(a.name for a in accounts)
    scheduler.account_logs = {a.name:hs.JsonlLogger(hs.LOGS/'accounts'/(hs.slug(a.name)+'.jsonl')) for a in accounts}
    scheduler.active = None
    tab_map = {a.name:a.tab_x for a in accounts}
    scheduler.state.global_state.update(verified_solo_tab_map=tab_map, tab_map=tab_map.copy())
    if not scheduler.no_content_clicks:
        scheduler.state.save_global()
    scheduler.event('dynamic_accounts_bound', mapping=mapping, unavailable=unavailable,
                    observations=3, content_clicks=getattr(scheduler,'content_click_count',0))
    return centers, mapping, frames, unavailable


def bind_visible_identity(scheduler, anonymous):
    """Enroll the already-selected current account, preserving old anonymous guards."""
    import hyol_scheduler as hs
    from hyol_checkpoints import joint_identity_assignment
    from hyol_identity_overlays import dismiss_identity_overlays
    # The quiz result may have an unclaimed reward. Its name glyph is visible
    # under a recognized dim layer, so observe it directly rather than closing
    # the result merely to establish identity.
    from PIL import Image
    from hyol_quiz import result_visible
    capture = getattr(scheduler, 'capture', None)
    frame = capture() if callable(capture) else None
    quiz_result = isinstance(frame, Image.Image) and result_visible(scheduler,frame)
    if not quiz_result:
        frame = (dismiss_current_final_result(scheduler, anonymous, frame)
                 if frame is not None else dismiss_current_final_result(scheduler, anonymous))
        frame = dismiss_identity_overlays(scheduler, anonymous, frame)
    masks, _frame = collect_current_identity(scheduler, anonymous, frame)
    try:
        mapping, _refs = register_observations(scheduler, {anonymous.index:masks})
    except hs.PendingError:
        # Similar server glyphs may need the complete simultaneous assignment.
        # This scope permits only observed title tabs; game content remains
        # disabled until the original selected role has been observed again.
        read_only = getattr(scheduler, 'no_content_clicks', True)
        observation_only = getattr(scheduler, '_identity_observation_only', False)
        try:
            if getattr(scheduler, 'config', None) is None:
                raise  # No verified scope for inspecting other tabs.
            hs.pending_if(scheduler.config.get('CurrentWindowOnly') == '1', '独立任务仅运行当前窗口；本窗口身份不能唯一确认，未切换其他标签')
            scheduler.no_content_clicks = True
            scheduler._identity_observation_only = True
            _centers, observations, _frames, _unavailable = observe_accounts(scheduler)
            hs.pending_if(anonymous.index not in observations, '原当前账号未连续确认，未启动任务')
            scheduler.chrome_click(anonymous.tab_x,10,'restore_current_account_observation',anonymous)
            scheduler.wait_interruptible(.8)
            fresh, _frame = collect_current_identity(scheduler,anonymous)
        finally:
            scheduler.no_content_clicks = read_only
            scheduler._identity_observation_only = observation_only
        mapping, refs = register_observations(scheduler,observations)
        hs.pending_if(anonymous.index not in mapping, '原当前账号未连续确认，未启动任务')
        current = {slot:rows[-1] for slot,rows in observations.items()}
        for mask in fresh:
            current[anonymous.index] = mask
            hs.pending_if(joint_identity_assignment(current,refs)[0] != mapping, '返回原标签后身份变化，未启动任务')
        scheduler._dynamic_identity_masks = current
        scheduler._dynamic_identity_masks[anonymous.index] = fresh[-1]
    else:
        # A new single-role binding must not inherit an earlier tab assignment.
        scheduler._dynamic_identity_masks = {anonymous.index:masks[-1]}
    scheduler._dynamic_identity_names = mapping
    hs.pending_if(anonymous.index not in mapping, '当前窗口身份仍有歧义，保留原断点；未启动其他账号任务')
    return mapping[anonymous.index]


def verify_dynamic_identity(scheduler, account, frame):
    from hyol_checkpoints import current_identity_mask, joint_identity_assignment
    refs = scheduler._dynamic_identity_materials
    expected = scheduler.state.aliases.get(account.name, account.name)
    bound = getattr(scheduler, '_dynamic_identity_names', {})
    cache = getattr(frame, '_hyol_observations', None)
    key = ('dynamic_identity', expected, account.index, account.tab_x, id(refs),
           id(getattr(scheduler,'_dynamic_identity_masks',None)), tuple(bound.items()))
    if cache is not None and key in cache:
        return cache[key]
    mask = current_identity_mask(frame, scheduler.templates)
    masks = dict(getattr(scheduler, '_dynamic_identity_masks', {}))
    masks[account.index] = mask
    mapping, matrix, _gap = joint_identity_assignment(masks, refs)
    result = (mapping.get(account.index) == expected
            and all(mapping.get(slot) == key for slot,key in bound.items())
            and scheduler._generic_active_tab_x(frame) == account.tab_x), matrix.get(account.index, {})
    if cache is not None:
        cache[key] = result
    return result
