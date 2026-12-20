from __future__ import annotations

import os
import queue
import re
import threading
from datetime import date, datetime

import hyol_scheduler as hs
from hyol_log_messages import event_labels, short_text_cache
from hyol_ui_common import (EventWindow, checkboxes, checked, flags, packed, packed_frame, read_record,
                            scrolled_log, set_controls, sync_rows, theme, tk, ttk)
if tk:
    from tkinter import messagebox


COMMAND_LABELS = {
    "full": "一键全流程",
    "recognize": "识别六标签（零内容点击）",
    "mail": "邮箱",
    "welfare": "福利",
    "team1": "第一队组队",
    "team2": "第二队组队",
    "arena": "竞技场",
    "survival": "生存",
    "market": "黑市查看/购买",
    "managed": "托管",
    "all_day": "全天值守",
}

PANEL_COMMAND_ORDER = tuple(COMMAND_LABELS)
MODULE_COLUMNS = PANEL_COMMAND_ORDER[2:]
COMPOSITE_ORDER = PANEL_COMMAND_ORDER[1:-1]


def composite_commands(selected, arena_wins=1, group_count=5, strong_count=7):
    selected = tuple(selected)
    if not selected or len(set(selected)) != len(selected) or any(k not in COMPOSITE_ORDER for k in selected):
        raise ValueError("请至少勾选一项有效任务")
    return tuple(hs.SchedulerCommand(
        kind, arena_victory_target=arena_wins if kind == "arena" else 1,
        group_instance_count=group_count if kind in ("team1", "team2") else None,
        strong_approach_count=strong_count if kind in ("team1", "team2") else None,
    ) for kind in COMPOSITE_ORDER if kind in selected)

STATUS_LABELS = {
    "new": "未开始",
    "running": "运行中",
    "pending": "待处理",
    "quarantined": "已隔离",
    "done": "完成",
    "done_no_reward": "无奖励已跳过",
    "waiting": "等待中",
    "complete": "完成",
    "stopped": "已停止",
    "unknown": "未知",
}

MODULE_LABELS = {
    **{key: COMMAND_LABELS[key] for key in MODULE_COLUMNS if key not in ("team1", "team2")},
    "market": "黑市",
    "full": "全流程",
    "independent": "独立任务",
    "team": "组队任务",
    "team1": "第一队",
    "team2": "第二队",
    "post_team_combat": "组队后战斗",
}

TEAM_ACTIVITY_LABELS = {
    "wanted": "组队通缉",
    "group_instance": "组队副本",
    "strong_approach": "强者挑战",
    "rescue_jinchuriki": "营救人柱力",
    "team_pvp": "组队竞技",
    "bond": "羁绊玩法",
}

