"""Current-window daily tasks: independent runners sharing visual navigation."""
from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from datetime import date, datetime
from pathlib import Path
import numpy as np

import hyol_scheduler as hs
from hyol_errors import TaskUnavailable
from hyol_team_controls import SPEED_ROI
from hyol_daily_common import (at_leaf, checkpoint, pending, ranking_verified, skip_closed_activity,
                               missing_activity_proof, task_evidence_verified)
from hyol_daruma_task import verified as daruma_verified
from hyol_ui_common import (ManagedClient, SOLO_LABELS, checkboxes, checked, choice, count_field, flags,
                            packed_frame, read_record, set_controls, tk, ttk)

VERSION = '2026.10.24.1'
TASKS = ("group", "survival", "wanted")
TEAM_OPTIONS = ("group", "wanted", "strong", "sealed")
SOLO_OPTIONS = ('mail', 'welfare', 'daruma', 'ranking', 'survival', 'quiz', 'arena', 'puzzle', 'weekend', 'treasure', 'training_record', 'escort', 'anniversary', 'grocery')
DEFAULT_SOLO_OPTIONS = ('mail', 'escort', 'ranking', 'survival', 'quiz', 'arena', 'welfare')
TASK_SEQUENCES = {"all": DEFAULT_SOLO_OPTIONS, "team": ("group", "wanted")}
LABELS = dict(
    group='组队副本', survival='生存演习', wanted='通缉任务', all='单人日常任务自选',
    team='组队任务自选', sealed='击败被封印的忍者（每日最多2次）', strong='强者降临',
    quiz='忍者测验（仅单人，全部选第一项）', mail='邮件附件', welfare='领取奖励',
    ranking='排位赛（第一位，剩余次数归零）', arena='竞技场（本次追加胜场可设置）',
    treasure='藏宝图（每账号5分钟，到时暂停并回村，默认不选）',
    weekend='周末任务（拼图三难度＋达摩，自动识别）', daruma='达摩（奖励次数归零）',
    puzzle='忍者拼图（三个难度）', training_record='修行录目标',
    escort='押镖（三次，优先免费SS，无SS改铜币）', anniversary='周年庆薪火签到', grocery='杂货屋',
    group_instance='组队副本', strong_approach='强者降临', rescue_jinchuriki='营救人柱力',
    team_pvp='组队竞技', bond='羁绊', arena_3v3='竞技场3v3',
)
FORMATION_LABELS = {"保持不变": "keep", "主力阵容": "main", "速刷阵容（鲨鱼／速刷阵容）": "fast"}
GROUP_RETURN_ROI = (1110, 750, 1380, 890)
FORMATION_MAIN_ROI = (500, 290, 580, 430)
DAILY_ROI = (951, 119, 1501, 369)
ROW_ROI = (510, 310, 650, 710)
WANTED_SELECTED_ROI = (500, 310, 705, 710)
PAGE_ROIS = {"group": (850, 210, 1100, 290), "survival": (201, 69, 601, 419), "wanted": (500, 200, 1450, 850)}
PAGE_ANCHORS = {"group": "group_title_current.bmp", "survival": "survival_anchor.bmp", "wanted": "wanted_team_anchor.bmp"}


def read_json(path):
    return read_record(path) or {}


def _gold_preset(frame, box):
    red, green, blue = np.asarray(frame.crop(box).convert('RGB'), dtype=np.int16).transpose(2, 0, 1)
    gold = (red > 115) & (green > 75) & (blue < 90) & (red > blue + 50)
    return float(gold.mean()) >= .15


def latest_client_result(root, task):
    candidates = {}
    for suffix in ('result', 'failure'):
        path = root / f'daily_{task}_{suffix}.json'
        try:
            candidates[path] = path.stat().st_mtime_ns
        except OSError:
            continue
    for path in sorted(candidates, key=candidates.get, reverse=True):
        if value := read_json(path):
            return value
    return {}


class DailyScheduler(hs.AlternateScheduler):
    """Only this client changes the legacy direct survival entry."""
    navigator = None

    alternate_templates = {'strong_approach_anchor.bmp': ('strong_mirror_anchor.bmp', None, None)}

    def switch_account(self, account, verify=True):
        context = getattr(self, 'run_context', None)
        if context and context.binding and not context.probing:
            return super().switch_account(account, verify=verify)
        if self.generic_current_tab_x is not None:
            frame = self.content_guard(account)
            self.dismiss_unsolicited_team_invite(account, frame)
            return frame
        if (self.command_kind == 'multi_solo' and verify
                and self.active == account
                and self._saved_tab_mapping().get(account.name) == account.tab_x):
            self._validate_tab_binding(account)
            frame = self.capture()
            if (self.healthy(frame) and self.tab_is_visually_active(account, frame)
                    and self.verify_identity(account, frame)[0]):
                self.event('account_bound', account, tab_click_suppressed=True)
                return frame
        return super().switch_account(account, verify=verify)

    def _team_activity_completion_verified(self, team, leader, spec):
        if spec.key == 'strong_approach':
            return False  # Every user request re-reads the actual reward counter.
        return super()._team_activity_completion_verified(team, leader, spec)

    def _open_verified_survival(self, account):
        # The multi-account interleaved scheduler owns one navigator per tab.
        # Bind the correct account runner before entering its survival page.
        runners = getattr(self, '_combat_navigators', {})
        if account.name in runners:
            self.navigator = runners[account.name]
        hs.pending_if(getattr(self, 'navigator', None) is None, '生存演习入口缺少当前账号的任务上下文')
        self.navigator.enter("survival")

    def _ensure_survival_battle_x2(self, slot, frame=None):
        """Set x2 only from positively matched controls; never toggle blindly."""
        account = slot.account
        frame = frame or self.capture()
        run_index = 2 if self.state.action_status(account.name, 'survival_second_run_started') == 'done' else 1
        action = f'survival_run_{run_index}_battle_speed_x2_{slot.next_index}'
        if self.state.action_status(account.name, action) == 'expired':
            return False  # The original toggle remains unverified and must never be retried.
        roi = SPEED_ROI
        if self.template('battle_speed_x2.png', roi, frame, threshold=.84)[0]:
            if self.state.action_status(account.name, action) == 'pending':
                self.commit_action(account, action, 'x2 button positively visible after the pending toggle')
            return True
        if not (self.template('battle_speed_x1.png', roi, frame, threshold=.84)[0]
                and self._battle_auto_on_visible(frame)):
            return False
        status = self.state.action_status(account.name, action)
        hs.pending_if(status == 'pending', '生存二倍速切换结果未核实；禁止重复点击切换按钮')
        hs.pending_if(status == 'done', '本场二倍速曾确认开启，但当前画面又显示x1；保留状态待核实')
        anchors = ['battle_auto_on.bmp', 'battle_auto_on_current.bmp',
                   'battle_auto_on_current_core.bmp', 'battle_speed_x1.png']
        if not self.click_template(
                account, 'battle_speed_x1.png', roi, 14, 14, action, anchors,
                irreversible=True, threshold=.84, anchor_threshold=.90,
                frame_predicate=lambda fresh:
                    self._battle_auto_on_visible(fresh)
                    and self.template('battle_speed_x1.png', roi, fresh, threshold=.84)[0]):
            return False
        hs.require_observation(self.wait_template('battle_speed_x2.png', roi, 1.2, threshold=.84), '生存二倍速切换已发送，但x2状态尚未确认')
        self.commit_action(account, action, '生存战斗速度已从x1切换并确认x2')
        self.event('survival_battle_speed_x2_verified', account, index=slot.next_index)
        return True

    def _finish_survival_slot(self, slot):
        runners = getattr(self, "_combat_navigators", {})
        if slot.account.name in runners:
            self.navigator = runners[slot.account.name]
        if slot.complete:
            return
        account = slot.account
        runner = getattr(self,'navigator',None)
        rec = runner.record('survival') if runner is not None else None
        # Normal daily runs finish every positively available free round.
        # The shared state machine owns the one claim/reset transition; do
        # not run a second claim/finish pass in this wrapper.
        try:
            hs.Scheduler._finish_survival_slot(self, slot)
        finally:
            if rec is not None:
                from hyol_task_progress import survival_execution_counts
                rec.update(survival_execution_counts(self.state.accounts[account.name]))
                rec.update(followup_check_due=not slot.complete,
                           task_completed=slot.complete,
                           home_returned=slot.complete)
                if slot.complete:
                    runner.survival_inline_complete = True
                runner.save()

    def _poll_survival_slot(self, slot):
        frame = self.capture()
        hs.check_combat_slot_watchdog(self, slot, frame)
        return super()._poll_survival_slot(slot, frame)


def selected_sequence(task, selected_tasks=None):
    allowed = TEAM_OPTIONS if task == "team" else SOLO_OPTIONS if task == 'all' else TASK_SEQUENCES.get(task, (task,))
    if selected_tasks is None:
        return TASK_SEQUENCES.get(task, (task,))
    selected = tuple(selected_tasks)
    if not selected or len(set(selected)) != len(selected) or any(t not in allowed for t in selected):
        raise ValueError("请至少勾选一项有效任务")
    return selected


