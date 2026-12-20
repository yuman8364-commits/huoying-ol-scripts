"""Discover preformed teams, run their captains, then verified solo play."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from pathlib import Path
from dataclasses import replace
from PIL import Image
import time
import re
import json
import hashlib
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from functools import lru_cache
from itertools import accumulate, permutations

import hyol_scheduler as hs
from hyol_team_controls import (captain_proof, combat_visible, observation_frames, managed_verified,
                                member_names as _names, same_named_members, team_result)
from hyol_checkpoints import complete, decode_mask, encode_mask, read_checkpoint
from hyol_daily_common import checkpoint as save_checkpoint, configure_scheduler
from hyol_daily_tasks import CALENDAR_TASKS, DailyRunner, DEFAULT_SOLO_OPTIONS, SOLO_OPTIONS, LABELS, PAGE_ANCHORS, PAGE_ROIS, DAILY_ROI, ROW_ROI, WANTED_SELECTED_ROI, GROUP_RETURN_ROI, calendar_task_plan
from hyol_multi_solo import (MultiSoloRunner, request_task_complete, tab_close_positions,
                             active_tab_centers, finish_run_meter, set_solo_options)
from hyol_team_six import SixTabScheduler, ROOM, DISSOLVE, CREATE, room_member_assignment, room_observations, verify_dissolve_room, send_dissolve

TEAM_TASKS = ('group_instance', 'wanted')
SUPPORTED_TEAM_TASKS = (*TEAM_TASKS, 'strong_approach', 'bond', 'arena_3v3')
TASK_KEYS = {'group_instance': 'group', 'wanted': 'wanted', 'strong_approach': 'strong', 'bond': 'bond', 'arena_3v3':'arena_3v3'}
PUBLIC_ROOM = (1360, 250, 1450, 340)
PERSONAL_AVATAR_ROI = (0, 69, 45, 149)
PERSONAL_LEADER_ASSETS = ('team_personal_leader_core.bmp','team_personal_leader_white_core.bmp',
                          'team_personal_leader_text_core_current.bmp')
PARTY_NAME_ROIS = ((78,225,238,248), (292,225,452,248))
# The party strip uses a wider font than the main account-name reference.
PARTY_SERVER_WIDTH = 36
# These solo receipts are carried unchanged. A new team must still pass the
# main-page and preformed-room checks; its own unresolved actions always block.
INDEPENDENT_PENDING_PREFIXES = ('arena_', 'survival_', 'daily_ranking_', 'ranking_', 'mail_', 'welfare_')


def group_open_now(current=None):
    current = current or datetime.now(timezone(timedelta(hours=8)))
    return current.hour >= 8


def legacy_wanted_navigation(key, row, day):
    """Only an old named page-entry receipt can be reconciled on that page."""
    return (bool(re.fullmatch(r'team[12]_wanted_participate',key))
            and isinstance(row.get('updated_at'),str) and len(row['updated_at']) >= 10
            and row['updated_at'][:10] < day and isinstance(row.get('origin'),dict)
            and bool(row['origin'].get('token')))


def portrait_leader_score(scheduler, frame):
    cache = getattr(frame, '_hyol_observations', None)
    key = ('portrait_leader', id(scheduler))
    if isinstance(cache, dict) and key in cache:
        return cache[key]
    score = max(float(scheduler.template(asset, PERSONAL_AVATAR_ROI, frame, threshold=.95)[1])
                for asset in PERSONAL_LEADER_ASSETS)
    if isinstance(cache, dict):
        cache[key] = score
    return score


def portrait_leader_present(scheduler, frame):
    return portrait_leader_score(scheduler,frame) >= .95


def _daily_page(visible, frame):
    return ((visible('daily_practice_anchor.bmp', DAILY_ROI, frame, .98)
             or visible('daily_practice_title_core_current.bmp', (1190,140,1420,275), frame, .98))
            and visible('daily_practice_close.bmp', (1370,200,1460,280), frame, .98))


def daily_page_present(scheduler, frame):
    return _daily_page(lambda name, roi, f, t: hs.visible(scheduler, name, roi, f, threshold=t), frame)


def daily_list_signature(frame):
    """Observe row labels, excluding animated icons and the pointer."""
    if not isinstance(frame, Image.Image):
        return None
    edges = hs.edge_binary(frame.crop((528, 318, 687, 712)))
    return hashlib.sha256(edges.tobytes()).hexdigest()


def bond_ready(s, frame):
    return (s.template('bond_ready_anchor.bmp', (1000,200,1500,450), frame, threshold=.92)[0]
            and s.template('bond_match_battle.bmp', (650,700,1050,900), frame, threshold=.92)[0])


def wanted_daily_zero(scheduler, frame):
    """Match a completed row without its variable gray background and metadata."""
    if scheduler.template('daily_wanted_completed_zero_current.bmp',
                          (500,310,1090,720),frame,threshold=.98)[0]:
        return True
    ok,_score,x,y = scheduler.template('daily_wanted_zero_label_core_current.bmp',
                                       (510,310,650,720),frame,threshold=.98)
    if not ok:
        return False
    # Counter and completion badge must belong to that same wanted row.
    # The small 0/5 crop makes a nonzero digit materially different.
    return (scheduler.template('daily_wanted_zero_count_core_current.bmp',
                               (x+300,y+5,x+343,y+37),frame,threshold=.98)[0]
            and scheduler.template('daily_wanted_completed_badge_core_current.bmp',
                                   (x+455,y-12,x+535,y+40),frame,threshold=.98)[0])


def group_reward_zero_confirmed(record):
    return (type(record.get('daily_remaining')) is int and record['daily_remaining'] == 0
            and type(record.get('friendship_remaining')) is int and record['friendship_remaining'] == 0
            and record.get('reward_exhausted') is True and bool(record.get('zero_evidence')))


def strong_reward_zero_confirmed(record, captain):
    return (bool(captain) and record.get('captain') == captain
            and type(record.get('captain_remaining')) is int and record['captain_remaining'] == 0
            and record.get('captain_observations') == 3
            and record.get('reward_exhausted') is True and bool(record.get('zero_evidence')))


def strong_stop_confirmed(record, captain):
    return (strong_reward_zero_confirmed(record, captain)
            or (bool(captain) and record.get('captain') == captain
                and record.get('stop_reason') == 'stamina_exhausted'
                and record.get('stamina_exhausted') is True
                and record.get('stamina_observations') == 3
                and bool(record.get('stamina_evidence'))
                and record.get('refused_start_resolved') is True))


def task_verified(slot, task, runner=None):
    """A predecessor needs a real receipt. Final release adds bond and 3v3 exit proof."""
    rec = _mapping(slot.get('tasks')).get(TASK_KEYS[task])
    if not complete(rec) or not rec.get('evidence'):
        return False
    if task == 'group_instance':
        return group_reward_zero_confirmed(rec)
    if task == 'strong_approach':
        return strong_stop_confirmed(rec, slot.get('owner'))
    if task == 'wanted':
        return bool(rec.get('empty_evidence'))
    if task == 'bond':
        from hyol_team_bond import verified
        from hyol_bond_goals import team_goal
        return runner is not None and verified(rec, slot, runner.bond_count,
                                               team_goal(runner, slot.get('leader_slot', 0)))
    if runner is not None and task == 'arena_3v3':
        from hyol_arena_3v3 import verified
        members = slot.get('members')
        return (_names(members) and len(members) == len(set(members)) == 3
                and slot.get('owner') in members and verified(rec, members))
    return True


def _original_party(slot, index, owner, *, reservation=False):
    members = slot.get('members')
    return (type(slot.get('leader_slot')) is int and slot['leader_slot'] == index
            and owner and slot.get('owner') == owner and (reservation or slot.get('team_evidence'))
            and _names(members) and len(members) == len(set(members)) in (2, 3) and owner in members)


def released(slot):
    return slot.get('status') == 'done' and slot.get('dissolve_evidence') and slot.get('home_returned') is True


class StrongStaminaExhausted(hs.PendingError):
    def __init__(self, frame):
        super().__init__('强者页面明确提示体力不足，停止继续挑战')
        self.frame = frame


def party_name_masks(frame):
    if not isinstance(frame, Image.Image):
        return []
    masks = [hs.identity_text_mask(frame.crop(roi), 50) for roi in PARTY_NAME_ROIS]
    return [mask for mask in masks if int(mask.sum()) >= 40
            and int(mask[:, :PARTY_SERVER_WIDTH].sum()) >= 20]


def party_header_matches(proof, frame, members):
    """Compare only names enrolled alongside a three-frame verified team room."""
    if (not isinstance(proof, dict) or proof.get('source') != 'verified_team_room'
            or proof.get('observations') != 3 or not proof.get('evidence')
            or not same_named_members(proof.get('members', ()), members)
            or proof.get('owner') not in members):
        return False
    try:
        refs = [decode_mask(row['mask'], tuple(row['shape'])) for row in proof['names']]
        return _header_names_match(refs, party_name_masks(frame), len(members)-1)
    except (KeyError, TypeError, ValueError):
        return False


def _header_names_match(refs, current, count):
    if len(current) != count or len(refs) != count or count not in (1, 2):
        return False
    if any(ref.shape != current[0].shape or int(ref.sum()) < 40 for ref in refs):
        return False
    scores = []
    for order in permutations(current):
        pairs = []
        for ref, got in zip(refs, order):
            server = hs.mask_f1(ref[:, :PARTY_SERVER_WIDTH], got[:, :PARTY_SERVER_WIDTH])
            pairs.append((.6*server + .4*hs.mask_f1(ref, got), server))
        scores.append((sum(score for score, _ in pairs), pairs))
    scores.sort(key=lambda row: row[0], reverse=True)
    return (all(score >= .92 and server >= .92 for score, server in scores[0][1])
            and (count == 1 or scores[0][0]-scores[1][0] >= .08))


def enroll_party_header(frames, members, owner, evidence):
    if len(frames) != 3 or owner not in members or len(members) not in (2,3):
        return None
    names = party_name_masks(frames[0])
    count = len(members)-1
    if not evidence or len(set(members)) != len(members) or not _header_names_match(names, names, count):
        return None
    if all(_header_names_match(names, party_name_masks(frame), count) for frame in frames[1:]):
        return dict(source='verified_team_room', observations=3, owner=owner, members=list(members), evidence=evidence,
                    names=[dict(mask=encode_mask(mask), shape=list(mask.shape)) for mask in names])


@lru_cache(maxsize=64)
def _task_order(tasks):
    normal = tuple(TASK_KEYS[t] for t in tasks if t != 'bond')
    return (*normal, 'bond') if 'bond' in tasks else normal


def pipeline_action(record,slot,name):
    attempt = slot.get('tasks',{}).get('wanted',{}).get('attempt_id') if name.startswith('wanted_') else None
    return 'pipeline_'+record['id']+'_'+(('attempt_'+attempt+'_') if attempt else '')+name


def detect_leaders(*, event_sink=None, stop_event=None):
    """Read only tab titles and the active role portrait, never the party list."""
    s = PipelineScheduler(event_sink)
    s.no_content_clicks = True
    lease = hs.ForegroundRuntimeLease()
    hs.require_observation(lease.acquire(), '已有脚本占用游戏窗口，队长识别不争用控制权')
    result = dict(leaders=[],skipped=[],evidence={},portrait_scores={},content_clicks=0)
    try:
        s.start_f12_monitor()
        s.bind_window(wait=True,timeout_seconds=15)
        first = tab_close_positions(s.capture())
        s.wait_interruptible(.3)
        hs.pending_if(first != tab_close_positions(s.capture()), '标签位置发生变化，队长识别保持待处理')
        centers = active_tab_centers(first)
        hs.require_observation(1 <= len(centers) <= 6, '队长识别支持1～6个稳定游戏标签')
        s.accounts = [hs.Account(index,f'当前窗口标签{index}',center) for index,center in enumerate(centers,1)]
        s.by_name = {a.name:a for a in s.accounts}
        s.config['TabXs'] = ','.join(map(str,centers))
        for account in s.accounts:
            index = account.index
            if stop_event is not None and stop_event.is_set():
                raise KeyboardInterrupt('用户停止队长识别')
            s.check_stop()
            try:
                frame = s.switch_account(account)
                observations = []
                scores = []
                for frame in observation_frames(s, first=frame):
                    if stop_event is not None and stop_event.is_set():
                        raise KeyboardInterrupt('用户停止队长识别')
                    hs.pending_if(s._generic_active_tab_x(frame) != account.tab_x, '队长识别时标签变化，原选择保留')
                    observations.append(portrait_leader_present(s,frame))
                    scores.append(portrait_leader_score(s,frame))
                result['portrait_scores'][str(index)] = scores
                result['evidence'][str(index)] = str(s.save_raw_evidence(frame,account,'pipeline_portrait_leader',
                                                                       'verified' if all(observations) else 'observed'))
                if all(observations):
                    result['leaders'].append(index)
                elif any(observations):
                    result['skipped'].append(index)
            except hs.AccountOffline:
                result['skipped'].append(index)
        result['content_clicks'] = s.content_click_count
        if result['content_clicks'] != 0:
            raise hs.SafetyError('队长只读识别出现内容输入')
        hs.atomic_json(hs.LOGS/'team_leaders_latest.json',result)
        return result
    finally:
        s.stop.set()
        lease.release()


class PipelineScheduler(SixTabScheduler):
    """Keep the existing identity/foreground guards; never touch another tab to bind."""

    alternate_templates = {
        **SixTabScheduler.alternate_templates,
        'daily_group_detail_current.bmp': ('daily_group_detail_core_20261030.bmp', (1090,300,1230,350), .98),
        'strong_approach_anchor.bmp': ('strong_mirror_anchor.bmp', None, None),
    }

    def _resolve_template(self, match, name, roi, frame, threshold):
        if name in ('strong_approach_anchor.bmp','team_activity_start.bmp') and frame is None:
            frame = self.capture()
        result = super()._resolve_template(match, name, roi, frame, threshold)
        if not result[0] and name == 'strong_approach_anchor.bmp':
            footer = match('strong_reward_label_core_current.bmp', (700,800,960,850), frame, threshold=.98)
            close = match('team_activity_close.bmp', (1300,280,1420,390), frame, threshold=.90)
            if footer[0] and close[0]:
                return footer
        if not result[0] and name == 'team_activity_start.bmp':
            if self._resolve_template(match, 'strong_approach_anchor.bmp', hs.VIEW, frame, None)[0]:
                return match('strong_mirror_start.bmp', roi, frame, threshold=threshold)
        return result

    def click_template(self, account, name, roi, dx, dy, label, anchors, **kwargs):
        if name != 'team_activity_start.bmp' or '_strong_approach_attempt_' not in label:
            return super().click_template(account, name, roi, dx, dy, label, anchors, **kwargs)
        # The animated entrance shifts its detected border. Recheck the same
        # known button and page while keeping the point inside the button.
        before = self.content_click_count
        for attempt in range(5):
            if self.content_click_count != before or self.state.action_status(account.name,label) != 'new':
                return False
            frame = self.content_guard(account, anchors, anchor_threshold=kwargs.get('anchor_threshold'))
            match = self.template(name, roi, frame, threshold=kwargs.get('threshold', .90))
            if match[0] and self.template('strong_approach_anchor.bmp', frame=frame)[0]:
                _ok, _score, x, y = match
                def still_same_button(fresh):
                    got = self.template(name, roi, fresh, threshold=kwargs.get('threshold', .90))
                    return (got[0] and abs(got[2]-x) <= 12 and abs(got[3]-y) <= 8
                            and self.template('strong_approach_anchor.bmp', frame=fresh)[0])
                try:
                    self.click_point(account,x+dx,y+dy,label,anchors,kwargs.get('irreversible',False),
                                     anchor_threshold=kwargs.get('anchor_threshold'),frame_predicate=still_same_button)
                    return True
                except hs.TargetPreconditionChanged:
                    pass  # Retrying is allowed only if the next iteration proves no input/intent.
            if attempt < 4:
                self.wait_interruptible(.2)
        return False

    def strong_battle_owned(self, account):
        scope = getattr(self, '_strong_scope', None)
        if not scope:
            return False
        team, leader, spec = scope
        attempt = self._next_team_attempt_index(team, leader, spec)
        return (account.name == leader.name and spec.key == 'strong_approach'
                and self.state.action_status(leader.name, self._team_attempt_base(team,spec,attempt)+'_start')
                    in ('pending','done'))

    def bond_observation_owned(self, account, frame):
        """Bond's painted background can contain pixels in the village-name ROI."""
        rec=getattr(self,'_bond_observation_requests',{}).get(account.name)
        if not rec or rec.get('phase') not in ('ready','entering','match_pending','running','result_confirmed','finishing','done'):
            return False
        reference=self._tab_title_masks.get(account.index)
        current=self._title_mask(frame,account.tab_x)
        if reference is None or not ((reference==current).all() or hs.mask_f1(reference,current)>=.70):
            return False
        from hyol_bond_goals import lobby_identity_matches
        ready = bond_ready(self, frame)
        if ready and rec.get('captain_lobby_identity'):
            return lobby_identity_matches(rec,frame,self.templates)
        if rec.get('phase') in ('ready','entering'):
            return False
        return bool(self._team_result_template(frame) or self._team_reward_result_visible(frame)
            or combat_visible(self, frame) or ready)

    def _read_team_reward_remaining(self, account, spec, frame=None):
        if spec.key == 'strong_approach':
            spec=replace(spec,reward_counter_roi=(880,790,960,855))
        try:
            return super()._read_team_reward_remaining(account, spec, frame)
        except hs.PendingError as error:
            if spec.key != 'strong_approach':
                raise
            # No input while the counter is unknown. A newly enrolled local
            # asset may be used only on a fresh, identity-verified page.
            def inventory():
                return tuple(sorted((p.name,p.stat().st_mtime_ns) for p in hs.ASSETS.glob(spec.reward_counter_prefix+'*.bmp')))
            previous = inventory()
            self.event('pipeline_strong_counter_pending', account, detail=str(error), observation_seconds=30)
            deadline = time.monotonic()+30
            while time.monotonic() < deadline:
                self.wait_interruptible(.25)
                current = inventory()
                if current == previous:
                    continue
                previous = current
                fresh = self.capture()
                if (not self.verify_identity(account, fresh)[0]
                        or not hs.visible(self, spec.page_anchor, (250,80,1720,950), fresh)):
                    raise hs.PendingError('强者次数待核实期间页面或身份改变，保留原动作')
                try:
                    return super()._read_team_reward_remaining(account, spec, fresh)
                except hs.PendingError:
                    pass
            raise error

    def strong_stamina_warning(self, frame):
        asset = 'strong_stamina_insufficient_current.bmp'
        return ((hs.ASSETS / asset).is_file()
                and hs.visible(self, 'strong_approach_anchor.bmp', (250,80,1720,950), frame)
                and hs.visible(self, asset, (500,250,1450,850), frame, threshold=.98))

    def strong_battle_visible(self, frame):
        # Strong approach has a different battle shell from solo survival.
        # These two controls authorize observation only, never a click or win.
        return (self._battle_hud_visible(frame)
                or (hs.visible(self, 'strong_battle_round_label_current.bmp', (880,130,1050,210), frame, threshold=.95)
                    and hs.visible(self, 'strong_battle_retreat_core_current.bmp', (1510,870,1630,980), frame, threshold=.98)))

    def capture(self):
        frame = super().capture()
        if getattr(self, '_watch_strong_stamina', False) and self.strong_stamina_warning(frame):
            self._watch_strong_stamina = False
            raise StrongStaminaExhausted(frame)
        return frame

    def _strong_all_member_rewards_zero(self, team, leader, spec):
        # The pipeline operates only the captain. Member counters and battle
        # pages are deliberately not visited during strong approach.
        samples = []
        for frame in observation_frames(self, interval=.2):
            if (not hs.visible(self, spec.page_anchor, (250,80,1720,950), frame)
                    or not self.verify_identity(leader, frame)[0]):
                raise hs.PendingError('强者队长奖励检查的页面或实名未确认')
            samples.append(self._read_team_reward_remaining(leader, spec, frame))
        hs.pending_if(samples != [0,0,0], '强者队长奖励次数未连续三帧确认归零，保留队伍')
        evidence = str(self.save_raw_evidence(frame, leader, 'pipeline_strong_captain_zero', 'verified'))
        self.state.global_state.setdefault('generic_strong_counts', {})[str(team.index)] = dict(
            captain=self.state.aliases.get(leader.name,leader.name), captain_remaining=0,
            zero_evidence=evidence, checked_at=hs.now_iso(), captain_observations=3)
        self.state.save_global()
        self.event('pipeline_strong_captain_zero', leader, remaining=0, evidence=evidence)
        return True

    # Pipeline strong approach observes captain rewards only.
    captain_only_activities = ('strong_approach',)

    def switch_account(self, account, verify=True):
        context = getattr(self, 'run_context', None)
        if context and context.binding and not context.probing:
            rec=getattr(self,'_bond_observation_requests',{}).get(account.name)
            deadline=time.monotonic()+8
            while True:
                try:
                    frame = context.select(self, account,
                        allow_hidden=not verify or self.strong_battle_owned(account)
                            or account.name in getattr(self,'expected_invitation_members',set()),allow_transition=True)
                except hs.PendingError as exc:
                    if (not rec or not str(exc).startswith('当前标签身份或页面未稳定确认：')
                            or time.monotonic()>=deadline):raise
                    self.wait_interruptible(.2)
                    continue
                if rec and rec.get('captain_lobby_identity'):
                    from hyol_bond_goals import lobby_identity, lobby_identity_matches
                    if lobby_identity(frame,self.templates) is not None and not lobby_identity_matches(rec,frame,self.templates):
                        hs.pending_if(time.monotonic()>=deadline, '切标签后队长羁绊队名尚未显示，未采用上一队画面')
                        self.wait_interruptible(.2)
                        continue
                return self.clear_pipeline_interference(self.by_name[account.name], frame)
        prior = getattr(self,'_capture_account',None)
        self._capture_account = account
        try:
            frame = None
            if (getattr(self,'active',None) == account
                    and account.index in getattr(self,'_tab_title_masks',{})):
                current = self.capture()
                if self._generic_active_tab_x(current) == account.tab_x:
                    frame = self._observe_selected_account(account,current)
            if frame is None:
                frame = super().switch_account(account, verify)
            if self.offline_dialog_visible(frame):
                evidence = str(self.save_raw_evidence(frame,account,'pipeline_offline','pending'))
                raise hs.AccountOffline(account,evidence)
            return self.clear_pipeline_interference(account, frame)
        except hs.PendingError as exc:
            if '需要登录' in str(exc):
                raise hs.AccountOffline(account, str(exc)) from exc
            raise
        finally:
            self._capture_account = prior

    def clear_pipeline_interference(self, account, frame):
        """Close only the recognized X the user approved as a task interference."""
        if getattr(self, 'no_content_clicks', False) or not isinstance(frame, Image.Image):
            return frame
        if self.dismiss_unsolicited_team_invite(account,frame):
            frame = self.capture()
        room = ('team_room_close.bmp',ROOM)
        if (self.template(*room,frame,threshold=.98)[0]
                and any(hs.visible(self, asset,roi,frame,threshold=.98) for asset,roi in (
                    ('team_dissolve_button.bmp',DISSOLVE),('team_create_button.bmp',CREATE)))):
            before = str(self.save_raw_evidence(frame,account,'pipeline_residual_team_room','before'))
            hs.require_click(self, account, room[0], room[1], 20, 20, 'pipeline_interference_team_room_close',
                             [room[0],'team_dissolve_button.bmp','team_create_button.bmp'], threshold=.98,
                             anchor_threshold=.98, missing='残留队伍房间关闭前变化')
            hs.require_observation(self.wait_absent(*room,5,threshold=.98), '残留队伍房间原关闭尚未确认')
            frame = self.capture()
            evidence = str(self.save_raw_evidence(frame,account,'pipeline_residual_team_room','verified'))
            self.event('pipeline_interference_closed',account,before_evidence=before,evidence=evidence,
                       detail='关闭用户授权的残留队伍窗口，未解散或改变成员')
        anchor = 'pipeline_spirit_reward_text_current.bmp'
        close = 'pipeline_spirit_reward_close_current.bmp'
        anchor_roi, close_roi = (940,425,1200,545), (1195,408,1250,465)
        if not hs.visible(self, anchor, anchor_roi, frame, threshold=.98):
            return frame
        from hyol_navigation import move_cursor_clear
        move_cursor_clear(self)
        for frame in observation_frames(self, interval=.2, check_stop=True):
            if not (hs.visible(self, anchor, anchor_roi, frame, threshold=.98)
                    and hs.visible(self, close, close_roi, frame, threshold=.98)):
                raise hs.PendingError('干扰弹窗或专用关闭按钮变化，重新核验')
        before = str(self.save_raw_evidence(frame, account, 'pipeline_interference', 'before'))
        hs.require_click(self, account, close, close_roi, 15, 16,
                         'pipeline_interference_spirit_reward_close', [anchor], threshold=.98, anchor_threshold=.98,
                         missing='已识别干扰弹窗关闭前变化')
        hs.require_observation(self.wait_absent(anchor, anchor_roi, 5, threshold=.98), '干扰弹窗原关闭已发送，不重复点击')
        frame = self.capture()
        evidence = str(self.save_raw_evidence(frame, account, 'pipeline_interference', 'verified'))
        self.event('pipeline_interference_closed', account, before_evidence=before,
                   evidence=evidence, detail='已关闭用户授权的通灵兽奖励干扰弹窗，不计入所选任务完成')
        return frame