EVENT_LABELS = {
    "command_start": "开始执行命令",
    "arena_request_ready": "本轮胜利目标已登记",
    "arena_auto_enabled": "自动战斗已开启并确认取消按钮",
    "combat_transition_wait": "等待战斗过渡画面",
    "single_account_test_bound": "当前账号已核实",
    "single_account_tab_switch_suppressed": "保持当前账号，不切换标签",
    **event_labels("command", "命令", complete="完成", pending="待处理", summary="结果", exit="退出"),
    **event_labels("panel_worker", "任务线程", error="异常", finished="结束"),
    "pause_requested": "已请求模块完成后暂停",
    "scheduler_paused": "调度已暂停",
    **event_labels("scheduler", "调度器", start="启动", exit="退出", stopped="已停止"),
    "runtime_lease_acquired": "已取得前台操作锁",
    "runtime_lease_released": "已释放前台操作锁",
    "runtime_lease_blocked": "前台操作锁被占用",
    "runtime_lease_error": "前台操作锁不可用",
    "window_bound": "已绑定游戏窗口",
    "window_wait": "等待唯一健康游戏窗口",
    "window_unavailable": "游戏窗口不可用",
    "account_bound": "已绑定账号标签",
    "combat_account_bound": "已绑定战斗账号标签",
    "combat_account_bound_by_page": "已通过战斗页面绑定账号标签",
    "combat_identity_wait": "等待战斗页身份稳定",
    "identity_rebound": "六标签身份重绑完成",
    "identity_rebind_offline": "发现账号掉线",
    "identity_rebind_recovered_page": "已恢复已验证页面",
    "identity_rebind_recovery_rejected": "页面恢复被安全门拒绝",
    "identity_rebind_occluded_page": "战斗页身份遮挡，沿用已验证标签",
    "identity_rebind_white_tab_refresh": "白屏标签准备一次可信刷新",
    "identity_rebind_pending": "身份重绑待处理",
    "recognize_pass": "身份识别完成一轮",
    "recognize_pending": "身份识别待处理",
    **event_labels("stage", "阶段", complete="完成", pending="待处理"),
    **event_labels("module", "模块",
        start="开始", done="完成", pending="待处理", retry="准备重试",
        skip_done="已完成，跳过重复操作", repair_required="需要补齐历史记录",
        safety_pending="触发安全待处理", exception_pending="异常待处理"),
    "module_no_repeat_after_click": "点击后结果未知，禁止重复点击",
    "content_click": "已执行内容点击",
    "chrome_click": "已执行标签栏操作",
    "template_match": "已匹配界面模板",
    "irreversible_committed": "不可逆动作已确认",
    "lease_release_ready": "已确认回到主界面",
    "lease_release_wait": "等待确认回到主界面",
    "lease_release_blocked": "暂不释放账号操作锁",
    "lease_recovery_rejected": "账号页面恢复被拒绝",
    **event_labels("combat_interleaved", "交错战斗", start="开始", complete="完成"),
    **event_labels("combat_slot", "战斗账号", prepared="准备完成", pending="待处理"),
    **event_labels("combat_battle", "战斗", started="开始", finished="结束"),
    "combat_module_done": "战斗模块完成",
    **event_labels("arena", "竞技场",
        victory_confirmed="胜利已确认", defeat_confirmed="失败已确认",
        daily_reward_claimed="每日奖励已领取", daily_rewards_verified="每日奖励已核对"),
    "emergency_stop": "已触发紧急停止",
    "team_leader": "已确认队长",
    "team_membership_reconciled": "队伍成员核对完成",
    # The event codes are historical and remain in JSONL for compatibility;
    # their panel wording must also be correct for two-person bond teams.
    "team_three_member_template_enrolled": "已登记队伍成员模板",
    "team_three_member_template_pending": "队伍成员模板待处理",
    **event_labels("team_activity", "组队活动", done="完成", attempt_completed="单场完成", skip_no_reward="无奖励，按策略跳过"),
    **event_labels("team_reward", "组队活动奖励次数", counter_verified="已确认", counter_pending="待识别", zero_verified="已归零"),
    **event_labels("team_member_auto", "队员自动战斗", verified="已确认", pending="待确认"),
    "team_all_members_auto_verified": "全队自动战斗已确认",
    **event_labels("team", "队伍",
        rebuild_required="需要人工重建", pending="待处理",
        verified_daily_complete="全部活动完成", verified_daily_skip_done="已完成，跳过重复操作",
        verified_daily_deferred="其余活动完成，暂缓项目保留", dissolve_skip_done="已解散，跳过重复操作"),
    "invite_already_sent": "邀请已记录，跳过重复发送",
    "invite_retry_after_overlay": "清理遮挡后准备重试邀请",
    "invite_retry_wait": "等待邀请遮挡重试",
    "invite_not_visible_after_wait": "等待后仍未出现组队邀请",
    **event_labels("managed", "托管", warmup_start="暖机开始", warmup_complete="暖机完成", pending="待处理"),
    **event_labels("market", "黑市", pending="待处理", read_only="只读核对完成", purchase_cycle_done="批次完成"),
    "market_wait": "等待黑市批次开放",
    **event_labels("market_offer", "黑市",
        purchased="商品购买完成", skip_done="商品已完成，跳过重复操作", sold_out="商品已售罄",
        skip_no_item="没有目标商品", skip_non_coupon="货币类型不符合策略"),
    **event_labels("all_day", "全天值守",
        wait="等待批次", catch_up="补做历史批次", cycle="批次结果", cycle_skip_done="批次已完成",
        account_pending="账号待处理", account_quarantined="账号已隔离",
        paused="已暂停", complete="完成"),
    "activity_notice_closed": "活动提示已关闭",
    "white_tab_confirmed": "确认标签白屏",
    "white_tab_recovered": "标签白屏已恢复",
    **event_labels("account_bound_by_verified_team", "已沿用已核验队伍", room="标签绑定", battle="战斗标签绑定", activity="活动标签绑定"),
    "team_battle_membership_resume": "已沿用战斗画面核验队伍成员",
    "team_activity_membership_resume": "已沿用活动页面核验队伍成员",
    "team_activity_resume_page": "已从活动页面继续执行",
    "team_activity_direct_start": "已按页面直接进入战斗",
    "team_activity_start_retry_same_page": "首次点击未切页，执行一次有界重试",
    "team_rebuild_after_membership_loss": "队伍成员减少后已准备重建",
    "team_activity_pending_missing_assets": "组队活动模板缺失，队伍保留",
    "team_activity_team_size_pending": "组队人数不符，活动待处理",
    **event_labels("rescue", "营救",
        template_pending="难度模板待处理", template_captured="难度模板采集完成",
        participate_disabled_recovered="未开放按钮已安全恢复", participate_outcome_pending="参与结果未知，已暂停",
        calendar_pending="今日未开放", template_source_after_participate="参与后页面证据已保存"),
    "team_activity_participated": "队长已确认免费参与组队活动",
    "team_battle_start_pending": "队长战斗开始结果未知，队伍保留",
    **event_labels("team_auto", "队长已确认自动战斗", enabled="开启", already_enabled="原已开启"),
    "team_battle_timeout": "队长战斗等待超时，队伍保留",
    **event_labels("market_offer", "黑市点券不足", recheck_known_insufficient="状态已重新核对", skip_insufficient_coupon="，暂不购买"),
    "market_buy_confirmation_retry": "黑市购买确认框未出现，准备有限重试",
    "market_buy_confirmation_missing": "黑市购买确认框未出现",
}