CALENDAR_TASKS = frozenset(('daruma', 'puzzle', 'weekend'))


def calendar_task_plan(tasks, execution_day=None, *, at=None):
    """Keep the request intact; calendar skips never settle a task ledger."""
    current = at if at is not None else datetime.now()
    today = current.date().isoformat()
    day = today if execution_day is None else execution_day
    calendar_day = date.fromisoformat(day) if type(day) is str else None
    if calendar_day is None or calendar_day.isoformat() != day:
        raise ValueError('执行日期必须是YYYY-MM-DD，不能按当前日期重解旧运行')
    if at is not None and today != day:
        raise ValueError('指定观察时间与执行日期不一致')
    requested = list(tasks)
    skipped = {}
    if not CALENDAR_TASKS.isdisjoint(requested):
        # Sunday puzzle remains available until Monday 05:00. Historical
        # requests use their own day at noon unless a time is supplied.
        from hyol_weekend import is_weekend
        from hyol_daruma import is_weekend as daruma_weekend
        from hyol_puzzle import activity_day
        observed_at = current if day == today else datetime.combine(calendar_day, datetime.min.time()).replace(hour=12)
        opened = {'daruma': daruma_weekend(observed_at), 'weekend': is_weekend(observed_at),
                  'puzzle': date.fromisoformat(activity_day(observed_at)).weekday() >= 5}
        skipped = {task: dict(reason='non_weekend', execution_day=day, weekday=calendar_day.weekday())
                   for task in requested if task in opened and not opened[task]}
    return dict(execution_day=day, requested_tasks=requested,
                effective_tasks=[task for task in requested if task not in skipped],
                calendar_skipped=skipped)