class LeaderActivityRunner(DailyRunner):
    """One visual transition per tick. Attempts, deadlines and intent are durable."""

    _strong = replace(hs.TEAM_ACTIVITY_BY_KEY['strong_approach'], return_anchor='strong_approach_anchor.bmp',
                      require_all_member_auto=False, require_reward_confirmation=True)
    _daily = replace(hs.TEAM_ACTIVITY_BY_KEY['group_instance'], reward_counter_roi=(720,760,790,810))
    _friend = replace(_daily, key='group_friendship', label='组队副本友情', reward_counter_roi=(900,760,960,810))

    def __init__(self, owner, account, slot):
        self.owner, self.scheduler, self.account, self.slot = owner, owner.scheduler, account, slot
        self.records = slot.setdefault('tasks', {})
        self.formation = owner.formation
        self.formation_checked = True  # Preformed teams are prepared by the user.
        self.track_friendship = False
        self.prefix = 'pipeline_' + owner.record['id'] + '_'
        self.samples = {}
        self._round_watchdogs = {}
        self.next_poll_seconds = .6

    def save(self):
        self.owner.save()

    checkpoint = save_checkpoint

    def observed(self, key, count=3):
        self.samples[key] = self.samples.get(key, 0) + 1
        return self.samples[key] >= count

    def navigation_progress(self, nav):
        self.checkpoint(nav, last_progress_at=time.time(), deferred_at_progress=nav.get('deferred_seconds', 0))

    def group_rewards(self, frame):
        hs.require_observation(self.visible('group_friendship_reward_label_current.bmp', (755,765,925,810), frame, .98),
                               '副本友情奖励次数标签未确认，不能忽略另一奖励池')
        read = self.scheduler._read_team_reward_remaining
        return read(self.account, self._daily, frame), read(self.account, self._friend, frame)

    def recover_group_counter(self, rec):
        """Upgrade a running old counter only from its own pre-click evidence."""
        if rec.get('counter_scope') == 'daily_and_friendship':
            return
        label = self.action(f'group_{rec["completed"]+1}_select')
        hs.pending_if(self.scheduler.state.action_status(self.account.name, label) != 'done', '原副本选择未核实，不能补记友情奖励次数')
        directory = hs.LOGS/'scheduler_evidence'/self.scheduler.state.day/hs.slug(self.account.name)
        candidates = list(directory.glob('*_before_'+label+'.jpg'))
        hs.require_observation(candidates, '原场次缺少友情次数的开战前实拍，保留原场次')
        counts, receipts = set(), set()
        journal = self._archived_click_paths(label)
        for path in candidates:
            with Image.open(path) as image:
                frame = image.convert('RGB')
            if not self.scheduler.verify_identity(self.account,frame)[0]:
                target = path.resolve()
                while target not in receipts:
                    receipt = next(journal, None)
                    hs.require_observation(receipt, '原副本开战前实拍身份未确认')
                    receipts.add(receipt)
            counts.add(self.group_rewards(frame))
        hs.pending_if(len(counts) != 1, '原副本开战前奖励次数实拍存在冲突')
        daily,friend = counts.pop()
        hs.pending_if(daily != rec.get('reward_before'), '原日常次数与开战前实拍不一致')
        self.checkpoint(rec, daily_before=daily,friend_before=friend,reward_before=daily+friend,
                         counter_scope='daily_and_friendship',counter_before_evidence=[str(p) for p in candidates])
        self.event('pipeline_group_counter_recovered',daily=daily,friendship=friend,
                   detail='按原场次开战前实拍补齐友情次数，未重新入场')

    def archived_click_owner(self, evidence, label):
        return evidence.resolve() in self._archived_click_paths(label)

    def _archived_click_paths(self, label):
        # Old before-click JPEGs can lose the small dimmed server glyph. Only
        # their exact original journal, preceded by a positive identity bind,
        # can associate that archive; this never authorizes a live input.
        day = self.scheduler.state.day.replace('-','')
        target = label if isinstance(label, str) and re.fullmatch(r'[\w-]+', label) else ''
        for path in hs.LOGS.glob('HYOL_Scheduler_'+day+'_*.jsonl'):
            mapping = {}
            for line in path.read_text(encoding='utf-8').splitlines():
                # An escaped event name must still reach the JSON parser.
                if (line.startswith('{') and 'generic_team_' not in line and '\\u' not in line
                        and ('content_click' not in line or target not in line)):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get('event') in ('generic_team_joint_identity_verified','generic_team_checkpoints_bound'):
                    mapping = row.get('mapping',mapping)
                if (row.get('event') == 'content_click' and row.get('target') == label
                        and row.get('account') == self.account.name and row.get('tab_index') == self.account.index
                        and row.get('hwnd') == self.scheduler.hwnd and row.get('evidence')
                        and mapping.get(str(self.account.index)) == self.slot.get('owner')):
                    yield Path(row['evidence']).resolve()

    def action(self, name):
        return pipeline_action(self.owner.record,self.slot,name)

    def click(self, name, roi, dx, dy, label, anchors, irreversible=False,
              threshold=.90, anchor_threshold=.90):
        return super().click(name, roi, dx, dy, self.action(label), anchors,
                             irreversible, threshold, anchor_threshold)

    def send(self, asset, roi, dx, dy, label, *, irreversible=True):
        action = self.action(label)
        if irreversible and self.scheduler.state.action_status(self.account.name, action) != 'new':
            raise hs.PendingError('原操作结果未核实，不重复发送：' + label)
        self.click(asset, roi, dx, dy, label, [asset], irreversible)

    def absent_intent(self, rec, frame):
        intent = rec.get('intent')
        if not intent:
            return False
        action = self.action(intent['label'])
        if self.scheduler.state.action_status(self.account.name,action) == 'new':
            if intent.get('dispatch')=='not_sent' and intent['label']=='wanted_auto':
                s=self.scheduler
                if self.scene_transition(frame):
                    self.next_poll_seconds=3
                    return True
                if (self.visible('wanted_team_auto.bmp',(1050,300,1300,500),frame,.98)
                        and self.visible(PAGE_ANCHORS['wanted'],PAGE_ROIS['wanted'],frame,.98)
                        and s.verify_identity(self.account,frame)[0]):
                    if self.observed('wanted_unsent_ready'):
                        rec.setdefault('unsent_intents',[]).append(deepcopy(intent))
                        rec.pop('intent')
                        self.checkpoint(rec, phase='ready',last_progress=time.time())
                        self.event('pipeline_unsent_wanted_reconciled',battle_credit=False,task_credit=False,
                                   detail='原自动完成已证明未发送；实名活动页与按钮三帧核实，保留原意图历史')
                    return True
                self.samples['wanted_unsent_ready']=0
                if s.main_ready(frame) and s.verify_identity(self.account,frame)[0]:
                    self.navigate('wanted',rec,frame)
                    return True
            raise hs.PendingError('原操作没有发送凭据，保留意图，不补记结果：' + intent['label'])
        reason = '原匹配按钮已确认消失'
        if self.visible(intent['asset'], tuple(intent['roi']), frame):
            returned = False
            if (re.fullmatch(r'group_[0-9]+_select(?:_retry[1-3])?', intent['label'])
                    and self.visible(PAGE_ANCHORS['group'], PAGE_ROIS['group'], frame, .98)
                    and rec.get('counter_scope') == 'daily_and_friendship'):
                daily, friend = self.group_rewards(frame)
                returned = daily+friend == rec.get('reward_before', -2)-1
            if not returned:
                if time.time() >= intent['deadline']:
                    raise hs.PendingError('原按钮未确认消失，保留操作：' + intent['label'])
                return True
            if not self.observed('returned_selection'):
                return True
            reason = '同一原场次返回副本页且双奖励池三帧减少一次；未重复选择'
        self.scheduler.commit_action(self.account, action, reason)
        rec.pop('intent')
        self.checkpoint(rec, phase='running', last_progress=time.time())
        return True

    def send_once(self, rec, asset, roi, dx, dy, label):
        # Save intent before sending. A restart observes it, never sends it again.
        rec['intent'] = dict(asset=asset, roi=list(roi), label=label, deadline=time.time()+12)
        self.save()
        before=getattr(self.scheduler,'content_click_count',None)
        try:
            self.send(asset, roi, dx, dy, label)
        except (hs.SafetyError,hs.PendingError) as exc:
            if (type(before) is int and self.scheduler.content_click_count==before
                    and self.scheduler.state.action_status(self.account.name,self.action(label))=='new'):
                rec['intent'].update(dispatch='not_sent',dispatch_error=str(exc))
                self.save()
            raise

    def cancel_rejected_group_entry(self, rec, frame):
        """A positively refused selection can be cancelled without a battle."""
        intent = rec.get('intent', {})
        pattern = rf'group_{rec["completed"]+1}_select(?:_retry[1-3])?'
        hs.pending_if(not re.fullmatch(pattern, intent.get('label', ''))
                      or intent.get('asset') != 'team_instance_hard_card.bmp'
                      or self.scheduler.state.action_status(self.account.name, self.action(intent['label'])) != 'pending',
                      '已有队伍无法继续；原选择无法关联，该队整体待续')
        hs.require_observation(self.visible('group_solo_cancel_current.bmp', (960,530,1100,600), frame, .98), '队伍未满提示取消按钮未确认，该队整体待续')
        rec.setdefault('entry_rejection', dict(selection=dict(intent),
            before_evidence=captain_proof(self, frame, 'pipeline_group_entry_rejected', 'before')))
        self.save()
        self.click('group_solo_cancel_current.bmp',(960,530,1100,600),50,17,
                   intent['label']+'_cancel_rejected',['group_solo_warning_current.bmp'],
                   threshold=.98,anchor_threshold=.95)
        hs.require_observation(self.scheduler.wait_absent('group_solo_warning_current.bmp', (760,480,1150,540), 5, threshold=.95),
                               '原入场取消已发送，尚未确认关闭，该队整体待续')
        self.checkpoint(rec, phase='rejected_entry',last_progress=time.time())

    def acknowledge_duo_warning(self, rec, frame):
        """User authorized two-person entry and the login's Don't remind box."""
        s = self.scheduler
        body, body_roi = 'group_solo_warning_current.bmp', (760,480,1150,540)
        box_roi = (790,575,850,630)
        label = 'group_dont_remind_label_20261030.bmp'
        hs.require_observation(self.visible(label,(820,575,970,635),frame,.98), '不满三人提示的“不再提示”文字未确认')
        def checked(current):
            return self.visible('managed_checkbox_checked_current.bmp',box_roi,current,.96)
        if not checked(frame):
            hs.require_observation(self.visible('group_login_unchecked_current.bmp',box_roi,frame,.98), '不再提示勾选状态未识别，不切换未知选项')
            self.click('group_login_unchecked_current.bmp',box_roi,9,9,
                       f'group_{rec["completed"]+1}_dont_remind',[body,label],
                       threshold=.98,anchor_threshold=.95)
            for _ in range(3):
                s.wait_interruptible(.2)
                frame=s.capture()
                hs.require_observation(checked(frame), '不再提示尚未确认勾选，保留提示')
        evidence=captain_proof(self, frame, 'pipeline_duo_dont_remind')
        self.checkpoint(rec, dont_remind_evidence=evidence)
        action=self.action(f'group_{rec["completed"]+1}_duo_confirm')
        hs.pending_if(s.state.action_status(self.account.name,action) != 'new', '二人入场确认已有原动作，不重复确认')
        hs.require_click(s, self.account, 'group_duo_confirm_20261030.bmp', (810,525,960,590), 50, 15,
                         action, [body,label], irreversible=True, threshold=.98, anchor_threshold=.95,
                         missing='不满三人的确认进入按钮未确认')
        hs.require_observation(s.wait_absent(body,body_roi,8,threshold=.95), '二人入场确认尚未关闭提示，不重复点击')
        s.commit_action(self.account,action,'已勾选本次登录不再提示并确认二人继续；未补记战斗或奖励')
        rec.update(last_progress=time.time())
        if rec.get('intent'):
            rec['intent']['deadline'] = time.time()+12
        self.save()
        self.event('pipeline_duo_warning_confirmed',task='group',evidence=evidence,
                   detail='已勾选本次登录不再提示，确认二人队继续副本')

    def reconcile_rejected_group_entry(self, rec, frame):
        s = self.scheduler
        rejected = rec.get('entry_rejection')
        hs.pending_if(not rejected or not self.visible(PAGE_ANCHORS['group'], PAGE_ROIS['group'], frame, .98)
                      or not s.verify_identity(self.account, frame)[0], '原被拒入场的副本页面或实名未确认，保留原选择')
        daily,friend = self.group_rewards(frame)
        hs.pending_if((daily,friend) != (rec.get('daily_before'),rec.get('friend_before')), '原被拒入场后的奖励次数变化，结果仍未决')
        if not self.observed('entry_rejection'):
            return
        evidence = captain_proof(self, frame, 'pipeline_group_entry_rejected')
        selection = rejected['selection']
        hs.pending_if(rec.get('intent') != selection, '原被拒入场的选择凭据变化，保留原选择')
        s.commit_action(self.account,self.action(selection['label']),
                        '队伍未满入场已取消，三帧双奖励池未变化；没有开战或新增场次：'+evidence)
        rejected.update(evidence=evidence,daily_remaining=daily,friendship_remaining=friend,
                        outcome='rejected_without_battle',at=hs.now_iso())
        rec.setdefault('entry_rejections',[]).append(rec.pop('entry_rejection'))
        rec.pop('intent')
        self.checkpoint(rec, phase='verify_members',last_progress=time.time())
        self.event('pipeline_group_entry_reconciled',detail='原缺员入场取消，次数不变；重新核验原队伍',evidence=evidence)

    def scene_transition(self, frame):
        from hyol_treasure import loading_visible, AUTO_PATH_ROI, MAP_LOADING_ROI
        return (loading_visible(self,frame)
                or (self.visible('map_loading_word_current.bmp',MAP_LOADING_ROI,frame,.98)
                    and self.visible('map_loading_npc_path_current.bmp',MAP_LOADING_ROI,frame,.98))
                or self.visible('treasure_auto_path_running.bmp',AUTO_PATH_ROI,frame,.98))

    def wanted_task_present(self, frame):
        return any(self.visible(name,(1680,475,1919,565),frame,.98) for name in (
            'wanted_task_prefix_current.bmp','wanted_task_prefix_live.bmp'))

    def daily_page_present(self, frame):
        return _daily_page(self.visible, frame)

    def select_daily_row(self, nav, row, label):
        hs.pending_if(nav.get('row_selection_count',0) >= 3, '活动行已点选三次，详情尚未确认；保留入口断点，不重复点选')
        self.send(row,ROW_ROI,45,15,label+'_row',irreversible=False)
        nav['row_selection_count'] = nav.get('row_selection_count',0)+1
        self.navigation_progress(nav)

    def observe_existing_wanted(self, rec, frame):
        s = self.scheduler
        if (not s.main_ready(frame) or not s.verify_identity(self.account,frame)[0]
                or not self.wanted_task_present(frame)
                or not self.visible('treasure_auto_path_running.bmp',(800,140,1100,200),frame,.98)):
            return False
        nav = rec.get('navigation',{})
        started = min(nav.get('started_at',time.time()),rec.get('last_progress',time.time()))
        # This is observation of a chain already running in the game. Its
        # original navigation clock is retained; no Auto Complete is sent.
        rec.setdefault('deadline_at',started+1200)
        rec.update(phase='running',observed_existing_chain=True,
                   running_evidence=captain_proof(self, frame, 'pipeline_wanted_running', 'observed'))
        rec.pop('navigation',None)
        self.save()
        self.event('pipeline_wanted_observed',detail='接续观察已在运行的通缉链；不重复启动自动完成')
        return True

    def reconcile_closed_entry(self, task, rec, frame):
        """Observe an arrived page closed by preparation; never retry a start."""
        s=self.scheduler
        directory=getattr(s,'shared_state_directory',None)
        nav=rec.get('navigation',{})
        if (task!='wanted' or nav.get('phase')!='arriving' or rec.get('phase','ready')!='ready'
                or rec.get('intent') or rec.get('observed_existing_chain')
                or not isinstance(directory,Path)
                or s.state.action_status(self.account.name,self.action('wanted_auto'))!='new'
                or not s.main_ready(frame) or not s.verify_identity(self.account,frame)[0]
                or self.scene_transition(frame)):
            return False
        from hyol_navigation import preparation_blocked
        if preparation_blocked(s,frame):return False
        records=read_checkpoint(directory/'identity_overlay_cleanup.json')
        for identifier,proof in records.items():
            if (proof.get('status')!='done' or proof.get('kind')!='preparation_panel_wanted_team_anchor'
                    or proof.get('session')!=getattr(s,'session_token',None)
                    or proof.get('tab_x')!=self.account.tab_x):
                continue
            try:
                if datetime.fromisoformat(proof['started_at']).timestamp() < max(
                        nav.get('started_at',0),nav.get('route_requested_at',0)):
                    continue
                with Image.open(proof['before_evidence']) as before, Image.open(proof['evidence']) as after:
                    if (not s.verify_identity(self.account,before)[0]
                            or not self.visible(PAGE_ANCHORS[task],PAGE_ROIS[task],before,.98)
                            or not self.visible('wanted_team_auto.bmp',(1050,300,1300,500),before,.98)
                            or not s.verify_identity(self.account,after)[0] or not s.main_ready(after)
                            or self.visible(PAGE_ANCHORS[task],PAGE_ROIS[task],after,.98)):
                        continue
            except (KeyError,OSError,ValueError):
                continue
            rec.setdefault('navigation_history',[]).append(dict(navigation=deepcopy(nav),
                close_receipt=identifier,before_evidence=proof['before_evidence'],evidence=proof['evidence']))
            rec.pop('navigation')
            self.save()
            self.event('pipeline_closed_entry_reconciled',task=task,evidence=proof['evidence'],
                       close_receipt=identifier,battle_credit=False,task_credit=False,
                       detail='原活动页已到达并被准备阶段安全关闭；保留原导航，仅允许重开页面，不重发自动完成')
            return True
        return False

    def navigate(self, task, rec, frame):
        s = self.scheduler
        nav = rec.setdefault('navigation', {'phase': 'open', 'started_at': time.time(), 'scrolls': 0})
        label = f'{task}_{rec.get("completed", 0)}_entry'
        if self.visible(PAGE_ANCHORS[task], PAGE_ROIS[task], frame):
            action = self.action(label + '_participate')
            if s.state.action_status(self.account.name, action) == 'pending':
                if not self.observed(task + '_entry_arrived'):
                    return
                s.commit_action(self.account, action, '活动页已正向出现')
            rec.pop('navigation', None)
            return self.checkpoint(rec, phase='ready', last_progress=time.time())
        if self.reconcile_closed_entry(task,rec,frame):
            return
        deferred = max(0,nav.get('deferred_seconds',0)-nav.get('deferred_at_progress',0))
        hs.pending_if(time.time()-nav.get('last_progress_at',nav['started_at'])-deferred >= 60, '活动入口60秒未确认，保留原参与动作')
        if self.scene_transition(frame):
            self.next_poll_seconds = 6
            return  # Loading and automatic movement never authorize a page click.
        if task == 'wanted' and self.visible('wanted_available_auto_current.bmp', (1650,450,1910,560), frame):
            if nav.get('route_requested_at'):
                self.next_poll_seconds = 3
                return
            self.checkpoint(nav, phase='arriving',route_requested_at=time.time())
            self.send('wanted_available_auto_current.bmp', (1650,450,1910,560), 108,15,
                      label+'_navigate', irreversible=False)
            return
        if nav['phase'] == 'arriving':
            self.next_poll_seconds = 3
            return
        if not daily_page_present(s, frame):
            if not s.main_ready(frame):
                if not nav.get('unknown_page_evidence'):
                    nav['unknown_page_evidence'] = captain_proof(self, frame, 'pipeline_entry_transition', 'observed')
                    self.save()
                self.next_poll_seconds = 3
                return  # A render/foreground transition gets the bounded wait.
            clicks_before = s.content_click_count
            try:
                self.send('daily_practice_toolbar.bmp', (651,69,851,169),20,20,label+'_open',irreversible=False)
            except hs.SafetyError as exc:
                # The reversible toolbar target can disappear during an NPC
                # map transition. Observe only after a proven unsent input;
                # focus, geometry, title and all irreversible guards stay intact.
                if (not str(exc).startswith('identity and page-anchor guard failed:')
                        or s.content_click_count != clicks_before):
                    raise
                fresh = s.capture()
                reference = s._tab_title_masks.get(self.account.index)
                if (reference is None or s._generic_active_tab_x(fresh) != self.account.tab_x
                        or hs.mask_f1(reference, s._title_mask(fresh,self.account.tab_x)) < .70
                        or not self.scene_transition(fresh)):
                    raise
                self.next_poll_seconds = 3
                self.event('pipeline_navigation_loading_observed', task=task,
                           content_authorized=False, detail='原入口未点击；同标签正向加载画面，只等待过渡')
                return
            self.navigation_progress(nav)
            return
        tab = 'limited' if task == 'group' else 'normal'
        tab_roi = (510,250,800,310)
        if not self.visible(f'daily_{tab}_tab_selected.bmp', tab_roi, frame):
            asset = f'daily_{tab}_tab_current.bmp'
            if self.visible(asset, tab_roi, frame):
                self.send(asset, tab_roi, 40, 15, label+'_tab', irreversible=False)
                self.navigation_progress(nav)
            return
        detail = 'daily_wanted_selected_current.bmp' if task == 'wanted' else 'daily_group_detail_current.bmp'
        roi = WANTED_SELECTED_ROI if task == 'wanted' else (1090,310,1220,350)
        if self.visible(detail,roi,frame):
            participate = (1051,569,1351,819)
            if self.visible('daily_participate_disabled_current.bmp',participate,frame,.98):
                if task == 'group' and not group_open_now():
                    return self.skip_closed_group(rec, frame)
                raise hs.PendingError('活动未开放或不可参与，队伍保持待续')
            nav['phase'] = 'arriving'
            self.navigation_progress(nav)
            # This button opens the activity selection page. Battle selection,
            # auto-start, claims and dissolution retain irreversible intents.
            self.send('daily_participate.bmp',participate,51,18,label+'_participate',irreversible=False)
            return
        row = f'daily_{task}_current_row.bmp'
        if self.visible(row,ROW_ROI,frame):
            return self.select_daily_row(nav,row,label)
        # A hovered arrow changes appearance. Clear the pointer and resample
        # before searching; an observation is never counted as a scroll.
        from hyol_navigation import move_cursor_clear
        move_cursor_clear(s)
        s.wait_interruptible(.15)
        frame = s.capture()
        if not daily_page_present(s, frame):
            self.next_poll_seconds = 3
            return
        if self.visible(row, ROW_ROI, frame):
            return self.select_daily_row(nav,row,label)
        signature = daily_list_signature(frame)
        pending_scroll = nav.get('pending_scroll')
        if pending_scroll:
            hs.pending_if(signature is None, '日常列表滚动后的画面未核实')
            if signature == pending_scroll['before']:
                pending_scroll['unchanged'] = pending_scroll.get('unchanged', 0)+1
                if pending_scroll['unchanged'] < 2:
                    self.save()
                    return
                hs.pending_if(pending_scroll['direction'] == 'down', '日常列表已扫描至底，未找到所选活动')
                nav['scroll_direction'] = 'down'
            else:
                nav['scrolls'] += 1
                nav.update(last_progress_at=time.time(), deferred_at_progress=nav.get('deferred_seconds', 0))
            nav.pop('pending_scroll')
            self.save()
        hs.pending_if(nav['scrolls'] >= 28 or nav.get('scroll_attempts', 0) >= 32, '日常列表未找到所选活动')
        direction = nav.get('scroll_direction', 'up')
        arrow_roi = (1060,310,1095,350) if direction == 'up' else (1060,660,1095,720)
        arrow = f'daily_scroll_{direction}_current.bmp'
        if self.visible(arrow,arrow_roi,frame):
            hs.pending_if(signature is None, '日常列表画面未核实，不发送滚动')
            self.send(arrow,arrow_roi,10,10,label+'_scroll',irreversible=False)
            nav['scroll_attempts'] = nav.get('scroll_attempts', 0)+1
            nav['pending_scroll'] = dict(before=signature, direction=direction, unchanged=0)
            move_cursor_clear(s)
        self.save()

    def _close_daily(self, label):
        self.click('daily_practice_close.bmp', (1360,210,1470,285), 20, 20, label,
                   ['daily_practice_anchor.bmp','daily_practice_title_core_current.bmp'], threshold=.98, anchor_threshold=.98)

    def skip_closed_group(self, rec, frame):
        s = self.scheduler
        entry = self.action(f'group_{rec.get("completed", 0)}_entry_participate')
        if (rec.get('phase', 'ready') != 'ready' or rec.get('intent')
                or s.state.action_status(self.account.name, entry) == 'pending'):
            raise hs.PendingError('副本存在原入场或战斗未决，不能按未开放跳过')
        hs.require_observation(s.verify_identity(self.account, frame)[0], '未开放副本的队长实名未确认')
        if not self.observed('group_not_open'):
            return
        evidence = captain_proof(self, frame, 'pipeline_group_not_open')
        rec['availability'] = dict(status='not_open', reason='当前不在开放时间',
            opening_hours='08:00—24:00', at=hs.now_iso(), evidence=evidence,
            task_credit=False, original_navigation=deepcopy(rec.get('navigation', {})))
        self.save()
        self._close_daily('group_not_open_close')
        hs.require_observation(s.wait_until_main(6), '未开放副本关页回村未确认，暂不进入通缉')
        rec.pop('navigation', None)
        rec['availability']['home_returned'] = True
        if not hasattr(self.owner, '_not_open_tasks'):
            self.owner._not_open_tasks = set()
        self.owner._not_open_tasks.add((self.slot['leader_slot'], 'group'))
        self.save()
        self.owner.event('pipeline_task_not_open', self.account, task='group_instance',
            evidence=evidence, detail='组队副本当前不在开放时间（08:00—24:00），本轮跳过，继续通缉；未计完成')

    def finish_task(self, task, rec):
        s = self.scheduler
        hs.pending_if(task == 'group' and not group_reward_zero_confirmed(rec), '副本今日剩余奖励尚未正向确认归零，不能结束或解散；保留原场次')
        hs.pending_if(task == 'strong' and not strong_stop_confirmed(rec, self.slot.get('owner')), '强者队长尚未确认体力不足或奖励归零，不能结束或解散')
        if task == 'group' and self.visible(PAGE_ANCHORS[task],PAGE_ROIS[task]):
            return self.close_page(task)
        if task == 'strong' and self.visible('strong_approach_anchor.bmp',(250,80,1720,950)):
            s._close_team_activity_page(self.account,hs.TEAM_ACTIVITY_BY_KEY['strong_approach'])
            return
        from hyol_navigation import return_to_leaf
        return_to_leaf(s,self.account,allow_pending_navigation=True)
        members, evidence = self.owner.snapshot(self.account)
        hs.require_observation(same_named_members(members,self.slot['members']), '结束时队伍成员改变，该队整体待续')
        self.checkpoint(rec, status='done', task_completed=True, home_returned=True, phase='done',
                         evidence=evidence, finished_at=hs.now_iso(), evidence_scope='captain')

    def finish_strong_stamina(self, rec, team, spec, first_frame):
        s = self.scheduler
        frames = list(observation_frames(s, first=first_frame, interval=.1))
        hs.require_observation(all(s.strong_stamina_warning(frame) for frame in frames), '体力不足提示未连续三帧确认，保留强者未决动作')
        evidence = captain_proof(self, frames[-1], 'pipeline_strong_no_stamina')
        attempt = rec['completed']+1
        start = self.action(s._team_attempt_base(team, spec, attempt) + '_start')
        # The same verified activity page plus its explicit refusal proves
        # this pending start never became a battle. No battle is credited.
        if s.state.action_status(self.account.name, start) == 'pending':
            s.commit_action(self.account, start, '明确体力不足拒绝开战；battle_credit=false：' + evidence)
        self.checkpoint(rec, captain=self.slot.get('owner'), stop_reason='stamina_exhausted', stamina_exhausted=True,
                         stamina_observations=3, stamina_evidence=evidence,
                         refused_start_resolved=True, reward_exhausted=False, phase='finishing')
        self.finish_task('strong', rec)
        self.event('pipeline_strong_stamina_stop', task='strong_approach', evidence=evidence,
                   battle_credit=False, detail='体力不足已确认，停止强者；未将奖励次数记为0')

    def verify_strong_party(self, rec, team, spec, frame):
        s = self.scheduler
        if getattr(self.owner, 'preformed_duos', False):
            return frame
        for frame in observation_frames(s, first=frame):
            hs.pending_if(not s.verify_identity(self.account, frame)[0] or not portrait_leader_present(s, frame), '强者当前队长实名或队长标记未核实')
            if party_header_matches(self.slot.get('party_header'),frame,self.slot['members']):
                return frame
        hs.pending_if(rec.get('party_recheck_used') or rec.get('intent'), '强者原队伍头像栏未核实，保留原队伍和场次')
        # Map-player names can cross the party strip. Re-enrol only after
        # three fresh full-room member observations, never from failure alone.
        rec['party_recheck_used'] = True
        self.save()
        expected = tuple(self.slot['members'])
        previous = self.slot.get('party_header')
        hs.require_click(s, self.account, 'team_activity_close.bmp', (1300,280,1420,390), 17, 17,
                         self.action('strong_party_recheck_close'), [spec.page_anchor], threshold=.98,
                         anchor_threshold=.98, missing='强者核队前关闭按钮未确认')
        hs.require_observation(s.wait_until_main(6), '强者核队前主界面未确认')
        members, evidence = self.owner.snapshot(self.account)
        if not same_named_members(members,expected):
            self.slot['party_header'] = previous
            raise hs.PendingError('强者重新核对的原队伍名单变化，未开战')
        s.open_strong_approach(team,self.account,spec)
        frames = []
        for fresh in observation_frames(s):
            if (not s.verify_identity(self.account,fresh)[0] or not portrait_leader_present(s,fresh)
                    or not self.visible(spec.page_anchor,(250,80,1720,950),fresh)):
                raise hs.PendingError('强者重新采集时身份或页面变化，未开战')
            frames.append(fresh)
        proof = enroll_party_header(frames,list(expected),self.slot['owner'],evidence)
        hs.require_observation(proof, '强者页队员姓名仍被遮挡，未开战')
        proof['enrollment_page'] = 'strong_after_verified_room'
        self.slot['party_header'] = proof
        self.save()
        s.event('pipeline_strong_party_reverified',self.account,evidence=evidence,members=list(expected))
        return frames[-1]

    def check_round(self, mode, battle, frame, label):
        previous, guard = self._round_watchdogs.get(mode, (None, None))
        if previous != battle:
            guard = hs.BattleWatchdog.from_config(self.scheduler.config)
            self._round_watchdogs[mode] = battle, guard
        hs.check_battle_watchdog(self.scheduler, guard, self.account, frame, label, mode=mode)

    def mark_progress(self, rec, poll):
        rec['last_progress'] = time.time()
        self.next_poll_seconds = poll
        self.save()

    def observe_battle(self, rec, frame, battle, base, *, strong=False):
        """Record battle timing and consume at most one visible result control."""
        s = self.scheduler
        result, finished = team_result(s, frame)
        fighting = strong and s.strong_battle_visible(frame)
        # A result receipt must be durable before probing the optional return button.
        returning = not strong and not finished and self.visible('group_return_game_current.bmp', GROUP_RETURN_ROI, frame, .90)
        settled = finished or returning
        if settled:
            rec['launched_battle'] = battle
        playing = fighting or s._battle_auto_on_visible(frame)
        new_timer = playing and 'battle_timer_started_at' not in rec
        if new_timer:
            rec['battle_timer_started_at'] = time.time()
        if settled and 'battle_timer_started_at' in rec:
            rec.setdefault('battle_result_observed_at', time.time())
        if settled or playing and (new_timer or rec.get('launched_battle') != battle):
            self.checkpoint(rec, launched_battle=battle)
        if not strong and finished:
            returning = self.visible('group_return_game_current.bmp', GROUP_RETURN_ROI, frame, .90)
        if returning:
            self.send_once(rec, 'group_return_game_current.bmp', GROUP_RETURN_ROI, 45, 20, base+'_return')
        elif finished:
            point = (55, 18) if result and (not strong or result.startswith('team_')) else (64, 19)
            roi = hs.TEAM_BATTLE_RESULT_ROI if result else hs.TEAM_REWARD_RESULT_ROI
            suffix = '_result' if result else '_reward'
            self.send_once(rec, finished, roi, *point, base+suffix+('_confirm' if strong else ''))
        else:
            return fighting, playing

    def _battle_frame(self, task, rec):
        s = self.scheduler
        if task == 'strong' or getattr(s, 'run_context', None):
            phase = rec.get('phase', 'ready')
            frame = s.switch_account(self.account, verify=phase == 'ready' or task != 'strong' and phase == 'verify_members')
            self.account = s.by_name[self.account.name]
        else:
            frame = s.switch_account(self.account)
        if getattr(self.owner, 'verify_all_combatants', False):
            return self.owner.ensure_battle_controls(self, task, rec, frame)
        return frame

    def tick_strong(self, rec):
        s = self.scheduler
        bound = {s.state.aliases.get(a.name, a.name): a for a in s.accounts}
        team = hs.Team(self.account.index, tuple(bound[name].name if name in bound else name
                                                for name in self.slot['members']))
        spec = self._strong
        frame = self._battle_frame('strong', rec)
        if s.strong_stamina_warning(frame):
            return self.finish_strong_stamina(rec,team,spec,frame)
        if rec.get('phase') == 'finishing':
            return self.finish_task('strong',rec)
        if self.absent_intent(rec,frame):
            return
        battle = rec['completed']+1
        base = s._team_attempt_base(team,spec,battle)
        on_page = self.visible(spec.page_anchor,(250,80,1720,950),frame)
        if rec.get('phase','ready') == 'ready':
            if not on_page:
                s.open_strong_approach(team,self.account,spec)
                return
            frame = self.verify_strong_party(rec,team,spec,frame)
            remaining = s._read_team_reward_remaining(self.account,spec,frame)
            if remaining == 0:
                if self.observed('strong_zero'):
                    evidence = captain_proof(self, frame, 'pipeline_strong_captain_zero')
                    self.checkpoint(rec, captain=self.slot['owner'],captain_remaining=0,captain_observations=3,
                                     reward_exhausted=True,zero_evidence=evidence,phase='finishing')
                return
            self.samples['strong_zero'] = 0
            # One collaboration reward can leave the normal count unchanged.
            hs.pending_if(battle > spec.reward_counter_max+1, '强者已达到本轮免费场次上限，保留次数与原队伍')
            self.checkpoint(rec, status='running',phase='running',reward_before=remaining,
                             captain_remaining=remaining,last_progress=time.time())
            return self.send_once(rec,spec.start_template,(600,500,1450,1000),55,18,base+'_start')

        battle_state = self.observe_battle(rec, frame, battle, base, strong=True)
        if battle_state is None:
            return
        fighting, playing = battle_state
        acknowledged = all(s.state.action_status(self.account.name,self.action(base+suffix)) == 'done'
                           for suffix in ('_result_confirm','_reward_confirm'))
        if on_page and acknowledged:
            hs.require_observation(s.verify_identity(self.account,frame)[0], '强者结算返回后的队长实名未确认')
            remaining = s._read_team_reward_remaining(self.account,spec,frame)
            hs.pending_if(remaining not in (rec['reward_before'],rec['reward_before']-1), '强者结算后的普通奖励次数与本场不符，保留原场次')
            previous = self.samples.get('strong_settled')
            count = previous[1]+1 if previous and previous[0] == remaining else 1
            self.samples['strong_settled'] = (remaining,count)
            if count >= 3:
                evidence = captain_proof(self, frame, f'pipeline_strong_{battle}_settled')
                rec.update(completed=battle,phase='ready',captain_remaining=remaining,last_progress=time.time())
                rec.setdefault('battle_history',[]).append(dict(battle=battle,remaining=remaining,evidence=evidence,
                    result_action=self.action(base+'_result_confirm'),reward_action=self.action(base+'_reward_confirm')))
                self.samples.pop('strong_settled',None)
                self.save()
                self.event('pipeline_battle_complete',task='strong',completed=battle,remaining=remaining,evidence=evidence,
                           detail='队长结果、通关奖励及返回活动页均已核实，等待另一队完成本轮')
            return
        self.samples.pop('strong_settled',None)
        if s.main_ready(frame) and acknowledged:
            s.open_strong_approach(team,self.account,spec)
            return
        self._advance_battle(rec, frame, battle, base, playing, spec=spec, fighting=fighting)

    def _advance_battle(self, rec, frame, battle, base, playing, *, spec=None, fighting=False):
        s = self.scheduler
        strong = spec is not None
        if not strong:
            self.check_round('group_instance', battle, frame, f'pipeline_group_battle_{battle}')
        manual = fighting and self.visible('battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, frame)
        if fighting and not manual:
            self.check_round('strong_approach', battle, frame, base)
            return self.mark_progress(rec, 4)
        if s._team_battle_start_visible(frame):
            label = base + ('_battle_start' if strong else '_start')
            clicks_before = s.content_click_count if strong else None
            try:
                self.send_once(rec, hs.TEAM_BATTLE_START_TEMPLATE, hs.TEAM_BATTLE_START_ROI, 65, 23, label)
            except (hs.SafetyError, hs.PendingError):
                # The countdown may start the battle between detection and the
                # input guard. Only withdraw an unsent intent on positive live
                # battle/result evidence; never claim that an input was sent.
                if (not strong or s.content_click_count != clicks_before
                        or s.state.action_status(self.account.name, self.action(label)) != 'new'):
                    raise
                fresh = s.switch_account(self.account, verify=False)
                if (not s.strong_battle_visible(fresh) and not s._team_result_template(fresh)
                        and not s._team_reward_result_visible(fresh)):
                    raise
                rec.pop('intent')
                rec.update(launched_battle=battle, last_progress=time.time())
                evidence = captain_proof(self, fresh, 'pipeline_strong_automatic_start')
                self.save()
                self.event('pipeline_strong_automatic_start', evidence=evidence, content_clicks=0, battle_credit=False)
            return
        leader = spec.leader_start_template if strong else 'team_leader_final_start.bmp'
        roi = (650,400,1250,850)
        if leader and self.visible(leader, roi, frame, .92 if strong else .90):
            return self.send_once(rec, leader, roi, 55, 18, base+('_leader_start' if strong else '_final'))
        if manual or self.visible('battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, frame):
            return self.send_once(rec, 'battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, 29, 29, base+'_auto')
        if playing:
            if strong:
                self.check_round('strong_approach', battle, frame, base)
            self.mark_progress(rec, 4 if strong else 8)
        elif strong:
            hs.pending_if(time.time()-rec.get('last_progress',time.time()) >= 60, '强者60秒未确认战斗或结算进展，保留本场，不重复开战')
        else:
            hs.pending_if(time.time()-rec['last_progress'] >= 60, '副本60秒未确认进展，保留原场次')
            self.next_poll_seconds = 2

    def round_settled(self, task, completed_before):
        rec = self.record(task)
        return (rec.get('status') == 'done' or (rec.get('completed',0) > completed_before
                and not rec.get('intent') and rec.get('phase') in ('ready','verify_members','finishing','done')))

    def round_started(self, task, completed_before):
        rec = self.record(task)
        if self.round_settled(task,completed_before):
            return True
        if rec.get('intent'):
            return False
        if task == 'wanted':
            return rec.get('phase') in ('running','checking_empty','finishing','done') and not rec.get('navigation')
        return rec.get('launched_battle',0) > completed_before

    def tick(self, task):
        s, rec = self.scheduler, self.record(task)
        s._performance_task = 'team_' + task
        self.next_poll_seconds = .6
        if task == 'strong':
            return self.tick_strong(rec)
        f = self._battle_frame(task, rec)
        if task == 'group':
            if not (self.daily_page_present(f)
                    and self.visible('daily_group_detail_current.bmp', (1090,310,1220,350), f, .98)
                    and self.visible('daily_participate_disabled_current.bmp', (1051,569,1351,819), f, .98)):
                self.samples['group_not_open'] = 0
            if self.visible('group_solo_warning_current.bmp', (760,480,1150,540), f, .95):
                if getattr(self.owner, 'preformed_duos', False):
                    return self.acknowledge_duo_warning(rec, f)
                return self.cancel_rejected_group_entry(rec, f)
        hs.pending_if(self.visible('wanted_solo_warning_current.bmp',(780,500,1135,570),f,.95), '已有队伍无法继续；不确认单人参战，该队整体待续')
        phase = rec.get('phase', 'ready')
        if task == 'group' and phase == 'rejected_entry':
            return self.reconcile_rejected_group_entry(rec,f)
        if phase == 'finishing':
            return self.finish_task(task,rec)
        if phase == 'verify_members':
            if not getattr(self.owner, 'preformed_duos', False):
                if task == 'group' and self.owner.group_party_verified(self.account, self.slot, f):
                    self.next_poll_seconds = .05
                elif self.visible(PAGE_ANCHORS[task], PAGE_ROIS[task], f):
                    return self.close_page(task)
                elif not same_named_members(self.owner.snapshot(self.account)[0], self.slot['members']):
                    raise hs.PendingError('下一场开始前成员改变，该队整体待续')
            return self.checkpoint(rec, phase='ready', last_progress=time.time())
        if self.absent_intent(rec,f):
            return
        wanted_ready = task == 'wanted' and phase == 'ready'
        if wanted_ready and self.daily_page_present(f) and wanted_daily_zero(s, f):
            hs.require_observation(s.verify_identity(self.account,f)[0], '通缉完成行可见，但队长实名未确认')
            if self.observed('wanted_daily_zero'):
                rec.update(phase='checking_empty',daily_remaining=0,
                           daily_zero_evidence=captain_proof(self, f, 'pipeline_wanted_daily_zero'))
                rec.setdefault('deadline_at',time.time()+1200)
                rec.pop('navigation',None)
                self.save()
            return
        self.samples['wanted_daily_zero'] = 0
        if wanted_ready and self.observe_existing_wanted(rec, f):
            self.next_poll_seconds = 10
            return
        if 'navigation' in rec or phase == 'ready' and not self.visible(PAGE_ANCHORS[task], PAGE_ROIS[task], f):
            self.samples['group_zero'] = 0
            return self.navigate(task, rec, f)
        if task == 'wanted' or phase == 'ready' and task != 'group':
            return self._wanted(rec, f, phase)
        self._group(rec, f, phase == 'ready')

    def _wanted(self, rec, f, phase):
        s = self.scheduler
        if phase == 'ready':
            hs.pending_if(rec.get('deadline_at') is not None and time.time() >= rec['deadline_at'], '通缉原1200秒截止已到，不重新启动自动完成')
            legacy = [key for key in self.slot.get('legacy_navigation',[])
                      if s.state.action_status(self.account.name,key) == 'pending']
            if legacy:
                if self.observed('legacy_wanted_page'):
                    evidence = captain_proof(self, f, 'pipeline_legacy_wanted_page')
                    for key in legacy:
                        s.commit_action(self.account,key,'当前通缉页连续三帧正向核实原导航；未计战斗或奖励：'+evidence)
                    self.slot['legacy_navigation_evidence'] = evidence
                    self.save()
                return
            rec.update(phase='auto_pending',last_progress=time.time())
            rec.setdefault('deadline_at',time.time()+1200)
            self.save()
            return self.send_once(rec, 'wanted_team_auto.bmp', (1050,300,1300,500), 58, 17, 'wanted_auto')
        if phase == 'checking_empty' and self.daily_page_present(f):
            return self._close_daily('wanted_finished_daily_close')
        if (rec.get('observed_existing_chain') and not rec.get('intent')
                and self.visible(PAGE_ANCHORS['wanted'],PAGE_ROIS['wanted'],f,.98)
                and self.visible('wanted_team_close.bmp',PAGE_ROIS['wanted'],f,.98)):
            if self.observed('wanted_catalogue'):
                self.checkpoint(rec, phase='ready',observed_existing_chain=False)
            return
        self.samples['wanted_catalogue'] = 0
        empty = s.main_ready(f) and hs.wanted_task_list_is_empty(f)
        if empty and not self.scene_transition(f) and not self.wanted_task_present(f):
            rec['phase'] = 'checking_empty'
            self.next_poll_seconds = .3
            if self.observed('wanted', 5):
                evidence = captain_proof(self, f, 'pipeline_wanted_empty')
                self.checkpoint(rec, phase='finishing',completed=1,empty_evidence=evidence)
            return  # A late, positive empty list is reconciled without starting a new chain.
        self.samples['wanted'] = 0
        if phase == 'checking_empty':
            rec['phase'] = 'running'
        hs.pending_if(time.time() >= rec['deadline_at'], '通缉原1200秒截止已到，任务列表尚未核实清空')
        auto = s._battle_auto_on_visible(f)
        manual = not auto and self.visible('battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, f)
        in_battle = auto or manual
        # An empty list that reached here already showed movement or a wanted marker.
        known_progress = in_battle or empty or self.scene_transition(f) or self.wanted_task_present(f)
        if in_battle:
            if getattr(self, '_wanted_watchdog', None) is None:
                self._wanted_watchdog = hs.BattleWatchdog.from_config(s.config)
            hs.check_battle_watchdog(s, self._wanted_watchdog, self.account, f,
                                    'pipeline_wanted_battle', mode='wanted')
        else:
            self._wanted_watchdog = None
        if known_progress:
            self.checkpoint(rec, last_progress=time.time())
        elif time.time()-max(rec.get('last_progress',time.time()),rec.get('observation_resumed_at',0)) >= 60:
            raise hs.PendingError('通缉60秒未确认活动进展，保留原自动操作和截止时间')
        if manual or auto and self.visible('battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, f):
            rec['auto_sequence'] = rec.get('auto_sequence',0)+1
            self.send_once(rec,'battle_auto_off.bmp',hs.BATTLE_AUTO_ROI,29,29,
                           f'wanted_battle_auto_{rec["auto_sequence"]}')
        else:
            self.next_poll_seconds = 10

    def _group(self, rec, f, ready):
        if ready:
            daily, friend = self.group_rewards(f)
            remaining = daily+friend
            counts = dict(daily_remaining=daily, friendship_remaining=friend)
            if remaining == 0:
                if self.observed('group_zero'):
                    evidence = captain_proof(self, f, 'pipeline_group_reward_zero')
                    self.checkpoint(rec, phase='finishing', reward_exhausted=True, zero_evidence=evidence, **counts)
                return
            self.samples['group_zero'] = 0
            battle = rec['completed']+1
            self.event('pipeline_group_remaining', task='group', **counts, next_battle=battle,
                       detail=f'今日剩余{daily}次，友情剩余{friend}次；继续副本第{battle}场')
            self.checkpoint(rec, phase='running',reward_before=remaining,daily_before=daily,friend_before=friend,
                             counter_scope='daily_and_friendship',last_progress=time.time())
            label = f'group_{battle}_select'
            retries = sum(r['selection']['label'].startswith(label) for r in rec.get('entry_rejections',[]))
            hs.pending_if(retries > 3, '副本缺员入场反复被拒，保留队伍待续')
            if retries:
                label += f'_retry{retries}'
            return self.send_once(rec, 'team_instance_hard_card.bmp', (550,300,950,650), 200, 130, label)
        battle = rec['completed']+1
        if self.visible(PAGE_ANCHORS['group'],PAGE_ROIS['group'],f):
            self.recover_group_counter(rec)
            daily,friend = self.group_rewards(f)
            remaining = daily+friend
            if remaining == rec['reward_before']-1:
                settled = self.observed('group')
                if self.owner.group_party_verified(self.account, self.slot, f):
                    continued = self.observed('group_party')
                else:
                    self.samples['group_party'] = 0
                    continued = False
                if settled:
                    evidence = captain_proof(self, f, f'pipeline_group_{battle}_settled')
                    counts = dict(daily_remaining=daily, friendship_remaining=friend)
                    rec.update(completed=battle, phase='ready' if continued else 'verify_members', **counts, last_progress=time.time())
                    rec.setdefault('battle_history', []).append(dict(battle=battle, **counts, evidence=evidence, party_verified=continued))
                    self.samples.update(group=0, group_party=0)
                    self.next_poll_seconds = .05
                    self.save()
                    self.event('pipeline_battle_complete', task='group', completed=battle, remaining=remaining, **counts,
                               evidence=evidence, detail=f'副本第{battle}场结算；今日剩余{daily}，友情剩余{friend}；'
                               + ('继续下一场' if remaining else '奖励已归零，核实收尾'))
                return
        self.samples.update(group=0, group_party=0)
        base = f'group_{battle}'
        battle_state = self.observe_battle(rec, f, battle, base)
        if battle_state is not None:
            self._advance_battle(rec, f, battle, base, battle_state[1])


def _mapping(value):
    return value if isinstance(value, dict) else {}


class TeamPipelineRunner:
    # Non-bond clients predating per-team goals use the same immutable defaults.
    bond_count, preformed_duos, preformed_pairs, preformed_trio = 5, False, (), ()

    def __init__(self, leaders=(), tasks=TEAM_TASKS, solo_tasks=DEFAULT_SOLO_OPTIONS,
                 *, arena_wins=5, arena_target_mode='tickets', formation='keep', managed_enabled=True, event_sink=None, root=hs.ROOT,
                 run_context=None, bond_count=bond_count, preformed_duos=preformed_duos,
                 bond_target_mode='battles', bond_kill_target=160, bond_score_target=100, bond_team_goals=(), preformed_pairs=(), preformed_trio=()):
        from hyol_bond_goals import validate_options, validate_pairs
        validate_options(bond_target_mode, bond_kill_target, bond_score_target, bond_team_goals)
        validate_pairs(preformed_pairs, leaders)
        if (len(leaders) > 6 or len(set(leaders)) != len(leaders)
                or any(type(slot) is not int or slot not in range(1,7) for slot in leaders)):
            raise ValueError('队长标签须互不重复；留空可自动识别')
        if not tasks or len(set(tasks)) != len(tasks) or any(t not in SUPPORTED_TEAM_TASKS for t in tasks):
            raise ValueError('已有队伍衔接支持副本、通缉、强者和二人羁绊')
        if len(set(solo_tasks)) != len(solo_tasks) or any(t not in SOLO_OPTIONS for t in solo_tasks):
            raise ValueError('后续单人任务选择无效')
        if type(bond_count) is not int or not 1 <= bond_count <= 99:
            raise ValueError('每队羁绊场数须为1～99')
        if type(preformed_duos) is not bool or preformed_duos and not preformed_pairs and any(i not in (1,3,5) for i in leaders):
            raise ValueError('已组好二人队按1+2、3+4、5+6执行')
        set_solo_options(self, arena_wins, arena_target_mode, formation, managed_enabled, pipeline=True)
        self.leaders = tuple(leaders)
        from hyol_arena_3v3 import normalize_tasks,validate_trio
        self.tasks = normalize_tasks(tuple(t for t in tasks if t != 'bond') + (('bond',) if 'bond' in tasks else ()))
        self.preformed_trio=validate_trio(preformed_trio) if 'arena_3v3' in tasks else ()
        self.bond_count = bond_count
        self.bond_target_mode, self.bond_kill_target = bond_target_mode, bond_kill_target
        self.bond_score_target, self.bond_team_goals = bond_score_target, tuple(tuple(row) for row in bond_team_goals)
        self.preformed_duos = preformed_duos
        self.preformed_pairs = tuple(tuple(row) for row in preformed_pairs)
        self.verify_all_combatants = True
        self.solo_tasks = tuple(solo_tasks)
        self.root, self.sink = Path(root), event_sink
        from hyol_run_context import RunContext
        self.run_context = run_context or RunContext.create(self.root)
        self.deferred_solo_tasks = tuple(getattr(self.run_context, 'pipeline_deferred_tasks', ()))
        with self.run_context.activate():
            self.scheduler = PipelineScheduler(event_sink)
        self.scheduler.command_kind = 'team_pipeline'
        if self.preformed_duos:
            self.scheduler.config['PreserveActivityNotices'] = '1'
        self.scheduler.config['AllowMarketPurchase'] = '0'
        self.path = self.scheduler.shared_state_directory / 'team_pipeline_latest.json'
        self.record = {}
        self.drivers = {}
        self.bond_drivers = {}
        self._wanted_last_poll = {}
        self._wanted_deferred = {}
        self._poll_clock = time.monotonic
        self.solo = None
        self.solo_exclusions = {}
        self._not_open_tasks = set()

    def save(self):
        self.record['updated_at'] = hs.now_iso()
        hs.atomic_json(self.path,self.record)

    def ensure_battle_controls(self, driver, task, rec, frame):
        from hyol_team_controls import ensure
        return ensure(self, driver, task, rec, frame)

    def _solo_calendar_plan(self):
        day = self.record.get('execution_day')
        if day is None:
            return {}  # Never reinterpret a historical request using today.
        try:
            plan = calendar_task_plan(self.solo_tasks, day)
        except (TypeError, ValueError):
            return {}
        return dict(requested_solo_tasks=plan['requested_tasks'], effective_solo_tasks=plan['effective_tasks'],
                    calendar_skipped_tasks=plan['calendar_skipped'])

    def _effective_solo_selection(self):
        has_calendar = not CALENDAR_TASKS.isdisjoint(self.solo_tasks)
        requested = _mapping(self.record.get('request')).get('solo_tasks')
        if (has_calendar or requested is not None) and requested != list(self.solo_tasks):
            return self.solo_tasks, {}, False
        names = ('requested_solo_tasks', 'effective_solo_tasks', 'calendar_skipped_tasks')
        if not has_calendar and not any(name in self.record for name in names):
            return self.solo_tasks, {}, True
        expected = self._solo_calendar_plan()
        saved = {key: self.record.get(key) for key in names}
        if not expected or hs.checkpoint_bytes(saved) != hs.checkpoint_bytes(expected):
            return self.solo_tasks, {}, False
        return tuple(expected['effective_solo_tasks']), expected['calendar_skipped_tasks'], True

    def event(self, name, account=None, **fields):
        self.scheduler.event(name,account,**fields)

    def request_key(self):
        return dict(leaders=list(self.leaders),team_tasks=list(self.tasks),solo_tasks=list(self.solo_tasks),
                    arena_wins=self.arena_wins,arena_target_mode=self.arena_target_mode,
                    formation=self.formation,final_managed=self.managed_enabled,
                    bond_count=self.bond_count, preformed_duos=self.preformed_duos,
                    bond_target_mode=getattr(self,'bond_target_mode','battles'), bond_kill_target=getattr(self,'bond_kill_target',0),
                    bond_score_target=getattr(self,'bond_score_target',100), bond_team_goals=list(getattr(self,'bond_team_goals',())),
                    preformed_pairs=list(self.preformed_pairs),
                    **({'preformed_trio':list(self.preformed_trio)} if self.preformed_trio else {}))

    def _selected_party(self, index):
        names = self.scheduler._bound_identity_names
        slots = self.preformed_trio
        if self.preformed_duos:
            pairs = self.preformed_pairs or ((1,2), (3,4), (5,6))
            slots = (index, dict(pairs).get(index))
        hs.require_observation(all(i in names for i in slots), '已组队标签身份未全部核实，本队暂缓')
        return [names[i] for i in slots]

    def _resume_leaders(self, record, leaders):
        s = self.scheduler
        teams = _mapping(record.get('teams'))
        expected = record.get('expected_accounts')
        hs.require_observation(isinstance(leaders, list) and leaders
                and all(type(i) is int and 1 <= i <= len(s.accounts) for i in leaders)
                and len(set(leaders)) == len(leaders) and set(teams) == set(map(str, leaders))
                and _names(expected) and len(set(expected)) == len(expected) == record.get('required_account_count'),
                '原队长标签或账号范围不完整，保留原队伍')
        missing = set()
        if not self.leaders:
            # Saved badges identify original roles only. A fresh snapshot still
            # verifies captain and members immediately before any new dissolve.
            missing = set(leaders).difference(s._automatic_captain_slots, vars(s).get('_original_captain_slots', ()))
        assigned = set()
        for index in leaders:
            slot = _mapping(teams[str(index)])
            if (index not in missing and slot.get('status') in ('new', 'pending')
                    and not slot.get('tasks') and not slot.get('members') and not slot.get('phase')):
                continue  # Stopped before the first room observation.
            if _mapping(slot.get('tasks')).get('arena_3v3') and _names(slot.get('members')):
                slot['members'] = [s.state.aliases.get(name, name) for name in slot['members']]
            party = self._selected_party(index)
            owner = s._bound_identity_names.get(index)
            # Older duo runs persisted a reservation before the first observation.
            reservation = (self.preformed_duos and slot.get('membership_source') == 'user_preformed_pairs'
                           and slot.get('status') == 'pending' and not slot.get('team_evidence')
                           and not slot.get('tasks') and not slot.get('phase'))
            hs.require_observation(_original_party(slot, index, owner, reservation=reservation)
                    and (not party or (slot['members'] == party if self.preformed_duos
                                       else same_named_members(slot['members'], party)))
                    and (index not in missing or released(slot) or slot.get('phase') == 'dissolve')
                    and set(slot['members']).issubset(expected) and assigned.isdisjoint(slot['members']),
                    '原队长或原队伍成员未核实，保留原任务')
            assigned.update(slot['members'])
            if released(slot) and not {'bond','arena_3v3'}.intersection(self.tasks):
                action = 'pipeline_'+record['id']+'_dissolve'
                status = s.state.action_status(s.accounts[index-1].name, action)
                hs.require_observation(status in ('done', 'pending'), '解散结果缺少原动作，不能交接单人')
                if status == 'pending':
                    slot.update(status='complete', phase='dissolve', home_returned=False)
        self.leaders, self._unseen_captains = tuple(leaders), missing

    def initialize_run(self):
        s = self.scheduler
        if getattr(self.run_context,'pipeline_resume',False):
            original = read_checkpoint(self.path)
            request = self.request_key()
            if not self.leaders:
                request['leaders'] = _mapping(original.get('request')).get('leaders')
            if (original.get('id') != self.run_context.identifier or original.get('execution_day') != s.state.day
                    or original.get('requested_solo_tasks', request['solo_tasks']) != request['solo_tasks']
                    or hs.checkpoint_bytes(original.get('request')) != hs.checkpoint_bytes(request)
                    or original.get('session_token') != s.session_token):
                raise hs.PendingError('已有队伍原请求、执行日期或会话不一致，未重开任务')
            if 'leaders' in request:
                self._resume_leaders(original, request['leaders'])
            self.record = original
            self._selected_solo_tasks(())
            self.event('pipeline_original_run_restored',content_clicks=0,
                       detail='恢复原场次、奖励次数、通缉自动链和未决动作，不创建新预算')
            return
        self.record = dict(id=self.run_context.identifier, request=self.request_key(),
            source_day=s.state.day, execution_day=s.state.day, session_token=s.session_token,
            phase='teams', teams={str(i):dict(status='new',tasks={}) for i in self.leaders},
            required_account_count=len(s._bound_identity_names),
            expected_accounts=sorted(set(s._bound_identity_names.values())))
        # Freeze the selection once. A 05:00 cutoff must not rewrite unfinished work.
        self.record.update(self._solo_calendar_plan())
        prior=getattr(self.run_context,'pipeline_previous_arena_scope',None)
        if prior:self.record['previous_arena_scope']=prior
        self.save()
        from hyol_team_resume import checkpoint_started
        checkpoint_started(self.run_context)


    def snapshot(self, account, *, leave_open=False):
        s = self.scheduler
        if self.preformed_duos:
            # User supplied the three already formed pairs. No member-room
            # opening or re-enrolment is performed in this mode.
            members = self._selected_party(account.index)
            evidence = str(s.save_raw_evidence(s.capture(), account, 'pipeline_preformed_duo', 'observed'))
            return tuple(members), evidence
        hs.require_observation(s.main_ready(), '队长未确认主界面，不能打开队伍覆盖战斗')
        hs.require_observation(portrait_leader_present(s,s.capture()), '当前角色头像未确认队长标记；队员栏标记不作为队长证据')
        s.open_team_room(account,'pipeline_snapshot_open')
        hs.require_observation(s.wait_template('team_room_close.bmp',ROOM,6), '已有队伍房间未确认')
        frames = room_observations(s, captain_error='所选标签没有正向队长权限', check_stop=True)
        result, observed, verified = None, [], False
        try:
            for frame, got in frames:
                owner = s.state.aliases.get(account.name)
                required_size = self.record.get('required_team_size')
                if (owner not in got or len(got) not in (2,3)
                        or required_size is not None and len(got) != required_size
                        or result is not None and got != result):
                    raise hs.PendingError('已有队伍人数或实名成员未连续核实')
                result = got
                observed.append(frame)
            evidence = str(s.save_raw_evidence(frame,account,'pipeline_existing_team','verified'))
            slot = self.record.get('teams', {}).get(str(account.index), {})
            hs.pending_if(slot.get('members') and not same_named_members(result, slot['members']),
                          '原队伍成员改变，保留原证据')
            proof = enroll_party_header(observed, result, slot.get('owner'), evidence)
            if proof is not None:
                slot['party_header'] = proof
            verified = True
            return result,evidence
        except hs.PendingError as exc:
            failed = str(s.save_raw_evidence(s.capture(),account,'pipeline_existing_team_unresolved','pending'))
            self.event('pipeline_membership_unresolved',account,detail=str(exc),evidence=failed)
            raise
        finally:
            if not (leave_open and verified):
                hs.require_click(s, account, 'team_room_close.bmp', ROOM, 20, 20, 'pipeline_snapshot_close',
                                 ['team_room_close.bmp'], missing='队伍房间关闭未确认')
                hs.require_observation(s.wait_until_main(6), '队伍房间关闭后未确认主界面')

    def group_party_verified(self, account, slot, frame):
        if not isinstance(frame, Image.Image) or not slot.get('party_header'):
            return False
        s = self.scheduler
        return (hs.visible(s, 'group_title_current.bmp', PAGE_ROIS['group'], frame, threshold=.98)
                and hs.visible(s, 'team_instance_close.bmp', (1370,240,1460,330), frame, threshold=.98)
                and portrait_leader_present(s, frame)
                and s.verify_identity(account, frame)[0]
                and party_header_matches(slot['party_header'], frame, slot.get('members', ())))

    def block(self, slot, detail, offline=False):
        offline = offline or isinstance(detail, hs.AccountOffline)
        slot.update(status='pending',last_error=str(detail))
        if offline:
            slot['offline'] = True
        account = getattr(self.scheduler,'active',None)
        if account is not None and account.index == slot.get('leader_slot'):
            try:
                slot['last_error_evidence'] = str(self.scheduler.save_raw_evidence(
                    self.scheduler.capture(),account,'pipeline_team_pending','pending'))
            except (hs.AccountOffline,hs.PendingError,hs.SafetyError):
                pass
        self.save()
        self.event('pipeline_team_pending',tab_index=slot.get('leader_slot'),detail=str(detail),offline=offline)

    def prepare_teams(self):
        s = self.scheduler
        restoring = getattr(self.run_context, 'pipeline_resume', False)
        for index in self.leaders:
            slot = self.record['teams'][str(index)]
            if restoring and released(slot):
                self._require_release(index, slot)
                continue
            closing = restoring and (slot.get('phase') == 'dissolve' or
                    slot.get('status') == 'complete' and not {'bond','arena_3v3'}.intersection(self.tasks))
            if not closing:
                slot['leader_slot'] = index
            account = s.accounts[index-1]
            try:
                if index not in s._bound_identity_names:
                    if getattr(s,'_unavailable_reasons',{}).get(index) == 'offline_prompt':
                        raise hs.AccountOffline(account,'该队长当前已掉线')
                    raise hs.PendingError('队长身份未唯一确认，本队暂缓')
                if closing:
                    # After a sent dissolve there may be no room left to inspect.
                    # Keep the original roster. A new click still needs a live match in dissolve().
                    hs.require_observation(_original_party(slot, index, s._bound_identity_names[index])
                            and not {'bond', 'arena_3v3'}.intersection(self.tasks),
                            '原解散队伍、队长或成员证据不一致，不重新组队或解散')
                    slot['status'] = 'complete'
                    continue
                slot['owner'] = s._bound_identity_names[index]
                existing_arena=slot.get('tasks',{}).get('arena_3v3',{})
                if existing_arena:
                    slot['members']=[s.state.aliases.get(name,name) for name in slot.get('members',[])]
                resuming = restoring and slot.get('members') and slot.get('team_evidence')
                if resuming and existing_arena.get('phase') in ('rewards','matching','battle','exiting','done'):
                    slot['status']='running'
                    self.drivers[index]=LeaderActivityRunner(self,account,slot)
                    self.event('pipeline_original_team_resumed',account,
                               detail='恢复原3v3匹配、战斗或领奖；保留队伍和原动作')
                    continue
                if self.preformed_trio:
                    from hyol_arena_3v3 import page_visible,verify_party,enter_from_world,observed_account
                    expected = self._selected_party(index)
                    frame=observed_account(s,account)
                    if self.tasks==('arena_3v3',) and not page_visible(frame,s.templates):
                        # Entering is reversible. The activity itself gives
                        # three independent own-role highlights and identical
                        # party names; verify those before any match/reward.
                        # This also avoids reinterpreting a preformed party
                        # through the differently rendered invitation room.
                        if not s.main_ready(frame) or not portrait_leader_present(s,frame):
                            raise hs.PendingError('3v3进入前本号主界面及队长标记尚未核实')
                        enter_from_world(s,account)
                        for _ in range(40):
                            s.wait_interruptible(.3);frame=s.capture()
                            if page_visible(frame,s.templates):break
                        else:raise hs.PendingError('3v3入口已点击，活动页尚未核实；不重新组队或匹配')
                    if page_visible(frame,s.templates):
                        hs.pending_if(any(t!='arena_3v3' for t in self.tasks), '已在3v3活动内，其他组队任务尚无本轮完成证据；保留页面，请先核对任务选择')
                        evidence=verify_party(s,self.preformed_trio)
                        slot.update(members=expected,team_evidence=evidence,status='running')
                        self.drivers[index]=LeaderActivityRunner(self,account,slot)
                        self.save()
                        continue
                if resuming and any(isinstance(rec, dict) and rec.get('status') != 'done'
                                    and (rec.get('phase') in ('running','checking_empty','finishing') or rec.get('intent'))
                                    for rec in slot.get('tasks', {}).values()):
                    slot['status']='running'
                    self.drivers[index]=LeaderActivityRunner(self,account,slot)
                    self.event('pipeline_original_team_resumed',account,content_clicks=0,
                               detail='本队原任务已发起，保留成员与自动链；不打开房间遮挡原战斗')
                    continue
                frame = s.switch_account(account)
                account = s.by_name[account.name]
                if not s.main_ready(frame):
                    from hyol_navigation import return_to_leaf
                    hs.pending_if(return_to_leaf(s,account) is not True, '当前页面未确认回到木叶，本队暂缓')
                members,evidence = self.snapshot(account)
                hs.pending_if(resuming and not same_named_members(members, slot['members']), '原队伍成员改变，保留原任务')
                hs.pending_if(self.preformed_trio and set(members)!=set(expected), '现有队伍与指定三人标签不一致，未开始3v3或其他组队任务')
                if self.preformed_duos:
                    slot['membership_source'] = 'user_preformed_pairs'
                slot.update(members=list(members),team_evidence=evidence,status='running')
                self.drivers[index] = LeaderActivityRunner(self,account,slot)
                self.save()
            except (hs.PendingError,hs.SafetyError) as exc:
                self.block(slot,exc)
        occupied = set()
        for slot in self.record['teams'].values():
            members = set(slot.get('members',[]))
            hs.pending_if(occupied & members, '队长所属队伍重叠，不能重复执行同一队伍')
            occupied.update(members)


    def defer_navigation(self,active_index,seconds):
        """Charge another team's foreground work only to unsent UI navigation."""
        if seconds <= 0:return
        changed=False
        for index in self.leaders:
            slot=self.record['teams'][str(index)]
            if index==active_index or slot.get('status')!='running':continue
            for task,rec in slot.get('tasks',{}).items():
                nav=rec.get('navigation')
                if (not nav or nav.get('phase')!='open' or rec.get('phase','ready')!='ready'
                        or rec.get('intent')):continue
                action=pipeline_action(self.record,slot,f'{task}_{rec.get("completed",0)}_entry_participate')
                account=self.scheduler.accounts[index-1]
                if self.scheduler.state.action_status(account.name,action)!='new':continue
                nav['deferred_seconds']=nav.get('deferred_seconds',0)+seconds
                changed=True
        if changed:self.save()

    def _next_pipeline_task(self, index):
        """Each verified captain advances independently through selected activities."""
        records = self.record['teams'][str(index)].get('tasks', {})
        closed = getattr(self, '_not_open_tasks', ())
        for task in _task_order(tuple(self.tasks)):
            if (index, task) not in closed and records.get(task, {}).get('status') != 'done':
                return task
        return None

    def _observe_team_battle_timing(self, driver, task, previous_completed):
        """Learn only from a positively settled round, never from a guessed ETA."""
        if task not in ('group', 'strong'):
            return
        rec = driver.record(task)
        now = time.time()
        completed = rec.get('completed', 0)
        started = rec.get('battle_timer_started_at')
        if completed > previous_completed:
            if isinstance(started, (int, float)) and 1 <= (duration := now - started) <= 1200:
                elapsed = round(duration, 3)
                samples = rec.setdefault('battle_durations', [])
                samples.append(elapsed)
                del samples[:-20]
                ended = rec.get('battle_result_observed_at')
                observed = isinstance(ended, (int, float))
                rec.setdefault('battle_timing_intervals', []).append(dict(
                    started_at=started, ended_at=ended if observed else now, settled_at=now,
                    result_observed=observed, task=task, completed=completed))
                self.event('pipeline_battle_duration', driver.account, task=task, seconds=elapsed, samples=len(samples))
            rec.pop('battle_timer_started_at', None)
            rec.pop('battle_result_observed_at', None)
            self.save()
        elif rec.get('launched_battle', 0) > completed and not rec.get('intent') and not isinstance(started, (int, float)):
            save_checkpoint(self, rec, battle_timer_started_at=now)

    @staticmethod
    def _adaptive_team_poll(driver, task):
        """Adjust observation frequency only. Completion still needs live proof."""
        combat = task in ('group', 'strong')
        base = max(.05, min(8.0 if combat else 60.0, float(getattr(driver, 'next_poll_seconds', .6))))
        if not combat:
            return base
        rec = driver.record(task)
        started = rec.get('battle_timer_started_at')
        durations = rec.get('battle_durations', ())
        if (not isinstance(started, (int, float)) or not durations
                or rec.get('intent') or rec.get('battle_result_observed_at') is not None
                or rec.get('phase') != 'running'
                or rec.get('launched_battle', 0) <= rec.get('completed', 0)):
            return base
        elapsed = max(0.0, time.time() - started)
        recent = sorted(float(value) for value in durations[-20:] if isinstance(value, (float, int)) and 1 <= value <= 1200)
        if not recent:
            return base
        # Long optional reward stages are a normal tail; do not enforce an ETA.
        remaining = recent[len(recent)//2] - elapsed
        if remaining > 12:
            return min(8.0, max(base, remaining / 3))
        return min(base, 2.0 if remaining > 0 else 3.0)

    def _pipeline_timing_summary(self, elapsed):
        teams, first_starts, fully_observed = [], [], True
        for index in self.leaders:
            tasks = self.record.get('teams', {}).get(str(index), {}).get('tasks', {})
            intervals = []
            for rec in tasks.values():
                for row in rec.get('battle_timing_intervals', ()):
                    if isinstance(row, dict):
                        start, end = row.get('started_at'), row.get('ended_at')
                        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
                            intervals.append((start, end))
                            fully_observed &= row.get('result_observed') is True
            teams.append(intervals)
            if intervals:
                first_starts.append(min(intervals)[0])
            else:
                fully_observed = False
        overlap = 0.0
        if len(teams) == 2:
            first, second = teams
            starts = [a for a, _ in second]
            ends = [b for _, b in second]
            if all(a <= b for a, b in zip(ends, starts[1:])):
                overlap = sum(max(0.0, min(b, d) - max(a, c)) for a, b in first
                              for c, d in second[bisect_right(ends, a):bisect_left(starts, b)])
            else:
                # Replays may overlap. Bound the search by the latest end but sum
                # hits in ledger order, retaining float zeroes for disjoint rows.
                order = sorted(range(len(second)), key=starts.__getitem__)
                starts = [starts[i] for i in order]
                latest = list(accumulate((ends[i] for i in order), max))
                terms = (max(0.0, min(b, second[i][1]) - max(a, second[i][0])) for a, b in first
                         for i in sorted(order[bisect_right(latest, a):bisect_left(starts, b)]))
                lo, hi = min(ends), max(starts)
                overlap = sum(terms, 0.0 if any(a >= lo or b <= hi for a, b in first) else 0)
        return dict(total_team_seconds=round(max(0.0, elapsed), 3),
                    observed_start_gap_seconds=round(abs(first_starts[0]-first_starts[1]), 3)
                    if len(first_starts) >= 2 else None,
                    observed_battle_overlap_seconds=round(overlap, 3),
                    battle_overlap_fully_observed=fully_observed,
                    note='Battle starts are first positive observations; overlap is approximate.')

    def _wanted_poll_delay(self, index, now, *, task=None):
        """Park a running wanted chain, never its unresolved start or finish.

        Navigation/action deadlines remain unchanged. A deliberate observation
        gap is not evidence of a frozen battle or sixty seconds of unknown UI.
        """
        if (task or self._next_pipeline_task(index)) != 'wanted':
            return None
        rec = self.record['teams'][str(index)].get('tasks', {}).get('wanted', {})
        if rec.get('phase') != 'running' or rec.get('intent') or rec.get('navigation'):
            return None
        last_poll = getattr(self,'_wanted_last_poll',{}).get(index)
        deferred = getattr(self,'_wanted_deferred',{})
        if index not in deferred and (last_poll is None or now + 1e-7 >= last_poll + 120):
            return None
        blockers = [peer for peer in self.leaders if peer != index
                    and self.record['teams'][str(peer)].get('status') == 'running'
                    and self._next_pipeline_task(peer) not in (None,'wanted')]
        if blockers and last_poll is not None and now+1e-7 < last_poll+120:
            delay = max(0, last_poll + 120 - now)
            if index in deferred:
                return delay
            self._wanted_deferred = deferred
            deferred[index] = now
            rec.update(observation_policy='other_team_priority_120s', observation_deferred_at=time.time(),
                       observation_interval_seconds=120)
            event = 'pipeline_wanted_observation_deferred'
            fields = dict(other_teams=blockers, seconds=round(delay, 3),
                          detail='其他队组队任务优先；通缉自动链两分钟检查一次，原截止时间不变')
        elif index in deferred:
            deferred.pop(index)
            rec['observation_resumed_at'] = time.time()
            delay = 0.0
            event = 'pipeline_wanted_observation_resumed'
            fields = dict(reason='120_seconds_due' if blockers else 'other_teams_finished',
                          detail='轮到通缉检查；全队自动仍逐号核实，不重开原自动链')
        else:
            return None
        driver = self.drivers.get(index)
        if driver is not None:
            driver._wanted_watchdog = None
        self.save()
        self.event(event, tab_index=index, **fields)
        return delay

    def _driver(self, index, slot, task):
        if task not in ('bond', 'arena_3v3'):
            return self.drivers.get(index)
        drivers = self.bond_drivers if task == 'bond' else self.__dict__.setdefault('arena3v3_drivers', {})
        if index not in drivers:
            if task == 'bond':
                from hyol_team_bond import TeamBondDriver as Driver
            else:
                from hyol_arena_3v3 import Arena3v3Driver as Driver
            drivers[index] = Driver(self, self.drivers[index].account, slot)
        return drivers[index]

    def run_teams(self):
        """Single foreground executor; two independent, nonblocking battle states.

        No global per-round barrier: a team can settle and start its next round
        while the other captain remains in a longer bonus/reward battle.
        """
        clock = getattr(self, '_poll_clock', time.monotonic)
        stage_started = clock()
        next_check = dict.fromkeys(self.leaders, stage_started)
        while True:
            self.scheduler.check_stop()
            active = [index for index in self.leaders
                      if self.record['teams'][str(index)].get('status') in ('running', 'complete')]
            if not active:
                timing = self._pipeline_timing_summary(clock() - stage_started)
                self.record['team_timing_summary'] = timing
                self.event('pipeline_timing_summary', **timing)
                self.save()
                return
            progressed = False
            for index in active:
                slot = self.record['teams'][str(index)]
                task = self._next_pipeline_task(index)
                now = clock()
                if task == 'wanted':
                    delay = self._wanted_poll_delay(index, now, task=task)
                    if delay is not None:
                        next_check[index] = clock() + delay
                        if delay > 1e-7:
                            continue
                    now = clock()
                if now + 1e-7 < next_check[index]:
                    continue
                progressed = True
                if slot['status'] == 'complete' or task is None:
                    task = None
                    started = clock()
                    if slot['status'] != 'complete':
                        save_checkpoint(self, slot, status='complete')
                else:
                    driver = self._driver(index, slot, task)
                    if driver is None:
                        self.block(slot, '已核实队伍缺少任务执行器，保留当前进度')
                        continue
                    started = clock()
                    rec = (driver.record(task) if hasattr(driver, 'record') else
                           slot.setdefault('tasks', {}).setdefault(task, {'status': 'new'}))
                    previous = rec.get('completed', 0)
                try:
                    if task is not None:
                        self.event('pipeline_team_tick', driver.account, task=task)
                        driver.tick(task)
                        self._observe_team_battle_timing(driver, task, previous)
                        following = self._next_pipeline_task(index)
                        if following is not None:
                            next_check[index] = clock() + (self._adaptive_team_poll(driver, task) if following == task else 0)
                            continue
                        save_checkpoint(self, slot, status='complete')
                    self.dissolve(index, slot)
                except hs.PendingError as exc:
                    self.block(slot, exc)
                finally:
                    if task == 'wanted':
                        self.__dict__.setdefault('_wanted_last_poll', {})[index] = clock()
                    self.defer_navigation(index, max(0, clock() - started))
            if not progressed:
                earliest = min(next_check[index] for index in active)
                self.scheduler.wait_interruptible(max(.05, min(8.0, earliest - clock())))

    def _release(self, slot, evidence, **fields):
        save_checkpoint(self, slot, status='done', phase='done', dissolve_evidence=evidence, home_returned=True, **fields)

    def _require_release(self, index, slot, *, committed=False):
        reasons = {
            'bond': '二人羁绊场数、结算或回村尚未确认，不解散队伍',
            'group_instance': '副本今日剩余奖励未确认归零，不解散或交接单人',
            'wanted': '通缉任务清空或回村尚未确认，不解散或交接单人',
            'strong_approach': '强者队长未确认体力不足或奖励归零，不解散或交接单人',
            'arena_3v3': '3v3奖励、退出解散或逐号回村证据未齐全',
        }
        for task in self.tasks:
            if task == 'group_instance' and (index, 'group') in getattr(self, '_not_open_tasks', ()):
                continue
            if task == 'group_instance' and (committed or released(slot)):
                group = _mapping(_mapping(slot.get('tasks')).get('group'))
                skip = _mapping(group.get('availability'))
                if (group.get('status') != 'done' and skip.get('status') == 'not_open' and skip.get('evidence')
                        and skip.get('task_credit') is False and skip.get('home_returned') is True):
                    continue
            hs.require_observation(task_verified(slot, task, self), reasons[task])

    def dissolve(self, index, slot):
        if 'arena_3v3' in self.tasks:
            self._require_release(index, slot)
            self._release(slot, slot['tasks']['arena_3v3']['evidence'], release_kind='arena3v3_exit_to_solo')
            return
        s = self.scheduler
        account = s.accounts[index-1]
        if 'bond' in self.tasks:
            self._require_release(index, slot)
            s.switch_account(account)
            rec = slot['tasks']['bond']
            # Leaving Bond already returns to solo play. Do not send a
            # second dissolve/leave-team action after that exit.
            self._release(slot, rec['evidence'], release_kind='bond_exit_to_solo')
            self.event('pipeline_team_released', account, evidence=rec['evidence'],
                       detail='羁绊已退出并恢复单人状态，无额外解散操作')
            return
        # Direct, pre-pipeline room closures have only the two zero counters.
        # A pipeline always records its request and marks the slot complete first.
        tasks = _mapping(slot.get('tasks'))
        direct = (slot.get('status') == 'running' and 'request' not in self.record
                  and 'group_instance' in self.tasks and set(self.tasks) <= set(TEAM_TASKS)
                  and tasks.keys() == {'group'} and group_reward_zero_confirmed(_mapping(tasks['group'])))
        action = 'pipeline_'+self.record['id']+'_dissolve'
        lookup = getattr(s.state, 'action_status', None)
        previous = lookup(account.name, action) if callable(lookup) else None
        hs.pending_if(previous == 'new' and index in getattr(self, '_unseen_captains', ()),
                      '原队长标记未核实，只能核对已发解散，不补点')
        if previous != 'pending' and not direct:
            self._require_release(index, slot, committed=previous == 'done' and slot.get('phase') == 'dissolve')
        hs.require_observation(previous in ('new', 'pending', 'done'), '原解散动作状态未知，不切换或重复解散')
        s.switch_account(account)
        status = s.state.action_status(account.name, action)
        hs.pending_if(status not in ('new', 'pending', 'done') or previous != 'new' and status == 'new',
                      '原解散动作凭据发生变化，未重复解散')
        if status == 'new':
            members,_ = self.snapshot(account,leave_open=True)
            hs.require_observation(same_named_members(members,slot['members']), '解散前队伍成员改变，整队待续')
            save_checkpoint(self, slot, phase='dissolve')
            if self.preformed_duos:
                s.open_team_room(account, 'pipeline_dissolve_open')
                hs.require_observation(s.wait_template('team_room_close.bmp', ROOM, 6), '解散前组队房间未打开')
                _, members = verify_dissolve_room(s, slot['members'])
            send_dissolve(s, account, action, (account.name,), observed=members,
                          threshold=.98, missing='解散按钮未确认')
            hs.require_observation(s.wait_absent('team_room_close.bmp',ROOM,6), '解散后的房间尚未关闭')
        evidence = verify_unteamed(s,account)
        if status != 'done':
            s.commit_action(account,action,'队长连续三帧已无队，解散已确认')
        from hyol_navigation import return_to_leaf
        return_to_leaf(s,account,allow_pending_navigation=True)
        self._release(slot, evidence)
        self.event('pipeline_team_dissolved',account,detail='已完成队伍解散，等待单人交接')

    def _released_members(self):
        return {name for slot in self.record['teams'].values() if released(slot) for name in slot.get('members', ())}

    def _solo_origin(self, s, account, label, missing):
        from hyol_navigation import return_to_leaf
        s.switch_account(account)
        if self.preformed_duos and 'bond' in self.tasks:
            evidence = str(s.save_raw_evidence(s.capture(), account, label, 'verified'))
        else:
            evidence = verify_unteamed(s, account)
        hs.require_observation(return_to_leaf(s, account, allow_pending_navigation=True) is True, missing)
        return evidence

    def handoff(self,solo):
        pending = [slot.get('members', ()) for slot in self.record['teams'].values() if slot.get('status') != 'done']
        pending_members = {name for group in pending for name in group}
        unknown_pending_team = not all(pending)
        released_members = self._released_members()
        s = solo.scheduler
        eligible = []
        for account in tuple(s.accounts):
            s.check_stop()
            try:
                hs.pending_if(account.name in pending_members, '本轮组队任务尚未结束，暂缓该队单人任务')
                hs.pending_if(unknown_pending_team and account.name not in released_members, '仍有未核实成员的原队伍，本号没有解散交接证据，暂缓单人')
                # Captains finish strong approach without visiting members.
                # Dismiss their finished scrolls at this boundary, on the
                # already bound tab, before requiring the visible role again.
                # This acknowledges UI only and never adds battle/task credit.
                frame = s.capture()
                if not self.run_context.layout_matches(frame):
                    frame = self.run_context.stable_layout_frame(s,frame)
                    account = s.by_name[account.name]
                if s._generic_active_tab_x(frame) != account.tab_x:
                    s.chrome_click(account.tab_x,10,f'pipeline_handoff:{account.index}',account)
                    s.wait_interruptible(.35)
                    frame = s.capture()
                from hyol_accounts import dismiss_current_final_result
                for repaint in range(8):
                    frame = dismiss_current_final_result(s,account,frame)
                    if (s.main_ready(frame) or not any(
                            hs.visible(s, asset,hs.TEAM_BATTLE_RESULT_ROI,frame,threshold=.98)
                            for asset in ('team_result_confirm.bmp','arena_result_confirm.bmp'))):
                        break
                    s.wait_interruptible(.75)
                    frame = s.capture()
                evidence = self._solo_origin(s, account, 'pipeline_bond_solo_handoff', '无队已确认，但单人开场木叶原点尚未核实')
                eligible.append(account)
                self.event('pipeline_solo_eligible',account,evidence=evidence)
            except hs.PendingError as exc:
                self.solo_exclusions[account.name] = 'offline_prompt' if isinstance(exc, hs.AccountOffline) else str(exc)
                self.event('pipeline_solo_skipped',account,detail=str(exc))
        s.accounts[:] = eligible
        s.available_account_names = {a.name for a in eligible}
        # The pipeline just proved the same identity, a positively empty team
        # room and the stable village. Historical solo receipts stay pending
        # for their own task runners and do not prevent independent work.
        solo.startup_returned.update(s.available_account_names)
        save_checkpoint(self, self.record, solo_exclusions=self.solo_exclusions, solo_eligible=[a.name for a in eligible])

    def completed(self):
        return self._completion_status(self._effective_solo_selection())

    def _selected_solo_tasks(self, deferred):
        tasks, _, valid = self._effective_solo_selection()
        hs.require_observation(valid, '原单人请求与活动日历不一致，保留原进度')
        return tuple(task for task in tasks if task not in deferred)

    def _use_solo_scheduler(self, scheduler):
        configure_scheduler(scheduler, self)
        if self.scheduler.config.get('PreserveActivityNotices') == '1':
            scheduler.config['PreserveActivityNotices'] = '1'
        self.scheduler = scheduler

    def _missing_receipts(self, tasks, account, name=None):
        account = _mapping(account)
        for task in tasks:
            rec = _mapping(account.get(task))
            if not request_task_complete(task, rec, final=True):
                yield task, rec
            elif (task == 'mail' and task in getattr(self, 'deferred_solo_tasks', ())
                  and getattr(self, 'solo', None) is not None
                  and hs.pending_mail(self.solo.scheduler.state.accounts.get(name))):
                # A deferred claim keeps its original receipt and never authorizes a retry.
                yield task, dict(rec, status='pending', task_completed=False)
        if self.managed_enabled:
            rec = _mapping(account.get('managed'))
            if not managed_verified(rec):
                yield 'managed', rec

    def _completion_status(self, selection):
        tasks, _, valid = selection
        record = self.record
        teams = _mapping(record.get('teams'))
        if (not valid or not teams or set(teams) != set(map(str, self.leaders))
                or record.get('phase') != 'done' or type(record.get('solo_result')) is not int
                or record['solo_result'] != 0 or not self.tasks
                or not all(released(_mapping(slot)) and isinstance(slot.get('tasks'), dict)
                           for slot in teams.values())):
            return False
        if (record.get('completion_scope') == 'captains_only' and self.tasks == ('bond',)
                and not tasks and not self.managed_enabled):
            return all(self._bond_verified(slot) for slot in teams.values())
        count = record.get('required_account_count')
        size = record.get('required_team_size')
        if (type(count) is not int or not 1 <= count <= 6
                or size is not None and (type(size) is not int or size not in (2, 3))
                or record.get('solo_exclusions') or record.get('solo_initial_unavailable')
                or record.get('solo_disconnected')):
            return False
        members = []
        for slot in teams.values():
            group = slot.get('members')
            if (not _names(group) or len(group) not in (2, 3) or size is not None and len(group) != size
                    or not all(task_verified(slot, task, self) for task in self.tasks)):
                return False
            members.extend(group)
        expected = record.get('expected_accounts', members)
        eligible = record.get('solo_eligible')
        if (not same_named_members(expected, eligible) or len(expected) != count
                or len(set(members)) != len(members) or not set(members).issubset(expected)):
            return False
        records = record.get('solo_records', {})
        return isinstance(records, dict) and not any(
            next(self._missing_receipts(tasks, records.get(name), name), None) for name in expected)

    def _bond_verified(self, slot):
        return task_verified(slot, 'bond', self)

    def verify_released_accounts(self):
        """Team-only runs still prove every named member is unteamed and home."""
        effective_tasks,_,_=self._effective_solo_selection()
        if self.tasks==('bond',) and not effective_tasks and not self.managed_enabled:
            hs.require_observation(all(slot.get('status') == 'done' and self._bond_verified(slot)
                                       for slot in self.record['teams'].values()), '羁绊队长目标或回村尚未核实')
            save_checkpoint(self, self.record, completion_scope='captains_only', solo_exclusions=[],
                            solo_eligible=[slot['owner'] for slot in self.record['teams'].values()])
            return
        from hyol_accounts import dismiss_current_final_result
        s = self.scheduler
        bond_slots = {}
        if self.preformed_duos and 'bond' in self.tasks:
            scopes=getattr(s,'_bond_observation_requests',{})
            if not isinstance(scopes,dict):scopes={}
            bond_slots = {name: slot for slot in self.record['teams'].values()
                          if slot.get('status') == 'done' and self._bond_verified(slot)
                          for name in slot.get('members', ())}
            for account in s.accounts:
                name=s._bound_identity_names.get(account.index)
                if name in bond_slots:scopes[account.name]=bond_slots[name]['tasks']['bond']
            s._bond_observation_requests=scopes
        released = self._released_members()
        eligible = []
        for account in tuple(s.accounts):
            name = s._bound_identity_names.get(account.index)
            if name not in released:
                continue
            try:
                frame = s.switch_account(account, verify=False)
                def close_finished_bond(current):
                    if not bond_ready(s, current):
                        return current
                    hs.pending_if(name not in bond_slots, '该成员羁绊原请求尚未完成，不关闭未知准备页')
                    from hyol_team_bond import TeamBondDriver
                    cleanup=TeamBondDriver(self,account,bond_slots[name])
                    cleanup.close_ready()
                    return s.capture()
                frame=close_finished_bond(frame)
                try:
                    frame = dismiss_current_final_result(s, account, frame)
                except hs.PendingError:
                    # Its original result acknowledgement may have already
                    # arrived at Bond ready instead of the village.
                    frame=close_finished_bond(s.capture())
                    frame=dismiss_current_final_result(s,account,frame)
                evidence = self._solo_origin(s, account, 'pipeline_bond_solo_return', '多人结束后该成员尚未核实回村')
                eligible.append(name)
                self.record.setdefault('release_evidence', {})[name] = evidence
                if self.managed_enabled:
                    s.run_managed_gate(account)
                    frame = s.capture()
                    hs.pending_if(s.managed_active_score(frame) < .90, '最后托管尚未确认')
                    proof = str(s.save_raw_evidence(frame, account, 'pipeline_final_managed', 'verified'))
                    self.record.setdefault('solo_records', {}).setdefault(name, {})['managed'] = dict(
                        status='done', task_completed=True, evidence=proof)
            except hs.PendingError as exc:
                self.solo_exclusions[name] = str(exc)
            save_checkpoint(self, self.record, solo_eligible=eligible, solo_exclusions=self.solo_exclusions)

    def _timed_call(self, phase, function, *args, **kwargs):
        s = self.scheduler
        previous = getattr(s, '_performance_task', None)
        s._performance_task = phase
        started = time.perf_counter()
        outcome = 'error'
        self.event('pipeline_stage_started', phase=phase)
        try:
            result = function(*args, **kwargs)
            outcome = 'finished'
            return result
        finally:
            s._performance_task = previous
            self.event('pipeline_stage_elapsed', phase=phase, outcome=outcome,
                       seconds=round(time.perf_counter()-started, 6))

    def run(self):
        s = self.scheduler
        lease = hs.ForegroundRuntimeLease()
        if not lease.acquire():
            lease.release()
            raise hs.PendingError('已有脚本占用游戏窗口')
        stop = s.stop
        meter = None
        try:
            from hyol_performance import PerformanceMeter
            meter = PerformanceMeter(s)
            self.run_context.begin()
            s.start_f12_monitor()
            if self.preformed_duos and not self.leaders:
                self.leaders = tuple(row[0] for row in self.preformed_pairs) or (1,3,5)
            self._timed_call('identity_binding', s.bind_session, self.leaders,
                             allow_unavailable=True, leaders_only=True)
            if not self.leaders and not getattr(self.run_context, 'pipeline_resume', False):
                self.leaders = s._automatic_captain_slots
                hs.require_observation(self.leaders, '未识别到可核实队长，请先在游戏组成队伍')
            self.initialize_run()
            deferred = tuple(getattr(self, 'deferred_solo_tasks', ()))
            self.record['deferred_solo_tasks'] = list(deferred)
            self._timed_call('team_preparation', self.prepare_teams)
            self._timed_call('team_tasks', self.run_teams)
            s.check_stop()
            if not any(map(released, self.record['teams'].values())):
                save_checkpoint(self, self.record, phase='teams')
                self.event('pipeline_solo_deferred', detail='没有已核实解散并回村的队伍，保留多人阶段；不扫描单人账号')
                return 2
            for index in self.leaders:
                slot = self.record['teams'][str(index)]
                if released(slot):
                    self._require_release(index, slot)
            save_checkpoint(self, self.record, phase='solo')
            selected_solo = self._selected_solo_tasks(deferred)
            if deferred and not selected_solo:
                self.event('pipeline_solo_deferred', tasks=list(deferred),
                           detail='所选后续任务已暂缓；保留原请求与凭据，不启动单人任务。')
                return 2
            if not selected_solo:
                self._timed_call('team_release_verification', self.verify_released_accounts)
                save_checkpoint(self, self.record, solo_result=0, phase='done')
                return 0 if self.completed() else 2
            self.solo = MultiSoloRunner(selected_solo,config_path=self.root/'HYOL_Daily.ini',
                account_count=6,arena_wins=self.arena_wins,arena_target_mode=self.arena_target_mode,
                formation=self.formation,managed_enabled=self.managed_enabled,
                event_sink=self.sink,run_context=self.run_context,
                execution_day=self.record['execution_day'])
            hs.pending_if(self.solo.scheduler.state.day != self.record['execution_day'], '运行期间日期改变，本轮结束；请重新开始')
            self._use_solo_scheduler(self.solo.scheduler)
            result = self._timed_call('solo_tasks', self.solo.run, manage_lease=False,
                before_prepare=lambda solo: self._timed_call('handoff', self.handoff, solo))
            selected = (*self.solo_tasks, 'managed')
            records = self.record.setdefault('solo_records', {})
            for name, runner in self.solo.runners.items():
                records.setdefault(name, {}).update(deepcopy({task:runner.records[task]
                    for task in selected if task in runner.records}))
            self.record.update(solo_result=result,solo_exclusions=self.solo_exclusions,
                solo_initial_unavailable=sorted(self.solo.initial_unavailable),
                solo_disconnected=sorted(self.solo.disconnected),
                phase='done' if result == 0 and not self.solo_exclusions
                    and all(t['status']=='done' for t in self.record['teams'].values()) else 'solo')
            complete = self.completed()
            if not complete:
                self.record['phase'] = 'solo'
            self.save()
            return 0 if complete else 2
        finally:
            try:
                stop.set()
                finish_run_meter(self, meter, 'pipeline_performance',
                                 '仅exclusive_seconds可相加；阶段及账号墙钟可重叠')
            finally:
                lease.release()


    def summary(self):
        selection = self._effective_solo_selection()
        effective_tasks, calendar_skipped, calendar_valid = selection
        teams = {i:_mapping(row) for i, row in _mapping(self.record.get('teams')).items()}
        done = sum(t.get('status') == 'done' for t in teams.values())
        pending = len(teams)-done
        def names(key):
            values = self.record.get(key, [])
            return values if _names(values) else []
        eligible = len(names('solo_eligible'))
        excluded = len(_mapping(self.record.get('solo_exclusions')))
        offline = len(set(names('solo_initial_unavailable')) | set(names('solo_disconnected')))
        reasons = '；'.join(f'标签{index}：{slot["last_error"]}' for index,slot in teams.items()
                           if slot.get('status') == 'pending' and slot.get('last_error'))
        solo_pending = []
        records = _mapping(self.record.get('solo_records')).copy()
        records.update({name: runner.records for name, runner in
                        getattr(getattr(self, 'solo', None), 'runners', {}).items()})
        for account in dict.fromkeys([*names('expected_accounts'), *records]):
            for task, rec in self._missing_receipts(effective_tasks, records.get(account), account):
                detail = rec.get('last_error') or ('托管尚未确认' if task == 'managed'
                         else '生存补跑未结束' if rec.get('followup_check_due')
                         else '回村尚未确认' if rec.get('task_completed') and not rec.get('home_returned')
                         else '周末拼图或达摩尚未确认' if task == 'weekend'
                         else '任务完成凭据不足' if rec.get('status') == 'done' else '任务尚未完成')
                if task in getattr(self, 'deferred_solo_tasks', ()):
                    detail = '按本次选择暂缓，原记录保留'
                solo_pending.append(dict(account=account,task=task,status=rec.get('status','new'),detail=detail))
        solo_reasons = '；'.join(f'{row["account"]}/{LABELS.get(row["task"],row["task"])}：{row["detail"]}'
                                for row in solo_pending[:6])
        not_open = [dict(leader=index, task=key, **rec['availability'])
                    for index, slot in teams.items() for key, rec in _mapping(slot.get('tasks')).items()
                    if isinstance(rec, dict) and rec.get('status') != 'done'
                    and _mapping(rec.get('availability')).get('status') == 'not_open']
        complete = not solo_pending and self._completion_status(selection)
        return dict(teams=teams,solo_eligible=self.record.get('solo_eligible',[]),
                    solo_exclusions=self.record.get('solo_exclusions',{}),
                    effective_solo_tasks=list(effective_tasks), calendar_skipped_tasks=calendar_skipped,
                    calendar_valid=calendar_valid,
                    solo_pending=solo_pending,not_open=not_open,
                    batch_status='complete' if complete else 'pending',
                    offline_skipped=offline,phase=self.record.get('phase'),
                    detail=('整批任务已确认完成。' if complete else '本轮任务未完成。')
                           + f'多人任务已完成并退出{done}队；本轮暂缓{pending}队；单人已核实可运行{eligible}号、暂缓{excluded}号、掉线或未绑定跳过{offline}号。'
                           + (reasons+'。' if reasons else '')
                           + ('组队副本当前不在开放时间，本轮已跳过并继续后续任务；未计完成。' if not_open else '')
                           + (f"{self.record['execution_day']}非周末，达摩和周末活动按日历跳过；原请求及旧记录保留。"
                              if calendar_skipped else '')
                           + (f'单人待处理{len(solo_pending)}项：'+solo_reasons
                              +('；其余原因见运行日志。' if len(solo_pending)>6 else '。') if solo_pending else ''))


def verify_unteamed(scheduler,account):
    """Positive Create proof, never a leave click or absence of a team badge."""
    s = scheduler
    f=s.capture()
    if s.active!=account or s._generic_active_tab_x(f)!=account.tab_x:
        raise hs.SafetyError('无队检查标签与当前账号不一致')
    if hs.visible(s, 'market_anchor.bmp', (651,69,1251,319), f, threshold=.98):
        from hyol_navigation import close_black_market
        hs.pending_if(close_black_market(s, account, frame=f) is not True, '黑市关闭后的主界面尚未核实，暂不打开无队检查')
        f = s.capture()
        if s.active != account or s._generic_active_tab_x(f) != account.tab_x:
            raise hs.SafetyError('黑市关闭后标签变化，未打开组队页面')
    def room_region(frame):
        if (hs.visible(s, 'team_public_room_title_current.bmp',(900,230,1100,315),frame,threshold=.98)
                and hs.visible(s, 'team_room_close.bmp',PUBLIC_ROOM,frame,threshold=.98)):
            return PUBLIC_ROOM
        if hs.visible(s, 'team_room_close.bmp',ROOM,frame,threshold=.98):return ROOM
        return None
    # Classify the initial frame and the fresh frame after each open, even on timeout.
    for attempt in range(3):
        room = room_region(f)
        if room is not None and hs.visible(s, 'team_create_button.bmp',CREATE,f,threshold=.98):
            break
        hs.pending_if(attempt == 2, '无队检查房间未确认')
        hs.pending_if(room is not None, '队伍房间内未正向确认无队，保留当前页面')
        hs.require_observation(s.main_ready(f), '账号不在可核实主界面，原结算/战斗保留')
        if attempt and (not s.verify_identity(account,f)[0]
                or not (hs.visible(s, 'team_toolbar_core_current.bmp',(1685,70,1735,120),f,threshold=.98)
                        or hs.visible(s, 'team_toolbar.bmp',(1650,69,1770,149),f,threshold=.98))):
            raise hs.PendingError('无队检查入口重试前身份或图标未确认')
        try:
            s.open_team_room(account,'pipeline_verify_solo_open')
        except hs.PendingError:
            # The public room can appear during the toolbar's own fresh guard.
            f = s.capture()
            room = room_region(f)
            if room is not None and hs.visible(s, 'team_create_button.bmp',CREATE,f,threshold=.98):
                break
            raise
        s.wait_template('team_create_button.bmp',CREATE,6)
        f = s.capture()
    try:
        for f in observation_frames(s, check_stop=True):
            if (room_region(f)!=room or not hs.visible(s, 'team_create_button.bmp',CREATE,f,threshold=.98)
                    or hs.visible(s, 'team_dissolve_button.bmp',DISSOLVE,f,threshold=.98)):
                raise hs.PendingError('未正向确认无队；本账号保留待续')
        return str(s.save_raw_evidence(f,account,'pipeline_unteamed','verified'))
    finally:
        if not s.click_template(account,'team_room_close.bmp',room,20,20,'pipeline_verify_solo_close',
                                ['team_create_button.bmp','team_room_close.bmp'],threshold=.98,anchor_threshold=.98):
            raise hs.PendingError('无队检查房间关闭未确认')
        hs.require_observation(s.wait_until_main(6), '无队检查后主界面未确认')