FIELD_LABELS = {
    "account": "账号",
    "module": "模块",
    "command": "命令",
    "mode": "模式",
    "stage": "阶段",
    "activity": "活动",
    "team": "队伍",
    "leader": "队长",
    "status": "状态",
    "result": "结果码",
    "pending": "待处理数",
    "clicks": "点击数",
    "content_clicks": "内容点击数",
    "attempt": "尝试次数",
    "index": "序号",
    "next_index": "下一序号",
    "seconds": "秒数",
    "cycle": "批次",
    "latest_cycle": "最新批次",
    "failures": "失败数",
    "reason": "原因",
    "detail": "详情",
    "evidence": "证据",
    "raw_evidence": "原始证据",
    "claims": "领取数",
    "wins": "胜利数",
    "member_count": "成员数",
    "required_member_count": "要求人数",
    "remaining": "剩余奖励次数",
    "maximum": "次数上限",
    "display": "界面状态",
}


def _lookup(labels, fallback):
    def render(value: object) -> str:
        return labels.get(str(value), fallback)
    return render


_label_status = _lookup(STATUS_LABELS, "待处理")
_label_command = _lookup(COMMAND_LABELS, "当前命令")
_label_mode = _lookup({key: COMMAND_LABELS[key] for key in ("arena", "survival")}, "当前战斗")
_label_activity = _lookup(TEAM_ACTIVITY_LABELS, "组队活动")


@short_text_cache
def _label_module(value: object) -> str:
    if value in MODULE_LABELS:
        return MODULE_LABELS[value]
    match = re.fullmatch(r"(team[12])_(.+)", value)
    if match:
        return MODULE_LABELS[match[1]] + _label_activity(match[2])
    for prefix in ("market", "all_day"):
        if value.startswith(prefix + "_"):
            return MODULE_LABELS[prefix] + "批次"
    return "当前模块"


_label_stage = _label_module


@short_text_cache
def _label_cycle(value: object) -> str:
    """Render internal batch keys without exposing machine-only codes."""
    if value == "PRE08":
        return "未开放"
    if re.fullmatch(r"\d{4}", value):
        return f"{value[:2]}:{value[2:]}"
    return "当前批次"


_ACTIONS = (
    ('arena_ranked_battle_', '竞技场第{}场'),
    (('arena_daily_reward_claim_', 'arena_reward_claim_'), '竞技场每日奖励第{}项'),
    ('arena_rankup_confirm_', '竞技场段位确认'),
    ('arena_defeat_confirm_', '竞技场失败确认'),
    ('arena_result_confirm_', '竞技场结果确认'),
    ('survival_battle_step_', '生存第{}关'),
    ('welfare_claim_', '福利第{}项'),
    ('market_', '黑市操作'),
    (('managed', 'start_managed'), '托管操作'),
)


@short_text_cache
def _label_action(value: object) -> str:
    if value == 'arena_daily_rewards':
        return '竞技场每日奖励核对'
    if value == 'arena_victory_1':
        return '竞技场胜利确认'
    for prefix, label in _ACTIONS:
        if value.startswith(prefix):
            return label.format(value.rpartition('_')[2])
    match = re.match(r'(team[12])_.+', value)
    return MODULE_LABELS[match[1]] + '组队操作' if match else '当前操作'