class DailyRunner:
    def __init__(self, task="all", group_count=5, event_sink=None, *, formation="keep", config_path=None, generic_current_window=True, selected_tasks=None, arena_wins=5, arena_target_mode='tickets', managed_enabled=True):
        if (task not in (*TASKS, *TASK_SEQUENCES, *SOLO_OPTIONS) or type(group_count) is not int or not 0 <= group_count <= 99
                or type(arena_wins) is not int or not 1 <= arena_wins <= hs.ARENA_MAX_ATTEMPTS
                or formation not in ("keep", "main", "fast")
                or arena_target_mode not in ('tickets', 'wins')):
            raise ValueError("任务、竞技场结束条件或次数无效")
        self.task, self.group_count = task, group_count
        self.arena_wins, self.arena_target_mode = arena_wins, arena_target_mode
        if not isinstance(managed_enabled, bool):
            raise ValueError("最后托管选项必须为开启或关闭")
        self.managed_enabled = managed_enabled
        self.requested_tasks = selected_sequence(task, selected_tasks)
        self.calendar_plan = calendar_task_plan(self.requested_tasks)
        self.selected_tasks = tuple(self.calendar_plan['effective_tasks'])
        self.track_friendship = task == 'team'
        self.formation = formation
        self.formation_checked = False
        self.generic_current_window = generic_current_window
        config_path = config_path or (hs.ROOT / "DAILY_Client.ini")
        from hyol_run_context import RunContext, current_run
        config = hs.read_config(config_path)
        config['EscortCompletionPolicy'] = 'coupon_priority_remaining'
        config['HideOtherPlayers'] = '1'
        self.run_context = current_run() or RunContext.create(Path(config_path).parent,config)
        with self.run_context.activate():
            self.scheduler = DailyScheduler(config, "daily_client", False, False, event_sink=event_sink)
        # Single-person daily completion explicitly includes starting managed mode.
        # The gate still requires the live toolbar, start control and active badge.
        if task == 'all' and managed_enabled:
            self.scheduler.config['ManagedSafetyVerified'] = '1'
        self.scheduler.navigator = self
        self.account = None
        self.records = {}
        self.path = None
        self.current = ""
        self.group_selection_cancelled = False
        self.wanted_selection_cancelled = False

    @classmethod
    def for_bound_account(cls, scheduler, account, tasks, *, formation='keep', arena_wins=5, arena_target_mode='tickets', managed_enabled=True):
        """Share one verified account's task ledger without creating another worker."""
        requested = tuple(tasks)
        plan = calendar_task_plan(tasks, getattr(scheduler.state, 'day', None))
        return cls._bound_runner(scheduler, account, requested, tuple(plan['effective_tasks']), plan,
                                 formation, arena_wins, arena_target_mode, managed_enabled,
                                 generic_current_window=scheduler.generic_current_tab_x is not None)

    @classmethod
    def _bound_runner(cls, scheduler, account, requested, selected, plan,
                      formation, arena_wins, arena_target_mode, managed_enabled, *, generic_current_window):
        """Use the caller's calendar decision unchanged when resuming a bound tab."""
        runner = object.__new__(cls)
        runner.scheduler = scheduler
        runner.task, runner.current, runner.group_count = 'all', '', 0
        runner.arena_wins, runner.arena_target_mode = arena_wins, arena_target_mode
        runner.managed_enabled = managed_enabled
        runner.requested_tasks, runner.selected_tasks, runner.calendar_plan = requested, selected, plan
        runner.formation, runner.formation_checked = formation, False
        runner.generic_current_window = generic_current_window
        runner.track_friendship = False
        runner.group_selection_cancelled = runner.wanted_selection_cancelled = False
        runner._use_account(account)
        return runner

    def _use_account(self, account):
        from hyol_checkpoints import load_tasks
        self.account = account
        self.path, self.records = load_tasks(self.scheduler.state, account.name)
        mail = self.records.get('mail')
        if ('mail' in getattr(self, 'selected_tasks', ()) and isinstance(mail, dict) and mail.get('task_completed')
                and hs.pending_mail(self.scheduler.state.accounts[account.name])):
            mail.update(status='pending', task_completed=False, last_error='原邮件提取结果尚未核实')

    def event(self, name, **fields):
        self.scheduler.event(name, self.account, **fields)

    def save(self):
        if self.path:
            self.records["updated_at"] = hs.now_iso()
            hs.atomic_json(self.path, self.records)

    def visible(self, name, roi=hs.VIEW, frame=None, threshold=.92):
        return hs.visible(self.scheduler, name, roi, frame, threshold=threshold)

    def click(self, name, roi, dx, dy, label, anchors, irreversible=False,
              threshold=.90, anchor_threshold=.90, frame_predicate=None):
        options = dict(irreversible=irreversible,threshold=threshold,anchor_threshold=anchor_threshold)
        if frame_predicate is not None:
            options['frame_predicate'] = frame_predicate
        if not self.scheduler.click_template(self.account, name, roi, dx, dy, label, anchors,
                                              **options):
            rejected=getattr(self.scheduler,'last_click_rejection',None)
            if isinstance(rejected,dict) and rejected.get('target')==name and rejected.get('reason')=='precondition_changed':
                raise hs.PendingError(f'操作前页面或按钮已变化，未发送点击：{name}')
            raise hs.PendingError(f"未识别按钮：{name}")

    def wait(self, name, roi, seconds=12):
        if not self.scheduler.wait_template(name, roi, seconds, threshold=.90):
            detail = f"页面未确认：{name}"
            # Keep the final observed frame. A second capture could already
            # show another page or replace the original failure with a pause.
            frame = getattr(self.scheduler, '_last_frame', None)
            evidence = None
            if frame is not None:
                try:
                    evidence = self.scheduler.save_raw_evidence(
                        frame, self.account, 'daily_page_wait_'+Path(name).stem, 'pending')
                    detail += f'；截图={evidence}'
                except OSError as exc:
                    detail += f'；截图保存失败：{exc}'
            task = next((key for key, value in PAGE_ANCHORS.items() if value == name), None)
            self.event('daily_page_wait_pending', task=task, template=name,
                       evidence=str(evidence) if evidence else None, detail=detail)
            raise hs.PendingError(detail)

    def close_page(self, task):
        name, roi = {"group": ("team_instance_close.bmp", (1370, 240, 1460, 330)),
                     "survival": ("survival_close.bmp", (1585, 77, 1685, 177)),
                     "wanted": ("wanted_close_current.bmp", (1310, 290, 1400, 390))}[task]
        self.click(name, roi, 17, 17, f"daily_close_{task}", [PAGE_ANCHORS[task], name])
        if not self.scheduler.wait_until_main(10):
            raise hs.PendingError(f"{LABELS[task]}未确认返回主界面")

    def enter(self, task):
        s = self.scheduler
        if self.visible(PAGE_ANCHORS[task], PAGE_ROIS[task]):
            return
        if task == 'survival' and s.main_ready():
            hs.Scheduler._open_verified_survival(s,self.account)
            self.event('daily_entry_verified',task=task,detail='生存演习顶部入口已核实')
            return
        if not self.visible("daily_practice_anchor.bmp", DAILY_ROI):
            hs.require_observation(s.main_ready(), "请停留在游戏主界面、日常秘炼或当前任务页面")
            self.click("daily_practice_toolbar.bmp", (651,69,851,169), 20,20,
                       "daily_open", ["anchor_top_menu.bmp"])
            self.wait("daily_practice_anchor.bmp", DAILY_ROI)
        tab = "limited" if task == "group" else "normal"
        # A tab can already be selected. The task-specific detail is the final gate.
        tab_name = f"daily_{tab}_tab_current.bmp"
        if s.wait_template(tab_name, (510,250,800,310), 3, threshold=.90):
            self.click(tab_name, (510,250,800,310),40,15,"daily_tab_"+tab,["daily_practice_anchor.bmp"])
        self.wait(f"daily_{tab}_tab_selected.bmp",(510,250,800,310),5)
        s.wait_interruptible(.6)
        row = f"daily_{task}_current_row.bmp"
        found = False
        for direction in ("up", "down"):
            for _ in range(14):
                if self.visible(row, ROW_ROI, threshold=.90):
                    found = True
                    break
                arrow = f"daily_scroll_{direction}_current.bmp"
                roi = (1060,310,1095,350) if direction == "up" else (1060,660,1095,720)
                if not self.visible(arrow, roi, threshold=.90):
                    break
                before = hs.image_hash(s.capture().crop((510,315,1060,710)))
                self.click(arrow, roi,10,10,"daily_scroll_"+direction,["daily_practice_anchor.bmp"])
                s.wait_interruptible(.4)
                if before == hs.image_hash(s.capture().crop((510,315,1060,710))):
                    break
            if found:
                break
        if not found:
            raise hs.PendingError(f"日常秘炼未找到{LABELS[task]}，未点击参与")
        self.click(row, ROW_ROI,45,15,"daily_select_"+task,["daily_practice_anchor.bmp"])
        # The rotating artwork covers the wanted header. Its selected row can move vertically.
        detail, roi = (('daily_wanted_selected_current.bmp', WANTED_SELECTED_ROI) if task == 'wanted'
                       else (f'daily_{task}_detail_current.bmp', (1090, 310, 1220, 350)))
        self.wait(detail, roi, 5)
        participate_roi = (1051,569,1351,819)
        if self.visible("daily_participate_disabled_current.bmp", participate_roi, threshold=.98):
            hs.pending_if(task == "group", "组队副本当前未开放（开放时间08:00—24:00），未点击灰色参与按钮")
            raise hs.PendingError(f"{LABELS[task]}当前不可参与，未点击灰色参与按钮")
        self.click("daily_participate.bmp", participate_roi,51,18,
                   "daily_participate_"+task,["daily_practice_anchor.bmp",detail],
                   threshold=.97)
        if task == "wanted":
            deadline = time.monotonic()+45
            while time.monotonic() < deadline:
                frame = s.capture()
                if self.visible(PAGE_ANCHORS[task],PAGE_ROIS[task],frame):
                    break
                if self.visible("wanted_available_auto_current.bmp",(1650,450,1910,560),frame,.92):
                    self._follow_wanted("daily_open_wanted_from_task_auto")
                    break
                s.wait_interruptible(.4)
            else:
                raise hs.PendingError(f"页面未确认：{PAGE_ANCHORS[task]}")
        else:
            self.wait(PAGE_ANCHORS[task], PAGE_ROIS[task], 15)
        self.event("daily_entry_verified", task=task, detail=LABELS[task]+"入口已核实")

    def record(self, task):
        if task not in self.records:
            self.records[task] = {"status": "new", "completed": 0, "phase": "ready"}
        record = self.records[task]
        if task in ('weekend', 'puzzle'):
            from hyol_puzzle import normalize_weekend_record
            normalize_weekend_record(record)
        return record

    def once(self, name, roi, dx, dy, action, seconds=12, *, frame_predicate=None):
        s = self.scheduler
        status = s.state.action_status(self.account.name, action)
        if status == "pending":
            raise hs.PendingError(f"{action}结果未知，禁止重复点击")
        if status == "done":
            raise hs.PendingError(f"{action}已点击但按钮仍可见，停止重复操作")
        if frame_predicate is None:
            self.click(name, roi, dx,dy,action,[name],True)
        else:
            self.click(name, roi, dx,dy,action,[name],True,frame_predicate=frame_predicate)
        if not s.wait_absent(name,roi,seconds,threshold=.90):
            raise hs.PendingError(f"{name}点击后未消失，结果待确认")
        s.commit_action(self.account,action,"按钮消失，动作已确认")

    def friendship_remaining(self, frame=None):
        from dataclasses import replace
        spec = replace(hs.TEAM_ACTIVITY_BY_KEY['group_instance'],
                       reward_counter_roi=(916,780,941,803))
        return self.scheduler._read_team_reward_remaining(self.account,spec,frame)

    def group_needs_more(self, rec):
        return not rec.get('reward_exhausted')

    def prepare_request(self):
        """A completed request is repeatable; an unfinished request keeps its target."""
        tasks = getattr(self, 'selected_tasks', TASK_SEQUENCES.get(self.task, (self.task,)))
        if self.task == 'all' and self.record('managed').get('status') in ('pending', 'running') and all(
            self.record(t).get('status') == 'done' for t in tasks
        ):
            return
        if any(self.record(t).get('status') in ('pending','running') for t in tasks):
            return
        for task in tasks:
            rec = self.record(task)
            if rec.get('status') != 'done':
                continue
            if task == 'group':
                rec.setdefault('history', []).append({k: v for k, v in rec.items() if k != 'history'})
                rec.update(status='new', phase='ready', task_completed=False,
                           home_returned=False, reward_exhausted=False,
                           request_target=rec.get('completed', 0) + self.group_count)
                self.event('daily_request_reopened', task=task, detail='再次启动：保留累计场数，重新读取游戏次数，归零才完成')
            elif task in ('strong','wanted','quiz','ranking','arena'):
                rec.update(status='new', task_completed=False, home_returned=False)
                rec.pop('attempt_target', None)
                if task == 'wanted':
                    actions = self.scheduler.state.accounts[self.account.name].get('actions', {})
                    keys = [key for key in actions if key.startswith('daily_wanted_')]
                    hs.pending_if(any(actions[key].get('status') == 'pending' for key in keys), '通缉上次操作仍未核实，先续接结果')
                    rec.setdefault('action_history', []).append({key: actions.pop(key) for key in keys})
                    rec['phase'] = 'ready'
                    self.scheduler.state.save_account(self.account.name)
        self.save()

    def friendship_settled(self, rec):
        before = rec.get('friendship_before')
        return isinstance(before,int) and before > 0 and self.friendship_remaining() == before-1

    def group(self):
        s, rec = self.scheduler, self.record("group")
        frame = s.capture()

        def active(frame):
            return (s._team_battle_start_visible(frame) or s._battle_auto_on_visible(frame)
                    or self.visible("battle_auto_off.bmp", hs.BATTLE_AUTO_ROI, frame)
                    or self.visible("group_return_game_current.bmp", GROUP_RETURN_ROI, frame, .90)
                    or s._team_result_template(frame) or s._team_reward_result_visible(frame))

        def rewards(frame):
            return s._read_team_reward_remaining(self.account, hs.TEAM_ACTIVITY_BY_KEY["group_instance"], frame)

        def settle(battle, before=None):
            self.poll_group(battle)
            after = rewards(s.capture())
            resumed = before is None
            if resumed:
                before = rec["reward_before"]
            if after != before - 1 and not self.friendship_settled(rec):
                raise hs.PendingError("组队续接后奖励次数不符" if resumed else
                                      f"组队结算后奖励次数未减少1：{before}→{after}，本场未计完成")
            checkpoint(self, rec, completed=battle, phase='ready')

        if active(frame) and rec["phase"] in ("running", "result_confirmed"):
            settle(rec["completed"] + 1)
        # Prepare the preset before the first entry. The former flow entered
        # only to read a counter, closed it, then entered again even for keep.
        formation_prepared='group' in self.__dict__.get('_activity_formations',{})
        if rec['phase']=='ready':
            if self.visible(PAGE_ANCHORS['group'],PAGE_ROIS['group']):
                self.close_page('group')
            self.ensure_activity_formation('group')
            formation_prepared=True
        if not self.visible(PAGE_ANCHORS['group'],PAGE_ROIS['group']):
            self.enter("group")
        if rec["phase"] in ("running","result_confirmed"):
            after = rewards(s.capture())
            reward_before = rec.get("reward_before",-1)
            reward_delta = reward_before - after
            if reward_delta == 0 and rec['phase'] == 'result_confirmed' and self.friendship_settled(rec):
                reward_delta = 1
            if 1 <= reward_delta <= reward_before:
                s.wait_interruptible(1)
                if (self.visible(PAGE_ANCHORS["group"], PAGE_ROIS["group"]) and rewards(s.capture()) == after
                        and (reward_before-after == reward_delta or self.friendship_settled(rec))):
                    checkpoint(self, rec, completed=rec['completed'] + reward_delta, phase='ready')
                    self.event("daily_group_settlement_reconciled",detail=f"稳定返回选择页且奖励次数减少{reward_delta}，补记{reward_delta}场自动结算")
            elif reward_delta == 0 and rec["phase"] == "running":
                # A manual stop can land after the selection/solo-confirm
                # clicks but before the game actually enters battle. Reopen
                # that one attempt only after a stable selection page proves
                # there is no battle/result and the reward count is unchanged.
                for _ in range(6):
                    s.wait_interruptible(1)
                    f = s.capture()
                    in_battle = active(f)
                    remaining = rewards(f)
                    friendship_changed = (getattr(self,'track_friendship',False)
                                          and self.friendship_remaining(f) != rec.get('friendship_before'))
                    if in_battle or remaining != reward_before or friendship_changed or not self.visible(PAGE_ANCHORS["group"],PAGE_ROIS["group"],f):
                        break
                else:
                    battle = rec["completed"] + 1
                    for suffix in ("select", "solo_confirm"):
                        s.state.set_action(self.account.name,f"daily_group_{battle}_{suffix}","new",
                                           "暂停恢复：稳定选择页且奖励未减少，确认尚未入场")
                    checkpoint(self, rec, phase='ready')
                    self.event("daily_group_unstarted_reopened",detail="暂停发生在实际入场前，已安全恢复本场重试")
        if self.group_selection_cancelled and rec["phase"] in ("start_pending", "running"):
            remaining = rewards(s.capture())
            if remaining == rec.get("reward_before") and (not getattr(self,'track_friendship',False)
                    or self.friendship_remaining() == rec.get('friendship_before')):
                battle = rec["completed"] + 1
                s.state.set_action(self.account.name,f"daily_group_{battle}_select","new","实机未组队确认框已取消，奖励次数未变化，尚未入场")
                checkpoint(self, rec, phase='ready')
        hs.pending_if(rec["phase"] != "ready", "上次组队副本战斗未完整结算，保留断点，不能重复开战")
        if self.group_needs_more(rec):
            remaining_now = rewards(s.capture())
            if remaining_now == 0:
                checkpoint(self, rec, reward_exhausted=True)
            elif not formation_prepared:
                self.close_page("group")
                self.ensure_activity_formation('group')
                self.enter("group")
        while self.group_needs_more(rec):
            remaining = rewards(s.capture())
            if remaining == 0:
                checkpoint(self, rec, reward_exhausted=True)
                break
            battle = rec["completed"] + 1
            rec.update(phase="start_pending", reward_before=remaining)
            if getattr(self,'track_friendship',False):
                rec['friendship_before'] = self.friendship_remaining()
            self.save()
            self.once("team_instance_hard_card.bmp",(550,300,950,650),200,130,
                      f"daily_group_{battle}_select")
            checkpoint(self, rec, phase='running')
            settle(battle, remaining)
            self.event("daily_battle_complete", task="group", completed=battle, requested=self.group_count)
        self.close_page("group")

    def owned_group_card_result(self, frame, battle):
        from hyol_navigation import group_card_result_visible
        s, rec = self.scheduler, self.record('group')
        if (rec.get('phase') not in ('running', 'result_confirmed')
                or rec.get('completed', 0) + 1 != battle
                or s.state.action_status(self.account.name, f'daily_group_{battle}_select') != 'done'
                or not group_card_result_visible(s, frame)
                or s._generic_active_tab_x(frame) != self.account.tab_x):
            return False
        if s.verify_identity(self.account, frame)[0]:
            return True
        context = getattr(s, 'run_context', None)
        return (isinstance(getattr(context, 'binding', None), dict)
                and context.hidden_identity_observation(s, self.account, frame))

    def poll_group(self, battle):
        s = self.scheduler
        result_seen = self.record("group")["phase"] == "result_confirmed"
        loading_since = None
        transition_since = None
        unknown_since = time.monotonic()
        while True:
            s.check_stop()
            f = s.capture()
            from hyol_navigation import group_card_result_visible
            if group_card_result_visible(s, f):
                self.event('daily_group_return_detected', task='group', battle=battle,
                           detail='结算标题与返回游戏按钮已确认，优先处理原场返回')
                self.once('group_return_game_current.bmp', GROUP_RETURN_ROI, 45, 20,
                          f'daily_group_{battle}_return_game', seconds=8,
                          frame_predicate=lambda current: self.owned_group_card_result(current, battle))
                result_seen = True
                checkpoint(self, self.record('group'), phase='result_confirmed')
                self.event('daily_group_return_game', detail='结算页已点击返回游戏')
                continue
            if s._battle_auto_on_visible(f):
                unknown_since = time.monotonic()
            elif time.monotonic()-unknown_since >= 60:
                raise hs.PendingError("组队副本60秒未确认阶段进展，保留原战斗")
            if self.visible("arena_loading_anchor.bmp", hs.ARENA_LOADING_ROI,f, .90):
                loading_since = loading_since or time.monotonic()
                hs.pending_if(time.monotonic()-loading_since >= 60, "游戏超时：玩家加载60秒无进展")
                s.wait_interruptible(.4)
                continue
            loading_since = None
            result = s._team_result_template(f)
            reward = s._team_reward_result_visible(f)
            hs.pending_if(self.visible("group_return_game_current.bmp",GROUP_RETURN_ROI,f,.90), '返回游戏按钮存在，但结算标题尚未核实，保留原场')
            if self.visible("group_solo_warning_current.bmp",(760,480,1150,540),f,.95):
                self.dismiss_login_warning()
                self.once("group_solo_confirm_current.bmp",(810,530,960,600),50,17,f"daily_group_{battle}_solo_confirm")
                continue
            if result or reward:
                name = result or hs.TEAM_REWARD_RESULT_TEMPLATE
                roi = hs.TEAM_BATTLE_RESULT_ROI if result else hs.TEAM_REWARD_RESULT_ROI
                self.once(name,roi,55 if result and name.startswith("team_") else 64,
                          18 if result and name.startswith("team_") else 19,
                          f"daily_group_{battle}_"+("result" if result else "reward"))
                result_seen = True
                checkpoint(self, self.record('group'), phase='result_confirmed')
                continue
            if s._team_battle_start_visible(f):
                self.once(hs.TEAM_BATTLE_START_TEMPLATE,hs.TEAM_BATTLE_START_ROI,65,23,f"daily_group_{battle}_start")
            elif self.visible("team_leader_final_start.bmp",(650,400,1250,850),f,.90):
                self.once("team_leader_final_start.bmp",(650,400,1250,850),55,18,f"daily_group_{battle}_final_start")
            elif self.visible("battle_auto_off.bmp",hs.BATTLE_AUTO_ROI,f):
                self.click("battle_auto_off.bmp",hs.BATTLE_AUTO_ROI,29,29,f"daily_group_{battle}_auto",["battle_auto_off.bmp"])
                hs.require_observation(s._wait_battle_auto_on(5), "组队副本自动战斗未确认开启")
            elif self.ensure_battle_x2(f,battle):
                continue
            elif self.visible(PAGE_ANCHORS["group"],PAGE_ROIS["group"],f):
                if not result_seen:
                    remaining = s._read_team_reward_remaining(self.account,hs.TEAM_ACTIVITY_BY_KEY["group_instance"],f)
                    if remaining == self.record("group").get("reward_before",-1)-1:
                        result_seen = True
                        self.event("daily_group_auto_settled",detail="奖励次数减少1，游戏已自动结算")
                        continue
                    if transition_since is None:
                        transition_since = time.monotonic()
                    hs.pending_if(time.monotonic()-transition_since >= 60, "组队副本60秒未离开选择页或未确认结算，不计数")
                    s.wait_interruptible(.4)
                    continue
                for _ in range(3):
                    s.wait_interruptible(.6)
                    f = s.capture()
                    if s._team_result_template(f) or s._team_reward_result_visible(f) or not self.visible(PAGE_ANCHORS["group"],PAGE_ROIS["group"],f):
                        break
                else:
                    return
            else:
                transition_since = None
            s.wait_interruptible(.4)

    def dismiss_login_warning(self):
        roi = (805,588,840,620)
        if self.visible("group_login_unchecked_current.bmp",roi,threshold=.98):
            self.click("group_login_unchecked_current.bmp",roi,9,9,
                       "group_hide_warning_this_login",["group_solo_warning_current.bmp"])
            if not self.scheduler.wait_absent("group_login_unchecked_current.bmp",roi,3,threshold=.98):
                raise hs.PendingError("本次登录不再提示勾选后未变化")
            self.event("daily_login_warning_disabled",detail="已勾选本次登录不再提示")

    def survival(self):
        self.ensure_formation_once()
        self.enter("survival")
        # Use the tested score-checkpoint state machine, scoped to this account.
        self.scheduler.accounts = [self.account]
        self.scheduler.run_combat_interleaved("survival")
        hs.pending_if(self.scheduler.state.module_status(self.account.name, "survival") != "done", "生存演习仍有未核实战斗或奖励，保留断点")
        if not self.scheduler.wait_until_main(8):
            # The reward page can repaint after the module close click. Use the
            # shared guarded return path to finish the transition; it never
            # retries a combat or reward action.
            self.return_to_main()
        hs.require_observation(self.scheduler.main_ready(), "生存演习结束后未确认主界面")
        from hyol_task_progress import survival_execution_counts
        counts = survival_execution_counts(self.scheduler.state.accounts[self.account.name])
        self.record('survival').update(counts, home_returned=True)

    def _follow_wanted(self, label):
        name = 'wanted_available_auto_current.bmp'
        self.click(name, (1650, 450, 1910, 560), 108, 15, label, [name])
        self.wait(PAGE_ANCHORS['wanted'], PAGE_ROIS['wanted'], 45)

    def wanted(self):
        s, rec = self.scheduler, self.record("wanted")
        if rec["phase"] == "running":
            if self.visible("wanted_available_auto_current.bmp",(1650,450,1910,560),threshold=.92):
                checkpoint(self, rec, phase='ready')
                self._follow_wanted("daily_recover_wanted_from_task_auto")
                self.event("daily_wanted_navigation_reconciled",detail="自动寻路已到达NPC，进入通缉页继续")
            else:
                self.event("daily_wanted_resumed",detail="继续观察已启动的通缉链，不重复点击自动完成")
                return self.poll_wanted(rec)
        if not self.visible(PAGE_ANCHORS["wanted"],PAGE_ROIS["wanted"]):
            self.ensure_formation_once()
            self.enter("wanted")
        if self.wanted_selection_cancelled and rec["phase"] == "auto_pending":
            s.state.set_action(self.account.name,"daily_wanted_auto","new","单人确认框已取消，自动链尚未启动")
            rec["phase"] = "ready"
        hs.pending_if(rec["phase"] != "ready", "上次通缉自动链结果未知，禁止重新点击自动完成")
        checkpoint(self, rec, phase='auto_pending')
        action = "daily_wanted_auto"
        self.click("wanted_team_auto.bmp",(1050,300,1300,500),58,17,action,["wanted_team_anchor.bmp"],True)
        start_deadline = time.monotonic()+30
        while self.visible("wanted_team_anchor.bmp",PAGE_ROIS["wanted"]):
            hs.pending_if(time.monotonic() >= start_deadline, "通缉自动完成未离开任务页，保留待确认")
            if self.visible("wanted_solo_warning_current.bmp",(780,500,1135,570),threshold=.95):
                self.once("wanted_solo_yes_current.bmp",(810,555,945,620),50,15,"daily_wanted_solo_yes")
            s.wait_interruptible(.4)
        s.commit_action(self.account,action,"已确认单人提示并离开通缉任务页")
        checkpoint(self, rec, phase='running')
        return self.poll_wanted(rec)

    def poll_wanted(self, rec):
        s = self.scheduler
        deadline = time.monotonic()+1200
        next_report = time.monotonic()
        stable = 0
        while time.monotonic() < deadline:
            s.check_stop()
            f = s.capture()
            hs.pending_if(self.visible("offline_login_prompt.bmp",(780,450,1140,660),f,.98), "通缉过程中账号掉线，保留待处理")
            if time.monotonic() >= next_report:
                self.event("daily_wanted_observed",detail="通缉自动链运行中，等待任务列表清空")
                next_report = time.monotonic()+15
            if s.main_ready(f) and hs.wanted_task_list_is_empty(f):
                stable += 1
                if stable >= 5:
                    checkpoint(self, rec, phase='ready', completed=1)
                    return
            else:
                stable = 0
            s.wait_interruptible(.6)
        raise hs.PendingError("游戏超时：通缉任务列表未确认清空，保留断点")

    def ensure_battle_x2(self, frame, battle):
        """Return True only when this call changed x1 to x2."""
        if (self.visible('battle_speed_x2.png', SPEED_ROI, frame, .84)
                or not self.visible('battle_speed_x1.png', SPEED_ROI, frame, .84)
                or not self.scheduler._battle_auto_on_visible(frame)):
            return False
        anchors = ["battle_auto_on.bmp", "battle_auto_on_current.bmp",
                   "battle_auto_on_current_core.bmp"]
        self.click("battle_speed_x1.png",SPEED_ROI,14,14,
                   f"daily_group_{battle}_speed_x2",anchors,
                   threshold=.84, anchor_threshold=.90)
        hs.require_observation(self.scheduler.wait_template("battle_speed_x2.png",SPEED_ROI,5,threshold=.84), "战斗速度未确认切换到x2")
        self.event("daily_battle_speed_verified",detail=f"第{battle}场战斗已切换x2")
        return True

    def ensure_formation_once(self):
        if self.formation_checked:
            return
        self.verify_main_formation()
        self.formation_checked = True

    def ensure_activity_formation(self, activity):
        """Strong: main; group: named fast, then main; missing presets keep the lineup."""
        checked=self.__dict__.setdefault('_activity_formations',{})
        if activity in checked:return checked[activity]
        s=self.scheduler
        priority=('fast','main') if activity=='group' else ('main',)
        page_roi=(300,270,490,345);presets=(490,295,595,760)
        selected=None;switched=False
        def fast_selected(frame):
            # A selected 速刷 preset has no historical gold bitmap. Require
            # its exact name and gold button together; 鲨鱼 is a different name.
            from hyol_ocr import recognize
            rows=[]
            data=recognize(frame.crop(presets))
            for line in data.get('lines',[]):
                if re.sub(r'\s+','',line.get('text',''))!='速刷' or not line.get('words'):continue
                y=presets[1]+min(word['y'] for word in line['words'])
                box=(presets[0],max(presets[1],y-5),presets[2],min(presets[3],y+24))
                if _gold_preset(frame, box):
                    rows.append(box)
            return len(rows)==1
        def save_result(preset,reason,evidence):
            value=dict(preset=preset,priority=list(priority),switched=switched,reason=reason,evidence=str(evidence))
            self.record(activity)['formation_selection']=value
            checked[activity]=value;self.save()
            self.event('daily_activity_formation_selected' if preset!='keep' else 'daily_activity_formation_preserved',
                task=activity,detail=reason,evidence=str(evidence))
            return value
        frame=s.capture()
        if not self.visible('ninja_page_current.bmp',page_roi,frame):
            if not s.main_ready(frame) or not self.visible('ninja_toolbar_current.bmp',(1380,950,1490,1030),frame,.90):
                return save_result('keep','未识别到安全的阵容入口，保持当前阵容',
                    s.save_raw_evidence(frame,self.account,activity+'_formation_kept','observed'))
            self.click('ninja_toolbar_current.bmp',(1380,950,1490,1030),20,14,
                       'daily_'+activity+'_open_formation',['anchor_top_menu.bmp'])
            if not s.wait_template('ninja_page_current.bmp',page_roi,3,threshold=.90):
                frame=s.capture()
                if s.main_ready(frame):
                    return save_result('keep','阵容入口未打开，保持当前阵容',
                        s.save_raw_evidence(frame,self.account,activity+'_formation_kept','observed'))
                raise hs.PendingError('阵容入口后的页面未确认，保留当前页面')
        frame=s.capture()
        hs.require_observation(self.visible('ninja_close_current.bmp',(1570,100,1640,175),frame,.95), '阵容页关闭按钮未确认，未切换预设')
        for mode in priority:
            already=(self.visible('ninja_main_selected_current.bmp',presets,frame,.98)
                     if mode=='main' else fast_selected(frame))
            if already:selected=mode;break
            name='ninja_'+mode+'_unselected_current.bmp'
            if not self.visible(name,presets,frame,.98):continue
            self.click(name,presets,27,13,'daily_'+activity+'_select_'+mode+'_formation',
                       ['ninja_page_current.bmp'],threshold=.98)
            selected=mode;switched=True;break
        if selected is not None:
            for _ in range(3):
                s.wait_interruptible(.35);frame=s.capture()
                active=(self.visible('ninja_main_selected_current.bmp',presets,frame,.98)
                        if selected=='main' else fast_selected(frame))
                if not active or not self.visible('ninja_four_deployed_current.bmp',(870,310,1020,360),frame,.95):
                    raise hs.PendingError('阵容切换后所选预设及上阵4/4尚未核实，保留待处理')
        evidence=s.save_raw_evidence(s.capture(),self.account,activity+'_formation_'+(selected or 'kept'),'verified')
        self.click('ninja_close_current.bmp',(1570,100,1640,175),20,20,
                   'daily_'+activity+'_close_formation',['ninja_page_current.bmp'],threshold=.95)
        hs.require_observation(s.wait_main_after_close(self.account,'ninja_page_current.bmp',page_roi), '阵容检查后未核实返回主界面')
        label={'fast':'速刷','main':'主力'}.get(selected)
        return save_result(selected or 'keep',
            (label+'预设已核实，上阵4/4' if selected else '未识别到'+('速刷或主力' if activity=='group' else '主力')+'预设，保持当前阵容'),evidence)

    def verify_main_formation(self):
        if self.formation == 'keep':
            self.event('daily_formation_preserved', detail='保持当前阵容，不进入忍者页面')
            return
        s = self.scheduler
        page_roi = (300,270,490,345)
        if not self.visible("ninja_page_current.bmp",page_roi):
            hs.require_observation(s.main_ready(), "阵容核对前未确认主界面，停止开战")
            self.click("ninja_toolbar_current.bmp",(1380,950,1490,1030),20,14,
                       "daily_open_ninja",["anchor_top_menu.bmp"])
            self.wait("ninja_page_current.bmp",page_roi)
        selected = "ninja_main_selected_current.bmp"
        # Live capture places the main-preset button at y=390.  The former
        # 295..340 range covered the title area and could never select it.
        roi = FORMATION_MAIN_ROI
        if self.formation == "main" and not self.visible(selected,roi,threshold=.98) and not s.wait_template(selected,roi,4,threshold=.98):
            # The preset buttons paint a moment after the page anchor.  Wait
            # for the selected appearance before treating it as unselected.
            self.click("ninja_main_unselected_current.bmp",roi,28,14,"daily_select_main_formation",["ninja_page_current.bmp"])
        # A fast preset must be identified by its selected button.  When the
        # verified 速刷 button is present, select it before the 4/4 gate.
        fast_selected = ("ninja_shark_selected_current.bmp", "ninja_fast_selected_current.bmp")
        def fast_gold(frame):
            point = getattr(self, "fast_preset_point", None)
            if point is None:
                return False
            x, y = point
            return _gold_preset(frame, (x, y, x+58, y+27))
        if self.formation == "fast" and not any(
            (hs.ASSETS / name).exists() and self.visible(name, (490,295,595,760), threshold=.96)
            for name in fast_selected
        ) and not fast_gold(s.capture()):
            ok, _score, x, y = s.template("ninja_fast_unselected_current.bmp", (490,295,595,760), threshold=.95)
            hs.require_observation(ok, "速刷／鲨鱼预设按钮未确认，停止开战")
            self.click("ninja_fast_unselected_current.bmp", (490,295,595,760), 27, 13,
                       "daily_select_fast_formation", ["ninja_page_current.bmp"])
            self.fast_preset_point = (x, y)
        # Require stable selected preset and a full four-ninja deployment.
        for _ in range(3):
            s.wait_interruptible(.7)
            f = s.capture()
            selected_ok = (self.visible(selected,roi,f,.98) if self.formation == "main" else
                           (any((hs.ASSETS / name).exists() and self.visible(name,(490,295,595,760),f,.96)
                                for name in fast_selected) or fast_gold(f)))
            if not selected_ok or not self.visible("ninja_four_deployed_current.bmp",(870,310,1020,360),f,.95):
                raise hs.PendingError("未确认所选阵容上阵4/4，停止开战")
        detail = "主力预设已选中，上阵4/4" if self.formation == "main" else "鲨鱼／速刷预设已选中，上阵4/4"
        evidence = s.save_raw_evidence(s.capture(),self.account,self.formation+"_formation_verified","verified")
        self.event("daily_formation_verified",detail=detail+"；本次启动不再重复查询",evidence=str(evidence))
        self.click("ninja_close_current.bmp",(1570,100,1640,175),20,20,"daily_close_ninja",["ninja_page_current.bmp"])
        hs.require_observation(s.wait_main_after_close(self.account, "ninja_page_current.bmp", page_roi), "阵容核对后未返回主界面")

    def _cancel_selection(self, task, prompt_roi, button, button_roi, dy, label):
        prompt = f'{task}_solo_warning_current.bmp'
        if not self.visible(prompt, prompt_roi, threshold=.95):
            return False
        self.click(f'{task}_solo_{button}_current.bmp', button_roi, 50, dy, f'daily_cancel_unstarted_{task}', [prompt])
        hs.require_observation(self.scheduler.wait_absent(prompt, prompt_roi, 5, threshold=.95), label + '确认框未关闭')
        return True

    def bind(self):
        s = self.scheduler
        s.bind_window(wait=True,timeout_seconds=15)
        frame = s.capture()
        binding_main_ready = s.main_ready(frame)
        if self.generic_current_window:
            context = getattr(s, 'run_context', None)
            selected = getattr(self, 'selected_tasks', ())
            binding = context.binding if context and isinstance(context.binding, dict) else {}
            if binding.get('resumed_original_binding') and tuple(selected) == ('training_record',):
                hs.pending_if(len(context.binding['mapping']) != 1, '独立修行录原范围不是单窗口，未扩大或缩小账号范围')
                context.adopt_solo(s)
                self._use_account(next(iter(s.accounts)))
                return
            if binding.get('prepared_leaf_verified') is True:
                # Preparation has already performed three-frame identity and
                # village checks for this Start. Reuse that exact account only
                # after checking the current frame, tab, role and page again.
                self._use_account(context.adopt_prepared_current(s, frame))
                return
            self._use_account(s.bind_generic_current_window(require_game_context=False))
            frame = s.capture()
            if 'ranking' in selected:
                from hyol_ranking import PAGE
                if (self.visible('ranking_page.bmp', PAGE, frame)
                        or self.record('ranking').get('phase', 'ready') != 'ready'):
                    return
            if 'treasure' in selected:
                if (self.visible('treasure_page_anchor.bmp', (560,250,1380,810), frame, .96)
                        or self.visible('treasure_result_anchor.bmp', (760,440,1170,670), frame, .96)):
                    return
            if not {'daruma', 'puzzle', 'weekend'}.isdisjoint(selected):
                if (self.visible('daruma_game_page.bmp', (920,220,1300,325), frame, .93)
                        or self.visible('daruma_weekend_page.bmp', (880,245,1190,360), frame, .93)
                        or self.visible('puzzle_game_anchor.bmp', hs.VIEW, frame, .95)
                        or self.visible('puzzle_select_title.bmp', hs.VIEW, frame, .95)):
                    return
        else:
            self.account = None
            battle_accounts = [a for a in s.accounts if any(
                (hs.ASSETS / name).exists() and self.visible(name, (300,250,850,650), frame, .95)
                for name in (f'accounts/{hs.slug(a.name)}_battle_identity.bmp',
                             f'accounts/{hs.slug(a.name)}_group_identity.bmp'))]
            if len(battle_accounts) == 1:
                a = battle_accounts[0]
                from hyol_checkpoints import load_tasks
                path, records = load_tasks(s.state, a.name)
                if self.task in ("group","all") and records.get("group",{}).get("phase") in ("running","result_confirmed"):
                    s.current_account_only = a.name
                    s.active = a
                    s.joint_identity_bound = {a.name}
                    self.event("daily_battle_identity_bound",detail=a.name+"战斗角色文字核实")
                    self.account,self.path,self.records = a,path,records
                    return
            # Close only known non-battle pages to reveal identity before binding.
            bootstrap = hs.Account(0,"日常入口核对",0)
            s.current_account_only = bootstrap.name
            s.active = bootstrap
            s.state.account_paths[bootstrap.name] = hs.STATE_DIR/s.state.day/(hs.slug(bootstrap.name)+".json")
            s.state.accounts[bootstrap.name] = {"date":s.state.day,"account":bootstrap.name,"modules":{},"pending":[]}
            s.account_logs[bootstrap.name] = hs.JsonlLogger(hs.LOGS/"accounts"/(hs.slug(bootstrap.name)+".jsonl"))
            self.account = bootstrap
        if self._cancel_selection('wanted', (780, 500, 1135, 570), 'no', (980, 555, 1110, 620), 15, '通缉单人'):
            self.wanted_selection_cancelled = True
        if (self.visible('ninja_owned_title_current.bmp',(1070,280,1280,340),threshold=.98)
                or self.visible('fragment_refinery_title_current.bmp',(680,220,950,310),threshold=.98)
                or self.visible('fragment_exchange_scope_current.bmp',(780,500,1135,560),threshold=.98)):
            from hyol_inventory import close_shells
            close_shells(s,self.account,cancel_prompt=True)
        if self.visible("ninja_page_current.bmp",(300,270,490,345)):
            self.click("ninja_close_current.bmp",(1570,100,1640,175),20,20,"daily_bootstrap_close_ninja",["ninja_page_current.bmp"])
            hs.require_observation(s.wait_until_main(8), "关闭忍者界面后未返回主界面")
        if self._cancel_selection('group', (760, 480, 1150, 540), 'cancel', (960, 530, 1100, 600), 17, '未组队'):
            self.group_selection_cancelled = True
        for task in TASKS:
            if self.visible(PAGE_ANCHORS[task],PAGE_ROIS[task]):
                self.close_page(task)
                break
        if self.visible('strong_approach_anchor.bmp',(250,80,1720,950)):
            self.click('team_activity_close.bmp',(1300,280,1420,390),17,17,
                       'daily_bootstrap_close_strong',['strong_approach_anchor.bmp'])
            hs.require_observation(s.wait_absent('strong_approach_anchor.bmp',(250,80,1720,950),8), '强者页面未关闭')
        if self.visible("daily_practice_anchor.bmp",DAILY_ROI):
            self.click("daily_practice_close.bmp",(1370,200,1460,280),20,20,"daily_bootstrap_close",["daily_practice_anchor.bmp"])
            hs.require_observation(s.wait_until_main(8), "关闭日常秘炼后未返回主界面")
        # Ranking is a solo-only page and is therefore not part of TASKS.
        # A previous safe stop can leave it open and hide the normal identity
        # strip; close only after its page anchor is positively matched.
        if not self.generic_current_window:
            from hyol_ranking import PAGE as ranking_page
            if self.visible("ranking_page.bmp", ranking_page):
                self.click("ranking_close.bmp",(1600,95,1670,160),17,17,
                           "daily_bootstrap_close_ranking",["ranking_page.bmp"])
                hs.require_observation(s.wait_until_main(8), "关闭排位赛后未返回主界面")
        if self.generic_current_window and not s.main_ready() and not any(
            self.visible(PAGE_ANCHORS[task],PAGE_ROIS[task]) for task in TASKS
        ):
            # Team/friend panels and lower-right notices can cover the neutral
            # main-page anchors while the player is already standing in a team.
            # Closing these views does not alter or dissolve the current team.
            s.prepare_main(self.account)
        if (not binding_main_ready and self.generic_current_window and self.account.name.startswith('当前窗口标签')
                and s.main_ready()):
            # A known full-screen shell hid the role at initial binding. Once
            # it closes, repeat unique two-frame binding before task actions.
            from hyol_checkpoints import bind_current_identity
            self._use_account(bind_current_identity(s, self.account))
        elif not self.generic_current_window:
            self._use_account(s.bind_visible_account_only())

    def return_to_main(self):
        from hyol_navigation import return_to_leaf
        return return_to_leaf(self.scheduler, self.account)

    def sealed(self):
        from hyol_sealed import run
        self.ensure_formation_once()
        return run(self)

    # Plain task handlers already take the runner as their only argument.
    # Bind them directly, keeping custom setup and settlement below.
    from hyol_quiz import run as quiz
    from hyol_grocery import run as grocery
    from hyol_ranking import run as ranking
    from hyol_treasure import run as treasure
    from hyol_weekend import run_all as weekend
    from hyol_daruma_task import run as daruma
    from hyol_anniversary import run as anniversary

    def puzzle(self):
        from hyol_puzzle import run
        run(self)
        checkpoint(self, self.record('puzzle'), puzzle=self.record('weekend')['puzzle'])

    def training_record(self):
        from hyol_training_record import run
        return run(self)

    def mail(self):
        self.scheduler.module_mail(self.account)

    def welfare(self):
        self.scheduler.module_welfare(self.account)
        hs.require_observation(self.scheduler.welfare_claims_complete(self.account), '在线福利尚未全部核实领取')

    def escort(self):
        from hyol_escort import run
        from hyol_daily_common import run_with_task_deadline
        return run_with_task_deadline(self, run)

    def arena(self):
        self.scheduler.arena_victory_target = self.arena_wins
        self.scheduler.arena_target_mode = self.arena_target_mode
        self.scheduler.accounts = [self.account]
        self.scheduler.prepare_additional_arena_request(
            self.account, self.arena_wins, target_mode=self.arena_target_mode)
        from hyol_errors import ArenaQuotaExhausted
        from hyol_arena_outcome import exhausted_record
        try:
            self.scheduler.run_combat_interleaved('arena')
        except ArenaQuotaExhausted:
            outcome=exhausted_record(self.scheduler,self.account)
            if outcome:
                checkpoint(self, self.record('arena'), **outcome)
            raise
        hs.pending_if(self.scheduler.state.module_status(self.account.name, 'arena') != 'done', '竞技场尚未核实每日目标')

    def strong(self):
        from dataclasses import replace
        self.ensure_activity_formation('strong')
        # Reuse the established start/result/counter state machine. This
        # current-window client controls only the selected account's auto UI.
        spec = replace(hs.TEAM_ACTIVITY_BY_KEY['strong_approach'], require_all_member_auto=True,
                       return_anchor='strong_approach_anchor.bmp')
        team = hs.Team(0,(self.account.name,))
        rec = self.record('strong')
        self.scheduler.run_verified_strong_approach(team, self.account, spec, target_count=None)
        checkpoint(self, rec, completed=self.scheduler._next_team_attempt_index(team, self.account, spec) - 1)

    def _can_resume_result(self, task, rec):
        return (task != 'group' or not self.group_needs_more(rec)) and task_evidence_verified(task, rec)

    def _task_pending(self, task, rec, detail, **fields):
        pending(self, rec, detail, **fields)
        self.event('daily_task_pending', task=task, detail=detail)

    def _process_task(self, task, skipped):
        from hyol_checkpoints import complete
        from hyol_daily_observation import after_task
        from hyol_escort import EscortNotOpen

        self.current = task
        rec = self.record(task)
        if missing_activity_proof(task, rec):
            skipped.append(LABELS[task] + '旧完成记录缺少凭据，保留原进度，不重复执行')
            self._task_pending(task, rec, skipped[-1])
            return
        hook = getattr(self, 'current_task_complete', None)
        done = hook(task, rec) if callable(hook) else complete(rec)
        if done and task != 'grocery' and self._can_resume_result(task, rec):
            checkpoint(self, rec, last_error='')
            self.event('daily_task_skipped', task=task, detail='本日已有完整完成记录')
            return
        if task == 'quiz':
            from hyol_quiz import prepare_entry
            try:
                prepare_entry(self, self.scheduler.capture())
            except TaskUnavailable as exc:
                skipped.append(str(exc))
                self._task_pending(task, rec, str(exc))
                return
        checkpoint(self, rec, status='running')
        self.event('daily_task_started', task=task, detail=LABELS[task] + '开始')
        resume = rec.get('task_completed') and self._can_resume_result(task, rec)
        recheck = getattr(self, 'force_handler_recheck', None)
        if task == 'grocery' or callable(recheck) and recheck(task):
            resume = False
        if resume and task == 'survival':
            self.scheduler.reconcile_survival_result_confirmations(self.account)
        if not resume:
            # Only a new handler can supply fresh proof of its own return.
            rec['home_returned'] = False
            observation = self.scheduler.begin_task_observation(self.account, task)
            try:
                getattr(self, task)()
            except (hs.WelfareNotReady, hs.MailBackpackFull, EscortNotOpen, TaskUnavailable) as exc:
                skipped.append(str(exc))
                self._task_pending(task, rec, str(exc), task_completed=False)
                self.return_to_main()
                checkpoint(self, rec, home_returned=True)
                if task == 'arena' and rec.get('outcome') == 'quota_exhausted':
                    after_task(self, task)
                return
            finally:
                self.scheduler.end_task_observation(observation, complete=rec.get('task_completed', False))
            partial = getattr(self, 'escort_remaining_only', None) if task == 'escort' else None
            if partial:
                from hyol_escort import remaining_verified
                result = self.record('escort_remaining')
                hs.require_observation(remaining_verified(result, partial), '剩余押镖完成及回村凭据不足，保留待处理')
                pending(self, rec, '仅本次剩余押镖已核实，此前次数未补记为脚本完成',
                        task_completed=False, home_returned=True, partial_scope='remaining_only', partial_completed=partial)
                self.event('daily_task_partial_complete', task=task,
                           detail=f'本次剩余{partial}次押镖和回村已核实；此前次数保留原记录',
                           evidence=result['legs'][-1]['completion_evidence'])
                return
            if skip_closed_activity(self, task, rec):
                return
            checkpoint(self, rec, task_completed=True)

        preserve = self._preserves_activity(task)
        if preserve:
            rec.update(activity_ready=True, team_preserved=True)
            suffix = 'current_complete'
            event = dict(completion_scope='current_account', detail=LABELS[task] + '本号已完成，保留当前活动页及队伍；队友状态未核实')
        else:
            if not rec.get('home_returned'):
                self.return_to_main()
            suffix = 'complete'
            event = dict(detail=LABELS[task] + '完成并返回主界面')
        checkpoint(self, rec, status='done', home_returned=not preserve, finished_at=hs.now_iso(), last_error='')
        evidence = self.scheduler.save_raw_evidence(self.scheduler.capture(), self.account, f'daily_{task}_{suffix}', 'verified')
        self.event('daily_task_complete', task=task, **event, evidence=str(evidence))
        if not preserve and task in ('quiz', 'arena', 'ranking', 'survival', 'escort') and not rec.get('preexisting_complete'):
            after_task(self, task)

    def _preserves_activity(self, task):
        preserve = getattr(self, 'preserve_activity_page', None)
        return callable(preserve) and preserve(task)

    def run(self):
        calendar = getattr(self, 'calendar_plan', {})
        if calendar.get('calendar_skipped'):
            self.scheduler.event('solo_calendar_filtered', **calendar,
                                 detail='执行日非周末，跳过达摩和周末活动；原请求及旧断点保留')
        if not getattr(self, 'selected_tasks', TASK_SEQUENCES.get(self.task, (self.task,))):
            self.scheduler.event('weekend_calendar_skip', **calendar,
                                 detail='执行日非周末；未绑定或识别游戏窗口，未计任务完成')
            return 0
        lease = hs.ForegroundRuntimeLease()
        owned = False
        code, detail = 2, ""
        skipped = []
        try:
            owned = lease.acquire()
            hs.require_observation(owned, "已有脚本占用游戏窗口，请等其结束")
            if getattr(self, 'run_context', None):
                self.run_context.begin()
            self.scheduler.start_f12_monitor()
            self.bind()
            if getattr(self.scheduler, 'config', {}).get('HideOtherPlayers', '0') == '1':
                frame = self.scheduler.capture()
                if at_leaf(self.scheduler, frame):
                    from hyol_player_display import ensure_hidden
                    ensure_hidden(self.scheduler, self.account)
            self.prepare_request()
            from hyol_daily_observation import before_tasks
            before_tasks(self)
            for task in getattr(self, 'selected_tasks', TASK_SEQUENCES.get(self.task, (self.task,))):
                self._process_task(task, skipped)
            # Even an all-skipped request must verify the current physical
            # page.  Do not invoke the navigation reconciler when the account
            # is already positively on the village main page: an unrelated
            # unresolved action (for example an arena result awaiting audit)
            # must not turn a safe quiz skip into a false return error.
            keep_activity = self._preserves_activity(self.current)
            final_frame = self.scheduler.capture()
            if keep_activity:
                self.event('daily_request_activity_preserved',detail='本号活动处理结束，保留当前准备页与队伍')
            elif self.scheduler.main_ready(final_frame):
                self.event("daily_request_main_verified", detail="当前已在木叶主界面，无需重复回村")
            else:
                self.return_to_main()
            if self.task == 'all' and not keep_activity and getattr(self, 'managed_enabled', True):
                from hyol_managed import blocking_tasks
                blockers = blocking_tasks(self, self.selected_tasks)
                if not skipped or not blockers:
                    self.finish_solo_managed()
                else:
                    reason = '最后托管暂未执行，以下任务仍未核实结束或回村：' + '、'.join(LABELS[t] for t in blockers)
                    self._task_pending('managed', self.record('managed'), reason, task_completed=False)
            code = 2 if skipped else 0
            detail = '；'.join(dict.fromkeys(skipped))
            if skipped and self.records.get('managed', {}).get('status') == 'done':
                detail += '；最后托管已核实，未达成的奖励仍保留'
        except KeyboardInterrupt:
            code, detail = 130,"F12紧急停止，进度已保留"
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            self.event("daily_error", detail=detail)
            if self.current:
                pending(self, self.record(self.current), detail)
            if owned and self.account:
                try:
                    self.scheduler.save_raw_evidence(self.scheduler.capture(),self.account,"daily_client_failure","pending")
                except Exception:
                    pass
        finally:
            self.scheduler.stop.set()
            if owned:
                lease.release()
            summary = dict(result=code,task=self.task,current=self.current,detail=detail,
                           records=self.records,managed_enabled=getattr(self, 'managed_enabled', True),
                           calendar_plan=getattr(self, 'calendar_plan', {}),
                           external_input_sessions=getattr(self.scheduler, 'external_input_sessions', 0),
                           external_input_count=getattr(self.scheduler, 'external_input_count', 0),
                           clicks=self.scheduler.content_click_count,ts=hs.now_iso())
            self.last_summary = summary
            result_path = hs.ROOT/("daily_"+self.task+"_result.json")
            if code != 0 and read_json(result_path).get("result") == 0:
                result_path = hs.ROOT / f"daily_{self.task}_failure.json"
            hs.atomic_json(result_path, summary)
            self.event("daily_summary",**summary)
        return code

    def finish_solo_managed(self):
        """Leave the account managed only after every selected task settled."""
        from hyol_managed import blocking_tasks
        tasks = self.selected_tasks
        hs.pending_if(not tasks or blocking_tasks(self, tasks), '单人日常仍有未完成或未回村任务，不能开始托管')
        self.scheduler.check_stop()
        self.current = 'managed'
        rec = self.record('managed')
        checkpoint(self, rec, status='running', task_completed=False, last_error='')
        incomplete = [task for task in tasks if not self.record(task).get('task_completed')]
        detail = ('竞技场战令已用尽并回村，未达成奖励保留，开始最后托管'
                  if incomplete else '单人日常完成，开始托管')
        self.event('daily_task_started', task='managed', detail=detail)
        self.scheduler.run_managed_gate(self.account)
        evidence = self.scheduler.save_raw_evidence(
            self.scheduler.capture(), self.account, 'solo_managed_complete', 'verified')
        checkpoint(self, rec, status='done', task_completed=True, finished_at=hs.now_iso(),
                   evidence=str(evidence), last_error='')
        self.event('daily_task_complete', task='managed', detail='已确认托管中', evidence=str(evidence))


