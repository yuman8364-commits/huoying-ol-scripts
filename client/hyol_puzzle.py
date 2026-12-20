"""Weekend Ninja Puzzle: three daily difficulties using the supplied solver.

The client owns account selection, page entry, reward evidence and navigation.
The legacy solver is permitted to run only on the yellow Start Game page.
An uncertain in-flight puzzle is reconciled, never started a second time.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import time
import uuid

import numpy as np
from PIL import Image

import hyol_scheduler as hs
from hyol_checkpoints import read_checkpoint
from hyol_puzzle_backend import PuzzleScriptSession, verify_executable, backend_path, require_account_tab
from hyol_vision import channel_bounds


@dataclass(frozen=True)
class Difficulty:
    key: str
    label: str
    index: int
    grid: int


DIFFICULTIES = (Difficulty('easy', '简单', 0, 4), Difficulty('normal', '普通', 1, 5),
                Difficulty('hard', '困难', 2, 6))
MAX_SCRIPT_SECONDS = 240
IN_FLIGHT = ('solving', 'await_claim', 'claim_pending')
# The supplied activity notice starts/ends at 05:00. Use that same operational
# day boundary so a midnight restart cannot consume the previous day's request.
ACTIVITY_BOUNDARY_HOUR = 5


def activity_day(at=None):
    return ((at or datetime.now()) - timedelta(hours=ACTIVITY_BOUNDARY_HOUR)).date().isoformat()


def _claimed_count(record, day):
    if not isinstance(record, dict) or record.get('game_day') != (day or activity_day()):
        return 0
    rows = record.get('difficulties', {})
    if not isinstance(rows, dict):
        return 0
    return sum(1 for d in DIFFICULTIES if isinstance(row := rows.get(d.key), dict)
               and row.get('claimed') is True and row.get('solved') is True and row.get('claim_evidence'))


def progress_complete(record, day=None):
    return _claimed_count(record, day) == len(DIFFICULTIES) and record.get('status') == 'done'


def normalize_weekend_record(record, day=None):
    """Invalidate only the old aggregate gate, preserving all Daruma fields."""
    if record.get('status') == 'done' and not progress_complete(record.get('puzzle'), day):
        if record.get('task_completed') and record.get('home_returned'):
            record.setdefault('legacy_daruma_finished', True)
            if not record.get('daruma_game_day') and record.get('finished_at'):
                try:
                    record['daruma_game_day'] = activity_day(datetime.fromisoformat(record['finished_at']))
                except (ValueError, TypeError):
                    pass
        record.update(status='new', task_completed=False, home_returned=False)
    return record


def weekend_verified(record, day=None, *, require_daruma=False):
    from hyol_checkpoints import complete
    day = day or activity_day()
    if not complete(record) or not progress_complete(record.get('puzzle'), day):
        return False
    if not require_daruma:
        return True
    if record.get('daruma_game_day') != day:
        return False
    from hyol_daruma_task import verified
    return verified(record, require_checkpoint=record.get('daruma_engine') == 'standalone')


def _match(r, name, frame=None, roi=hs.VIEW, threshold=.95):
    if not (hs.ASSETS / name).is_file():
        return False, 0., 0, 0
    return r.scheduler.template(name, roi, frame, threshold=threshold)


def _visible(r, name, frame, roi=hs.VIEW, threshold=.95):
    return (hs.ASSETS / name).is_file() and hs.visible(r.scheduler, name, roi, frame, threshold)


def _locate(r, name, frame, threshold=.95):
    if not (hs.ASSETS / name).is_file():
        return False, 0., 0, 0
    return hs.locate_template(r.scheduler, name, hs.VIEW, frame, threshold)


def select_layout(r, frame):
    found, _, x, y = _locate(r, 'puzzle_select_title.bmp', frame)
    if not found:
        return None
    # The title plus all three distinct rows identify the page, not a generic X.
    for diff in DIFFICULTIES:
        roi = (x-170, y+70+80*diff.index, x-35, y+125+80*diff.index)
        if not _visible(r, 'puzzle_'+diff.key+'_label.bmp', frame, roi):
            return None
    return x, y


def row_rois(layout, diff):
    x, y = layout
    return ((x+192, y+108+80*diff.index, x+300, y+173+80*diff.index),
            (x+113, y+117+80*diff.index, x+200, y+163+80*diff.index))


def claim_state(r, frame, layout, diff):
    start, claim = row_rois(layout, diff)
    label = _match(r, 'puzzle_claim_text.bmp', frame, claim)
    start_match = _match(r, 'puzzle_row_start.bmp', frame, start, .93)
    if not start_match[0]:
        return 'unknown'
    _, _, sx, sy = start_match
    control = frame.crop((sx+12, sy+6, sx+72, sy+28))
    red, green, blue = np.asarray(control if control.mode == 'RGB' else control.convert('RGB'),
                                  dtype=np.int16).transpose(2, 0, 1)
    if np.mean((blue > 120) & (blue-red > 35) & (blue-green > 15)) < .12:
        return 'unknown'
    if _visible(r,'puzzle_claimed_text.bmp',frame,claim,.97):
        return 'claimed'
    if not label[0]:
        return 'unknown'
    # Exclude the golden border and white lettering; dimming the whole modal
    # also fails the still-blue Start control above. Grey alone proves nothing.
    _, _, x, y = label
    low, peak = channel_bounds(frame.crop((x-8, y-3, x+44, y+21)))
    colorful = float(np.mean((peak-low > 65) & (peak > 110)))
    gray = _visible(r, 'puzzle_claim_gray.bmp', frame, claim, .97)
    if gray and colorful < .18:
        return 'gray'
    if colorful >= .22:
        return 'active'
    return 'unknown'


def game_layout(r, frame):
    found, _, x, y = _locate(r, 'puzzle_game_anchor.bmp', frame)
    if not found:
        shell, _, sx, sy = _locate(r, 'puzzle_game_shell_core.bmp', frame, .98)
        if not shell:
            return None
        # A delegated tile drag can cover the central scroll. The independent
        # outer artwork and the close control still locate the same board.
        x, y = sx+534, sy+123
    left = (x-448, y-32, x-21, y+394)
    close = (x+390, y-122, x+450, y-55)
    if not (1 <= left[0] < left[2] < 1919 and 69 <= left[1] < left[3] < 1031):
        return None
    if not _visible(r, 'puzzle_game_close.bmp', frame, close):
        return None
    return left, close


def board_error(reference, current, grid):
    """Compare tile interiors, excluding the yellow Start overlay and seams."""
    if reference.size != current.size or not 4 <= grid <= 6:
        return float('inf')
    w, h = reference.size
    radius = min(12, round(min(w,h)/grid*.14))
    # Only immutable snapshots have a cache. A mutable image is always read anew.
    cache = getattr(reference, '_hyol_observations', {})
    key = ('puzzle_tiles', grid)
    def tiles(image, cells):
        pixels = np.asarray(image if image.mode == 'RGB' else image.convert('RGB'))
        return np.array([pixels[y-radius:y+radius,x-radius:x+radius] for x,y in cells])
    if key not in cache:
        ref = reference if reference.mode == 'RGB' else reference.convert('RGB')
        xs = [round((i+.5)*w/grid) for i in range(grid)]
        ys = [round((i+.5)*h/grid) for i in range(grid)]
        cells = [(x,y) for y in ys for x in xs
                 if not (x+radius >= w-100 and h*.38 <= y+radius and y-radius <= h*.57)]
        # The original RGB standard deviation must reach 20. Accumulate
        # its two integer moments without a full-size floating-point image.
        # A 427 x 426 RGB board exceeds 32-bit sums of squared intensities.
        counts = np.asarray(ref.histogram(), dtype=np.int64).reshape(3,256).sum(axis=0)
        values = np.arange(256, dtype=np.int64)
        n = w*h*3
        detailed = n*int(counts @ (values**2)) - int(counts @ values)**2 >= (20*n)**2
        samples = tiles(ref,cells) if radius and cells and detailed else None
        cache[key] = cells, samples
    cells, samples = cache[key]
    if samples is None:
        return float('inf')
    delta = np.subtract(samples, tiles(current,cells), dtype=np.int16)
    np.abs(delta, out=delta)
    # Every tile has at most 24×24 RGB pixels. All sums fit in int32 and
    # share one denominator, so divide just the worst tile's exact sum.
    return int(delta.sum(axis=(1,2,3), dtype=np.int32).max()) / samples[0].size


def activity_ledger_path(scheduler, account, day):
    """Reuse only positively matched activity identities across fresh runs."""
    materials = getattr(scheduler, '_dynamic_identity_materials', {})
    material = materials.get(account.name) if isinstance(materials, dict) else None
    if not isinstance(material, dict) or not material.get('mask') or not material.get('shape'):
        return scheduler.state.directory / 'weekend_puzzle' / day / (hs.slug(account.name)+'.json'), False
    from hyol_checkpoints import decode_mask, identity_mask_scores
    context = getattr(scheduler, 'run_context', None)
    root = Path(context.identity_directory if context else scheduler.shared_state_directory)/'activities'/'puzzle'
    def unresolved(owner, except_day=None):
        return any(row.get('phase') in IN_FLIGHT
                   for path in root.glob('????-??-??/'+owner+'.json') if path.parent.name != except_day
                   for row in read_checkpoint(path).get('difficulties', {}).values())

    registry_path = root/'identities.json'
    registry = read_checkpoint(registry_path)
    mask = decode_mask(material['mask'],tuple(material['shape']))
    scores = identity_mask_scores(mask,registry)
    ranked = sorted(scores,key=scores.get,reverse=True)
    if ranked and scores[ranked[0]] >= .92:
        hs.pending_if(len(ranked)>1 and scores[ranked[0]]-scores[ranked[1]] < .08, '拼图活动身份记录存在歧义，不重开或领取')
        owner=ranked[0]
    else:
        for candidate,value in scores.items():
            if value < .80:
                continue
            hs.pending_if(unresolved(candidate), '拼图活动身份与未决记录相似，保留原断点')
        owner=uuid.uuid4().hex
        registry[owner]=dict(mask=material['mask'],shape=material['shape'])
        hs.atomic_json(registry_path,registry)
    hs.pending_if(unresolved(owner, day), '拼图有上个活动日的未决开始或领奖；保留原票据')
    return root/day/(owner+'.json'), True


class PuzzleRun:
    def __init__(self, runner, *, session_factory=PuzzleScriptSession, at=None):
        self.r, self.s, self.account = runner, runner.scheduler, runner.account
        self.session_factory = session_factory
        self.day = activity_day(at)
        self.parent = runner.record('weekend')
        previous = self.parent.get('puzzle', {})
        if (previous and previous.get('game_day') != self.day
                and any(row.get('phase') in ('solving', 'claim_pending')
                        for row in previous.get('difficulties', {}).values())):
            raise hs.PendingError('拼图有上个活动日的未决开始或领奖；保留原票据，先核实原结果')
        self.path, matched_identity = activity_ledger_path(self.s,self.account,self.day)
        current = read_checkpoint(self.path)
        hs.pending_if(current and current.get('account') != self.account.name and not matched_identity,
                      '拼图断点账号与实名绑定不一致，未操作游戏')
        if current and previous.get('game_day') == self.day and previous != current:
            # The canonical activity ledger is saved before its daily view.
            # Only a view explicitly linked to that ledger may lag behind it.
            hs.require_observation(previous.get('ledger_path') == str(self.path), '拼图存在不同来源的断点，先核实原结果')
        self.record = current or (previous if previous.get('game_day') == self.day else {}) or dict(
            version=1, account=self.account.name, game_day=self.day, status='new', difficulties={})
        self.record['ledger_path'] = str(self.path)
        self.record['current_run_account'] = self.account.name
        self.record.setdefault('difficulties', {})
        for diff in DIFFICULTIES:
            self.record['difficulties'].setdefault(diff.key, dict(phase='ready', solved=False, claimed=False))
        self.parent['puzzle'] = self.record

    def save(self):
        self.record['updated_at'] = hs.now_iso()
        hs.atomic_json(self.path, self.record)
        self.parent['puzzle'] = self.record
        self.r.save()

    def evidence(self, frame, label, phase='pending'):
        return str(self.s.save_raw_evidence(frame, self.account, label, phase))

    def capture(self):
        self.s.check_input_pause()
        frame = self.s.capture()
        require_account_tab(self.s, self.account, frame)
        return frame

    def click(self, *args, **kwargs):
        self.capture()
        return self.r.click(*args, **kwargs)

    def action(self, diff, suffix):
        label = f'puzzle_{hs.slug(self.account.name)}_{self.day}_{diff.key}_{suffix}'
        attempt = self.record['difficulties'][diff.key].get('attempt',1)
        return label+f'_attempt_{attempt}' if suffix=='start' and attempt>1 else label

    def close_board(self, frame, label):
        layout = game_layout(self.r, frame)
        hs.require_observation(layout, '拼图关闭前未确认当前游戏页')
        self.click('puzzle_game_close.bmp', layout[1], 18, 18, label,
                     ['puzzle_game_anchor.bmp'], threshold=.95, anchor_threshold=.95)
        self.r.wait('puzzle_select_title.bmp', hs.VIEW, 10)

    def _selection(self):
        frame = self.capture()
        return frame, select_layout(self.r, frame)

    def open_selection(self):
        frame, layout = self._selection()
        if layout:
            return frame, layout
        if game_layout(self.r, frame):
            hs.pending_if(any(row.get('phase') == 'solving' for row in self.record['difficulties'].values()), '原拼图仍在进行，不能切换难度')
            hs.require_observation(_visible(self.r, 'puzzle_game_start.bmp', frame), '拼图游戏已经开始但缺少当前难度断点，保留现场')
            self.close_board(frame, 'puzzle_close_unstarted')
            frame, layout = self._selection()
            if layout:
                return frame, layout
        from hyol_daruma import _open_weekend
        _open_weekend(self.r)
        frame = self.capture()
        matched, _, x, y = _locate(self.r, 'puzzle_entry_title.bmp', frame)
        if not matched:
            from hyol_weekend import WeekendUnavailable, puzzle_replaced_by_known_activities
            actions = self.s.state.accounts.get(self.account.name, {}).get('actions', {})
            pending = (any(row.get('phase') not in ('ready','done')
                           for row in self.record['difficulties'].values())
                       or any(key.startswith('puzzle_') and isinstance(row,dict)
                              and row.get('status') == 'pending' for key,row in actions.items()))
            if not pending and puzzle_replaced_by_known_activities(self.r, frame):
                self.s.wait_interruptible(.25)
                frame = self.capture()
                if puzzle_replaced_by_known_activities(self.r, frame):
                    proof = self.evidence(frame, 'puzzle_not_in_current_rotation', 'verified')
                    reason = '本期展示忍者任务、骰子手气王和达摩，未提供忍者拼图；本轮跳过拼图'
                    self.record['availability'] = dict(status='not_offered', evidence=proof, reason=reason)
                    self.save()
                    raise WeekendUnavailable(reason)
            raise hs.PendingError('周末福利中未确认忍者拼图入口；可能尚未开放')
        self.click('daruma_go.bmp', (x+425,y+45,x+555,y+99), 47,18,
                     'puzzle_open_selection', ['puzzle_entry_title.bmp'], threshold=.94)
        self.r.wait('puzzle_select_title.bmp', hs.VIEW, 10)
        frame, layout = self._selection()
        hs.require_observation(layout, '忍者拼图三个难度的选择页未确认')
        return frame, layout

    def enter_board(self, diff, layout, row):
        start, _ = row_rois(layout, diff)
        row.update(phase='prepared', entered_at=hs.now_iso())
        self.save()
        self.click('puzzle_row_start.bmp', start, 40,19, self.action(diff,'enter'),
                     ['puzzle_select_title.bmp'], threshold=.94, anchor_threshold=.95)
        self.r.wait('puzzle_game_start.bmp', hs.VIEW, 30)
        return self._preview(diff,row,resuming=False)

    def prepared_board(self, diff, row):
        if row.get('phase')!='prepared' or not row.get('entered_at'):
            return None
        hs.require_observation(row.get('loading_recovery',{}).get('status')!='pending', '原加载页关闭请求未核实，不能启动拼图')
        return self._preview(diff,row,resuming=True)

    def _preview(self, diff, row, *, resuming):
        # A slow load can complete after the entry wait. Refresh its evidence
        # without repeating either the original entry or the Start click.
        frame = self.capture()
        board = game_layout(self.r, frame)
        if not board or not _visible(self.r, 'puzzle_game_start.bmp', frame):
            hs.require_observation(resuming, '未进入该难度的开始拼图页面，未启动解题')
            return None
        suffix = '_prepared_resumed' if resuming else '_prepared'
        row['reference_evidence'] = self.evidence(frame, 'puzzle_'+diff.key+suffix)
        self.save()
        return frame, board

    def _outcome(self, frame, diff, row, *, stopped=False):
        if _visible(self.r, 'puzzle_success_text.bmp', frame, hs.VIEW, .97):
            key, label = 'success', 'success_after_stop' if stopped else 'success'
        elif not stopped and _visible(self.r, 'puzzle_timeout_banner.bmp', frame, hs.VIEW, .97):
            key, label = 'timeout', 'timeout_observed'
        else:
            selection = select_layout(self.r, frame)
            if not selection or claim_state(self.r, frame, selection, diff) != 'active':
                return None
            key, label = 'solved', 'claim_after_stop' if stopped else 'claim_ready'
        row[key+'_evidence'] = self.evidence(frame, f'puzzle_{diff.key}_{label}', 'verified')
        return key

    def observe_result_after_stop(self, session, diff, row):
        """Stop all delegated input first, then inspect a bounded finish repaint."""
        session.close()
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            try:
                current=self.capture()
            except (hs.SafetyError,hs.PendingError):
                return False
            if self._outcome(current, diff, row, stopped=True):
                return True
            self.s.wait_interruptible(.15)
        return False

    def solve(self, diff, row, frame, layout):
        reference = frame.crop(layout[0])
        reference._hyol_observations = {}
        with self.session_factory(self.s, self.account) as session:
            # The intent is persisted after native settings are verified and
            # immediately before the first delegated game input.
            start = self.action(diff,'start')
            self.s.state.set_action(self.account.name, start, 'pending',
                                    '已核实开始页面；即将委托原程序自动识别解题')
            row.update(phase='solving',solver='legacy',operation_id=uuid.uuid4().hex,
                       script_started_at=hs.now_iso(),external_input_count=None,
                       start_action=start)
            self.save()
            session.start()
            began=time.monotonic()
            deadline, dispersed, stable = began+MAX_SCRIPT_SECONDS, False, 0
            while time.monotonic() < deadline:
                try:
                    current = self.capture()
                except hs.SafetyError:
                    # The supplied program may show its own UI on completion.
                    # Stop all delegated input before looking for a positive
                    # game result; foreign foreground never supplies evidence.
                    if self.observe_result_after_stop(session,diff,row):
                        break
                    raise
                outcome = self._outcome(current, diff, row)
                if outcome == 'timeout':
                    self.save()
                    # Keep the started phase. Reconcile owns the positively
                    # failed round and its bounded retry, after the job stops.
                    return
                if outcome:
                    break
                try:
                    session.check_running()
                    if hs.Win32.foreground() != self.s.hwnd:
                        raise hs.SafetyError('拼图解题期间游戏前台窗口发生变化，已停止原解题程序')
                except hs.SafetyError:
                    if self.observe_result_after_stop(session,diff,row):
                        break
                    raise
                board = game_layout(self.r, current)
                if not board:
                    if time.monotonic()-began<8:
                        self.s.wait_interruptible(.15)
                        continue
                    raise hs.PendingError('原解题程序运行后页面未知；未计入完成')
                if board[0] != layout[0]:
                    raise hs.SafetyError('拼图游戏区域发生变化，停止原解题程序')
                if _visible(self.r, 'puzzle_game_start.bmp', current):
                    hs.pending_if(dispersed, '本局结束后重新出现开始按钮，结果未核实；不自动重开')
                else:
                    error = board_error(reference, current.crop(board[0]), diff.grid)
                    dispersed = dispersed or error > 18
                    stable = stable+1 if dispersed and error <= 7 else 0
                    if stable >= 3:
                        row['assembled_evidence'] = self.evidence(current, 'puzzle_'+diff.key+'_assembled', 'verified')
                        break
                self.s.wait_interruptible(.15)
            else:
                raise hs.PendingError('拼图解题超时，保留原局；不重复开始')
        row['phase'] = 'await_claim'
        self.save()

    def reconcile(self, diff, row):
        frame = self.capture()
        if _visible(self.r,'puzzle_success_text.bmp',frame,hs.VIEW,.97):
            hs.require_observation(row.get('phase') in ('solving','await_claim'), '拼图成功弹窗缺少当前难度开始断点，保留现场')
            row['success_evidence']=self.evidence(frame,'puzzle_'+diff.key+'_success','verified')
            row['phase']='await_claim';self.save()
            action=self.action(diff,'success_confirm')
            self.click('puzzle_success_confirm.bmp',(880,560,1040,650),40,14,action,
                       ['puzzle_success_text.bmp'],irreversible=True,threshold=.95,anchor_threshold=.97)
            hs.require_observation(self.s.wait_absent('puzzle_success_text.bmp',hs.VIEW,8,threshold=.97), '拼图成功确认后弹窗仍在，保留原确认票据')
            self.s.commit_action(self.account,action,'本难度成功弹窗已确认并消失')
            frame=self.capture()
        if _visible(self.r,'puzzle_timeout_banner.bmp',frame,hs.VIEW,.97):
            hs.require_observation(row.get('operation_id') and row.get('phase')=='solving', '时间到页面缺少本账号本难度开始票据，保留现场')
            failure=self.evidence(frame,'puzzle_'+diff.key+'_timeout','verified')
            action=row.get('start_action') or self.action(diff,'start')
            row.setdefault('attempt_history',[]).append(dict(operation_id=row.get('operation_id'),
                action=action,result='timeout',evidence=failure,at=hs.now_iso()))
            self.s.commit_action(self.account,action,'本局时间到已核实；未通关、未领奖')
            if row.get('attempt',1)>=3:
                self.save()
                raise hs.PendingError('该难度三次有凭据失败，停止重试并保留记录')
            found, _, x, y = _locate(self.r, 'puzzle_game_close.bmp', frame)
            if not found:
                self.save()
                raise hs.PendingError('时间到已核实，关闭按钮未知，未重开')
            self.click('puzzle_game_close.bmp',(x-2,y-2,x+45,y+45),18,18,
                       self.action(diff,'close_failed'),['puzzle_timeout_banner.bmp'],threshold=.95)
            self.r.wait('puzzle_select_title.bmp',hs.VIEW,10)
            current, selection = self._selection()
            hs.require_observation(selection and claim_state(self.r,current,selection,diff)=='gray', '失败后原难度与未领奖状态尚未核实，不重开')
            row.update(attempt=row.get('attempt',1)+1,phase='ready',solved=False,claimed=False)
            self.save()
            prepared,board=self.enter_board(diff,selection,row)
            self.solve(diff,row,prepared,board)
            return self.reconcile(diff,row)
        selection = select_layout(self.r, frame)
        if selection and claim_state(self.r, frame, selection, diff) == 'active':
            return frame, selection
        board = game_layout(self.r, frame)
        reference_path = Path(row.get('reference_evidence', ''))
        if board and reference_path.is_file():
            hs.pending_if(row.get('solver') == 'native' and row.get('phase') == 'solving',
                          '原局仍在进行；已改用用户现有拼图脚本，先保留原局或核实时间到，不重发开始')
            if row.get('assembled_evidence') or row.get('success_evidence'):
                with Image.open(reference_path) as reference:
                    assembled = board_error(reference.crop(board[0]), frame.crop(board[0]), diff.grid) <= 7
                    if assembled or row.get('success_evidence'):
                        self.close_board(frame, self.action(diff, 'close_solved'))
                        current, selection = self._selection()
                        if selection:
                            return current, selection
        if row.get('phase') == 'claim_pending' and selection:
            return frame, selection
        raise hs.PendingError('原拼图的结果尚未核实；保留原局和开始票据，不再次调用解题')

    def claim(self, diff, row, frame, layout):
        label = self.action(diff, 'claim')
        state = self.s.state.action_status(self.account.name, label)
        before_path = Path(row.get('claim_before_evidence', ''))
        prior_active = False
        if before_path.is_file():
            with Image.open(before_path) as before:
                prior_layout = select_layout(self.r, before)
                prior_active = bool(prior_layout and claim_state(self.r, before, prior_layout, diff) == 'active')
        current = claim_state(self.r, frame, layout, diff)
        if state == 'pending' or row.get('phase') == 'claim_pending':
            hs.require_observation(prior_active and current == 'claimed', '拼图原领奖结果未知，禁止重复点击领取')
        else:
            hs.require_observation(current == 'active', '拼图未出现可领取奖励；灰色按钮不能证明完成或已领取')
            row.update(solved=True, phase='claim_pending',
                       solved_evidence=self.evidence(frame, 'puzzle_'+diff.key+'_solved', 'verified'),
                       claim_before_evidence=self.evidence(frame, 'puzzle_'+diff.key+'_before_claim'))
            self.s.commit_action(self.account, self.action(diff,'start'), '该难度可领取奖励，通关已核实')
            self.save()
            _, roi = row_rois(layout, diff)
            self.click('puzzle_claim_text.bmp', roi,17,8,label,
                         ['puzzle_select_title.bmp'], irreversible=True, threshold=.94,
                         anchor_threshold=.95)
        deadline, stable = time.monotonic()+8, 0
        while time.monotonic() < deadline:
            last, found = self._selection()
            valid = bool(found and claim_state(self.r, last, found, diff) == 'claimed')
            stable = stable+1 if valid else 0
            if stable >= 3:
                break
            self.s.wait_interruptible(.2)
        else:
            raise hs.PendingError('拼图领取后未连续确认已领取文字，保留原领奖票据')
        self.s.commit_action(self.account, label, '原可领取按钮已变为已领取，三帧难度页和开始按钮仍确认')
        row.update(phase='done', solved=True, claimed=True, finished_at=hs.now_iso(),
                   claim_evidence=self.evidence(last, 'puzzle_'+diff.key+'_claimed', 'verified'))
        self.save()
        self.r.event('puzzle_difficulty_complete', difficulty=diff.label, game_day=self.day,
                     evidence=row['claim_evidence'])

    def run(self):
        if datetime.fromisoformat(self.day).weekday() < 5:
            from hyol_weekend import WeekendUnavailable
            raise WeekendUnavailable('本期周末拼图未通过活动公告05:00日期门；保留待处理')
        if progress_complete(self.record, self.day):
            if self.record.get('last_error'):
                self.record['last_error']='';self.save()
            self.r.event('puzzle_daily_already_complete', game_day=self.day)
            return
        if self.session_factory is not None:
            verify_executable(backend_path())
        self.record['status'] = 'running'
        self.save()
        request = getattr(self.r, 'training_request', None)
        request = request if isinstance(request, dict) and request.get('task') == 'puzzle' else None
        rows = self.record['difficulties']
        def claimed_keys(*, scripted=False):
            return {d.key for d in DIFFICULTIES if rows[d.key].get('claimed') and rows[d.key].get('claim_evidence')
                    and (not scripted or rows[d.key].get('origin')!='observed_claimed')}
        if request is not None:
            claimed_before = set(request.setdefault('base_difficulties', sorted(claimed_keys())))
            request.update(available=len(DIFFICULTIES)-len(claimed_before), quantity_state='verified')
            self.r.save()
        try:
            for diff in DIFFICULTIES:
                if request is not None and len(claimed_keys(scripted=True)-claimed_before) >= request['required']:
                    break
                row = rows[diff.key]
                if row.get('claimed') and row.get('claim_evidence'):
                    continue
                self.s.check_input_pause()
                prepared=self.prepared_board(diff,row)
                resume = row.get('phase') in IN_FLIGHT
                if not resume and not prepared:
                    frame, layout = self.open_selection()
                    state = claim_state(self.r, frame, layout, diff)
                    hs.require_observation(state != 'unknown', '拼图领奖按钮状态无法核实；未开始挑战')
                    if state == 'claimed':
                        for _ in range(2):
                            self.s.wait_interruptible(.2)
                            frame, checked = self._selection()
                            if not checked or claim_state(self.r,frame,checked,diff)!='claimed':
                                raise hs.PendingError('已领取文字未连续确认，未重开该难度')
                        row.update(phase='done',solved=True,claimed=True,origin='observed_claimed',
                                   claim_evidence=self.evidence(frame,'puzzle_'+diff.key+'_already_claimed','verified'))
                        self.save()
                        continue
                    if state != 'active':
                        prepared = self.enter_board(diff, layout, row)
                if prepared and not resume:
                    self.solve(diff, row, *prepared)
                if prepared or resume:
                    frame, layout = self.reconcile(diff, row)
                self.claim(diff, row, frame, layout)
            total = len(DIFFICULTIES)
            completed = _claimed_count(self.record, self.day)
            finished = completed == total
            self.record.update(status='done' if finished else 'pending', finished_at=hs.now_iso(),last_error='')
            if request is not None:
                request['settled'] = len(claimed_keys(scripted=True)-claimed_before)
                request['scheduled'] = min(request['required'],request['available'])
            self.save()
            frame, layout = self._selection()
            progress = '三个难度奖励已核实' if finished else f'拼图今日已核实领奖 {completed}/{total} 个难度'
            hs.require_observation(layout, progress+'，难度页退出仍待处理')
            x, y = layout
            self.click('puzzle_select_close.bmp', (x+275,y-5,x+330,y+65),18,18,
                         'puzzle_close_selection_complete', ['puzzle_select_title.bmp'], threshold=.95)
            summary = dict(game_day=self.day, completed_difficulties=completed,
                           external_input_count=getattr(self.s, 'external_input_count', 0))
            if finished:
                self.r.event('puzzle_daily_complete', **summary)
            else:
                self.r.event('daily_task_partial_complete', task='puzzle', task_completed=False,
                             completed=completed, remaining=total-completed, detail=progress, **summary)
        except BaseException as exc:
            self.record.update(status='pending', last_error=str(exc))
            self.save()
            raise


def run(r):
    PuzzleRun(r).run()