DETAIL_LABELS = {
    "F12_or_keyboard_interrupt": "已按下紧急停止键或收到停止信号",
    "another scheduler owns the shared-window runtime lease": "其他调度任务正在使用共享窗口",
    "account is offline and requires manual login; content clicks disabled": "账号掉线，需要人工登录，已禁止内容点击",
    "offline login prompt requires manual login": "发现掉线登录提示，需要人工登录",
    "identity and page-anchor guard failed": "身份和页面锚点核对失败",
    "content clicks disabled by invocation": "本次调用已禁止内容点击",
    "team activity task list is not positively empty; team retained": "组队活动列表未确认为空，队伍保持不解散",
    "one arena victory and two daily reward claims verified": "已确认竞技场胜利1场并领取左侧每日2项奖励",
    "two left-side daily reward claims verified": "已确认左侧每日2项奖励",
    "arena daily reward claim outcome unknown; refusing duplicate": "竞技场每日奖励结果未知，为避免重复操作已停止",
    "arena battle is recorded but no positive victory was confirmed": "竞技场战斗已有记录，但尚未确认胜利",
    "arena returned without a positively confirmed victory or defeat": "竞技场返回页面但胜负结果未确认",
    "arena returned without a positive victory marker": "竞技场返回页面但未发现胜利凭证",
    "arena pending battle returned without a positive victory marker": "竞技场待处理战斗返回但未发现胜利凭证",
    "arena result confirmation disappeared": "竞技场结果确认框已消失",
    "rank-up confirmation matched and acknowledged; victory verified": "段位确认框已匹配并确认，胜利已核实",
    "arena rank-up confirmation outcome unknown; refusing duplicate": "竞技场段位确认结果未知，为避免重复操作已停止",
    "arena defeat confirmation outcome unknown; refusing duplicate": "竞技场失败确认结果未知，为避免重复操作已停止",
    "arena defeat confirmation remained after click": "竞技场失败确认框点击后仍存在",
    "arena configured one-win target was not positively completed": "竞技场一次胜利目标未能核实完成",
    "arena left-side daily rewards are not both positively claimed": "竞技场左侧每日两项奖励尚未全部确认领取",
}


def _translate_detail(value: object) -> str:
    """Return Chinese-only user-facing detail while keeping raw JSONL intact."""
    return _detail(value or "")


@short_text_cache
def _detail(text):
    if not _ENGLISH.search(text) or text in DETAIL_LABELS:
        return DETAIL_LABELS.get(text, text)
    for prefix, message in (
        ("visible account does not positively match", "当前账号身份未确认，请回到主界面后继续。"),
        ("running arena slot has no positive battle/page anchor", "战斗过渡等待后仍无法识别。请检查掉线或遮挡，保留当前战斗页面再重试。"),
        ("game geometry changed", "游戏窗口尺寸发生变化，已停止点击。请恢复1920×1032窗口后重试。"),
        ("game lost foreground", "游戏窗口无法取得前台，请关闭遮挡或恢复窗口后重试。"),
        ("chrome target is not client", "标签位置落在标题栏或窗口控制按钮，已拒绝点击。请核对当前标签布局。"),
        ("selected current tab position", "当前游戏标签位置变化，请重新识别当前账号。"),
        ("arena auto-battle", "未能确认自动战斗已开启，请检查游戏画面并重试。"),
        ("arena casual battle button", "休闲战斗按钮未能稳定识别，请等待竞技场加载完成后重试。"),
    ):
        if text.startswith(prefix):
            return message
    replacements = (
        ("missing assets:", "缺少必要界面模板："),
        ("missing managed safety assets:", "缺少托管安全模板："),
        ("expected one healthy game window; found", "未找到唯一健康游戏窗口，当前数量"),
        ("shared-window runtime lease unavailable:", "共享窗口操作锁不可用："),
        ("identity mismatch scores=", "身份核对不一致，评分"),
        ("scores=", "评分"),
        ("world map timeout", "世界地图等待超时"),
        ("leaf-village submap timeout", "木叶子地图等待超时"),
        ("timeout", "等待超时"),
        ("did not", "未能"),
        ("missing", "缺少"),
        ("unknown", "未知"),
        ("refusing duplicate", "为避免重复操作已停止"),
        ("pending", "待处理"),
        ("requires manual login", "需要人工登录"),
    )
    for before, after in replacements:
        text = text.replace(before, after)
    # The JSONL retains untranslated codes, paths and exception names.
    return "详细原因请查看审计日志" if _ENGLISH.search(text) else text


_ENGLISH = re.compile(r"[A-Za-z]")
_DETAIL_FIELDS = (FIELD_LABELS.keys() - {'account'}) | {'target', 'template'}