class DailyClient(ManagedClient):
    running_status = '运行中，请保持游戏窗口可见，不切换账号'
    log_prefix = 'daily_'
    log_events = ('combat_module_done', 'combat_slot_pending')

    def __init__(self, task, *, config_path=None, generic_current_window=True):
        self.task = task
        self.config_path = config_path
        self.generic_current_window = generic_current_window
        intro = ('锁定当前游戏标签，从日常秘炼进入；沿用已组好的队伍，不校验三人数量。'
                 if task == 'team' else '锁定当前游戏标签，不识别账号名称；F12或停止按钮可中断。')
        if task == 'all':
            intro += ' 所选任务全部完成并回木叶后，可按选项进入托管。'
        super().__init__(f'火影OL {LABELS[task]} {VERSION}', '800x680+50+100',
                         '就绪：请打开当前账号的游戏主界面', LABELS[task], intro, 710, pady=12)

    def build_options(self, body):
        task = self.task
        self.count = tk.IntVar(value=5)
        self.arena_wins = tk.IntVar(value=5)
        self.until_zero = tk.BooleanVar(value=True)
        self.formation = tk.StringVar(value='保持不变')
        self.task_options = {}
        self.task_checks = []
        if task in TASK_SEQUENCES:
            options = TEAM_OPTIONS if task == 'team' else SOLO_OPTIONS
            box = packed_frame(body, '勾选本次要执行的任务', padding=6)
            self.task_options = flags(options, TASK_SEQUENCES[task])
            labels = dict(LABELS, sealed=LABELS['sealed'] + ' · 队长执行，试运行', grocery=SOLO_LABELS['grocery'])
            self.task_checks = checkboxes(box, self.task_options, labels, anchor='w')
        if task in ('group', 'team'):
            ttk.Label(body, text='消耗次数的任务持续执行，识别游戏剩余次数为0才完成。').pack(anchor='w')
        if task in ('all', 'arena'):
            arena_controls = packed_frame(body, pady=(8, 0))
            self.arena_spin = count_field(arena_controls, '竞技场本次追加胜场：', self.arena_wins, hs.ARENA_MAX_ATTEMPTS)
        ttk.Label(body, text='开战阵容（保持不变时不进入忍者页）：').pack(anchor='w', pady=(8, 0))
        self.formation_box = choice(body, self.formation, 26, FORMATION_LABELS, anchor='w')
        if task == 'all':
            self.managed_control = ttk.Checkbutton(body, text='最后进入托管', variable=self.managed_enabled)
            self.managed_control.pack(anchor='w', pady=(8, 0))

    def _set_running(self, running):
        controls = [self.start_button, *self.task_checks]
        if hasattr(self, 'spin'):
            controls.extend((self.spin, self.until_zero_check))
        if hasattr(self, 'arena_spin'):
            controls.append(self.arena_spin)
        set_controls(running, *controls, readonly=(self.formation_box,))

    def make_runner(self):
        return DailyRunner(self.task, 0, self.events.put, formation=FORMATION_LABELS[self.formation.get()],
                           config_path=self.config_path, generic_current_window=self.generic_current_window,
                           selected_tasks=list(checked(self.task_options)) if self.task_options else None,
                           arena_wins=self.arena_wins.get(), arena_target_mode='wins',
                           managed_enabled=self.managed_enabled.get())

    def summary_message(self, event):
        message = '完成：所选任务均已核实' if event['result'] == 0 else '未完成：' + event['detail']
        if event.get('diagnostic_path'):
            message += '\n诊断包：' + event['diagnostic_path']
        return message


def main(task="all", *, config_path=None, generic_current_window=True):
    parser = argparse.ArgumentParser(description=LABELS[task]+"独立视觉脚本")
    parser.add_argument("--cli",action="store_true")
    parser.add_argument("--group-count",type=int,default=5)
    parser.add_argument("--arena-wins",type=int,default=5)
    parser.add_argument("--tasks",nargs='+',choices=(*TASKS,'sealed','strong',*SOLO_OPTIONS),help="只执行所选任务，例如 --tasks ranking")
    parser.add_argument("--formation",choices=("keep","main","fast"),default="keep")
    parser.add_argument("--task",choices=(*TASKS,*TASK_SEQUENCES,*SOLO_OPTIONS),default=task)
    args = parser.parse_args()
    task = args.task
    if args.cli:
        return DailyRunner(task,args.group_count,lambda e: print(json.dumps(e,ensure_ascii=False),flush=True) if sys.stdout and e.get("event","").startswith("daily_") else None, formation=args.formation,
                           config_path=config_path,generic_current_window=generic_current_window,selected_tasks=args.tasks,arena_wins=args.arena_wins).run()
    DailyClient(task,config_path=config_path,generic_current_window=generic_current_window).mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