def format_panel_event(event: dict[str, object]) -> str:
    """Render an event for the panel without exposing internal English codes."""
    name = str(event.get("event", ""))
    label = EVENT_LABELS.get(name, "内部调度事件")
    timestamp = str(event.get("ts", "")).replace("T", " ")
    parts = [timestamp, f"【{label}】"]
    if event.get("account"):
        parts.append(f"账号：{event.get('account_label') or event['account']}")
    if _DETAIL_FIELDS.isdisjoint(event):
        return " ".join(parts).strip()
    if name in ("command_start", "command_complete", "command_pending", "command_summary", "command_exit") and event.get("command"):
        parts.append(f"命令：{_label_command(event['command'])}")
    for key, render in (('module', _label_module), ('mode', _label_mode),
                        ('stage', _label_stage), ('activity', _label_activity)):
        if event.get(key):
            parts.append(f"{FIELD_LABELS[key]}：{render(event[key])}")
    if event.get("team") is not None:
        team_label = {1: "第一队", 2: "第二队"}.get(event["team"], "当前队伍")
        parts.append(f"队伍：{team_label}")
    if event.get("status"):
        parts.append(f"状态：{_label_status(event['status'])}")
    if event.get("result") is not None:
        parts.append(f"结果码：{event['result']}")
    for key in ("detail", "reason"):
        if event.get(key) and (text := _translate_detail(event[key])):
            parts.append(f"{FIELD_LABELS[key]}：{text}")
    if event.get("target"):
        parts.append(f"操作：{_label_action(event['target'])}")
    if event.get("template"):
        parts.append("模板：已匹配")
    for key in ("pending", "clicks", "content_clicks", "attempt", "seconds", "failures", "cycle", "latest_cycle", "claims", "wins", "member_count", "required_member_count", "remaining", "maximum", "display"):
        if event.get(key) is not None:
            value = _label_cycle(event[key]) if key in ("cycle", "latest_cycle") else event[key]
            parts.append(f"{FIELD_LABELS[key]}：{value}")
    if event.get("evidence") or event.get("raw_evidence"):
        parts.append("证据：已保存")
    return " ".join(parts).strip()


def _cycle_done(records, cycle):
    record = records.get(cycle) if isinstance(records, dict) else None
    return isinstance(record, dict) and record.get("status") == "done"


def display_market_cycle(config: dict[str, str], global_state: dict[str, object], now: str | None = None) -> str:
    """Display the earliest due unsettled batch, matching scheduler catch-up order."""
    configured = [value.replace(":", "") for value in hs.parse_csv(config.get("MarketRefreshTimes", "08:00,11:00,14:00,17:00,20:00,23:00"))]
    current_text = (now or datetime.now().strftime("%H:%M")).replace(":", "")
    latest = next((value for value in reversed(configured) if current_text >= value), "PRE08")
    if latest == "PRE08":
        return latest
    cycles = global_state.get("all_day_cycles", {})
    if not isinstance(cycles, dict):
        return latest
    earlier = configured[:configured.index(latest)]
    return next((key for key in earlier if not _cycle_done(cycles, key)), latest)


def _latest_evidence(directory):
    # DirEntry caches stat data. Keep the first entry on a timestamp tie.
    try:
        with os.scandir(directory) as entries:
            latest = max((item for item in entries if item.is_file()),
                         key=lambda item: item.stat().st_mtime, default=None)
            return latest.name if latest else ""
    except FileNotFoundError:
        return ""


class PanelTaskController:
    """Own exactly one scheduler worker and expose a cooperative pause."""

    def __init__(self, events: queue.Queue | queue.SimpleQueue):
        self.events = events
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._scheduler: hs.Scheduler | None = None
        self._pause_sequence = threading.Event()

    @property
    def busy(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def _execute(self, commands):
        for item in commands:
            if self._pause_sequence.is_set():
                return 130
            config = hs.read_config(hs.CONFIG_PATH)
            self._scheduler = self.last_scheduler = hs.Scheduler(
                config, "panel", False, False, event_sink=self.events.put)
            if self._pause_sequence.is_set():
                return 130
            result = self._scheduler.execute_command(item)
            if result != 0:
                return result
        return 130 if self._pause_sequence.is_set() else result

    def start(self, command: hs.SchedulerCommand, *, sequence=None) -> bool:
        commands = tuple(sequence) if sequence is not None else (command,)
        if not commands:
            raise ValueError("请至少勾选一项任务")
        if not self._lock.acquire(blocking=False):
            return False
        self._pause_sequence.clear()

        def worker() -> None:
            result = 3
            try:
                result = self._execute(commands)
            except Exception as exc:
                self.events.put({"event": "panel_worker_error", "detail": f"{type(exc).__name__}: {exc}"})
            finally:
                self._scheduler = None
                self.events.put({"event": "panel_worker_finished", "command": command.kind, "result": result})
                self._lock.release()

        try:
            self._thread = threading.Thread(target=worker, name=f"HYOL-{command.kind}", daemon=False)
            self._thread.start()
        except Exception:
            self._thread = None
            self._lock.release()
            raise
        return True

    def request_pause(self) -> bool:
        if not self.busy:
            return False
        self._pause_sequence.set()
        scheduler = self._scheduler
        if scheduler is not None:
            scheduler.request_pause_after_module()
        return True


class HyolPanel(EventWindow):
    def __init__(self) -> None:
        super().__init__("火影OL 六账号视觉自动化", "1180x760", (980, 650))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.controller = PanelTaskController(self.events)
        config = hs.read_config(hs.CONFIG_PATH)
        self.current_account = config.get("PanelCurrentAccount", "").strip() or None
        self.current_tab_x = int(config.get("PanelCurrentTabX", "180"))
        self.last_result_detail = tk.StringVar(value="等待开始。任务完成或失败原因会显示在这里。")
        if self.current_account:
            self.title("火影OL 当前账号独立客户端")
        self.active_account = "—"
        self.clicks = 0
        self.buttons: list[ttk.Button] = []
        self.arena_wins = tk.IntVar(value=1)
        self.group_instance_count = tk.IntVar(value=5)
        self.strong_approach_count = tk.IntVar(value=7)
        self.composite_options = flags(COMPOSITE_ORDER, ("mail", "welfare", "arena", "survival"))
        initial = dict(window="游戏窗口：检查中", run="状态：空闲", account="当前账号：—",
                       clicks="点击：0", f12="F12：待命")
        self.status_vars = {key: tk.StringVar(value=text) for key, text in initial.items()}
        self._build_ui()
        from hyol_client_tools import add_diagnostic_controls
        add_diagnostic_controls(self, hs.ROOT, lambda: getattr(self.controller, "last_scheduler", None))
        self.refresh_state()
        self.after(self.interval, self.drain_events)
        self.after(1000, self.poll_window)

    def _build_ui(self) -> None:
        style = theme(self)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 14, "bold"))
        style.configure("Warn.TLabel", foreground="#9b3b00")

        header = packed_frame(self, padding=(12, 10))
        ttk.Label(header, text="当前账号独立客户端" if self.current_account else "多账号共享标签日常调度", style="Title.TLabel").pack(side="left")
        for variable in self.status_vars.values():
            ttk.Label(header, textvariable=variable, padding=(12, 0)).pack(side="left")

        self.warning_label = packed(ttk.Label(self, style="Warn.TLabel", padding=(14, 0, 14, 8)), fill="x")

        commands = packed_frame(self, '运行命令', padding=10, padx=12, pady=(0, 8))
        kinds = ("arena",) if self.current_account else PANEL_COMMAND_ORDER
        for index, kind in enumerate(kinds):
            button = ttk.Button(commands, text="执行勾选任务" if kind == "full" else COMMAND_LABELS[kind], command=lambda value=kind: self.start_command(value))
            button.grid(row=index // 5, column=index % 5, padx=5, pady=5, sticky="ew")
            commands.columnconfigure(index % 5, weight=1)
            self.buttons.append(button)
        if not self.current_account:
            selection = ttk.LabelFrame(commands, text="复合任务（按排列顺序执行；托管最后运行）", padding=6)
            selection.grid(row=5, column=0, columnspan=5, sticky="ew")
            self.buttons.extend(checkboxes(selection, self.composite_options, COMMAND_LABELS,
                                           columns=5, padx=5, pady=3))
        counts = ttk.LabelFrame(commands, text="战斗次数（运行前可自由选择）", padding=6)
        counts.grid(row=3, column=0, columnspan=5, padx=5, pady=(8, 5), sticky="ew")
        label = "每次点击新增胜利次数" if self.current_account else "竞技场胜利次数"
        ttk.Label(counts, text=label).grid(row=0, column=0, padx=(6, 2), sticky="e")
        ttk.Spinbox(counts, from_=1, to=hs.ARENA_MAX_ATTEMPTS, width=5,
                    textvariable=self.arena_wins).grid(row=0, column=1, padx=(2, 12), sticky="w")
        if not self.current_account:
            for column, title in ((2, "组队副本场数"), (4, "强者挑战场数")):
                ttk.Label(counts, text=title).grid(row=0, column=column, padx=(6, 2), sticky="e")
                ttk.Label(counts, text="游戏次数归零").grid(row=0, column=column + 1, padx=(2, 12), sticky="w")
        self.pause_button = ttk.Button(commands, text="完成当前模块后暂停", command=self.request_pause, state="disabled")
        self.pause_button.grid(row=4, column=0, columnspan=2, padx=5, pady=5, sticky="ew")
        ttk.Button(commands, text="刷新状态", command=self.refresh_state).grid(row=4, column=2, padx=5, pady=5, sticky="ew")
        ttk.Label(commands, text="立即急停请按 F12；面板不提供台账清除。", style="Warn.TLabel").grid(
            row=4, column=3, columnspan=2, padx=5, pady=5, sticky="w"
        )
        ttk.Label(self, textvariable=self.last_result_detail, wraplength=1100, padding=(14, 8), foreground="#9b3b00").pack(fill="x")

        content = packed(ttk.Panedwindow(self, orient="vertical"), fill="both", expand=True, padx=12, pady=(0, 12))
        state_box = ttk.LabelFrame(content, text="六账号当日状态", padding=6)
        log_box = ttk.LabelFrame(content, text="实时日志", padding=6)
        content.add(state_box, weight=2)
        content.add(log_box, weight=3)

        columns = ("account", "tab", *MODULE_COLUMNS, "pending", "evidence")
        self.tree = ttk.Treeview(state_box, columns=columns, show="headings", height=8)
        if self.current_account:
            self.tree.configure(displaycolumns=("account", "arena", "pending", "evidence"))
        headings = dict(MODULE_LABELS, account="账号", tab="标签位置", pending="最近pending", evidence="最近证据")
        widths = dict(account=125, tab=65, all_day=78, pending=260, evidence=150)
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(column, width=widths.get(column, 58), anchor="w", stretch=column in ("pending", "evidence"))
        self.tree.pack(fill="both", expand=True)

        self.log = scrolled_log(log_box, vertical=True, height=18, wrap="none", font=("Consolas", 9),
                                background="#111827", foreground="#d1fae5")

    def start_command(self, kind: str) -> None:
        if self.current_account and kind != "arena":
            self.last_result_detail.set("此入口运行当前账号的竞技场任务。")
            return
        try:
            sequence = composite_commands(
                checked(self.composite_options),
                self.arena_wins.get(), self.group_instance_count.get(), self.strong_approach_count.get(),
            ) if kind == "full" else None
            command = hs.SchedulerCommand(
                kind,
                arena_victory_target=self.arena_wins.get() if kind == "arena" else 1,
                group_instance_count=self.group_instance_count.get() if kind in ("team1", "team2") else None,
                strong_approach_count=self.strong_approach_count.get() if kind in ("team1", "team2") else None,
                generic_current_window=bool(self.current_account),
                arena_additional_victories=bool(self.current_account),
            )
        except (tk.TclError, ValueError) as exc:
            messagebox.showerror("次数无效", str(exc), parent=self)
            return
        if not self.controller.start(command, **({"sequence": sequence} if sequence is not None else {})):
            messagebox.showwarning("任务运行中", "已有调度任务正在运行，不能启动第二个任务。", parent=self)
            return
        self.clicks = 0
        self.last_result_detail.set("正在执行完整任务；完成后可再次点击。未完成时再次点击会续接本轮。")
        if sequence is not None:
            self.last_result_detail.set("本次任务：" + " → ".join(COMMAND_LABELS[item.kind] for item in sequence))
        self.status_vars["run"].set(f"状态：运行 {COMMAND_LABELS[kind]}")
        self.status_vars["f12"].set("F12：待命")
        self._set_running(True)
        self._log_event("command_start", command=kind)

    def _log_event(self, name, **fields):
        self.append_log(format_panel_event(dict(ts=datetime.now().isoformat(timespec="seconds"), event=name, **fields)))

    def request_pause(self) -> None:
        if self.controller.request_pause():
            self.status_vars["run"].set("状态：等待当前模块结束后暂停")
            self.pause_button.configure(state="disabled")
            self._log_event("pause_requested")

    def _set_running(self, running: bool) -> None:
        set_controls(running, *self.buttons, stop=self.pause_button)

    def append_log(self, line):
        self.append(line)

    def drain_events(self) -> None:
        self.dispatch(self.drain_events)

    def handle_event(self, event):
        name = str(event.get("event", "event"))
        if event.get("account") and self.active_account != str(event["account"]):
            self.active_account = str(event["account"])
            self.status_vars["account"].set(f"当前账号：{self.active_account}")
        if name == "content_click":
            self.clicks += 1
            self.status_vars["clicks"].set(f"点击：{self.clicks}")
        elif name in ("emergency_stop", "scheduler_stopped"):
            self.status_vars["f12"].set("F12：已触发")
        elif name == "panel_worker_finished":
            result = int(event.get("result", 3))
            self.status_vars["run"].set("状态：完成，可再次执行" if result == 0 else "状态：未完成，请查看原因")
            self._set_running(False)
            self.refresh_state()
        elif name == "command_summary":
            status = _label_status(event.get("status", "unknown"))
            self.status_vars["run"].set(f"状态：{status}（结果码 {event.get('result', 3)}）")
            if int(event.get("result", 3)) == 0:
                self.last_result_detail.set("本轮任务已完成：胜利目标、每日奖励及返回主界面均已核实。再次点击将开始新一轮，已领日常奖励不会重复领取。")
            else:
                self.last_result_detail.set("本轮未完成：" + _translate_detail(event.get("detail", "")))
            if event.get("detail"):
                # Unknown errors must remain inspectable inside the client.
                self.append_log("原始诊断：" + str(event["detail"]))
        elif name == "panel_worker_error":
            self.last_result_detail.set("运行异常：" + str(event.get("detail", "未知异常")))
        self.append_log(format_panel_event(event))

    def poll_window(self) -> None:
        try:
            windows = hs.Win32.game_windows()
            if len(windows) == 1:
                hwnd = windows[0]
                rect = hs.Win32.rect(hwnd)
                fg = "前台" if hs.Win32.foreground() == hwnd else "后台"
                self.status_vars["window"].set(f"游戏窗口：{hwnd} {rect[2]}×{rect[3]} {fg}")
            else:
                self.status_vars["window"].set(f"游戏窗口：{len(windows)} 个（应为 1）")
        except Exception as exc:
            self.status_vars["window"].set(f"游戏窗口：检查失败 {_translate_detail(exc)}")
        self.after(1000, self.poll_window)

    def refresh_state(self) -> None:
        config = hs.read_config(hs.CONFIG_PATH)
        purchase_enabled = config.get("AllowMarketPurchase", "0") == "1"
        purchase_text = "黑市点券购买已启用（仅点券、无铜钱）；" if purchase_enabled else "黑市购买尚未启用；"
        warning = ("自动识别当前账号；失败后再次点击可续接。" if self.current_account else
                   "自动识别在线账号并依次运行；" + purchase_text + "缺模板、身份不明、掉线、付费框或未决动作只进入 pending。")
        self.warning_label.configure(text=warning)
        names = hs.parse_csv(config.get("TabAccountNames", ""))
        tab_xs = hs.parse_int_csv(config.get("TabXs", ""))
        today = date.today().isoformat()
        global_state = read_record(hs.STATE_DIR / f"{today}.json") or {}
        teams = global_state.get("teams", {})
        cycle = display_market_cycle(config, global_state)
        if global_state.get("all_day_completed_at") or (
                cycle != "PRE08" and _cycle_done(global_state.get("all_day_cycles"), cycle)):
            all_day_status = "done"
        else:
            all_day_status = "waiting" if cycle == "PRE08" else "pending"

        # A later non-market entry can replace the detail without resolving a pending batch.
        recent, day_pending = {}, set()
        for row in global_state.get("pending", []):
            if not isinstance(row, dict) or row.get("status") in ("resolved", "cleared"):
                continue
            name = row.get("scope")
            if not isinstance(name, str):
                continue
            recent[name] = row.get("detail", "")
            module = str(row.get("module", ""))
            if module.startswith("all_day_") and (cycle == "PRE08" or module == f"all_day_{cycle}"):
                day_pending.add(name)
        self.tree.heading("market", text=f"黑市[{_label_cycle(cycle)}]")
        rows = {}
        for index, name in enumerate(names):
            slug = hs.slug(name)
            state = read_record(hs.STATE_DIR / today / f"{slug}.json") or {}
            modules = state.get("modules", {})
            module_values = []
            for key in MODULE_COLUMNS[:-1]:
                if key in ('team1', 'team2'):
                    team = teams.get(key[-1], {}) if isinstance(teams, dict) else {}
                    status = team.get("status") if team.get("leader") == name else None
                    module_values.append("完成" if status == "dissolved_after_activities" else
                                         "其余完成" if status == "deferred_activities" else "—")
                elif key == 'market' and cycle == "PRE08":
                    module_values.append("等待中")
                else:
                    module = f"market_{cycle}" if key == 'market' else key
                    module_values.append(_label_status(modules.get(module, {}).get("status", "new")))
            account_all_day_pending = name in day_pending
            module_values.append("待处理" if account_all_day_pending else _label_status(all_day_status))
            rows[str(index)] = (name, tab_xs[index] if index < len(tab_xs) else "—", *module_values,
                                _translate_detail(recent.get(name))[:80], _latest_evidence(hs.EVIDENCE_DIR / today / slug))
        sync_rows(self.tree, rows)

    def on_close(self) -> None:
        if self.controller.busy:
            self.iconify()
            self._log_event("command_exit", detail="面板已最小化，任务继续运行")
            return
        self.destroy()


def main() -> int:
    app = HyolPanel()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
