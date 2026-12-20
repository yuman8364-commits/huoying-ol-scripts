from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import sys
import threading
import time
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time, timedelta
from io import BytesIO
from pathlib import Path
from typing import Callable, Iterable

from hyol_daily_common import mail_claim_key, pending_mail, pending_mail_action
from hyol_environment import configure_numeric_runtime
from hyol_performance import template_method
from hyol_app_paths import application_root, atomic_bytes, config_items
configure_numeric_runtime()
import numpy as np
from PIL import Image, ImageGrab
from hyol_diagnostics import Diagnostics, export_from_scheduler, mark_manual_pause, run_id
from hyol_recognition import Detection, OnnxDetector, fuse
from hyol_geometry import BrowserChrome, GameGeometry, REFERENCE_VIEW as VIEW
from hyol_survival_counts import GRADES as SURVIVAL_GRADES, grade_candidates, choose_grade
from hyol_combat_watchdog import BattleWatchdog
from hyol_arena_outcome import counted_wins, defeat_keys, legacy_win, pending_arena, tickets_empty, NOTICE_ONLY
from hyol_errors import SafetyError, PendingError, LeaseBlocked
from hyol_platform import Win32, VK_F12
from hyol_storage import JsonlLogger, StateStore, read_record, save_input_intent, save_ledger_row
from hyol_vision import (
    read_template_digits, edge_binary, edge_f1, best_edge_f1, rgb_region, content_loaded,
    identity_text_mask, mask_f1, pack_mask, packed_f1, wanted_task_list_is_empty, image_hash,
    _fast_fft_length, TemplateSpectra, ncc_map, ncc, TemplateStore,
    IDENTITY_SERVER_WIDTH, IDENTITY_TEXT_THRESHOLD, IDENTITY_TEXT_SATURATION,
)


# Folder installations retain their existing paths. The single-file edition
# keeps editable data in its own per-user directory, outside temporary extraction.
ROOT = application_root()
ASSETS = ROOT / "assets"
LOGS = ROOT / "logs"
STATE_DIR = ROOT / "state"
EVIDENCE_DIR = LOGS / "scheduler_evidence"
CONFIG_PATH = ROOT / "HYOL_Daily.ini"

EXPECTED_WINDOW = (0, 0, 1920, 1032)
TARGET_CARD_CLOSE_ROI = (695, 80, 760, 145)
TARGET_CARD_ACTIONS_ROI = (520, 145, 590, 200)
MARKET_NOTICE_ROI = (1550, 600, 1919, 950)
# Opaque anchors and offsets within the translucent or animated toolbar art.
TOOLBAR_CORES = {
    'ranking_toolbar.bmp': ('ranking_toolbar_core_20261109.bmp', 6, 6),
    'grocery_toolbar.bmp': ('grocery_toolbar_label_core_20261109.bmp', 6, 48),
}
# The black-market NPC can render beside the minimap at the right edge of the
# game viewport.  Keep the lower bound above the notification card, but do not
# cut off the edge label: doing so makes the market command appear to do
# nothing when the map is already in South Konoha.
MARKET_NPC_ROI = (200, 100, 1919, 600)
BATTLE_AUTO_ROI = (1120, 820, 1320, 980)
# A live team battle can remain on the shared leader tab after the activity
# catalogue has already closed.  This is the fixed-client blue ``开战(2)``
# control captured from the Team2 battle evidence.  Keep its ROI narrow and
# require the enrolled button image; a generic center click is unsafe here.
TEAM_BATTLE_START_TEMPLATE = "team_battle_start_current.bmp"
TEAM_BATTLE_START_ROI = (800, 540, 1100, 700)
TEAM_PAGE_ROI = (250, 80, 1720, 950)
TEAM_BATTLE_RESULT_ROI = (650, 400, 1250, 850)
TEAM_REWARD_RESULT_TEMPLATE = "team_reward_result_confirm.bmp"
TEAM_REWARD_RESULT_ROI = TEAM_BATTLE_RESULT_ROI
# Reward counters are the authoritative completion gates for the two repeated
# cooperative activities.  A successful return from one battle is only an
# attempt completion; the activity is complete exclusively when the matching
# counter is positively read as zero.
GROUP_INSTANCE_DAILY_REWARD_ROI = (735, 775, 790, 810)
GROUP_INSTANCE_DAILY_REWARD_MAX = 5
STRONG_APPROACH_WEEKLY_REWARD_ROI = (900, 805, 950, 850)
STRONG_APPROACH_WEEKLY_REWARD_MAX = 7
TEAM_MEMBER_AUTO_WAIT_SECONDS = 12.0
ARENA_VICTORY_ROI = (800, 300, 1120, 600)
ARENA_LOADING_ROI = (750, 380, 1200, 500)
# The daily arena target is deliberately small: one positively confirmed
# victory is enough.  The two left-side daily claim controls are separate from
# that target and must each be positively observed before the module is done.
ARENA_REQUIRED_WINS = 1
ARENA_DAILY_REWARD_CLAIMS = 2
ARENA_MAX_ATTEMPTS = 10
ARENA_MAX_BATTLES_PER_RUN = 3
ARENA_MAX_REQUESTED_WINS = 99
ARENA_POLL_INTERVAL_SECONDS = 2.0
ARENA_OPENING_POLL_SECONDS = 0.2
ARENA_MATCHING_POLL_SECONDS = 0.4
ARENA_ACTIVE_POLL_SECONDS = 1.0
ARENA_SETTLEMENT_POLL_SECONDS = 0.2
ARENA_SLOT_PENDING_LIMIT = 3
SURVIVAL_SLOT_PENDING_LIMIT = 6
ARENA_STALE_PENDING_SECONDS = 900
IDENTITY_ROI = (105, 72, 250, 104)
# Hash and decode a single snapshot, even after an in-place same-size rewrite.
_IDENTITY_REFERENCE_CACHE = {}


def _enrolled_masks(path):
    digest, raw = TemplateStore._snapshot(path)
    cached = _IDENTITY_REFERENCE_CACHE.get(digest)
    if cached is None:
        with Image.open(BytesIO(raw)) as image:
            mask = identity_text_mask(image.crop(
                (0, 0, IDENTITY_ROI[2] - IDENTITY_ROI[0], IDENTITY_ROI[3] - IDENTITY_ROI[1])))
        if len(_IDENTITY_REFERENCE_CACHE) >= 64:
            _IDENTITY_REFERENCE_CACHE.clear()
        mask.setflags(write=False)
        cached = mask, pack_mask(mask), pack_mask(mask[:, :IDENTITY_SERVER_WIDTH])
        _IDENTITY_REFERENCE_CACHE[digest] = cached
    return cached


def _identity_reference_mask(path):
    return _enrolled_masks(path)[0]


POWER_ROI = (92, 112, 315, 153)

# The online-gift page renders three independent claim cards.  The old
# implementation searched one large ROI for every card; after the first click
# the grey "已领取" button matched that same ROI for card 2 and card 3, so a
# one-claim run was incorrectly recorded as complete.  Keep each card in its
# own bounded ROI so a positive match cannot be borrowed from a neighbouring
# card.  These coordinates are relative to the fixed 1920x1032 game client.
WELFARE_CLAIM_ROIS = (
    (730, 680, 880, 760),
    (925, 680, 1080, 760),
    (1120, 680, 1280, 760),
)

# The member list in the fixed 1920×1032 team room is a 500×370 panel.  Its
# origin is stable in the enrolled screenshots, but Flash can repaint a few
# pixels around the panel; the enrollment matcher searches a small bounded
# neighbourhood before saving a new exact-member asset.
TEAM_ROOM_MEMBER_SIZE = (500, 370)
TEAM_ROOM_MEMBER_ORIGIN = (700, 380)
TEAM_ROOM_MEMBER_ROW_HEIGHTS = (123, 123, 124)
RESCUE_OPEN_FROM = clock_time(18, 0)
RESCUE_OPEN_UNTIL = clock_time(22, 30)
RESCUE_OPEN_WEEKDAYS = frozenset((3, 4, 6))  # 周四、周五、周日


def rescue_activity_open_now(current: datetime | None = None) -> bool:
    """Return whether the live rescue activity is scheduled to be open."""
    current = current or datetime.now()
    return current.weekday() in RESCUE_OPEN_WEEKDAYS and RESCUE_OPEN_FROM <= current.time() <= RESCUE_OPEN_UNTIL


class TargetPreconditionChanged(SafetyError):
    """A freshly captured target no longer satisfies its observed precondition."""


class BattleStalled(PendingError):
    """Treat an unchanged step as offline for this run, preserving its result."""
    def __init__(self, detail, account=None, evidence=''):
        self.account, self.evidence = account, str(evidence)
        super().__init__(detail)


def check_battle_watchdog(scheduler, watchdog, account, frame, label, *, mode, now=None):
    if (isinstance(frame, Image.Image) and hasattr(scheduler, 'offline_dialog_visible')
            and scheduler.offline_dialog_visible(frame) is True):
        evidence = scheduler.save_raw_evidence(frame, account, 'offline_prompt', 'pending')
        scheduler.event('account_offline', account, reason='offline_prompt', evidence=str(evidence),
                        detail='已掉线：提示确认')
        raise AccountOffline(account, str(evidence))
    watchdog.mode = mode
    focus = getattr(scheduler, '_tab_focus_generation', 0)
    backgrounded = (getattr(watchdog, '_tab_focus_generation', focus) != focus
                    or getattr(watchdog, '_task_observation_suspended', False))
    watchdog._task_observation_suspended = False
    watchdog._tab_focus_generation = focus
    observation = watchdog.observe(frame, time.monotonic() if now is None else now,
                                   backgrounded=backgrounded)
    if observation is None:
        return
    evidence = scheduler.save_raw_evidence(frame, account, label + '_stalled', 'pending')
    detail = (f"页面连续30秒无变化；本环节已等待{observation['elapsed_seconds']:.0f}秒，"
              f"画面无变化{observation['unchanged_seconds']:.0f}秒。已中止等待并保留原场未决，"
              f"不会自动重开或计胜；画面={evidence}")
    scheduler.event('combat_watchdog_timeout', account, mode=mode, battle=label,
                    evidence=str(evidence), detail=detail, **observation)
    unavailable = getattr(scheduler, '_stalled_accounts', None)
    if not isinstance(unavailable, dict):
        scheduler._stalled_accounts = unavailable = {}
    unavailable[account.name] = detail
    raise BattleStalled(detail, account, evidence)


class AccountOffline(PendingError):
    """A positive disconnect dialog ends this account's slot, preserving its actions."""
    def __init__(self, account, evidence=''):
        self.account = account
        self.evidence = evidence
        super().__init__('检测到中央你已掉线窗口，本轮跳过该账号，断点已保留')


class WelfareNotReady(PendingError):
    """Online reward time has not elapsed; this is an expected pending state."""
    pass


class MailBackpackFull(PendingError):
    """A verified ordinary-capacity notice leaves attachments pending."""


class ForegroundRuntimeLease:
    """Serialize every scheduler process that can click the shared window."""

    NAME = "Local\\HYOL_ForegroundScheduler"
    WAIT_OBJECT_0 = 0x00000000
    WAIT_ABANDONED_0 = 0x00000080
    WAIT_TIMEOUT = 0x00000102

    def __init__(self) -> None:
        self.handle = None
        self.acquired = False

    def acquire(self) -> bool:
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.ReleaseMutex.argtypes = kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.ReleaseMutex.restype = ctypes.c_int
        kernel32.CloseHandle.restype = ctypes.c_int
        self.handle = kernel32.CreateMutexW(None, False, self.NAME)
        if not self.handle:
            raise OSError("CreateMutexW failed")
        try:
            result = int(kernel32.WaitForSingleObject(self.handle, 0))
            self.acquired = result in (self.WAIT_OBJECT_0, self.WAIT_ABANDONED_0)
            if not self.acquired and result != self.WAIT_TIMEOUT:
                raise OSError(f"WaitForSingleObject failed: {result}")
            return self.acquired
        finally:
            # Some callers return immediately when another worker owns the mutex.
            if not self.acquired:
                self.release()

    def release(self) -> None:
        if not self.handle:
            return
        kernel32 = ctypes.windll.kernel32
        if self.acquired:
            kernel32.ReleaseMutex(self.handle)
        kernel32.CloseHandle(self.handle)
        self.handle = None
        self.acquired = False


COMMAND_KINDS = (
    "recognize",
    "mail",
    "welfare",
    "arena",
    "survival",
    "team1",
    "team2",
    "market",
    "managed",
    "all_day",
    "full",
)


@dataclass(frozen=True)
class SchedulerCommand:
    kind: str
    readonly_preflight: bool = False
    arena_victory_target: int = ARENA_REQUIRED_WINS
    group_instance_count: int | None = None
    strong_approach_count: int | None = None
    current_account: str | None = None
    current_tab_x: int | None = None
    arena_additional_victories: bool = False
    generic_current_window: bool = False

    def __post_init__(self) -> None:
        if self.kind not in COMMAND_KINDS:
            raise ValueError(f"unknown scheduler command: {self.kind}")
        if any(type(flag) is not bool for flag in (self.readonly_preflight, self.arena_additional_victories, self.generic_current_window)):
            raise ValueError("scheduler flags must be boolean")
        if (self.current_account is None) != (self.current_tab_x is None):
            raise ValueError("current_account and current_tab_x must be supplied together")
        if self.current_account is not None and (self.kind != "arena" or type(self.current_tab_x) is not int
                                                 or not 50 <= self.current_tab_x <= 1800):
            raise ValueError("current-account testing supports arena and a valid visible tab position only")
        if self.arena_additional_victories and self.kind != "arena":
            raise ValueError("additional victories require arena")
        if self.generic_current_window and (self.kind != "arena" or self.current_account is not None):
            raise ValueError("generic current-window mode supports arena without a configured account only")
        if type(self.arena_victory_target) is not int or not 1 <= self.arena_victory_target <= ARENA_MAX_REQUESTED_WINS:
            raise ValueError(f"arena_victory_target must be 1..{ARENA_MAX_REQUESTED_WINS}")
        for name, value, maximum in (
            ("group_instance_count", self.group_instance_count, GROUP_INSTANCE_DAILY_REWARD_MAX),
            ("strong_approach_count", self.strong_approach_count, STRONG_APPROACH_WEEKLY_REWARD_MAX),
        ):
            if value is not None and (type(value) is not int or not 0 <= value <= maximum):
                raise ValueError(f"{name} must be 0..{maximum} or None")

    @property
    def team_index(self) -> int | None:
        return {"team1": 1, "team2": 2}.get(self.kind)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def slug(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]
    return f"account_{digest}"


def read_config(path: Path) -> dict[str, str]:
    return {key: value for _, key, value in config_items(path)} if path.exists() else {}


def parse_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def parse_int_csv(value: str) -> list[int]:
    return [int(item.strip()) for item in value.split(",") if item.strip()]


def choose_leader(members: Iterable[str], powers: dict[str, int]) -> str:
    ordered = list(members)
    if not ordered or any(name not in powers for name in ordered):
        raise ValueError("leader selection requires a power for every team member")
    return max(ordered, key=powers.__getitem__)


def pending_if(blocked, reason: str) -> None:
    """Preserve the current action when its safety or receipt check blocks progress."""
    if blocked:
        raise PendingError(reason)


def require_observation(confirmed, missing: str) -> None:
    """Keep an unconfirmed transition pending, without issuing another action."""
    if not confirmed:
        raise PendingError(missing)


OFFLINE_DIALOGS = ('offline_login_prompt.bmp', 'offline_login_prompt_current.bmp',
                   'offline_login_text_current.bmp', 'offline_health_login_prompt_current.bmp')
QUICK_LOGIN = ('qq_quick_login_title.bmp', 'qq_quick_login_scope.bmp')
BATTLE_AUTO_PROBES = (
    ("battle_auto_off.bmp", BATTLE_AUTO_ROI),
    ("battle_auto_on.bmp", BATTLE_AUTO_ROI),
    ("battle_auto_on_current.bmp", BATTLE_AUTO_ROI),
    ("battle_auto_on_current_core.bmp", BATTLE_AUTO_ROI),
)


ARENA_ASSETS = (
    "arena_toolbar_core.bmp", "arena_ready_anchor.bmp", "arena_ranked_button_current.bmp", "arena_casual_button_current.bmp",
    "arena_battle_button_current.bmp",
    *[f'arena_tokens_remaining_{count}.bmp' for count in range(4)],
    "arena_condition_unmet.bmp", "arena_reward_claim.bmp", "arena_matching_anchor.bmp", "arena_result_confirm.bmp",
)
AUTO_ASSETS = tuple(name for name, _ in BATTLE_AUTO_PROBES)


def _standard_store(store):
    return type(store) is TemplateStore and getattr(store.match, '__func__', None) is _NATIVE_STORE_MATCH


def _plain_matcher(s):
    return (getattr(getattr(s, 'detector', None), 'session', None) is None
            and Scheduler.template is _NATIVE_TEMPLATE
            and template_method(s.template) in (_NATIVE_TEMPLATE, _NATIVE_ALTERNATE)
            and getattr(s._match_template, '__func__', None) is _NATIVE_MATCH
            and _standard_store(getattr(s, 'templates', None)))


def plain_templates(s, frame):
    """Only ordinary bitmap decisions can use a score-free negative test."""
    return frame is not None and not getattr(frame, '_hyol_chrome_only', False) and _plain_matcher(s)


def login_prompt(s, frame):
    """The legacy central gate covers exactly three skins at the original cutoff."""
    roi = (780, 450, 1140, 660)
    if not plain_templates(s, frame):
        return visible(s, "offline_login_prompt.bmp", roi, frame, threshold=.98)
    present = s.templates.presence(frame, roi)
    return any(present(ASSETS / name, .98) for name in OFFLINE_DIALOGS[:3])


def visible(s, name, roi, frame=..., threshold=...):
    """With no frame, preserve independent captures for the main and alternate skins."""
    fresh = frame is ...
    if plain_templates(s, frame):
        return s._visible_template(name, roi, None if fresh else frame, None if threshold is ... else threshold)
    if fresh:
        return (s.template(name, roi) if threshold is ... else s.template(name, roi, threshold=threshold))[0]
    return (s.template(name, roi, frame) if threshold is ... or threshold is None else
            s.template(name, roi, frame, threshold=threshold))[0]


def locate_template(s, name, roi, frame, threshold):
    """Find coordinates. A miss carries no score, a hit always uses the full tie rules."""
    if isinstance(getattr(frame, '_hyol_observations', None), dict) and plain_templates(s, frame):
        return s._resolve_template(s._coordinate_template, name, roi, frame, threshold)
    return s.template(name, roi, frame, threshold=threshold)


def any_visible(s, frame, probes, threshold=None):
    return any(visible(s, name, roi, frame, threshold) for name, roi in probes)


def require_click(scheduler, account, name, roi, dx, dy, label, anchors, *, missing, **checks):
    """A missing required control pauses the task. Preserve the normal click guard."""
    if not scheduler.click_template(account, name, roi, dx, dy, label, anchors, **checks):
        raise PendingError(missing)


def require_dismissal(scheduler, account, name, roi, dx, dy, label, anchors, *, missing, stuck, seconds=5, **checks):
    """Wait for the clicked control to disappear from the same region before the caller can commit."""
    require_click(scheduler, account, name, roi, dx, dy, label, anchors, missing=missing, **checks)
    # Keep the clicked control's threshold. Anchor thresholds apply only to the click.
    if 'threshold' in checks:
        gone = scheduler.wait_absent(name, roi, seconds, threshold=checks['threshold'])
    else:
        gone = scheduler.wait_absent(name, roi, seconds)
    require_observation(gone, stuck)


def checkpoint_bytes(value: object) -> bytes:
    """Use the native encoder for frequent writes and byte-for-byte comparisons."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')


def atomic_json(path: Path, value: object) -> None:
    atomic_bytes(path, checkpoint_bytes(value), durable=True)


@dataclass(frozen=True)
class Account:
    index: int
    name: str
    tab_x: int

    @property
    def account_id(self) -> str:
        return self.name if re.fullmatch(r'account_[0-9a-f]{32}', self.name) else slug(self.name)

    @property
    def identity_path(self) -> Path:
        return ASSETS / "accounts" / f"{slug(self.name)}_identity.bmp"


def _bind_verified_account(s, account: Account, tab_x: int, scores, **details) -> Account:
    """Publish a single verified binding without clicking the tab."""
    name = account.name
    bound = Account(account.index, name, tab_x)
    s.accounts = [bound if item.name == name else item for item in s.accounts]
    s.by_name[name] = bound
    s.current_account_only = name
    s.joint_identity_bound = {name}
    s.active = bound
    s.event("single_account_test_bound", bound, scores=scores, tab_clicks=0, **details)
    return bound


def preserve_unknown_tab_assignments(
    rebound: list[Account], unknown_positions: set[int],
    previous_by_x: dict[int, Account], expected_names: set[str],
) -> list[Account]:
    """Keep obscured accounts at their last verified positions or fail closed."""
    result = list(rebound)
    result.extend(previous_by_x[tab_x] for tab_x in sorted(unknown_positions))
    names = [account.name for account in result]
    if len(names) != len(set(names)) or set(names) != expected_names:
        raise PendingError("unknown tabs conflict with last verified identity map")
    return result


@dataclass(frozen=True)
class Team:
    index: int
    # Existing configured teams contain three accounts.  Bond gameplay uses a
    # two-account team, so the runtime must not encode a three-member invariant
    # into the shared invitation/reconciliation code.
    members: tuple[str, ...]

    @property
    def member_count(self) -> int:
        return len(self.members)

    @property
    def member_label(self) -> str:
        return f"{self.member_count}人队伍"


@dataclass(frozen=True)
class TeamActivitySpec:
    """Describe one leader-driven team activity.

    Existing team-instance and wanted flows have activity-specific pages and
    are kept behind their tested runners.  The remaining activities use the
    same generic entry/free/difficulty/start/result/return contract as the
    disabled Q candidate.  Keeping the contract in data makes the team gate
    and the offline simulator cover every activity without duplicating the
    safety rules in five separate implementations.
    """

    key: str
    label: str
    runner: str
    prefix: str = ""
    entry_templates: tuple[str, ...] = ()
    page_anchor: str = ""
    highest_unlocked: str | None = None
    free_template: str | None = None
    start_template: str | None = None
    reward_pending: str | None = None
    result_confirm: str | None = None
    return_anchor: str | None = None
    close_template: str | None = None
    leader_start_template: str | None = None
    closed_template: str | None = None
    no_reward_template: str | None = None
    entry_navigation: str | None = None
    participate_template: str | None = None
    required_member_count: int | None = None
    reward_only: bool = False
    direct_start: bool = False
    reward_counter_prefix: str | None = None
    reward_counter_roi: tuple[int, int, int, int] | None = None
    reward_counter_max: int = 0
    require_all_member_auto: bool = False
    require_reward_confirmation: bool = False


def _generic_activity(key, label, *, direct_start=False, **options):
    return TeamActivitySpec(
        key, label, "generic", prefix=key, entry_templates=(f"{key}_entry.bmp",),
        page_anchor=f"{key}_anchor.bmp", highest_unlocked=f"{key}_highest_unlocked.bmp",
        closed_template=f"{key}_closed.bmp", free_template="team_activity_free.bmp",
        start_template="team_activity_start.bmp", leader_start_template="team_leader_final_start.bmp",
        result_confirm="team_result_confirm.bmp", return_anchor="team_return_anchor.bmp",
        close_template="team_activity_close.bmp" if direct_start else "limited_activity_close.bmp",
        direct_start=direct_start, entry_navigation=None if direct_start else "daily_limited",
        **options,
    )


# The leader is the only account whose catalogue, reward count, and result are
# used for activity completion. Repeated cooperative battles additionally
# switch every member tab solely to verify the visible ``取消`` auto state.
# New generic assets are intentionally named
# here without fabricating BMPs; until they are captured from the live client,
# the preflight gate keeps the activity in pending and makes no content click.
TEAM_ACTIVITY_SPECS = (
    TeamActivitySpec(
        "wanted",
        "组队通缉",
        "wanted",
        entry_templates=("daily_practice_toolbar.bmp", "daily_wanted_row.bmp", "daily_participate.bmp"),
        page_anchor="wanted_team_anchor.bmp",
    ),
    TeamActivitySpec(
        "group_instance",
        "组队副本",
        "group_instance",
        entry_templates=("team_instance_left_entry.bmp", "team_instance_participate.bmp", "team_instance_close.bmp", "team_instance_hard_card.bmp"),
        page_anchor="team_instance_close.bmp",
        reward_counter_prefix="group_instance_reward_digit_",
        reward_counter_roi=GROUP_INSTANCE_DAILY_REWARD_ROI,
        reward_counter_max=GROUP_INSTANCE_DAILY_REWARD_MAX,
        require_all_member_auto=True,
    ),
    _generic_activity(
        "strong_approach", "强者挑战", direct_start=True,
        reward_counter_prefix="strong_approach_reward_digit_",
        reward_counter_roi=STRONG_APPROACH_WEEKLY_REWARD_ROI,
        reward_counter_max=STRONG_APPROACH_WEEKLY_REWARD_MAX,
        require_all_member_auto=True,
    ),
    _generic_activity("rescue_jinchuriki", "营救人柱力", participate_template="daily_participate.bmp"),
    _generic_activity(
        "team_pvp", "组队竞技", reward_pending="team_pvp_reward_pending.bmp",
        no_reward_template="daily_participate.bmp", required_member_count=2, reward_only=True,
    ),
)
TEAM_ACTIVITY_BY_KEY = {spec.key: spec for spec in TEAM_ACTIVITY_SPECS}


@dataclass
class CombatSlot:
    """Cooperative state for one account's in-flight combat page.

    The desktop has one shared foreground window, so this is intentionally a
    round-robin state machine rather than a thread per account.  A slot may be
    in a battle while another slot is being started; every tab switch still
    passes through a positive page/identity gate.
    """

    account: Account
    mode: str
    next_index: int = 1
    running: bool = False
    complete: bool = False
    unavailable: bool = False
    result_index: int = 0
    victory_confirmed: bool = False
    defeat_confirmed: bool = False
    progress_hash: str = ""
    progress_phase: str = ""
    progress_changed_at: float = 0.0
    queue_started_at: float | None = None
    battle_watchdog: BattleWatchdog | None = None
    battle_watchdog_index: int = 0
    next_poll_at: float = 0.0
    pending_checks: int = 0
    start_confirmed: bool = False
    start_requested_at: float | None = None
    needs_prepare: bool = False
    poll_phase: str = 'opening'
    observation_frame: Image.Image | None = field(default=None, repr=False, compare=False)


def pending_survival(actions):
    """An unresolved older start or settlement still owns the original battle."""
    # A reused origin can have disagreeing statuses in two ledgers. Do not
    # deduplicate by token before deciding whether it is safe to reset.
    return any(not isinstance(row, dict) or row.get('status') == 'pending' or row.get('checkpoint_conflict')
               for key, row in actions.items() if key.startswith(('survival_battle_step_', 'survival_result_confirm_')))


def _market_number(value):
    """Legacy quotes may use decimal strings. Never truncate fractions or treat a flag as a count."""
    if type(value) in (int, str) and re.fullmatch('[0-9]+', str(value)):
        return int(value)
    raise ValueError('invalid nonnegative market number')


def survival_reward_verified(row):
    return (isinstance(row, dict) and row.get('claimed') is True and bool(row.get('evidence'))
            and row.get('origin') in ('actual', 'preexisting', 'reconciled'))


def archive_survival_round(s, account, event, reason=None):
    """Archive the first round durably before reusing its action names."""
    from copy import deepcopy
    ledger = s.state.accounts[account.name]
    actions = {k:v for k,v in ledger.get('actions', {}).items() if k.startswith('survival_')}
    pending_if(pending_survival(actions), '生存首轮仍有未决战斗，禁止覆盖为第二轮')
    archives = ledger.setdefault('survival_round_archives', {})
    key, label = 'inline_run_1', 'survival_first_run_archived'
    if reason is not None:
        reset = s.state.action_record(account.name, 'survival_reset')
        key = reset.get('operation_id', 'second_round') if isinstance(reset, dict) else 'second_round'
        label = 'multi_solo_survival_first_run_archived'
    if key not in archives:
        row = dict(archived_at=now_iso(), actions=deepcopy(actions))
        if reason is not None:
            row['reason'] = reason
        save_ledger_row(archives, key, row, s.state.save_account, account.name)
    event(label, account, actions=actions)
    start_second_survival_round(s, account, reason)


def start_second_survival_round(s, account, reason=None):
    """Reset only the local action keys after the verified first round is archived."""
    from hyol_storage import save_local_transition
    inline = reason is None
    changes = []
    for step in range(1, s._combat_limit("survival") + 1):
        action = s._combat_action_name("survival", step)
        for key in (action, f"{action}_start", f"survival_select_step_{step}", f"survival_result_confirm_{step}"):
            changes.append((key, 'new', "首轮完成并重置，开始第二轮" if inline else reason))
    for key in ("survival_claim_rewards", "survival_claim_yes", "survival_reward_result_confirm"):
        changes.append((key, 'new', "首轮奖励已领取，第二轮可再次领取" if inline else reason))
    changes.append(("survival_second_run_started", "done", "首轮满分领奖后已确认重置" if inline else reason))
    if inline:
        changes.append(("survival_route_c_first", "new", "重置后第二轮从0/220开始"))
    save_local_transition(s.state, account.name, changes)


def _arena_attempts(actions, stop=None):
    """Index only issued rounds. A malformed pending number cannot be treated as a fresh start."""
    attempts = {}
    prefix = 'arena_casual_battle_'
    if stop:
        stop()
    for key, row in actions.items():
        if stop:
            stop()
        if not isinstance(key, str) or not key.startswith(prefix):
            continue
        suffix = key[len(prefix):]
        status = row.get('status') if isinstance(row, dict) else None
        if not suffix.isascii() or not suffix.isdigit() or suffix[0] == '0' or len(suffix) > 10:
            pending_if(status == 'pending', '原竞技场未决场次编号无效，保留原场并禁止新开')
            continue
        attempts[int(suffix)] = status
    return attempts


def arena_poll_interval(slot: CombatSlot) -> float:
    """Pace successful observations; unresolved safety checks keep their backoff."""
    return {'opening': ARENA_OPENING_POLL_SECONDS,
            'matching': ARENA_MATCHING_POLL_SECONDS,
            'loading': ARENA_OPENING_POLL_SECONDS,
            'active': ARENA_ACTIVE_POLL_SECONDS,
            'settlement': ARENA_SETTLEMENT_POLL_SECONDS}.get(
                slot.poll_phase, ARENA_POLL_INTERVAL_SECONDS)


def check_combat_slot_watchdog(scheduler, slot, frame, *, now=None, sampling_phase=None):
    watchdog = getattr(slot, 'battle_watchdog', None)
    if watchdog is None or getattr(slot, 'battle_watchdog_index', 0) != slot.next_index:
        watchdog = BattleWatchdog.from_config(getattr(scheduler, 'config', {}), started_at=now)
        slot.battle_watchdog = watchdog
        slot.battle_watchdog_index = slot.next_index
    if sampling_phase is not None and watchdog.sampling_phase != sampling_phase:
        watchdog.sampling_phase = sampling_phase
        # All arena samples have the same shape. A phase label alone must
        # never reset the clock; the newly sampled pixels must actually change.
    check_battle_watchdog(scheduler, watchdog, slot.account, frame,
                         f'{slot.mode}_battle_{slot.next_index}', mode=slot.mode, now=now)


GUARD_ANCHOR_ROIS = {
    'anniversary_title_20261105.bmp': (880,210,1180,310),
    'anniversary_catalogue_title_20261105.bmp': (880,210,1180,310),
    'anniversary_shell_20261105.bmp': (540,270,620,330),
    'arena_ready_anchor.bmp': (851,199,1451,449),
    'arena_result_confirm.bmp': (651,449,1151,829),
    'arena_ranked_button_current.bmp': (521,719,851,919),
    'arena_casual_button_current.bmp': (760,719,1050,919),
    'ranking_page.bmp': (790,95,1080,195),
    'ranking_counter_label.bmp': (1470,153,1586,184),
    'ranking_result_confirm.bmp': (860,640,1060,710),
    'daily_practice_anchor.bmp': (951,119,1501,369),
    'survival_anchor.bmp': (201,69,601,419),
    'team_room_close.bmp': (1150,200,1450,350),
}


class Scheduler:
    def release_resources(self):
        """Release disposable recognition buffers, without touching ledgers."""
        if not getattr(self, 'run_context', None):
            shutdown = getattr(self, '_f12_monitor_shutdown', None)
            if shutdown is not None:
                shutdown.set()
        self._last_frame = None
        templates = getattr(self, 'templates', None)
        if templates is not None:
            templates.clear()
        detector = getattr(self, 'detector', None)
        if detector is not None:
            detector.cached_frame = None
            detector.cached_predictions = []
            detector.session = None
        # 20261106 ZCode: persistent JSONL handles must not outlive the run on
        # Windows — an open handle blocks temp-dir cleanup and log rotation.
        # Any event logged after this point simply reopens its handle.
        log = getattr(self, 'log', None)
        if log is not None and hasattr(log, 'close'):
            log.close()
        for account_log in getattr(self, 'account_logs', {}).values():
            if hasattr(account_log, 'close'):
                account_log.close()

    def __init__(
        self,
        config: dict[str, str],
        stage: str,
        enroll: bool,
        no_content_clicks: bool,
        event_sink: Callable[[dict[str, object]], None] | None = None,
    ):
        self.config = config
        self.training_cooperative_enabled = True
        self.arena_calendar_policy_enabled = True
        self.account_mode = config.get("AccountMode", "tab6").strip().lower()
        self.automatic_accounts = self.account_mode == 'dynamic' or config.get('AccountDiscovery') == 'automatic'
        self.portable_accounts = self.automatic_accounts and config.get('PortableAccounts', '1') == '1'
        names = parse_csv(config.get("TabAccountNames", ""))
        tab_xs = parse_int_csv(config.get("TabXs", "180,310,445,590,730,860"))
        if self.account_mode == 'dynamic':
            names = [f'当前窗口标签{i}' for i in range(1,7)]
            tab_xs = [100+100*i for i in range(6)]
        if self.account_mode == "current":
            if not tab_xs or any(not 50 <= x <= 1800 for x in tab_xs):
                raise ValueError("current-window mode requires one or more valid TabXs")
            names = ["当前窗口"]
            self.accounts = [Account(1, names[0], sorted(set(tab_xs))[0])]
        else:
            if stage == "multi_solo":
                if not names or len(names) != len(tab_xs) or len(set(names)) != len(names) or len(set(tab_xs)) != len(tab_xs):
                    raise ValueError("multi_solo requires unique TabAccountNames and TabXs with equal counts")
            elif len(names) != 6 or len(tab_xs) != 6:
                raise ValueError("TabAccountNames and TabXs must each contain exactly six values")
            self.accounts = [Account(i + 1, name, tab_xs[i]) for i, name in enumerate(names)]
        self.by_name = {account.name: account for account in self.accounts}
        # Availability filters may remove an offline slot. Its enrolled role
        # remains a competing identity; removing that competitor can turn a
        # similar server prefix into a false positive on an online account.
        self.identity_candidates = tuple(
            Account(i + 1, name, 0)
            for i, name in enumerate(parse_csv(config.get("TabAccountNames", "")))
        ) or tuple(self.accounts)
        self.teams = [] if self.account_mode in ("current", "dynamic") else [
            Team(1, tuple(parse_csv(config.get("Team1", "")))),
            Team(2, tuple(parse_csv(config.get("Team2", "")))),
        ]
        if self.account_mode not in ("current", "dynamic") and stage != "multi_solo":
            if any(
                team.member_count not in (2, 3)
                or len(set(team.members)) != len(team.members)
                or any(name not in self.by_name for name in team.members)
                for team in self.teams
            ):
                raise ValueError("Team1 and Team2 must each contain two or three unique configured account names")
        self.stage = stage
        self.enroll = enroll
        self.no_content_clicks = no_content_clicks
        self.auto_foreground = config.get("AutoForeground", "1") == "1"
        self.rescue_enabled = config.get("RescueJinchurikiEnabled", "1") == "1"
        self.allow_purchase = config.get("AllowMarketPurchase", "0") == "1"
        self.market_currency = config.get("MarketCurrency", "coupon_only")
        self.market_max_price = config.get("MarketMaxPrice", "none")
        self.market_direct_buy_verified = config.get("MarketDirectBuyVerified", "0") == "1"
        if self.allow_purchase:
            if not self.market_direct_buy_verified:
                raise SafetyError("market purchase requires MarketDirectBuyVerified=1")
            if self.market_currency != "coupon_only":
                raise SafetyError("Python market purchase supports coupon_only only")
            if self.market_max_price != "none":
                try:
                    if int(self.market_max_price) < 0:
                        raise ValueError
                except ValueError as exc:
                    raise SafetyError("MarketMaxPrice must be none or a non-negative integer") from exc
        self.threshold = float(config.get("TemplateThreshold", "0.90"))
        self.identity_threshold = float(config.get("IdentityThreshold", "0.82"))
        self.identity_margin = float(config.get("IdentityMargin", "0.08"))
        self.identity_assignment_threshold = float(config.get("IdentityAssignmentThreshold", "0.80"))
        self.identity_assignment_margin = float(config.get("IdentityAssignmentMargin", "0.03"))
        self.templates = TemplateStore(self.threshold, backend=config.get('TemplateBackend', 'opencv'))
        from hyol_accounts import state_directory
        from hyol_run_context import current_run
        self.run_context = current_run()
        self.identity_directory = (self.run_context.identity_directory if self.run_context
                                   else state_directory(config, ROOT))
        self.shared_state_directory = self.run_context.directory if self.run_context else self.identity_directory
        self.state = StateStore(names, directory=self.shared_state_directory, restore_history=self.run_context is None)
        from hyol_checkpoints import register_identity_materials
        register_identity_materials(self)
        run_name = self.run_context.identifier if self.run_context else run_id()
        self.diagnostics = Diagnostics(ROOT, run_name)
        # In shadow mode, model inference is diagnostic only and cannot authorize
        # a click. Keep it opt-in for regular production runs.
        self.detector = OnnxDetector(
            ROOT / "models" / "detector.json",
            allow_shadow=config.get("EnableShadowDetection", "0") == "1",
        )
        self.last_detection = None
        self.log = JsonlLogger(LOGS / f"HYOL_Scheduler_{run_name}.jsonl")
        self.account_logs = {name: JsonlLogger(LOGS / "accounts" / f"{slug(name)}.jsonl") for name in names}
        self.stop = self.run_context.stop if self.run_context else threading.Event()
        self.hwnd = 0
        self.active: Account | None = None
        self.click_count = 0
        self.content_click_count = 0
        self._last_frame: Image.Image | None = None
        self.event_sink = event_sink
        self.pause_after_module = threading.Event()
        self.joint_identity_bound: set[str] = set()
        # None means no availability probe has run yet.  After a full rebind
        # this contains only online, healthy, positively identified accounts.
        self.available_account_names: set[str] | None = None
        self.current_account_only: str | None = None
        self.generic_current_tab_x: int | None = None
        self.command_kind: str | None = None
        self.command_started_at: str | None = None
        self.command_new_pending: list[dict[str, object]] = []
        self._full_market_cycle: str | None = None
        self.arena_victory_target = ARENA_REQUIRED_WINS
        self.arena_eligible_accounts: set[str] | None = None
        self.team_battle_targets: dict[str, int] | None = None
        self.selected_team_commands_done: set[int] = set()
        # Only invitations sent by this scheduler may be accepted by its team flow.
        self.expected_invitation_members: set[str] = set()

    def event(self, event: str, account: Account | None = None, **fields: object) -> None:
        payload = {"hwnd": self.hwnd, **fields}
        diagnostics = getattr(self, "diagnostics", None)
        if diagnostics is not None:
            payload["run_id"] = diagnostics.identifier
            diagnostics.observe(event, payload)
        if account is not None:
            payload["account"] = account.name
            payload["tab_index"] = account.index
            if re.fullmatch(r'account_[0-9a-f]{32}',account.name):
                refs = getattr(self,'_dynamic_identity_materials',{})
                payload['account_label'] = refs.get(account.name,{}).get('display_label',f'账号{account.index}')
            account_log = self.account_logs.get(account.name)
            if account_log is None:
                # Discovery observes anonymous tabs before they have a durable
                # identity. Logging those observations must not abort binding.
                account_log = JsonlLogger(LOGS / 'accounts' / (slug(account.name)+'.jsonl'))
                self.account_logs[account.name] = account_log
            account_log.write(event, **payload)
        self.log.write(event, **payload)
        if diagnostics is not None and (event in ("scheduler_stopped", "emergency_stop", "scheduler_paused") or fields.get("result") == 130):
            try:
                mark_manual_pause(ROOT, diagnostics.identifier, str(fields.get("detail") or fields.get("reason") or "manual stop"))
            except OSError as exc:
                payload["pause_record_error"] = str(exc)
        if diagnostics is not None and event in ("command_summary", "daily_summary", "bond_command_summary", "stage_pending"):
            if fields.get("result", 2) != 0:
                try:
                    report = export_from_scheduler(self, {"event": event, **payload})
                    payload["diagnostic_path"] = str(report) if report else "诊断文件写入失败"
                except Exception as exc:
                    payload["diagnostic_error"] = str(exc)
        if getattr(self.log, "last_error", ""):
            payload["log_warning"] = self.log.last_error
        if self.event_sink is not None:
            try:
                self.event_sink({"ts": now_iso(), "event": event, **payload})
            except Exception:
                # A display callback must never interrupt or alter game input.
                pass

    def request_pause_after_module(self) -> None:
        self.pause_after_module.set()
        self.event("pause_requested", mode="after_current_module")

    def check_pause_boundary(self) -> bool:
        if self.pause_after_module.is_set():
            self.event("scheduler_paused", mode="after_current_module")
            return True
        return False

    def command_summary(self, command: SchedulerCommand, status: str, result: int, detail: str = "") -> None:
        """Emit one authoritative completion record consumed by the panel."""
        pending = self.state.unresolved_pending_count(self.command_started_at or "")
        self.event(
            "command_summary",
            command=command.kind,
            status=status,
            result=result,
            pending=pending,
            clicks=self.click_count,
            content_clicks=self.content_click_count,
            detail=detail,
        )

    def start_f12_monitor(self) -> None:
        context = getattr(self, 'run_context', None)
        if context:
            if context.monitor_started:
                return
            context.monitor_started = True
        shutdown = threading.Event()
        self._f12_monitor_shutdown = shutdown
        def monitor() -> None:
            was_down = False
            while not self.stop.is_set() and not shutdown.is_set():
                down = Win32.f12_down()
                if down and not was_down:
                    if context:
                        context.interrupted = True
                    self.stop.set()
                    self.event("emergency_stop", reason="F12")
                    return
                was_down = down
                time.sleep(0.05)

        self._f12_monitor_thread = threading.Thread(target=monitor, name="F12Monitor", daemon=True)
        self._f12_monitor_thread.start()

    def check_stop(self) -> None:
        if self.stop.is_set():
            raise KeyboardInterrupt("F12 emergency stop")

    def check_input_pause(self) -> None:
        """Read the shared F12 record immediately before every input handoff."""
        from hyol_diagnostics import manual_pause_status
        self.check_stop()
        pause = manual_pause_status(ROOT)
        if pause['paused']:
            self.stop.set()
            self.event('manual_pause_input_blocked', pause=pause)
            raise KeyboardInterrupt('人工暂停记录仍生效，未发送游戏输入')

    def bind_window(self, wait: bool = True, timeout_seconds: float | None = None) -> None:
        if wait and timeout_seconds is None:
            timeout_seconds = 60.0
        deadline = time.monotonic() + timeout_seconds if wait and timeout_seconds is not None else None
        while True:
            self.check_stop()
            windows = Win32.game_windows()
            if len(windows) == 1:
                self.hwnd = windows[0]
                if self.validate_geometry(activate=True):
                    if getattr(self, 'run_context', None):
                        self.run_context.bind_window(self)
                    self.event("window_bound", rect=Win32.rect(self.hwnd), pid=Win32.pid(self.hwnd))
                    return
                if Scheduler._readonly_identity_discovery(self):
                    try:
                        chrome = self._blank_discovery_chrome_frame()
                    except SafetyError:
                        chrome = None
                    if chrome is not None:
                        if getattr(self, 'run_context', None):
                            self.run_context.bind_window(self)
                        self.event('window_bound_chrome_only', rect=Win32.rect(self.hwnd),
                                   content_available=False, content_clicks=0)
                        return
            if deadline is not None and time.monotonic() >= deadline:
                detail, fields = Scheduler._window_binding_failure(self, windows)
                self.event("window_wait_timeout", **fields)
                raise SafetyError(detail)
            self.event("window_wait", count=len(windows), reason="expected_one_healthy_game_window")
            if not wait:
                detail, fields = Scheduler._window_binding_failure(self, windows)
                self.event("window_binding_failed", **fields)
                raise SafetyError(detail)
            time.sleep(3)

    def _window_binding_failure(self, windows) -> tuple[str, dict]:
        """Diagnose a refused binding with read-only probes, without recovery."""
        fields = dict(count=len(windows), reason="expected_one_healthy_game_window")
        if len(windows) != 1:
            return f"expected one healthy game window; found {len(windows)}", fields
        hwnd = windows[0]
        fields['expected_hwnd'] = hwnd
        if Win32.user32.IsIconic(hwnd):
            fields['reason'] = 'window_minimized'
            return "游戏窗口已最小化，请恢复游戏主界面后重试", fields
        rect = Win32.rect(hwnd)
        fields['rect'] = rect
        if getattr(self, 'config', {}).get('AdaptiveGeometry', '1') != '1' and rect != EXPECTED_WINDOW:
            fields['reason'] = 'window_geometry_mismatch'
            return f"游戏窗口位置或尺寸不符：当前{rect}，要求{EXPECTED_WINDOW}；请恢复窗口后重试", fields
        foreground = Win32.foreground()
        fields['foreground_hwnd'] = foreground
        if foreground != hwnd:
            fields['reason'] = 'window_not_foreground'
            return f"游戏窗口未取得前台焦点：当前前台{foreground}，游戏窗口{hwnd}；请恢复游戏窗口后重试", fields
        try:
            if getattr(self, "config", {}).get("AdaptiveGeometry", "1") == "1":
                content = Win32.game_content_rect(hwnd)
                fields['content_rect'] = content
                GameGeometry(rect, content)
        except (SafetyError, ValueError) as exc:
            fields.update(reason='game_geometry_unavailable', error_type=type(exc).__name__,
                          error=str(exc))
            return f"游戏窗口已在前台，但游戏内容区域或几何不可用：{type(exc).__name__}: {exc}", fields
        fields['reason'] = 'window_validation_failed'
        return "游戏窗口已在前台，但未通过窗口健康检查；请检查游戏内容后重试", fields

    def validate_geometry(self, activate: bool = False) -> bool:
        try:
            attempts = 3 if activate and self.auto_foreground else 1
            for attempt in range(attempts):
                if self.hwnd not in Win32.game_windows():
                    return False
                if activate and self.auto_foreground:
                    self.check_stop()
                    Win32.activate(self.hwnd)
                    self.wait_interruptible(0.4)
                if Win32.user32.IsIconic(self.hwnd):
                    return False
                if getattr(self, "config", {}).get("AdaptiveGeometry", "1") == "1":
                    GameGeometry(Win32.rect(self.hwnd), Win32.game_content_rect(self.hwnd))
                elif Win32.rect(self.hwnd) != EXPECTED_WINDOW:
                    return False
                foreground = Win32.foreground() if activate else None
                if not activate or foreground == self.hwnd:
                    return True
                # A desktop panel can briefly win focus while it repaints.
                # Retry only this read-only check, with fresh geometry each
                # time; never replay the click or extend the account's task.
                if attempt + 1 < attempts:
                    self.event("window_focus_retry", attempt=attempt + 1,
                               foreground_hwnd=foreground)
            return False
        except (SafetyError, ValueError):
            return False

    def ensure_window(self) -> None:
        self.check_stop()
        if (not getattr(self, 'auto_foreground', False) and getattr(self, 'hwnd', 0)
                and Win32.foreground() != self.hwnd):
            foreground = Win32.foreground()
            self.event('window_foreground_lost', foreground_hwnd=foreground)
            raise SafetyError(f"game lost foreground before input: foreground={foreground}")
        if getattr(self, "current_account_only", None) is not None:
            self.check_stop()
            if not self.validate_geometry(activate=True):
                raise SafetyError("当前游戏窗口不可用或尺寸发生变化，请恢复游戏窗口后再次点击任务")
            return
        deadline = time.monotonic() + 60.0
        while not self.validate_geometry(activate=True):
            self.check_stop()
            if time.monotonic() >= deadline:
                self.event("window_wait_timeout", reason="no_healthy_window_for_60_seconds")
                raise PendingError("游戏超时：60秒未恢复可用窗口，进度已保留")
            self.event("window_unavailable", reason="foreground_or_geometry")
            self.wait_interruptible(min(3.0, max(0.0, deadline - time.monotonic())))
            windows = Win32.game_windows()
            if len(windows) == 1:
                self.hwnd = windows[0]
            self.check_stop()

    def _readonly_identity_discovery(self) -> bool:
        return (getattr(self, 'no_content_clicks', False)
                and getattr(self, '_capture_binding_probe', False))

    def _blank_discovery_chrome_frame(self) -> Image.Image:
        if not self._readonly_identity_discovery():
            raise SafetyError('raw browser capture requires read-only identity discovery')
        return self._blank_browser_chrome_frame()

    def _blank_browser_chrome_frame(self) -> Image.Image:
        """Only the visible toolbar survives in a blank-tab observation."""
        self.check_stop()
        if getattr(self, 'run_context', None):
            self.run_context.check_window(self)

        def guarded_window():
            if (not self.hwnd or Win32.game_windows() != [self.hwnd]
                    or Win32.foreground() != self.hwnd
                    or Win32.user32.IsIconic(self.hwnd)):
                raise SafetyError('read-only blank-tab browser window is not uniquely stable')
            rect = Win32.rect(self.hwnd)
            if getattr(self, 'config', {}).get('AdaptiveGeometry', '1') != '1' and rect != EXPECTED_WINDOW:
                raise SafetyError('window changed during blank-tab chrome validation')
            try:
                Win32.game_content_rect(self.hwnd)
            except SafetyError as exc:
                if str(exc) != 'game content surface is ambiguous: 0 visible regions':
                    raise
            else:
                raise SafetyError('blank-tab content changed during browser-only observation')

            return BrowserChrome(rect, Win32.chrome_height(self.hwnd))

        geometry = guarded_window()
        raw = ImageGrab.grab(bbox=geometry.window, all_screens=True).convert('RGB')
        self.check_stop()
        if guarded_window() != geometry:
            raise SafetyError('window changed during blank-tab observation')
        # Do not replace _last_frame, _capture_geometry or the template cache.
        return geometry.observe(raw)

    def capture_account_observation(self) -> Image.Image:
        try:
            return self.capture()
        except SafetyError as exc:
            if (not self._readonly_identity_discovery()
                    or str(exc) != 'game content surface is ambiguous: 0 visible regions'):
                raise
        return self._blank_discovery_chrome_frame()

    def capture(self) -> Image.Image:
        self.check_stop()
        if getattr(self, 'run_context', None):
            self.run_context.check_window(self)
        # ImageGrab captures desktop coordinates, not an HWND.  A user can
        # bring Codex or another app forward during any repaint wait after the
        # last guarded click.  Never interpret that foreign foreground as a
        # game page or use it to authorize a subsequent content action.
        if not self.hwnd:
            raise SafetyError("game window is not bound before capture")
        if Win32.foreground() != self.hwnd:
            previous = Win32.foreground()
            if not getattr(self, 'auto_foreground', False):
                self.event("capture_rejected", reason="game_not_foreground", foreground_hwnd=previous)
                raise SafetyError(f"game lost foreground before capture: foreground={previous}")
            self.event("capture_focus_reacquire", previous_foreground_hwnd=previous)
            if not self.validate_geometry(activate=True):
                foreground = Win32.foreground()
                self.event("capture_rejected", reason="game_not_foreground", foreground_hwnd=foreground)
                raise SafetyError(f"game lost foreground before capture: foreground={foreground}")
        adaptive = getattr(self, "config", {}).get("AdaptiveGeometry", "1") == "1"
        if not adaptive and Win32.rect(self.hwnd) != EXPECTED_WINDOW:
            self.event("capture_rejected", reason="geometry_changed", rect=Win32.rect(self.hwnd))
            raise SafetyError("game geometry changed before capture")
        try:
            geometry = GameGeometry(Win32.rect(self.hwnd), Win32.game_content_rect(self.hwnd)) if adaptive else GameGeometry(EXPECTED_WINDOW, VIEW)
        except SafetyError as exc:
            if str(exc) != 'game content surface is ambiguous: 0 visible regions':
                raise
            from hyol_browser_recovery import recover_white_browser
            if not recover_white_browser(self):
                raise
            geometry = GameGeometry(Win32.rect(self.hwnd), Win32.game_content_rect(self.hwnd))
        raw = ImageGrab.grab(bbox=geometry.window, all_screens=True)
        if raw.mode != "RGB":
            raw = raw.convert("RGB")
        captured_foreground = Win32.foreground()
        if captured_foreground != self.hwnd:
            self.event("capture_rejected", reason="game_not_foreground_during_capture",
                       foreground_hwnd=captured_foreground)
            raise SafetyError("game lost foreground during capture; discard stale frame")
        if Win32.rect(self.hwnd) != geometry.window or (adaptive and Win32.game_content_rect(self.hwnd) != geometry.content):
            raise SafetyError("game geometry changed during capture; discard stale frame")
        frame = geometry.normalize(raw)
        frame._hyol_captured_at = time.monotonic()
        frame._hyol_observations = {}
        self._capture_geometry = geometry
        self.templates.resize_scale = (1918/(geometry.content[2]-geometry.content[0]),962/(geometry.content[3]-geometry.content[1]))
        self.templates.begin_frame(frame)
        self._last_frame = frame
        self._health_checked_at = time.monotonic()
        self.check_offline_frame(frame)
        scope = getattr(self, '_task_observation', None)
        if (isinstance(scope, tuple) and self.active == scope[0]
                and not getattr(self, '_capture_binding_probe', False)
                and getattr(self, '_capture_account', None) in (None, scope[0])):
            check_battle_watchdog(self, scope[2], scope[0], frame, scope[1], mode=scope[1])
        return frame

    def begin_task_observation(self, account, task):
        """Observe only the executing account; chrome switches never reset its timer."""
        previous = getattr(self, '_task_observation', None)
        if (isinstance(previous,tuple) and len(previous)==3 and previous[1]!=task
                and isinstance(previous[2],BattleWatchdog)):
            previous[2]._task_observation_suspended = True
        if task == 'treasure':
            # Excavation's intentional 300s goal wait is owned by its timer;
            # battle waits still have their own watchdog and offline prompts
            # remain checked by every capture.
            self._task_observation = None
            return previous
        watches = getattr(self, '_task_watchdogs', {})
        key = (account.name, task)
        watch = watches.setdefault(key, BattleWatchdog(mode=task))
        self._task_watchdogs = watches
        self._task_observation = (account, task, watch)
        return previous

    def end_task_observation(self, previous=None, *, complete=False):
        scope = getattr(self, '_task_observation', None)
        if scope and (complete or self.stop.is_set()):
            getattr(self, '_task_watchdogs', {}).pop((scope[0].name, scope[1]), None)
        self._task_observation = previous

    def offline_dialog_visible(self, frame: Image.Image) -> bool:
        # Templates identify the dialog or its exact text, never a dimmed
        # background, a missing role name or an unhealthy screen.
        standard = _standard_store(self.templates)
        def probe(roi):
            if standard:
                present = self.templates.presence(frame, roi)
                return lambda name: present(ASSETS / name, .98)
            return lambda name: self.templates.match(frame, ASSETS / name, roi, .98)[0]
        quick_roi = (550,300,1370,780)
        if standard:
            self.templates.prepare_region(frame, quick_roi)
        ordinary = probe((650,350,1300,780))
        if any(ordinary(name) for name in OFFLINE_DIALOGS if (ASSETS/name).exists()):
            return True
        quick = probe(quick_roi)
        order = reversed(QUICK_LOGIN) if standard else QUICK_LOGIN
        return all((ASSETS/name).is_file() and quick(name) for name in order)

    def check_offline_frame(self, frame: Image.Image) -> bool:
        if not self.offline_dialog_visible(frame):
            return False
        account = getattr(self, '_capture_account', None) or getattr(self, 'active', None)
        if (account is None or getattr(self, '_capture_binding_probe', False)
                or getattr(self, 'no_content_clicks', False)):
            return True
        try:
            selected = self._generic_active_tab_x(frame)
        except PendingError:
            return True  # The dialog is real; its owner is not yet uniquely bound.
        bound_tab = account.tab_x
        if bound_tab == 0 and getattr(self, 'current_account_only', None) == account.name:
            bound_tab = getattr(self, '_connection_tab_x', None)
        if selected != bound_tab:
            return True
        offline = getattr(self, 'disconnected_accounts', None)
        if offline is None:
            self.disconnected_accounts = offline = set()
        if account.name not in offline:
            evidence = self.save_raw_evidence(frame, account, 'offline_dialog', 'pending')
            offline.add(account.name)
            if getattr(self, 'available_account_names', None) is not None:
                self.available_account_names.discard(account.name)
            self.state.accounts[account.name]['connection'] = {
                'status': 'disconnected', 'observed_at': now_iso(), 'evidence': str(evidence)}
            self.state.save_account(account.name)
            self.event('account_disconnected_skipped', account, evidence=str(evidence),
                       detail='中央掉线弹窗正向识别；未点击弹窗，保留未决动作')
        else:
            evidence = self.state.accounts[account.name].get('connection', {}).get('evidence', '')
        raise AccountOffline(account, str(evidence))

    def screen_point(self, x: int, y: int) -> tuple[int, int]:
        geometry = getattr(self, "_capture_geometry", None)
        if geometry is None:
            geometry = GameGeometry(Win32.rect(self.hwnd), Win32.game_content_rect(self.hwnd))
        if Win32.rect(self.hwnd) != geometry.window or Win32.game_content_rect(self.hwnd) != geometry.content:
            raise SafetyError("game geometry changed before input; discard stale target")
        return geometry.point(x, y)

    @staticmethod
    def healthy(frame: Image.Image) -> bool:
        if getattr(frame, '_hyol_chrome_only', False):
            return False
        cache = getattr(frame, '_hyol_observations', None)
        if isinstance(cache, dict) and 'healthy' in cache:
            return cache['healthy']
        healthy = content_loaded(frame, toolbar=True)
        if isinstance(cache, dict):
            cache['healthy'] = healthy
        return healthy

    alternate_templates = {}

    def _resolve_template(self, match, name, roi, frame, threshold):
        result = match(name, roi, frame, threshold=threshold)
        if not result[0] and name in self.alternate_templates:
            alternate, box, limit = self.alternate_templates[name]
            return match(alternate, box or roi, frame, threshold=threshold if limit is None else limit)
        return result

    def template(self, name: str, roi: tuple[int, int, int, int], frame: Image.Image | None = None, threshold: float | None = None) -> tuple[bool, float, int, int]:
        return self._match_template(name, roi, frame, threshold)

    def _visible_template(self, name, roi, frame, threshold):
        return self._resolve_template(self._probe_template, name, roi, frame, threshold)[0]

    def _coordinate_template(self, name, roi, frame, threshold):
        return self._match_template(name, roi, frame, threshold, decision='coordinates')

    def _probe_template(self, name, roi, frame, threshold):
        return self._match_template(name, roi, frame, threshold, decision=True)

    def _match_template(self, name, roi, frame, threshold, *, decision=False):
        frame = frame or self.capture()
        if getattr(frame, '_hyol_chrome_only', False):
            raise SafetyError('browser-only discovery frame cannot authorize a content template')
        if decision and getattr(getattr(self, 'detector', None), 'session', None) is not None:
            decision = False
        if decision == 'coordinates':
            result = self.templates.locate(frame, ASSETS / name, roi, threshold)
        elif decision:
            result = (self.templates.presence(frame, roi)(ASSETS / name, threshold),)
        else:
            result = self.templates.match(frame, ASSETS / name, roi, threshold)
        if name == TEAM_REWARD_RESULT_TEMPLATE and self._strong_score_result_visible(frame):
            # The following score page has a separate acknowledgement.
            result = (False, 0., -1, -1)
        elif name == TEAM_REWARD_RESULT_TEMPLATE and not result[0]:
            # This reward skin says 查看分数. Require the independent cleared
            # reward header and the opaque button text, preserving its center.
            core = ASSETS / 'strong_reward_score_core_20261109.bmp'
            if core.is_file():
                header = ASSETS / 'team_reward_result_header_current.bmp'
                box = (780,340,1140,470)
                title = (self.templates.presence(frame, box)(header, .98) if decision else
                         self.templates.match(frame, header, box, .98)[0])
                found = self.templates.match(frame, core, (850,610,1060,700), .98) if title else (False,0.,0,0)
                if found[0]:
                    shape = self.templates.load(ASSETS / name).shape[:2]
                    x, y = found[2] - 23, found[3] - 8
                    if roi[0] <= x and roi[1] <= y and x + shape[1] <= roi[2] and y + shape[0] <= roi[3]:
                        result = (True, found[1], x, y)
                        self.templates.last_match_size = shape
        if not result[0] and name in TOOLBAR_CORES:
            core, dx, dy = TOOLBAR_CORES[name]
            if (ASSETS / core).is_file():
                matched, score, x, y = self.templates.match(frame, ASSETS / core, roi, threshold=.98)
                shape = self.templates.load(ASSETS / name).shape[:2]
                x, y = x - dx, y - dy
                if matched and roi[0] <= x and roi[1] <= y and x+shape[1] <= roi[2] and y+shape[0] <= roi[3]:
                    result = (True, score, x, y)
                    self.templates.last_match_size = shape
        # The reconnect dialog has multiple live skins with identical safety
        # meaning.  Either positive template classifies the tab as offline;
        # neither path authorizes clicking the dialog.
        if name == "offline_login_prompt.bmp" and not result[0]:
            for fallback in ("offline_login_prompt_current.bmp", "offline_login_text_current.bmp"):
                current = self.templates.match(frame, ASSETS / fallback, roi, threshold)
                if current[0]:
                    result = current
                    break
        detector = getattr(self, "detector", None)
        if detector is None or detector.session is None:
            return result
        ok, score, x, y = result
        shape = self.templates.last_match_size or (self.templates.load(ASSETS / name).shape if (ASSETS / name).exists() else (0, 0))
        template = Detection(name, (x, y, x+shape[1], y+shape[0]) if ok else None, score,
                             self.templates.last_match_source, ok,
                             'missing_template' if not (ASSETS / name).exists() else '')
        predictions = []
        if detector.session is not None and name in detector.manifest.get("classes", []):
            try:
                predictions = [d for d in detector.predict(frame) if d.target == name
                               and roi[0] <= (d.box[0]+d.box[2])/2 <= roi[2]
                               and roi[1] <= (d.box[1]+d.box[3])/2 <= roi[3]]
            except Exception as exc:
                detector.error = f"{type(exc).__name__}: {exc}"
        # Shadow detections are observational and cannot override either outcome.
        fused = fuse(template, predictions, model_enabled=True) if detector.enabled_for(name) else template
        self.last_detection = fused
        if getattr(self, "diagnostics", None) is not None:
            self.diagnostics.observe("recognition", {"target": name, "roi": roi,
                "template": template.as_dict(), "model": [d.as_dict() for d in predictions],
                "decision": fused.as_dict(), "model_error": detector.error})
        if not fused.accepted:
            return False, fused.score, -1, -1
        return True, fused.score, round(fused.box[0]), round(fused.box[1])

    _disabled_variants = {
        'mail_attachment_warehouse.bmp': 'mail_warehouse_empty_disabled.bmp',
        'mail_claim_all.bmp': 'mail_claim_all_disabled.bmp',
        'fragment_exchange_current.bmp': 'fragment_exchange_disabled_current.bmp',
    }

    def active_template(
        self,
        name: str,
        roi: tuple[int, int, int, int],
        frame: Image.Image | None = None,
        threshold: float | None = None,
    ) -> tuple[bool, float, int, int]:
        """Match a control and reject the grey disabled version of it.

        The limited-activity catalogue reuses the same button outline for a
        disabled preview. Grayscale NCC therefore reports a match for both
        the orange ``参与`` control and the grey preview. Keep the normal
        match coordinates for evidence, but require a positive orange pixel
        ratio before this irreversible entry can be used.
        """
        matched, score, x, y = self.template(name, roi, frame, threshold)
        if matched and name in Scheduler._disabled_variants:
            original_detection = getattr(self, 'last_detection', None)
            store = getattr(self, 'templates', None)
            size = getattr(store, 'last_match_size', None)
            source = getattr(store, 'last_match_source', 'template')
            disabled = self.template(Scheduler._disabled_variants[name], roi, frame, threshold=.995)
            if disabled[0]:
                self.last_detection = Detection(name, None, score, 'classification', False, 'disabled_control')
                return False, score, x, y
            # The negative grey classification must not erase the actionable
            # model detection and thereby bypass its independent second frame.
            self.last_detection = original_detection
            if store is not None:
                store.last_match_size, store.last_match_source = size, source
        if not matched or name != "daily_participate.bmp":
            return matched, score, x, y
        size = Scheduler._scaled_match_size(self)
        if size:
            height, width = size
        else:
            with Image.open(ASSETS / name) as reference:
                width, height = reference.size
        crop = (frame or self.capture()).crop((x, y, x + width, y + height))
        red, green, blue = np.asarray(crop if crop.mode == 'RGB' else crop.convert('RGB'), np.int16).transpose(2, 0, 1)
        orange = (red >= 105) & (red >= green + 18) & (red >= blue + 30)
        if float(orange.mean()) < 0.12:
            return False, score, x, y
        return True, score, x, y

    def identity_scores(self, frame: Image.Image) -> dict[str, float]:
        if isinstance(getattr(self, '_dynamic_identity_materials', None), dict):
            from hyol_checkpoints import identity_mask_scores, current_identity_mask
            return identity_mask_scores(current_identity_mask(frame, self.templates), self._dynamic_identity_materials)
        if getattr(self, 'portable_accounts', False):
            return {}  # A new run must observe the live tabs, never personal bitmap files.
        scores: dict[str, float] = {}
        from hyol_checkpoints import current_identity_mask
        current = current_identity_mask(frame, self.templates)
        candidates = {account.name: account for account in getattr(self, "identity_candidates", ())}
        candidates.update((account.name, account) for account in self.accounts)
        full, server = pack_mask(current), pack_mask(current[:, :IDENTITY_SERVER_WIDTH])
        for account in candidates.values():
            try:
                _, reference, prefix = _enrolled_masks(account.identity_path)
            except FileNotFoundError:
                scores[account.name] = -1.0
                continue
            # The bitmap contract weights server plus full strip. Dynamic
            # enrollment above uses server plus suffix instead.
            scores[account.name] = .60 * packed_f1(prefix, server) + .40 * packed_f1(reference, full)
        return scores

    def _joint_identity_visible(self, account, frame, own, other):
        # Animated map pixels can lower the full-mask score. Still require the
        # positioned account to win and its tab to be visibly selected.
        return ((own >= self.identity_assignment_threshold and own >= other)
                or (own >= .60 and own - other >= .08)) and self.tab_is_visually_active(account, frame)

    def verify_identity(self, account: Account, frame: Image.Image | None = None) -> tuple[bool, dict[str, float]]:
        if getattr(self, 'run_context', None):
            account = self.run_context.resolve(self, account)
        frame = frame or self.capture()
        if isinstance(getattr(self, '_dynamic_identity_materials', None), dict):
            from hyol_accounts import verify_dynamic_identity
            return verify_dynamic_identity(self, account, frame)
        scores = self.identity_scores(frame)
        own = scores.get(account.name, -1.0)
        other = max((score for name, score in scores.items() if name != account.name), default=-1.0)
        strict = own >= self.identity_threshold and own - other >= self.identity_margin
        jointly_bound = (account.name in self.joint_identity_bound
                         and Scheduler._joint_identity_visible(self, account, frame, own, other))
        return strict or jointly_bound, scores

    def tab_is_visually_active(self, account: Account, frame: Image.Image) -> bool:
        def brightness(tab, mode):
            image = frame.crop((tab.tab_x - 48, 5, tab.tab_x + 48, 42))
            return float(np.asarray(image if image.mode == mode else image.convert(mode)).mean())

        target = brightness(account, 'RGB')
        neighbors = [brightness(other, 'L') for other in self.accounts if other != account]
        # Single-account/current-tab runs deliberately narrow ``accounts`` to
        # the already identity-bound account.  There is no competing tab paint
        # to compare in that mode, so the visual-active condition is vacuous.
        if not neighbors:
            return True
        return target >= (sum(neighbors) / len(neighbors)) - 12.0

    def identity_visible_for_rebind(
        self,
        expected: Account | None,
        tab_x: int,
        frame: Image.Image,
    ) -> bool:
        scores = self.identity_scores(frame)
        if expected is None and max(scores.values(), default=-1.0) >= self.identity_assignment_threshold:
            return True
        if not scores:
            return False
        if expected is None:
            best_name = max(scores, key=scores.get)
            expected = self.by_name.get(best_name)
            if expected is None:
                return False
        own = scores.get(expected.name, -1.0)
        other = max((score for name, score in scores.items() if name != expected.name), default=-1.0)
        positioned = Account(expected.index, expected.name, tab_x)
        return Scheduler._joint_identity_visible(self, positioned, frame, own, other)

    def chrome_click(self, x: int, y: int, label: str, account: Account | None = None) -> None:
        self.check_input_pause()
        blank_tab_chrome = False
        tab_body = account is not None and (x, y) == (account.tab_x, 10)
        observing = tab_body and label == f'observe_account:{account.index}'
        discovery_switch = Scheduler._readonly_identity_discovery(self) and observing
        legacy_switch = tab_body and label in (f'switch_tab:{account.name}', f'switch_tab:{account.index}')
        probe = re.fullmatch(r'rebind_probe:([1-6])', label) if y == 10 else None
        blank_markers = blank_geometry = None

        def verify_discovery_target():
            nonlocal blank_markers, blank_geometry
            from hyol_multi_solo import tab_close_positions, active_tab_centers
            frame = self._blank_browser_chrome_frame()
            markers = tab_close_positions(frame)
            centers = active_tab_centers(markers)
            geometry = frame._hyol_chrome_only_geometry
            if blank_markers is not None and (centers != blank_markers or geometry != blank_geometry):
                raise SafetyError('browser tab layout changed during blank-tab chrome validation')
            blank_markers, blank_geometry = centers, geometry
            if (x not in centers or probe is not None
                    and (int(probe[1]) > len(centers) or centers[int(probe[1])-1] != x)):
                raise SafetyError('read-only blank-tab switch target is not an existing tab title')

        if ((legacy_switch or probe is not None or discovery_switch)
                and self.hwnd in Win32.game_windows()
                and Win32.foreground() == self.hwnd):
            try:
                Win32.game_content_rect(self.hwnd)
            except SafetyError as exc:
                if 'content surface is ambiguous: 0 visible regions' in str(exc):
                    # A white tab has no CEF child, but its verified browser
                    # chrome remains usable for switching to another tab.
                    blank_tab_chrome = True
                    verify_discovery_target()
                    self.event('blank_tab_chrome_switch', account, target=label)
                else:
                    raise
        if not blank_tab_chrome:
            self.ensure_window()
        if getattr(self, "current_account_only", None) is not None:
            identity_observation = (
                getattr(self, '_identity_observation_only', False)
                and getattr(self, 'automatic_accounts', False)
                and self.no_content_clicks
                and tab_body and (observing or label == 'restore_current_account_observation'))
            if not identity_observation:
                if account is None or account.name != self.current_account_only:
                    raise SafetyError("single-account test forbids other accounts and unscoped chrome actions")
                if not tab_body or not label.startswith(("switch_tab:", "combat_switch:")):
                    raise SafetyError("single-account test forbids chrome actions")
                self.event("single_account_tab_switch_suppressed", account, target=label)
                return
        if not (0 <= x < 1920 and 0 <= y < VIEW[1]):
            raise SafetyError(f"chrome click outside trusted toolbar: {x},{y}")
        if blank_tab_chrome:
            target = blank_geometry.point(x, y)
        else:
            target = self.screen_point(x, y) if hasattr(self, "screen_point") else (x, y)

        def verify_geometry(cause=None):
            if Win32.foreground() != self.hwnd:
                raise SafetyError("window changed during chrome target validation") from cause
            if blank_tab_chrome:
                if Win32.rect(self.hwnd) != blank_geometry.window:
                    raise SafetyError("window changed during blank-tab chrome validation") from cause
            elif hasattr(self, "screen_point") and self.screen_point(x, y) != target:
                raise SafetyError("window changed during chrome target validation") from cause

        for attempt in range(1, 4):
            try:
                hit = Win32.hit_test(self.hwnd, *target)
                break
            except SafetyError as exc:
                if str(exc) != "window hit test timed out or failed" or attempt == 3:
                    raise
                # A busy Flash/browser thread can miss one read-only WM_NCHITTEST.
                # No input has been sent. Revalidate the window and target before
                # observing again; an unsafe hit result is never retried.
                self.event("chrome_hit_test_retry", account, target=label, attempt=attempt)
                self.wait_interruptible(.2)
                if blank_tab_chrome:
                    verify_discovery_target()
                else:
                    self.ensure_window()
                self.check_input_pause()
                verify_geometry(exc)
        if hit != 1:  # HTCLIENT; caption, resize edges and system buttons are unsafe.
            self.event("chrome_click_rejected", account, target=label, x=x, y=y, hit_test=hit)
            raise SafetyError(f"chrome target is not client content: hit_test={hit}")
        # The hit-test response is not a lease: recheck focus and geometry
        # immediately before sending input, without silently waiting/retrying.
        verify_geometry()
        if blank_tab_chrome:
            verify_discovery_target()
        self.check_input_pause()
        def before_down():
            self.check_input_pause()
            verify_geometry()
            if blank_tab_chrome:
                verify_discovery_target()
        Win32.click(*target, expected_hwnd=self.hwnd, before_down=before_down)
        if tab_body:
            focus_key = (self.hwnd, account.tab_x)
            if getattr(self, '_tab_focus_key', None) != focus_key:
                self._tab_focus_generation = getattr(self, '_tab_focus_generation', 0) + 1
                self._tab_focus_key = focus_key
        self._capture_account = account
        self._capture_binding_probe = label.startswith(('rebind_probe:', 'observe_account:'))
        self.click_count += 1
        self.event("chrome_click", account, target=label, x=x, y=y)

    def _tab_mapping_key(self) -> str:
        return "verified_solo_tab_map" if self.command_kind == "multi_solo" else "tab_map"

    def _saved_tab_mapping(self) -> dict:
        mapping = self.state.global_state.get(self._tab_mapping_key(), {})
        return mapping if isinstance(mapping, dict) else {}

    def _validate_tab_binding(self, account: Account) -> None:
        duplicate_accounts = sorted(
            other.name for other in self.accounts
            if other.name != account.name and other.tab_x == account.tab_x
        )
        mapping = self._saved_tab_mapping()
        duplicate_mappings = {name for name, x in mapping.items() if name != account.name and x == account.tab_x}
        mapped_x = mapping.get(account.name)
        if mapped_x is not None and mapped_x != account.tab_x:
            duplicate_mappings.add(f"{account.name}:{mapped_x}")
        if not duplicate_accounts and not duplicate_mappings:
            return
        frame = getattr(self, "_last_frame", None)
        evidence = None
        if frame is not None:
            evidence = self.save_raw_evidence(frame, account, "tab_mapping_conflict", "pending")
        self.event("tab_mapping_conflict", account, tab_x=account.tab_x,
                   duplicate_accounts=duplicate_accounts,
                   duplicate_mappings=sorted(duplicate_mappings),
                   mapping_source=self._tab_mapping_key(), evidence=str(evidence) if evidence else None)
        raise PendingError(f"账号标签坐标冲突，已停止切换；证据={evidence}")

    def _record_tab_binding(self, account: Account) -> None:
        self._validate_tab_binding(account)
        self.state.global_state.setdefault(self._tab_mapping_key(), {})[account.name] = account.tab_x
        self.state.save_global()

    def switch_account(self, account: Account, verify: bool = True) -> Image.Image:
        context = getattr(self, 'run_context', None)
        if context and context.binding and not context.probing:
            return context.select(self, account)
        if self.active == account:
            frame = self.capture()
            if (self._generic_active_tab_x(frame) == account.tab_x and self.healthy(frame)
                    and not self.offline_dialog_visible(frame) and self.verify_identity(account,frame)[0]):
                self.check_stop()
                return frame
        # Click near the upper tab body rather than the close glyph.  The
        # browser recalculates tab widths as titles repaint; using the title
        # band keeps a fixed enrolled x-coordinate from landing on an adjacent
        # tab's close button during that reflow.
        self._validate_tab_binding(account)
        self.chrome_click(account.tab_x, 10, f"switch_tab:{account.name}", account)
        # 20261106 ZCode: the fixed 1.0s repaint wait was the largest
        # per-switch cost (553 switches per 5 metered runs).  0.4s covers the
        # common repaint; a stale frame is re-sampled by the read-only verify
        # loop below instead of paying the full sleep before any check.
        time.sleep(0.4)
        frame = self.capture()
        if not self.healthy(frame):
            frame = self.recover_white_tab(account)
        pending_if(login_prompt(self, frame), "account is offline and requires manual login; content clicks disabled")
        team_room = visible(self, "team_room_close.bmp", (1200,260,1280,340), frame)
        mapping = self._saved_tab_mapping()
        mapped = isinstance(mapping, dict) and mapping.get(account.name) == account.tab_x
        # A room, solo result or team page can hide the identity strip. Require
        # both its own enrolled control and the last verified position. Only
        # prepare_main or the owning activity can close or start anything.
        page, details = None, {}
        if team_room and mapped:
            page = "team_room"
        elif self.command_kind == "multi_solo" and mapped and self.tab_is_visually_active(account, frame):
            from hyol_quiz import result_visible, start_dialog_visible
            survival = visible(self, 'survival_anchor.bmp', (201,69,601,419), frame, .92)
            if result_visible(self, frame) or start_dialog_visible(self, frame) or survival:
                page = "solo_page"
        elif self.command_kind in ("team1", "team2"):
            if visible(self, TEAM_BATTLE_START_TEMPLATE, TEAM_BATTLE_START_ROI, frame, .90) and mapped:
                page = "team_battle"
            elif mapped and (activity := self._visible_generic_activity(frame)):
                page = "team_activity"
                details["activity"] = activity
        if page:
            self.active = account
            self.event("account_bound_by_verified_" + page, account, **details, mapping_source="last_verified_tab_map")
            return frame
        if verify:
            ok, scores = self.verify_identity(account, frame)
            # A shared Flash tab can still be repainting for one frame after a
            # browser-tab switch.  Re-sample only this non-mutating identity
            # check; never repeat a content click or an irreversible action.
            # Give a shared Flash tab a bounded repaint window before declaring
            # the identity ambiguous. This is a read-only check and cannot
            # duplicate a content action.  20261106 ZCode: the first re-sample
            # comes sooner (0.3s) since the leading sleep shrank to 0.4s; the
            # remaining steps keep the original 0.8s window.
            for attempt in range(10):
                # A low but non-zero score is often a stale repaint and can
                # even favour another same-server account.  Wait for the
                # requested account's strict margin, rather than accepting any
                # non-empty text as proof of identity.
                if ok:
                    break
                self.wait_interruptible(0.3 if attempt == 0 else 0.8)
                frame = self.capture()
                pending_if(login_prompt(self, frame), "account is offline and requires manual login; content clicks disabled")
                ok, scores = self.verify_identity(account, frame)
            if not ok:
                if visible(self, "start_game_button.bmp", (701, 569, 1251, 869), frame):
                    raise PendingError("account is at the saved-session Start Game page; automatic start is disabled")
                if not self.no_content_clicks and self.tab_is_visually_active(account, frame):
                    self.active = account
                    if self.recover_known_page(account, frame):
                        frame = self.capture()
                        ok, scores = self.verify_identity(account, frame)
                if not ok:
                    raise PendingError(f"identity mismatch scores={scores}")
            require_observation(self.tab_is_visually_active(account, frame), "active-tab visual gate failed")
        self.active = account
        self._record_tab_binding(account)
        self.event("account_bound", account, frame_hash=image_hash(frame))
        if not self.no_content_clicks:
            self.dismiss_unsolicited_team_invite(account, frame)
        return frame

    def dismiss_unsolicited_team_invite(self, account: Account, frame: Image.Image | None = None) -> bool:
        """Decline a positively identified invitation outside our own invite flow."""
        expected = getattr(self, "expected_invitation_members", None)
        if not isinstance(expected, set):
            return False
        if self.no_content_clicks or account.name in expected:
            return False
        frame = frame or self.capture()
        from hyol_team_invitation import decline as decline_wrapped_invitation
        if decline_wrapped_invitation(self,account,frame):
            return True
        question_roi = (500, 300, 1400, 800)
        question = "team_invite_question_current.bmp"
        button = "team_invite_decline_no_current.bmp"
        found, _, qx, qy = locate_template(self, question, question_roi, frame, .95)
        if not found:
            return False
        # Both controls must belong to the same modal, at the spacing shown
        # by the enrolled invitation. A generic blue "No" is insufficient.
        no_roi = (qx + 143, qy + 28, qx + 259, qy + 76)
        no_found, _, nx, ny = locate_template(self, button, no_roi, frame, .95)
        pending_if(not no_found or abs(nx - (qx + 149)) > 6 or abs(ny - (qy + 34)) > 6, "邀请弹窗已识别，但否按钮位置不符；未点击")
        identity_ok = (self.generic_current_tab_x is not None
                       or self.verify_identity(account, frame)[0])
        if (self.active != account or not self.tab_is_visually_active(account, frame)
                or not identity_ok):
            raise PendingError("邀请弹窗账号身份未确认；未点击")
        require_click(self, account, button, no_roi, 50, 17, "unsolicited_team_invite_decline", [question],
                      threshold=.95, anchor_threshold=.95, missing="邀请弹窗否按钮消失；未点击")
        require_observation(self.wait_absent(question, question_roi, 3, threshold=.95), "邀请弹窗点击否后仍在；未重复点击")
        self.event("unsolicited_team_invite_declined", account)
        return True

    def recover_white_tab(self, account: Account) -> Image.Image:
        unhealthy = 1
        frame = self.capture()
        for _ in range(2):
            time.sleep(1)
            frame = self.capture()
            if self.healthy(frame):
                return frame
            unhealthy += 1
        evidence = self.save_raw_evidence(frame, account, "white_tab_confirmed", "pending")
        self.event("white_tab_confirmed", account, consecutive=unhealthy, evidence=str(evidence))
        from hyol_browser_recovery import recover_white_browser
        if recover_white_browser(self, account):
            return self.capture()
        if self.config.get("AutoRefreshWhiteTab", "0") != "1":
            raise PendingError("white tab confirmed; automatic refresh disabled to preserve the saved login session")
        ok, score, x, y = self.templates.match(frame, ASSETS / "refresh_button.bmp", (1250, 0, 1410, 69))
        require_observation(ok, "white tab confirmed but trusted refresh button is missing")
        self.event("template_match", account, template="refresh_button.bmp", score=score, x=x, y=y)
        self.chrome_click(x + 33, y + 14, f"refresh_white_tab:{account.name}", account)
        for _ in range(20):
            self.wait_interruptible(1)
            frame = self.capture()
            if self.healthy(frame):
                self.event("white_tab_recovered", account, method="single_refresh")
                return frame
        raise PendingError("white tab remained unhealthy after one trusted refresh; saved-account recovery assets unavailable")

    def recover_known_page(self, account: Account, frame: Image.Image) -> bool:
        from hyol_managed import first_card_prompt_visible, stopped_panel_visible
        from hyol_navigation import close_black_market, group_card_result_visible, home_visible

        def close_to_main(name, roi, dx, dy, label, anchors, seconds=6, *, closed=None, event=None, **checks):
            if not self.click_template(account, name, roi, dx, dy, label, anchors, **checks):
                return False
            if closed and not closed():
                return False
            if event:
                self.event(event, account)
            return self.wait_until_main(seconds)

        # Only the owning task can acknowledge a result or spend a card.
        pending_if(login_prompt(self, frame), "offline login prompt requires manual login")
        if group_card_result_visible(self, frame) or first_card_prompt_visible(self, frame):
            return False
        recharge = 'interference_recharge_title_20261022.bmp', (900,235,1250,325)
        if visible(self, *recharge, frame, .98):
            from hyol_identity_overlays import dismiss_identity_overlays
            following = dismiss_identity_overlays(self, account, frame, only_kind='recharge_activity')
            return not visible(self, *recharge, following, .98)
        if stopped_panel_visible(self, frame):
            title = 'managed_settings_title_current.bmp'
            return close_to_main('managed_settings_close_current.bmp', (1320,230,1450,330), 18,18,
                                 'managed_settings_close_recover', [title], 8, threshold=.98, anchor_threshold=.98,
                                 closed=lambda: self.wait_absent(title, (750,190,1170,290), 5, threshold=.98))
        if home_visible(self, frame):
            return close_to_main("home_leave.bmp", (1800,930,1920,1032), 15,17,
                                 "recover_close_home", ["home_leave.bmp"], seconds=8)
        market = "market_dialog_close_current.bmp", (1100,350,1250,500)
        if visible(self, *market, frame, .88):
            return close_to_main(*market, 25,25, "recover_close_market_dialog", [market[0]], threshold=.88)

        # Battle, rank, team and survival overlays can leave the background
        # close button visible. Keep their lease until their own handler runs.
        if (visible(self, "arena_matching_anchor.bmp", (601,349,1201,751), frame)
                or self._arena_waiting_battle_visible(frame)
                or visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame)
                or self._battle_auto_on_visible(frame) or self._battle_hud_visible(frame)
                or visible(self, "arena_rankup_confirm.bmp", (801,600,1101,760), frame)
                or visible(self, "arena_defeat_confirm.bmp", (801,580,1101,760), frame)
                or any(self._team_activity_visible(spec, frame) for spec in TEAM_ACTIVITY_SPECS if spec.runner == "generic")
                or visible(self, "survival_reset_confirm_yes.bmp", (701,469,1151,719), frame, .92)):
            return False
        # The reward result blocks every control until the audited handler closes it.
        if self.template("survival_reward_result_confirm.bmp", (701, 569, 1151, 819), frame)[0]:
            return False
        if self.template("team_member_reduced_confirm.bmp", (750, 450, 1180, 700), frame, threshold=.96)[0]:
            # Only dismiss the notice. The team must still reconcile membership.
            return close_to_main(
                "team_member_reduced_confirm.bmp",
                (750, 450, 1180, 700),
                51,
                20,
                "team_member_reduced_confirm", ["team_member_reduced_confirm.bmp"], 5, threshold=.96,
                closed=lambda: self.wait_absent("team_member_reduced_confirm.bmp", (750,450,1180,700), 5, threshold=.96),
                event="team_member_reduced_notice_closed",
            )

        # The wanted card hides the normal catalogue anchor. Its X scored
        # 0.878 in the reference capture, hence the strictly local .86 cutoff.
        welfare = "welfare_close.bmp", (1301,219,1451,369)
        for anchor, area, close, box, label, delay, checks in (
            ("wanted_claim_task.bmp", (600,650,1350,780), "daily_practice_close.bmp", (1300,280,1400,390),
             "recover_close_wanted_task_catalogue", 8, dict(threshold=0.86)),
            ("daily_practice_anchor.bmp", (951,119,1501,369), "daily_practice_close.bmp", (1360,190,1470,290),
             "recover_close_daily_practice", 6, {}),
            ("arena_ready_anchor.bmp", (851,199,1451,449), "survival_close.bmp", (1550,60,1700,200),
             "recover_close_arena", 6, dict(threshold=.84, anchor_threshold=.84)),
            (*welfare, *welfare, "recover_close_welfare", 6, {}),
            ("welfare_online_anchor.bmp", (451,319,751,469), *welfare, "recover_close_welfare", 6, {}),
        ):
            if visible(self, anchor, area, frame):
                return close_to_main(close, box, 20,20, label, [anchor, close], delay, **checks)

        warehouse = "mail_warehouse_anchor.bmp"
        in_warehouse = visible(self, warehouse, (801,199,1101,389), frame)
        if in_warehouse:
            close = "mail_warehouse_close.bmp"
            if not self.click_template(account, close, (1174,259,1275,359), 20,20,
                                       "recover_close_mail_warehouse", [warehouse, close]):
                return False
            time.sleep(1)
            frame = self.capture()
        if visible(self, "mail_ready_anchor.bmp", (801,199,1101,369), frame):
            return close_to_main("mail_close.bmp", (1301,249,1401,349), 20,20,
                                 "recover_close_mail", ["mail_ready_anchor.bmp", "mail_close.bmp"])
        if in_warehouse:
            return False  # A warehouse transition must lead to the mail panel.
        if visible(self, "market_anchor.bmp", (651,69,1251,319), frame):
            return close_black_market(self, account, frame=frame)
        # Both map layers share one verified toggle.
        for anchor, box, label in (
            ("leaf_map_south.bmp", (851,519,1101,819), "recover_close_leaf_map"),
            ("world_map_training_field.bmp", (751,719,1051,1031), "recover_close_world_map"),
        ):
            if visible(self, anchor, box, frame):
                return close_to_main("world_map_button.bmp", (1769,69,1839,169), 7,7, label, [anchor], 8)
        if visible(self, "survival_anchor.bmp", (201,69,601,419), frame):
            return close_to_main("survival_close.bmp", (1585,77,1685,177), 20,20,
                                 "recover_close_survival", ["survival_anchor.bmp", "survival_close.bmp"])
        friends = "friends_panel_close.bmp", (1870,260,1920,350)
        if not visible(self, *friends, frame):
            return False
        return close_to_main(*friends, 20,20, "recover_close_friends_panel", [friends[0]],
                             closed=lambda: self.wait_absent("friends_panel_close.bmp", friends[1], 5))

    def enroll_identities(self) -> list[Image.Image]:
        ASSETS.joinpath("accounts").mkdir(parents=True, exist_ok=True)
        frames: list[Image.Image] = []
        for account in self.accounts:
            self.check_stop()
            frame = self.switch_account(account, verify=False)
            # A tab can be visually healthy while its Flash scene is still a
            # blank/transition frame.  Never overwrite a known identity asset
            # from that frame: wait for a non-empty identity strip and the
            # selected-tab chrome gate before persisting the crop.
            identity_ready = False
            for _ in range(12):
                mask = identity_text_mask(frame.crop(IDENTITY_ROI))
                if int(mask.sum()) >= 20 and self.tab_is_visually_active(account, frame):
                    identity_ready = True
                    break
                self.wait_interruptible(0.5)
                frame = self.capture()
            if not identity_ready:
                raise PendingError(f"identity strip did not stabilize while enrolling {account.name}")
            frames.append(frame)
            evidence = EVIDENCE_DIR / date.today().isoformat() / "enroll"
            evidence.mkdir(parents=True, exist_ok=True)
            frame.save(evidence / f"tab_{account.index}_{slug(account.name)}.png")
            frame.crop(IDENTITY_ROI).save(account.identity_path)
            self.event("identity_enrolled", account, roi=IDENTITY_ROI, path=str(account.identity_path))
        self.templates.cache.clear()
        matrix: dict[str, dict[str, float]] = {}
        for source, frame in zip(self.accounts, frames):
            matrix[source.name] = self.identity_scores(frame)
        atomic_json(EVIDENCE_DIR / date.today().isoformat() / "identity_matrix.json", matrix)
        return frames

    def rebind_tabs_by_identity(
        self,
        scope_accounts: Iterable[str] | None = None,
        skip_unavailable: bool = False,
        verified_only: bool = False,
        absent_positions: Iterable[int] = (),
    ) -> None:
        if getattr(self, 'automatic_accounts', False):
            # Dynamic constructor coordinates are placeholders, never input
            # targets. Discover actual tab titles before any rebinding probe.
            pending_if(scope_accounts is not None, '动态账号须先核实本轮队伍成员，再执行指定队伍任务')
            from hyol_accounts import discover_accounts
            discover_accounts(self)
            require_observation(self.accounts, '当前没有身份已确认的可用游戏账号')
            return
        all_positions = sorted(account.tab_x for account in self.accounts)
        previous_by_x = {account.tab_x: account for account in self.accounts}
        saved_map = self._saved_tab_mapping()
        # A saved order is stronger only when it is a complete permutation
        # over these physical slots. Rebuild Account with the actual x after a drag.
        saved_by_x = {}
        if (isinstance(saved_map, dict) and saved_map.keys() == self.by_name.keys()
                and all(type(x) is int or isinstance(x, str) and re.fullmatch(r'[0-9]{1,4}', x.strip())
                        for x in saved_map.values())):
            for name, raw_x in saved_map.items():
                configured, tab_x = self.by_name[name], int(raw_x)
                saved_by_x[tab_x] = Account(configured.index, configured.name, tab_x)
        saved_map_valid = bool(saved_by_x) and sorted(saved_by_x) == all_positions
        if saved_map_valid:
            previous_by_x = saved_by_x
        scope_names = set(scope_accounts) if scope_accounts is not None else None
        if scope_names is not None:
            if not scope_names or not scope_names.issubset({account.name for account in previous_by_x.values()}):
                raise PendingError("scoped identity rebind requires known configured accounts")
            require_observation(saved_map_valid, "scoped identity rebind requires a complete previously verified tab map")
            positions = sorted(tab_x for tab_x, account in previous_by_x.items() if account.name in scope_names)
        else:
            positions = all_positions
        tab_index_by_x = {tab_x: index for index, tab_x in enumerate(all_positions, 1)}
        frames = {}
        offline_positions: set[int] = set()
        unavailable_positions: set[int] = set()
        missing_slot_positions: set[int] = set()
        occluded_positions: dict[int, str] = {}
        rebind_evidence = EVIDENCE_DIR / date.today().isoformat() / "identity_rebind" / run_id()
        rebind_evidence.mkdir(parents=True, exist_ok=True)
        absent_positions = set(absent_positions)
        last_chrome_frame = None

        def report(event, *args, **details):
            self.event(event, *args, tab_index=actual_index, tab_x=tab_x, **details)

        def missing(reason, chrome=None):
            unavailable_positions.add(tab_x)
            missing_slot_positions.add(tab_x)
            if chrome is not None:
                chrome.save(rebind_evidence / f"tab_{actual_index}_x{tab_x}_missing.png")
            report("identity_rebind_missing_tab_skipped", reason=reason)

        def record_occlusion(*, mode):
            frames[tab_x] = frame
            occluded_positions[tab_x] = mode
            report("identity_rebind_occluded_page", previous_by_x[tab_x], mode=mode,
                   mapping_source="last_verified_tab_map")

        def observe_identity(frame, *, detect_offline):
            for _ in range(10):
                if detect_offline and login_prompt(self, frame):
                    offline_positions.add(tab_x)
                    report("identity_rebind_offline")
                    break
                if self.identity_visible_for_rebind(None, tab_x, frame):
                    return frame, True
                self.wait_interruptible(.8)
                frame = self.capture()
            return frame, False

        for tab_x in positions:
            actual_index = tab_index_by_x[tab_x]
            if tab_x in absent_positions:
                missing("requested_account_tab_absent")
                continue
            try:
                chrome_frame = self.capture()
                last_chrome_frame = chrome_frame
            except SafetyError as exc:
                if ('content surface is ambiguous: 0 visible regions' not in str(exc)
                        or not skip_unavailable):
                    raise
                # The previous tab may be white with no CEF child. Its
                # browser chrome and enrolled tab positions still exist.
                chrome_frame = last_chrome_frame
            if chrome_frame is not None:
                multi = "microclient_account_multi.bmp"
                found, _, left, _ = locate_template(self, multi, (0,0,1100,35), chrome_frame, .92)
                if found:
                    with Image.open(ASSETS / multi) as button:
                        occupied = left <= tab_x <= left + button.width
                    if occupied:
                        if not skip_unavailable:
                            raise PendingError(f"configured tab position {actual_index} is missing; account-multi control occupies x={tab_x}")
                        missing("account_multi_control_occupies_configured_slot", chrome_frame)
                        continue
            self.chrome_click(tab_x, 10, f"rebind_probe:{actual_index}")
            time.sleep(1.0)
            # A tab swap briefly removes the CEF content child on this client.
            # Keep the probe read-only until the unique surface reappears.
            for surface_retry in range(12):
                try:
                    frame = self.capture()
                    break
                except SafetyError as exc:
                    if 'content surface is ambiguous: 0 visible regions' not in str(exc):
                        raise
                    report('identity_rebind_surface_wait', attempt=surface_retry + 1)
                    self.wait_interruptible(.5)
            else:
                report('identity_rebind_surface_pending')
                unavailable_positions.add(tab_x)
                continue
            frame, identity_visible = observe_identity(frame, detect_offline=True)
            if tab_x in offline_positions:
                frame.save(rebind_evidence / f"tab_{actual_index}_x{tab_x}_offline.png")
                continue
            # Preserve an obscured mapping only on a fully enrolled tab.
            # Neither a reset confirmation nor a team room authorizes dismissal.
            if saved_map_valid and visible(self, "survival_reset_confirm_yes.bmp", (701,469,1151,719), frame, .92):
                record_occlusion(mode="survival_reset_confirm")
                continue
            if saved_map_valid and visible(self, "team_room_close.bmp", (1200,260,1280,340), frame):
                record_occlusion(mode="team_room")
                continue
            prior_active = self.active
            if not self.no_content_clicks and not identity_visible and max(self.identity_scores(frame).values(), default=-1.0) < .20:
                expected = previous_by_x[tab_x]
                self.active = expected
                try:
                    recovered = self.recover_known_page(expected, frame)
                except (PendingError, SafetyError) as exc:
                    recovered = False
                    report("identity_rebind_recovery_rejected", detail=str(exc))
                if recovered:
                    report("identity_rebind_recovered_page", expected)
                    frame, identity_visible = observe_identity(self.capture(), detect_offline=False)
                else:
                    self.active = prior_active
            if not identity_visible:
                identity_visible = self.identity_visible_for_rebind(None, tab_x, frame)
            if (not identity_visible and not self.healthy(frame) and saved_map_valid
                    and self.config.get("AutoRefreshWhiteTab", "0") == "1"):
                # Rebind used to reject a white CEF/Flash tab before it could
                # reach ``recover_white_tab``.  A one-time refresh is safe
                # only for a tab position covered by the last complete map;
                # the refreshed page is still required to pass the normal
                # identity/offline gates below before any content click.
                expected = previous_by_x[tab_x]
                self.active = expected
                report("identity_rebind_white_tab_refresh", expected)
                frame = self.recover_white_tab(expected)
                if login_prompt(self, frame):
                    offline_positions.add(tab_x)
                    frame.save(rebind_evidence / f"tab_{actual_index}_x{tab_x}_offline_after_refresh.png")
                    continue
                identity_visible = self.identity_visible_for_rebind(None, tab_x, frame)
            if not self.healthy(frame):
                if not skip_unavailable:
                    raise PendingError(f"tab position {actual_index} is unhealthy during identity rebind")
                unavailable_positions.add(tab_x)
                frame.save(rebind_evidence / f"tab_{actual_index}_x{tab_x}_unhealthy.png")
                reason = "unhealthy_after_identity" if identity_visible else "unhealthy"
                report("identity_rebind_unavailable_skipped", reason=reason)
                continue
            if not identity_visible:
                # A running arena/survival scene intentionally hides the
                # identity strip.  Preserve only a previously verified
                # position-to-account mapping; an arbitrary active page is
                # still pending and is never assigned by guesswork.
                active_mode = next(
                    (candidate for candidate in ("arena", "survival") if self._combat_active_visible(candidate, frame)),
                    None,
                )
                if active_mode is None and self.command_kind == "multi_solo" and saved_map_valid:
                    from hyol_quiz import result_visible, start_dialog_visible
                    if result_visible(self, frame):
                        active_mode = "quiz_result"
                    elif start_dialog_visible(self, frame):
                        active_mode = "quiz_start_dialog"
                    elif visible(self, 'survival_anchor.bmp', (201,69,601,419), frame, .92):
                        active_mode = "survival_page"
                if active_mode is None and self.command_kind in ("team1", "team2") and saved_map_valid:
                    # Team activity and its battle lobby can hide the normal
                    # identity strip. A scoped team command may preserve the
                    # last verified position only when an enrolled activity
                    # page or the enrolled leader battle control is visible.
                    if self._team_battle_start_visible(frame):
                        active_mode = "team_battle"
                    elif activity := self._visible_generic_activity(frame):
                        active_mode = f"team_activity:{activity}"
                if active_mode and saved_map_valid:
                    self.active = prior_active
                    record_occlusion(mode=active_mode)
                    continue
                report("identity_rebind_pending", reason="identity_strip_missing")
                frame.save(rebind_evidence / f"tab_{actual_index}_x{tab_x}_unknown.png")
                if skip_unavailable:
                    unavailable_positions.add(tab_x)
                    report("identity_rebind_unavailable_skipped", reason="identity_unknown")
                    continue
                raise PendingError(f"identity rebind could not verify tab x={tab_x}; page state is unknown")
            frame.save(rebind_evidence / f"tab_{actual_index}_x{tab_x}.png")
            frames[tab_x] = frame
        visible_frames = [(x, frame) for x, frame in frames.items() if x not in occluded_positions]
        # A disconnected position proves no role. In particular a prior
        # partial map/configured order cannot exclude its candidate name from
        # the visible tabs' joint assignment after tabs were reordered.
        online_only = verified_only or skip_unavailable
        require_observation(frames, "all tab positions are offline during identity rebind")
        from hyol_checkpoints import best_two_assignments
        scores = {x: self.identity_scores(frame) for x, frame in frames.items()}
        ranked = best_two_assignments((scores[x] for x, _ in visible_frames), [a.name for a in self.accounts])
        require_observation(ranked, "identity rebind produced no assignment")
        best_total, assignment = ranked[0]
        # A single visible tab can still have several plausible owners.
        assignment_gap = best_total - ranked[1][0] if len(ranked) > 1 else 1.
        rebound = [previous_by_x[x] for x in set(all_positions) - set(positions)]
        unavailable_positions.update(offline_positions)
        # A visible but blank/unidentified browser tab has no proven account
        # identity.  Do not pin the account formerly at that x before the
        # healthy tabs have been jointly assigned; tab reordering could put
        # that account in a different, healthy slot.
        if not online_only:
            rebound.extend(previous_by_x[tab_x] for tab_x in offline_positions)
        rebound.extend(previous_by_x[x] for x in sorted(occluded_positions))
        # Keep every candidate score for diagnosis, even on a rejected tie.
        matrix_path = rebind_evidence / "matrix.json"
        atomic_json(matrix_path, {f"position_{x}": row for x, row in scores.items()})
        for (tab_x, frame), column in zip(visible_frames, assignment, strict=True):
            account = self.accounts[column]
            row = scores[tab_x]
            if (row[account.name] < self.identity_assignment_threshold
                    and not self.identity_visible_for_rebind(account, tab_x, frame)):
                raise PendingError(f"identity rebind ambiguous at tab x={tab_x}: assigned={account.name} scores={row}")
            rebound.append(Account(account.index, account.name, tab_x))
        assigned_names = {account.name for account in rebound}
        if len(assigned_names) != len(rebound):
            raise PendingError("offline/occluded slot conflicts with an observed identity; keep original checkpoints")
        unknown_slot_positions = unavailable_positions - offline_positions
        if online_only:
            # A solo run can work with the positively identified tabs alone.
            # Never assign an unknown or missing slot to a leftover name.
            rebound = [a for a in rebound if a.tab_x not in unavailable_positions]
            if len({account.tab_x for account in rebound}) != len(rebound):
                raise PendingError("verified solo tabs conflict; no account content clicks")
        elif unknown_slot_positions and saved_map_valid:
            # Unknown tabs retain their last verified positions. Pairing
            # sorted slots with configured account order can silently swap two
            # obscured accounts and misattribute content clicks.
            rebound = preserve_unknown_tab_assignments(
                rebound, unknown_slot_positions, previous_by_x, set(self.by_name))
        elif unknown_slot_positions:
            raise PendingError("unknown tabs have no prior verified identity map")
        elif any(account.name not in assigned_names for account in self.accounts):
            raise PendingError("visible identity assignment could not uniquely reconcile missing browser tabs")
        if assignment_gap < self.identity_assignment_margin:
            raise PendingError(f"identity rebind global assignment gap too small: gap={assignment_gap:.6f}")
        if online_only and not rebound:
            raise PendingError("no positively identified online account")
        rebound.sort(key=lambda a: a.index)
        mapping = {a.name: a.tab_x for a in rebound}
        key = "verified_solo_tab_map" if verified_only else "tab_map"
        save_ledger_row(self.state.global_state, key, mapping, self.state.save_global)
        self.accounts = rebound
        self.by_name = {a.name: a for a in rebound}
        self.joint_identity_bound = {a.name for a in rebound if a.tab_x not in unavailable_positions}
        self.available_account_names = set(self.joint_identity_bound)
        self.event(
            "identity_rebound",
            mapping=mapping.copy(),
            scope=sorted(scope_names) if scope_names is not None else "all",
            offline_positions=sorted(offline_positions),
            unavailable_positions=sorted(unavailable_positions),
            missing_slot_positions=sorted(missing_slot_positions),
            occluded_positions={str(tab_x): mode for tab_x, mode in sorted(occluded_positions.items())},
            total_score=best_total,
            assignment_gap=assignment_gap,
            evidence_directory=str(rebind_evidence),
            matrix_evidence=str(matrix_path),
        )

    def recognize_two_passes(self) -> None:
        if self.account_mode == 'dynamic':
            from hyol_accounts import discover_accounts
            discover_accounts(self)
            require_observation(self.accounts, '未发现身份可核实的在线账号')
            self.state.global_state['stage'] = 'independent'
            self.state.global_state['recognize_completed_at'] = now_iso()
            self.state.save_global()
            return
        if self.enroll or not all(account.identity_path.exists() for account in self.accounts):
            self.enroll_identities()
        else:
            self.rebind_tabs_by_identity(skip_unavailable=True)
        eligible_accounts = self.available_accounts()
        eligible = [a.name for a in eligible_accounts]
        skipped = [a.name for a in self.accounts if a.name not in eligible]
        if skipped:
            self.event("recognize_unavailable_accounts_skipped", accounts=skipped, eligible=eligible)
        require_observation(eligible_accounts, "identity recognition found no online, positively identified account")
        failures: list[str] = []
        for pass_no in (1, 2):
            for account in eligible_accounts:
                try:
                    frame = self.switch_account(account, verify=True)
                    ok, scores = self.verify_identity(account, frame)
                    self.event("recognize_pass", account, pass_no=pass_no, ok=ok, scores=scores)
                    if not ok:
                        failures.append(f"{account.name}:pass{pass_no}")
                except PendingError as exc:
                    failures.append(f"{account.name}:pass{pass_no}:{exc}")
                    self.event("recognize_pending", account, pass_no=pass_no, detail=str(exc))
        if failures:
            raise PendingError("identity recognition incomplete: " + "; ".join(failures))
        self.state.global_state["stage"] = "independent"
        self.state.global_state["recognize_completed_at"] = now_iso()
        self.state.save_global()
        self.event("stage_complete", stage="recognize", content_clicks=self.content_click_count)

    def available_accounts(self) -> list[Account]:
        names = getattr(self, "available_account_names", None)
        offline = getattr(self, 'disconnected_accounts', set())
        return [account for account in self.accounts if account.name not in offline
                and (names is None or account.name in names)]

    def combat_eligible_accounts(self) -> list[Account]:
        # A generic current-window client has already verified its selected
        # tab highlight and deliberately has no configured identity assets.
        if self.generic_current_tab_x is not None:
            return list(self.accounts)
        return self.available_accounts()

    def content_guard(
        self,
        account: Account,
        page_anchors: Iterable[str] = (),
        anchor_threshold: float | None = None,
    ) -> Image.Image:
        anchors = tuple(page_anchors)
        deadline = time.monotonic() + 30.
        while True:
            try:
                return self._content_guard_once(account, anchors, anchor_threshold)
            except SafetyError as exc:
                message = str(exc)
                retry = message.startswith('page anchor guard failed:')
                hidden = message.startswith('identity and page-anchor guard failed: scores={} ')
                if (retry or hidden) and not {'treasure_battle_victory.bmp', 'treasure_result_anchor.bmp',
                                             'treasure_reward_title_20261030.bmp'}.isdisjoint(anchors):
                    # This result auto-closes. Its owner reconciles a still-new
                    # action against the fresh world/battle frame; waiting here
                    # for the old banner to return strands all other accounts.
                    self.event('treasure_result_guard_changed',account,
                               detail='挖宝结算画面已变化，交回原流程核对；未发送确认')
                    raise
                if hidden:
                    # Modal pages hide the role strip. Observe a repaint only
                    # while the previously named account's exact tab remains
                    # selected; never move a tab or relax a recognition score.
                    frame = getattr(self, '_last_frame', None)
                    mapping = self._saved_tab_mapping()
                    try:
                        retry = (self.active == account and frame is not None
                                 and isinstance(mapping, dict)
                                 and mapping.get(account.name) == account.tab_x
                                 and self._generic_active_tab_x(frame) == account.tab_x)
                    except (PendingError, SafetyError):
                        retry = False
                if not retry or time.monotonic() >= deadline:
                    frame = getattr(self, '_last_frame', None)
                    if frame is not None and self.active == account:
                        scope = getattr(self, '_task_observation', None)
                        try:
                            evidence = self.save_raw_evidence(frame, account, 'content_guard_failure', 'pending')
                            self.event('content_guard_pending', account, detail=message,
                                       task=scope[1] if scope and scope[0] == account else None,
                                       evidence=str(evidence))
                        except OSError:
                            pass  # Preserve the original guard failure.
                    raise
                self.event("page_anchor_retry", account, detail=str(exc))
                self.wait_interruptible(.2)

    def _content_guard_once(
        self,
        account: Account,
        page_anchors: Iterable[str] = (),
        anchor_threshold: float | None = None,
    ) -> Image.Image:
        context = getattr(self, 'run_context', None)
        if context:
            account = context.resolve(self, account)
        blocked = getattr(self, '_stalled_accounts', {}).get(account.name)
        if blocked:
            raise BattleStalled(blocked, account)
        self.ensure_window()
        if self.active != account:
            raise SafetyError("content click attempted without active account lease")
        frame = self.capture()
        if context and context.binding and not context.probing and not context.layout_matches(frame):
            raise PendingError('标签布局在动作前改变，未发送内容点击')
        if self.generic_current_tab_x is not None and not self._generic_current_tab_is_active(frame):
            raise SafetyError("current browser tab changed during generic current-window run")
        pending_if(login_prompt(self, frame), "account is offline and requires manual login; content clicks disabled")
        anchors = list(page_anchors)
        from hyol_treasure_recognition import trap_layout, ROIS as TRAP_ANCHOR_ROIS
        trap = trap_layout(frame, getattr(self, 'templates', None))
        if any(name in TRAP_ANCHOR_ROIS for name in anchors) and trap is None:
            raise SafetyError('挖宝埋伏文字、按钮及两侧边框未同时核实，禁止点击')
        if any(name.startswith(('puzzle_','training_record_','anniversary_')) for name in anchors):
            from hyol_puzzle_backend import require_account_tab
            activity=('限时签到' if any(name.startswith('anniversary_') for name in anchors)
                      else '修行录' if any(name.startswith('training_record_') for name in anchors) else '拼图')
            require_account_tab(self, account, frame,activity=activity)
        anchor_ok = False
        for name in anchors:
            if name == "arena_battle_frame_anchor.bmp" and self._battle_hud_visible(frame):
                # The shared pair stays visible when a tooltip/animation hides
                # the old arena frame patch. Require both on this fresh guarded
                # frame before allowing the already scoped battle control.
                anchor_ok = True
                break
            if name == "target_card_actions.bmp":
                # Recheck the full overlay at every input guard, not just its
                # generic red X; the magnifier contains no character identity.
                if self._target_card_visible(frame):
                    anchor_ok = True
                continue
            # The home-map leave control is a small bottom-right glyph.  A
            # full-client NCC search dilutes its score with dynamic map
            # pixels, so keep the safety check in the same bounded ROI used by
            # prepare/recovery rather than widening the click area.
            roi = (1800, 930, 1920, 1032) if name == "home_leave.bmp" else TRAP_ANCHOR_ROIS.get(name, GUARD_ANCHOR_ROIS.get(name, VIEW))
            if visible(self, name, roi, frame, anchor_threshold):
                anchor_ok = True
                break
        saved_map = self._saved_tab_mapping()
        if (not anchors and visible(self, "team_room_close.bmp", (1200,260,1280,340), frame)
                and isinstance(saved_map, dict) and saved_map.get(account.name) == account.tab_x):
            # A verified team-room shell hides the identity strip. Allow only
            # the no-anchor cleanup path (prepare_main) to proceed; the caller
            # must still close the matched room X before content actions.
            return frame
        if self.generic_current_tab_x is not None:
            ok, scores = True, {account.name: 1.0}
            reference = getattr(self, '_verified_current_mask', None)
            if reference is not None and (trap is not None or self.main_ready(frame)):
                if isinstance(getattr(self, '_dynamic_identity_materials', None), dict):
                    # Automatic binding already checks server and role glyphs
                    # separately, the .92 floor, .08 ambiguity gap and exact
                    # selected tab. Use that same rule at dispatch: a second
                    # whole-strip F1 incorrectly includes changing map pixels
                    # to the right of a short role name on escort delivery.
                    ok, scores = self.verify_identity(account, frame)
                else:
                    from hyol_checkpoints import current_identity_mask
                    current = current_identity_mask(frame, self.templates)
                    ok = mask_f1(reference, current) >= .92
                if not ok:
                    raise SafetyError('当前入口已关联账号的身份发生变化，禁止点击')
            elif trap is not None:
                ok, scores = self.verify_identity(account, frame)
        else:
            ok, scores = self.verify_identity(account, frame)
        if trap is not None and not ok:
            raise SafetyError('挖宝埋伏页账号身份未核实，页面边框不能替代身份校验')
        if not ok and not anchor_ok:
            raise SafetyError(f"identity and page-anchor guard failed: scores={scores} anchors={anchors}")
        if anchors and not anchor_ok:
            raise SafetyError(f"page anchor guard failed: {anchors}")
        return frame

    def save_evidence(self, frame: Image.Image, account: Account, label: str, phase: str) -> Path:
        folder = EVIDENCE_DIR / date.today().isoformat() / slug(account.name)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now():%H%M%S_%f}_{phase}_{label}.jpg"
        frame.save(path, quality=82)
        return path

    def save_raw_evidence(self, frame: Image.Image, account: Account, label: str, phase: str) -> Path:
        """Persist a lossless frame for OCR/template enrollment evidence."""
        folder = EVIDENCE_DIR / date.today().isoformat() / slug(account.name)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{datetime.now():%H%M%S_%f}_{phase}_{label}.png"
        frame.save(path)
        return path

    def click_point(
        self,
        account: Account,
        x: int,
        y: int,
        label: str,
        anchors: Iterable[str],
        irreversible: bool = False,
        anchor_threshold: float | None = None,
        frame_predicate: Callable[[Image.Image], bool] | None = None,
    ) -> None:
        if getattr(self, 'run_context', None):
            account = self.run_context.resolve(self, account)
        pending_if(self.no_content_clicks, "content clicks disabled by invocation")
        if not (0 <= x < EXPECTED_WINDOW[2] and VIEW[1] <= y < EXPECTED_WINDOW[3]):
            raise SafetyError(f"content click outside trusted client: {x},{y}")
        self.check_input_pause()
        target_geometry = getattr(self, "_capture_geometry", None)
        before = self.content_guard(account, anchors, anchor_threshold=anchor_threshold)
        if frame_predicate is not None and not frame_predicate(before):
            raise TargetPreconditionChanged("target precondition changed before click")
        if target_geometry is not None and target_geometry != getattr(self, "_capture_geometry", None):
            raise SafetyError("game geometry changed since target detection; discard stale target")
        evidence = None
        if irreversible:
            if self.state.action_status(account.name, label) == "pending":
                raise PendingError(f"irreversible action {label} has unknown prior outcome; refusing duplicate click")
            evidence = self.save_evidence(before, account, label, "before")
            save_input_intent(self.state, account.name, label, evidence)
        physical_x, physical_y = self.screen_point(x,y) if hasattr(self,"screen_point") else (x,y)
        self.check_input_pause()
        def before_down():
            self.check_input_pause()
            if hasattr(self, 'screen_point') and self.screen_point(x, y) != (physical_x, physical_y):
                raise SafetyError('game geometry changed during hover; discard stale target')
        Win32.click(physical_x, physical_y, expected_hwnd=self.hwnd, before_down=before_down)
        self.click_count += 1
        self.content_click_count += 1
        target = dict(target=label, x=x, y=y)
        if irreversible:
            # The following capture can fail on focus loss after mouse-up.
            # Preserve positive send evidence first; the outcome stays pending.
            self.event('content_input_dispatched', account, **target,
                       before_hash=image_hash(before),irreversible=True,
                       evidence=str(evidence),outcome='pending')
        time.sleep(0.35)
        after = self.capture()
        self.event("content_click", account, **target,
                   before_hash=image_hash(before), after_hash=image_hash(after),
                   irreversible=irreversible, evidence=str(evidence) if evidence else "")

    def commit_action(self, account: Account, label: str, detail: str) -> None:
        self.state.set_action(account.name, label, "done", detail)
        self.event("irreversible_committed", account, target=label, detail=detail)

    def _scaled_match_size(self):
        store = getattr(self, 'templates', None)
        if getattr(store, 'last_match_source', None) == 'template_scaled':
            return store.last_match_size
        return None

    def click_template(
        self,
        account: Account,
        name: str,
        roi: tuple[int, int, int, int],
        dx: int,
        dy: int,
        label: str,
        anchors: Iterable[str],
        irreversible: bool = False,
        threshold: float | None = None,
        anchor_threshold: float | None = None,
        frame_predicate: Callable[[Image.Image], bool] | None = None,
    ) -> bool:
        anchors = tuple(anchors)
        self.last_click_rejection=None
        deadline = time.monotonic() + max(0., min(5., float(self.config.get("RecognitionRetrySeconds", "1.2"))))
        while True:
            frame = self.content_guard(account, anchors, anchor_threshold=anchor_threshold)
            if frame_predicate is not None and not frame_predicate(frame):
                self.last_click_rejection=dict(target=name,reason='precondition_changed')
                return False
            ok, score, x, y = self.active_template(name, roi, frame, threshold=threshold)
            if ok or time.monotonic() >= deadline:
                break
            self.event("recognition_retry", account, target=name, score=score, detail="重新采样，未发送点击")
            self.wait_interruptible(.2)
        if not ok:
            self.last_click_rejection=dict(target=name,reason='not_found')
            return False
        scaled = Scheduler._scaled_match_size(self)
        detection = getattr(self, "last_detection", None)
        if detection is not None and detection.source != "template" and detection.box is not None:
            # Model-only observations need an independent frame before input.
            original_box = detection.box
            self.wait_interruptible(.2)
            frame = self.content_guard(account, anchors, anchor_threshold=anchor_threshold)
            if not self.active_template(name, roi, frame, threshold=threshold)[0]:
                return False
            from hyol_recognition import iou
            detection = self.last_detection
            if detection.box is None or iou(original_box, detection.box) < .5:
                return False
            x, y, right, bottom = detection.box
            shape = self.templates.load(ASSETS / name).shape
            dx, dy = round(dx*(right-x)/shape[1]), round(dy*(bottom-y)/shape[0])
            x, y = round(x), round(y)
        elif scaled:
            # The browser may keep controls at native resolution as the
            # viewport changes. Map offsets in the same space as the match.
            height, width = self.templates.load(ASSETS / name).shape[:2]
            dx, dy = round(dx*scaled[1]/width), round(dy*scaled[0]/height)
        self.event("template_match", account, template=name, score=score, x=x, y=y)
        def target_still_current(fresh):
            if frame_predicate is not None and not frame_predicate(fresh):
                return False
            ok, _score, fresh_x, fresh_y = self.active_template(name, roi, fresh, threshold=threshold)
            return (ok and (fresh_x, fresh_y) == (x, y)
                    and Scheduler._scaled_match_size(self) == scaled)
        try:
            self.click_point(account, x + dx, y + dy, label, anchors, irreversible,
                             anchor_threshold=anchor_threshold, frame_predicate=target_still_current)
        except TargetPreconditionChanged:
            self.last_click_rejection=dict(target=name,reason='precondition_changed')
            return False
        return True

    def _poll(self, seconds, condition, *, expired=False):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.check_stop()
            if result := condition():
                return result
            time.sleep(0.2)
        return expired

    def wait_template(self, name: str, roi: tuple[int, int, int, int], seconds: float, threshold: float | None = None) -> bool:
        return self._poll(seconds, lambda: visible(self, name, roi, threshold=threshold))

    def _battle_auto_on_visible(self, frame: Image.Image | None = None) -> bool:
        """Accept both known live skins for an already-enabled auto battle."""
        frame = frame or self.capture()
        return (
            visible(self, "battle_auto_on.bmp", BATTLE_AUTO_ROI, frame)
            or self.template("battle_auto_on_current.bmp", BATTLE_AUTO_ROI, frame, threshold=0.90)[0]
            or visible(self, "battle_auto_on_current_core.bmp", BATTLE_AUTO_ROI, frame, threshold=0.95)
        )

    def _wait_battle_auto_on(self, seconds: float = 5) -> bool:
        return self._poll(seconds, self._battle_auto_on_visible)

    def wait_absent(self, name: str, roi: tuple[int, int, int, int], seconds: float, threshold: float | None = None) -> bool:
        return self._poll(seconds, lambda: not visible(self, name, roi, threshold=threshold))

    def main_ready(self, frame: Image.Image | None = None) -> bool:
        frame = frame or self.capture()
        from hyol_treasure_recognition import trap_layout
        if trap_layout(frame, getattr(self, 'templates', None)) is not None:
            return False
        from hyol_navigation import content_loading_visible
        if content_loading_visible(self, frame):
            return False
        if login_prompt(self, frame):
            return False
        # anchor_bottom_menu.bmp contains one account's character portrait and is
        # deliberately excluded from the shared-tab gate. These two anchors are
        # account-neutral and live in independent parts of the main page.
        top = visible(self, "anchor_top_menu.bmp", (500,69,1500,189), frame)
        right = visible(self, "anchor_right_panel.bmp", (1569,289,1919,489), frame)
        if not top or not right:
            return False
        from hyol_navigation import group_card_result_visible
        if group_card_result_visible(self, frame):
            return False
        from hyol_navigation import home_visible
        return not any_visible(self, frame, Scheduler.MAIN_OVERLAYS) and not home_visible(self, frame)

    MAIN_OVERLAYS = (
        ("quiz_page.bmp", (820, 380, 1060, 450)),
        ("arena_matching_anchor.bmp", (601, 349, 1201, 751)),
        ("arena_rankup_confirm.bmp", (801, 600, 1101, 760)),
        ("arena_defeat_confirm.bmp", (801, 580, 1101, 760)),
        *BATTLE_AUTO_PROBES,
        ("arena_ready_anchor.bmp", (851, 199, 1451, 449)),
        ("mail_ready_anchor.bmp", (801, 199, 1101, 369)),
        ("mail_warehouse_anchor.bmp", (801, 199, 1101, 389)),
        ("welfare_close.bmp", (1301, 219, 1451, 369)),
        ("welfare_title_current.bmp", (1120,230,1320,380)),
        ('anniversary_shell_20261105.bmp', (540,270,620,330)),
        ("daruma_weekend_page.bmp", (850,230,1180,360)),
        ('interference_recharge_title_20261022.bmp',(900,235,1250,325)),
        ("daily_practice_anchor.bmp", (951, 119, 1501, 369)),
        ("survival_anchor.bmp", (201, 69, 601, 419)),
        ("wanted_team_anchor.bmp", (500, 200, 1450, 850)),
        ("strong_approach_anchor.bmp", TEAM_PAGE_ROI),
        ('strong_reward_label_core_current.bmp', (650,790,980,850)),
        ("rescue_jinchuriki_anchor.bmp", TEAM_PAGE_ROI),
        ("team_pvp_anchor.bmp", TEAM_PAGE_ROI),
        ("team_activity_close.bmp", (1350, 180, 1750, 350)),
        ("limited_activity_close.bmp", (1300, 180, 1500, 330)),
        ("team_result_confirm.bmp", (650, 400, 1250, 850)),
        (TEAM_REWARD_RESULT_TEMPLATE, TEAM_REWARD_RESULT_ROI),
        ('team_reward_result_header_current.bmp', (780,340,1140,470)),
        ('strong_score_title_20261109.bmp', (780,230,1140,370)),
        ("team_return_anchor.bmp", TEAM_PAGE_ROI),
        (TEAM_BATTLE_START_TEMPLATE, TEAM_BATTLE_START_ROI),
        ("team_room_close.bmp", (1200, 260, 1280, 340)),
        ("team_instance_close.bmp", (1370, 240, 1460, 330)),
        ("market_anchor.bmp", (651, 69, 1251, 319)),
        ("market_dialog_close_current.bmp", (1100, 350, 1250, 500)),
        ("start_game_button.bmp", (701, 569, 1251, 869)),
        ("hot_spring_title_current.bmp", (780, 230, 1100, 430)),
        ("managed_settings_title_current.bmp", (750,190,1170,290)),
    )

    def _activity_notice_close_match(
        self, frame: Image.Image | None = None
    ) -> tuple[str, float, int, int, float, int, int] | None:
        """Return a verified close-X match, including bounded scale drift."""
        frame = frame or self.capture()
        # 20261105 ZCode: the black-market merchant card draws the same
        # verified red X about 5px further left (caught live at 0.9872 with
        # its left columns clipped by the old 1865 edge), so widen the
        # bounded search window instead of lowering any threshold.
        roi = (1845, 700, 1919, 780)
        # This round X is shared by enrolled merchant and group notices.
        # Duel notifications use the same design at a larger native size.
        # Require a known notice body before matching either exact button.
        if self._activity_notice_anchor(frame) is not None:
            for name in ('activity_notice_merchant_close_current.bmp',
                         'activity_notice_round_large_close_current.bmp',
                         'activity_notice_cross_server_close_20261104.bmp'):
                matched, score, x, y = self.template(name, roi, frame, threshold=.98)
                if matched:
                    asset = self.templates.load(ASSETS / name)
                    return name, score, x, y, 1.0, int(asset.shape[1]), int(asset.shape[0])
        # Current clients render a dark one-pixel border around the X.  Keep
        # both exact assets as the first choice.  Some activity cards are
        # painted at 1.2x in the fixed client, so retry the same two assets at
        # a small, bounded scale set rather than lowering an unbounded NCC
        # threshold or clicking on color alone.
        for name in ("activity_notice_close_current.bmp", "activity_notice_close.bmp"):
            matched, score, x, y = self.template(name, roi, frame)
            if matched:
                asset = self.templates.load(ASSETS / name)
                return name, score, x, y, 1.0, int(asset.shape[1]), int(asset.shape[0])
        crop = np.asarray(frame.crop(roi).convert("L"), dtype=np.float64)
        for name in ("activity_notice_close_current.bmp", "activity_notice_close.bmp"):
            asset = self.templates.load(ASSETS / name)
            for scale in (1.15, 1.20, 1.25):
                width = max(2, round(asset.shape[1] * scale))
                height = max(2, round(asset.shape[0] * scale))
                resized = np.asarray(
                    Image.fromarray(asset.astype(np.uint8)).resize(
                        (width, height), Image.Resampling.BICUBIC
                    ),
                    dtype=np.float64,
                )
                score, x, y = ncc(crop, resized)
                if score >= 0.90 and x >= 0 and y >= 0:
                    return name, score, roi[0] + x, roi[1] + y, scale, width, height
        return None

    def _activity_notice_close_template(self, frame: Image.Image | None = None) -> str | None:
        """Return the verified close-X asset for the current notice rendering."""
        match = self._activity_notice_close_match(frame)
        return match[0] if match else None

    def _activity_notice_anchor(self, frame: Image.Image) -> str | None:
        name = 'activity_notice_cross_server_anchor_20261104.bmp'
        if (ASSETS/name).is_file() and visible(self, name, (1680,730,1919,930), frame, threshold=.98):
            return name
        name = 'activity_notice_merchant_title_current.bmp'
        if visible(self, name, (1680,700,1880,760), frame, threshold=.98):
            return name
        if self.template('activity_notice_anchor.bmp', (1680,730,1919,930), frame, threshold=.50)[0]:
            return 'activity_notice_anchor.bmp'
        return None

    def clear_transient_notifications(self, account: Account, frame: Image.Image | None = None) -> Image.Image:
        """Close only positively identified lower-right activity notices via their own X."""
        frame = frame or self.capture()
        # Direct execution of the user's preformed pairs needs no friend
        # invitations. Preserve these optional cards; task targets retain
        # their own page, identity and fresh-frame click guards.
        if getattr(self, 'config', {}).get('PreserveActivityNotices', '0') == '1':
            return frame
        from hyol_navigation import content_loading_visible
        pending_if(content_loading_visible(self, frame), '资源加载遮罩仍在进行，未点击下层活动通知')
        notice_roi = (1680, 730, 1919, 930)
        # Same widened close window as _activity_notice_close_match (20261105).
        close_roi = (1845, 700, 1919, 780)
        # The current Flash client can repaint the notice card with a lower
        # NCC score (the observed live rendering is about 0.624).  Keep this
        # relaxed cutoff confined to the small notification ROI and require
        # its dedicated close-X match before any click is allowed.
        notice_threshold = 0.50
        # A paused client can accumulate the full notification badge queue
        # (seven cards were observed live). Keep a finite ceiling, but allow
        # the verified card, X, and changed-frame loop to drain that queue.
        for _ in range(12):
            pending_if(content_loading_visible(self, frame), '活动通知清理途中出现资源加载遮罩，保留页面')
            notice_anchor = self._activity_notice_anchor(frame)
            notice = notice_anchor is not None
            close_match = self._activity_notice_close_match(frame)
            close_name = close_match[0] if close_match else None
            if notice and not close_name:
                raise PendingError("lower-right activity notice is visible but its verified X is missing")
            if not notice:
                return frame
            notice_hash_before = image_hash(frame.crop(notice_roi))
            if close_match[4] == 1.0:
                require_click(self, account, close_name, close_roi, close_match[5] // 2, close_match[6] // 2,
                              "close_lower_right_activity_notice", [notice_anchor, close_name],
                              frame_predicate=lambda fresh: not content_loading_visible(self, fresh) and self._activity_notice_anchor(fresh) is not None,
                              missing="lower-right activity notice X disappeared before click")
            else:
                _name, score, x, y, _scale, width, height = close_match
                self.event(
                    "template_match",
                    account,
                    template=close_name,
                    score=score,
                    x=x,
                    y=y,
                    scaled=True,
                )
                self.click_point(
                    account,
                    x + width // 2,
                    y + height // 2,
                    "close_lower_right_activity_notice",
                    [notice_anchor],
                    anchor_threshold=notice_threshold,
                    frame_predicate=lambda fresh: (not content_loading_visible(self, fresh)
                        and self._activity_notice_anchor(fresh) is not None
                        and (current := self._activity_notice_close_match(fresh)) is not None
                        and current[2:4] == close_match[2:4]),
                )
            self.event("activity_notice_closed", account, location="lower_right")
            replacement = False
            for settle_index in range(12):
                self.wait_interruptible(0.5)
                next_frame = self.capture()
                notice_after = self._activity_notice_anchor(next_frame) is not None
                close_after = self._activity_notice_close_match(next_frame)
                if not notice_after:
                    if close_after:
                        self.event('activity_notice_deferred', account,
                                   detail='原已识别通知已消失；剩余卡片正文未知，保留卡片且不再点击')
                    return next_frame
                if (
                    notice_after
                    and close_after
                    and image_hash(next_frame.crop(notice_roi)) != notice_hash_before
                ):
                    # A different activity card may be queued in the same
                    # slot.  Process it in the next bounded iteration, but do
                    # not click again while the same card is still settling.
                    frame = next_frame
                    replacement = True
                    break
                if settle_index == 11:
                    if notice_after and close_after:
                        # Some queued cards reuse nearly identical artwork,
                        # and Flash can also ignore the first reversible X
                        # click while repainting.  Re-enter the bounded outer
                        # loop only while both the notice and its dedicated X
                        # are freshly matched.  The finite outer-card limit
                        # prevents an infinite or coordinate-only retry.
                        frame = next_frame
                        replacement = True
                        self.event(
                            "activity_notice_retry",
                            account,
                            reason="verified_notice_and_close_remained_after_settle",
                        )
                        break
                    raise PendingError("lower-right activity notice did not settle after verified close")
            if replacement:
                continue
        raise PendingError("lower-right activity notices remained after 12 verified closes")

    def _target_card_visible(self, frame: Image.Image) -> bool:
        return (
            visible(self, "target_card_actions.bmp", TARGET_CARD_ACTIONS_ROI, frame, threshold=.96)
            and visible(self, "target_card_close.bmp", TARGET_CARD_CLOSE_ROI, frame, threshold=.96)
            and visible(self, "anchor_right_panel.bmp", (1569, 289, 1919, 489), frame)
            and not self._combat_active_visible("arena", frame)
        )

    # The first two shells need an independent X already on the initial
    # frame. The settings page probes it at the guarded click only.
    _RECOVERABLE_PANELS = (
        ('daruma_weekend_page.bmp', (850,230,1180,360), 'daruma_weekend_close.bmp', (1290,260,1420,370),
         16, 'weekend_shell_close_recover', True, '周末活动页面关闭前变化，保留原任务', '周末活动页面关闭尚未确认'),
        ('welfare_title_current.bmp', (1120,230,1320,380), 'welfare_close_current.bmp', (1320,250,1450,350),
         18, 'welfare_shell_close_recover', True, '福利页面关闭前变化，未点击购买', '福利页面关闭尚未确认'),
        ('managed_settings_title_current.bmp', (750,190,1170,290), 'managed_settings_close_current.bmp', (1320,230,1450,330),
         18, 'managed_settings_close_recover', False, '托管设置页关闭前变化，保留原任务', '托管设置页关闭尚未确认'),
    )

    def _close_recoverable_panel(self, account, frame):
        for page, area, close, roi, offset, label, check, missing, stuck in self._RECOVERABLE_PANELS:
            if not visible(self, page, area, frame, threshold=.98):
                continue
            if check and not visible(self, close, roi, frame, threshold=.98):
                continue
            require_click(self, account, close, roi, offset, offset, label, [page],
                          threshold=.98, anchor_threshold=.98, missing=missing)
            require_observation(self.wait_absent(page, area, 5, threshold=.98), stuck)
            return True
        return False

    def prepare_main(self, account: Account, clear_notifications: bool = True) -> None:
        from hyol_navigation import leave_hot_spring
        leave_hot_spring(self, account)
        for _ in range(5):
            frame = self.content_guard(account)
            if visible(self, 'interference_recharge_title_20261022.bmp',(900,235,1250,325),frame,threshold=.98):
                from hyol_identity_overlays import dismiss_identity_overlays
                dismiss_identity_overlays(self,account,frame,only_kind='recharge_activity')
                continue
            if self._close_recoverable_panel(account, frame):
                continue
            if Scheduler.dismiss_unsolicited_team_invite(self, account, frame):
                continue
            if self._target_card_visible(frame):
                require_dismissal(self, account, "target_card_close.bmp", TARGET_CARD_CLOSE_ROI, 15, 16,
                                  "target_card_close_recover", ["target_card_actions.bmp"], threshold=.96,
                                  missing="角色信息浮层关闭按钮消失，未点击其他位置", stuck="角色信息浮层关闭未确认，未重复点击")
                self.event("target_card_closed", account, detail="已关闭遮挡日常秘炼的角色信息浮层")
                continue
            if self.main_ready(frame):
                if clear_notifications:
                    frame = self.clear_transient_notifications(account, frame)
                    if not self.main_ready(frame):
                        continue
                return
            from hyol_navigation import home_visible
            if home_visible(self, frame):
                require_dismissal(self, account, "home_leave.bmp", (1800, 930, 1920, 1032), 15, 17,
                                  "home_leave_recover", ["home_leave.bmp"], missing="home-map leave control disappeared",
                                  seconds=6, stuck="home-map leave control remained after click")
                continue
            if self.template("market_dialog_close_current.bmp", (1100, 350, 1250, 500), frame, threshold=0.88)[0]:
                require_dismissal(self, account, "market_dialog_close_current.bmp", (1100, 350, 1250, 500), 25, 25,
                                  "market_dialog_close_recover", ["market_dialog_close_current.bmp"], threshold=.88,
                                  missing="market NPC dialog close disappeared", stuck="market NPC dialog remained after recovery X")
                continue
            if visible(self, "friends_panel_close.bmp", (1870, 260, 1920, 350), frame):
                # A failed friend-row probe must leave the account on the
                # verified main page before the next retry or tab switch.
                require_click(self, account, "friends_panel_close.bmp", (1870, 260, 1920, 350), 20, 20,
                              "friends_panel_close_recover", ["friends_panel_close.bmp"],
                              missing="friends panel recovery X disappeared")
                if not self.wait_absent("friends_panel_close.bmp", (1870, 260, 1920, 350), 5):
                    raise PendingError("friends panel remained after recovery X")
                continue
            if self.template("team_room_close.bmp", (1200, 260, 1280, 340), frame)[0]:
                # A previously verified Team1/Team2 room may still be open
                # when a later per-account module starts.  Closing the room
                # through its matched X is a reversible view cleanup; it does
                # not dissolve the team or repeat any invitation.
                require_click(self, account, "team_room_close.bmp", (1200, 260, 1280, 340), 20, 20,
                              "team_room_close_recover", ["team_room_close.bmp"],
                              missing="team-room recovery X disappeared")
                if not self.wait_absent("team_room_close.bmp", (1200, 260, 1280, 340), 5):
                    raise PendingError("team room remained after recovery X")
                continue
            if visible(self, "limited_activity_close.bmp", (1300, 180, 1500, 330), frame):
                # The daily/limited activity catalogue is a reversible
                # navigation shell. Close it only through its matched X so a
                # later module can safely return to the verified main page.
                require_dismissal(self, account, "limited_activity_close.bmp", (1300, 180, 1500, 330), 20, 20,
                                  "limited_activity_close_recover", ['daily_practice_anchor.bmp', 'rescue_jinchuriki_anchor.bmp',
                                                                     'team_pvp_anchor.bmp', 'limited_activity_close.bmp'],
                                  missing="限时活动目录关闭按钮消失", stuck="限时活动目录关闭按钮仍存在")
                continue
            if visible(self, "startup_popup_close.bmp", (1101, 219, 1501, 489), frame):
                self.click_template(account, "startup_popup_close.bmp", (1101, 219, 1501, 489), 8, 8, "startup_popup_close", ["startup_popup_close.bmp"])
                continue
            if visible(self, "startup_weekly_ok.bmp", (701, 719, 1201, 1031), frame):
                self.click_template(account, "startup_weekly_ok.bmp", (701, 719, 1201, 1031), 62, 21, "startup_weekly_ok", ["startup_weekly_ok.bmp"])
                continue
            raise PendingError("main anchors missing and no known popup is present")
        require_observation(self.main_ready(), "main page did not stabilize")

    def run_module(self, account: Account, name: str, fn: Callable[[Account], None]) -> None:
        module_done = self.state.module_status(account.name, name) == "done"
        if module_done and not self._daily_receipts_complete(account, name):
            module_done = False
            reason = 'daily_online_requires_three_claims' if name == "welfare" else 'unresolved_mail_claim'
            self.event("module_repair_required", account, module=name, reason=reason)
        if module_done:
            try:
                if name != "managed" and self.state.module_status(account.name, "managed") == "done":
                    self.exit_managed_for_market(account)
                self.switch_account(account)
            except PendingError as exc:
                if isinstance(exc, AccountOffline):
                    raise
                blocked = f"completed module {name} has an uncleared or unidentified page: {exc}"
                self.event("module_done_cleanup_pending", account, module=name, detail=blocked)
                raise LeaseBlocked(blocked)
            if not self.ensure_account_main_before_release(account, name):
                blocked = f"completed module {name} did not return through a verified X"
                self.event("module_done_cleanup_pending", account, module=name, detail=blocked)
                raise LeaseBlocked(blocked)
            self.event("module_skip_done", account, module=name, cleanup="main_verified")
            return
        self.state.set_module(account.name, name, "running")
        self.event("module_start", account, module=name)
        delays = (5, 30, 300)
        completed = False
        detail = "module did not pass its page/template safety gates"
        for attempt, delay in enumerate(delays, 1):
            clicks_before_attempt = self.content_click_count
            try:
                if name != "managed" and self.state.module_status(account.name, "managed") == "done":
                    # Managed mode can keep an account in an auto-battle screen
                    # where identity is not visible.  Leave it only through the
                    # verified exit control before attempting another module.
                    self.exit_managed_for_market(account)
                self.switch_account(account)
                fn(account)
                completed = True
                detail = ""
                break
            except WelfareNotReady as exc:
                detail = str(exc)
                self.event("welfare_not_ready", account, detail=detail)
                break
            except AccountOffline:
                raise
            except PendingError as exc:
                detail = str(exc)
                self.event("module_retry", account, module=name, attempt=attempt, detail=str(exc))
                if self.content_click_count > clicks_before_attempt:
                    self.event("module_no_repeat_after_click", account, module=name, attempt=attempt, detail=str(exc))
                    break
                if attempt < len(delays):
                    self.wait_interruptible(delay)
            except SafetyError as exc:
                detail = str(exc)
                self.event("module_safety_pending", account, module=name, attempt=attempt, detail=str(exc))
                break
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"
                self.event("module_exception_pending", account, module=name, attempt=attempt, detail=detail)
                break
        if not self.ensure_account_main_before_release(account, name):
            blocked = f"{name} did not return through a verified X; account lease retained"
            self.state.set_module(account.name, name, "quarantined", blocked)
            self.state.add_pending(account.name, name, blocked)
            raise LeaseBlocked(blocked)
        if completed:
            self.state.set_module(account.name, name, "done")
            self.event("module_done", account, module=name)
        else:
            self.state.set_module(account.name, name, "pending", detail)
            self.state.add_pending(account.name, name, detail)
            self.event("module_pending", account, module=name, detail=detail)

    def ensure_account_main_before_release(self, account: Account, module: str) -> bool:
        # This is the central no-drag/no-cross-account invariant: a lease is not
        # released and no other tab is selected until the current activity has
        # closed through a positively identified X and the main page is stable.
        if self.active != account:
            self.event("lease_release_blocked", account, module=module, reason="active_account_not_proven")
            return False
        for attempt in range(1, 4):
            self.check_stop()
            frame = self.capture()
            if module == 'survival':
                actions = getattr(getattr(self, 'state', None), 'accounts', {}).get(
                    account.name, {}).get('actions', {})
                if any(key.startswith('survival_claim_rewards') and isinstance(row, dict)
                       and row.get('status') == 'pending' for key, row in actions.items()):
                    # The claim has already been sent. A delayed loot dialog
                    # belongs to its original handler, not the background X.
                    # Reentry observes/acknowledges only that pending receipt;
                    # claim_survival_rewards refuses a duplicate claim.
                    try:
                        self.claim_survival_rewards(account)
                    except PendingError as exc:
                        self.event('lease_survival_reward_wait', account, module=module,
                                   attempt=attempt, detail=str(exc))
                        self.wait_interruptible(3)
                        continue
                    frame = self.capture()
            if self.main_ready(frame):
                self.event("lease_release_ready", account, module=module, attempt=attempt)
                return True
            try:
                recovered = self.recover_known_page(account, frame)
            except (PendingError, SafetyError) as exc:
                self.event("lease_recovery_rejected", account, module=module, attempt=attempt, detail=str(exc))
                recovered = False
            if recovered:
                frame = self.capture()
                if self.main_ready(frame):
                    self.event("lease_release_ready", account, module=module, attempt=attempt, recovery="verified_x")
                    return True
            self.event("lease_release_wait", account, module=module, attempt=attempt, reason="verified_main_not_visible")
            self.wait_interruptible(3)
        return False

    def wait_interruptible(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.check_stop()
            checked = getattr(self, '_health_checked_at', None)
            if (isinstance(checked, (float, int)) and time.monotonic()-checked >= 3
                    and getattr(self, 'active', None) is not None and getattr(self, 'hwnd', None)
                    and not getattr(self, 'no_content_clicks', False)
                    and Win32.foreground() == self.hwnd):
                self.capture()
            # The deadline can pass between the loop condition and the
            # sleep calculation.  Never hand ``time.sleep`` a negative
            # duration; doing so used to crash a panel worker during a tab
            # rebind and bypass its command summary/cleanup path.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.2, remaining))

    def ensure_assets(self, names: Iterable[str]) -> None:
        missing = [name for name in names if not (ASSETS / name).exists()]
        if missing:
            raise PendingError("missing assets: " + ",".join(missing))

    def welfare_claims_complete(self, account: Account) -> bool:
        """Return true only when all three daily-online claims are recorded.

        ``module`` status is deliberately not trusted here.  Older runs could
        mark welfare done after matching the first button three times because
        all cards were searched in one shared ROI.  The action ledger is the
        durable completion gate and lets a later run repair those accounts.
        """
        return all(
            self.state.action_status(account.name, f"welfare_claim_{index}") == "done"
            for index in range(1, 4)
        )

    def welfare_claim_enabled(self, index: int, frame: Image.Image | None = None) -> bool:
        """Require the orange button fill; grayscale NCC also matches disabled grey."""
        frame = self.capture() if frame is None else frame
        ok, _score, x, y = self.template(
            f"welfare_claim_{index}.bmp", WELFARE_CLAIM_ROIS[index-1], frame)
        if not ok:
            return False
        center = rgb_region(frame, (x+18, y+7, x+82, y+25), np.uint8)
        if center.shape[:2] != (18, 64):
            return False
        rgb = center.astype(np.float64).mean(axis=(0, 1))
        return bool(rgb[0] - rgb[1] >= 25 and rgb[1] - rgb[2] >= 10)

    def _mail_empty_verified(self, account: Account) -> bool:
        # mail_empty_list.bmp is a historical offline-dialog crop; it cannot
        # prove an empty mailbox. Require the genuine grey warehouse control.
        from hyol_navigation import move_cursor_clear
        move_cursor_clear(self)
        observations = []
        for _ in range(3):
            self.wait_interruptible(.3)
            frame = self.capture()
            ready = visible(self, 'mail_ready_anchor.bmp', (801,199,1101,369), frame)
            disabled, score, x, y = self.template('mail_warehouse_empty_disabled.bmp',
                (1001,719,1251,919), frame, threshold=.995)
            color_error = None
            if disabled:
                with Image.open(ASSETS/'mail_warehouse_empty_disabled.bmp') as reference:
                    a = np.asarray(reference.convert('RGB'), dtype=np.int16)
                b = np.asarray(frame.crop((x,y,x+a.shape[1],y+a.shape[0])).convert('RGB'), dtype=np.int16)
                color_error = float(np.abs(a-b).mean())
                disabled = color_error <= 8
            observations.append(dict(ready=ready, disabled=disabled, score=score, color_error=color_error))
            if not ready or not disabled:
                evidence = self.save_raw_evidence(frame, account, 'mail_attachment_state_unverified', 'pending')
                self.event('mail_attachment_observations', account, observations=observations, evidence=str(evidence))
                return False
        self.check_stop()
        evidence = self.save_raw_evidence(frame, account, 'mail_no_attachments', 'verified')
        self.event('mail_empty_attachments', account, observations=observations, evidence=str(evidence))
        return True

    def _close_empty_mail(self, account: Account) -> None:
        require_click(self, account, 'mail_close.bmp', (1301,249,1401,349), 20, 20,
                      'mail_close_empty', ['mail_ready_anchor.bmp', 'mail_close.bmp'], missing='已确认无附件，但邮件关闭按钮未核实')
        require_observation(self.wait_main_after_close(account, 'mail_ready_anchor.bmp', (801,199,1101,369)), '邮件关闭后主界面未连续两帧确认')

    def _mail_backpack_full_guard(self, account: Account, frame: Image.Image, evidence=None) -> None:
        if (visible(self, 'mail_warehouse_anchor.bmp', (801,199,1101,389), frame, threshold=.98)
                and visible(self, 'mail_backpack_full_current.bmp', (740,450,1180,580), frame, threshold=.985)):
            evidence = evidence or self.save_raw_evidence(frame,account,'mail_backpack_full','pending')
            self.event('mail_backpack_full',account,evidence=str(evidence),capacity='ordinary_backpack',
                       detail='邮件附件未领：普通背包已满，需清理；附件保留待领取')
            raise MailBackpackFull('邮件附件未领：普通背包已满，需清理；证据='+str(evidence))

    def module_mail(self, account: Account) -> None:
        self._collect_mail(account)
        pending_if(pending_mail(self.state.accounts[account.name]),
                   '原邮件提取结果尚未核实，保留领取断点，不按空邮箱记为完成')

    def _collect_mail(self, account: Account) -> None:
        self.ensure_assets(["mail_toolbar_icon.bmp", "mail_ready_anchor.bmp", "mail_close.bmp", "mail_attachment_warehouse.bmp", "mail_empty_list.bmp", "mail_warehouse_anchor.bmp", "mail_warehouse_close.bmp", "mail_claim_all.bmp", "mail_claim_all_disabled.bmp", "mail_claimed_stamp.bmp", "mail_backpack_full_current.bmp"])
        from hyol_inventory import FragmentRecovery, CapacityFull, capacity_notice_visible
        recovery = FragmentRecovery(self, account)
        if recovery.active:
            recovery.ensure_space()
        self.prepare_main(account, clear_notifications=False)
        if recovery.active and recovery.record.get('phase') == 'mail_claim_verified':
            recovery.finish()
            return
        if not self.click_template(account, "mail_toolbar_icon.bmp", (1729, 69, 1839, 149), 11, 9, "mail", ["anchor_top_menu.bmp"]):
            raise SafetyError("mail toolbar template does not match this account layout")
        require_observation(self.wait_template("mail_ready_anchor.bmp", (801, 199, 1101, 369), 6), "mail page timeout")
        if self._mail_empty_verified(account):
            if recovery.active:
                recovery.observe_empty()
            self._close_empty_mail(account)
            recovery.finish()
            return
        if not self.click_template(account, "mail_attachment_warehouse.bmp", (1001, 719, 1251, 919), 49, 15, "attachment_warehouse", ["mail_ready_anchor.bmp"]):
            if not self._mail_empty_verified(account):
                raise PendingError("attachment warehouse missing and empty-inbox state was not verified")
            self.event("mail_empty_inbox", account)
            self._close_empty_mail(account)
            return
        if not self.wait_template("mail_warehouse_anchor.bmp", (801, 199, 1101, 389), 6):
            if visible(self, 'mail_no_attachments_tooltip.bmp',(1150,810,1360,880),threshold=.97) and visible(self, 'mail_ready_anchor.bmp',(801,199,1101,369)):
                self.save_raw_evidence(self.capture(),account,'mail_no_attachments_tooltip','verified')
                if not self.click_template(account,'mail_close.bmp',(1301,249,1401,349),20,20,'mail_close_empty_warehouse',['mail_ready_anchor.bmp']):
                    raise PendingError('邮件空仓库已确认但未找到关闭按钮')
                require_observation(self.wait_main_after_close(account, 'mail_ready_anchor.bmp', (801,199,1101,369)), '邮件空仓库关闭未核实')
                self.event('mail_empty_attachments',account)
                return
            raise PendingError("mail warehouse timeout")
        from hyol_network_retry import run as retry_network
        def mail_claimed():
            frame = self.capture()
            self._mail_backpack_full_guard(account,frame)
            if (capacity_notice_visible(self, frame)
                    and visible(self, 'mail_warehouse_anchor.bmp', (801,199,1101,389), frame)):
                evidence = self.save_raw_evidence(frame,account,'mail_capacity_full','verified')
                recovery.request(evidence)
                raise CapacityFull('忍者碎片仓库已满')
            return (visible(self, 'mail_claim_all_disabled.bmp', (1001,689,1251,919), frame, threshold=.995)
                    and visible(self, 'mail_claimed_stamp.bmp', (701,329,1251,719), frame))
        def mail_retry_ready():
            if not visible(self, 'mail_warehouse_anchor.bmp', (801,199,1101,389)):
                return False
            self.content_guard(account, ['mail_warehouse_anchor.bmp'])
            # Remove button hover before strict enabled/disabled classification.
            from hyol_navigation import move_cursor_clear
            move_cursor_clear(self)
            self.wait_interruptible(.3)
            return visible(self, 'mail_claim_all.bmp', (1001,689,1251,919), threshold=.995)
        def claim(label):
            clicked = self.click_template(account, 'mail_claim_all.bmp', (1001,689,1251,919),
                                          47,16,label,['mail_warehouse_anchor.bmp'],
                                          irreversible=True,threshold=.995)
            if clicked:
                frame = self.capture()
                evidence = self.save_raw_evidence(frame,account,label+'_response','observed')
                self.event('mail_claim_response',account,target=label,evidence=str(evidence))
                self._mail_backpack_full_guard(account,frame,evidence)
                if capacity_notice_visible(self,frame):
                    recovery.request(evidence)
                    raise CapacityFull('忍者碎片仓库已满')
            return clicked
        if recovery.active:
            recovery.claim_remaining(mail_claimed, mail_retry_ready, claim)
        else:
            actions = self.state.accounts[account.name].get('actions', {})
            pending_if(not isinstance(actions, dict) or any(
                key.startswith('mail_capacity_claim_') and pending_mail_action(key, row)
                for key, row in actions.items()), '腾仓领取缺少原恢复票据，不重启普通领取')
            try:
                retry_network(self,account,'mail_claim_all','邮件全部提取',mail_claimed,mail_retry_ready,claim)
            except CapacityFull:
                # The ticket persists before leaving mail. Re-entry shares the
                # original budget and permits one claim after proven capacity change.
                recovery.ensure_space()
                return self.module_mail(account)
        if not self.click_template(account, "mail_warehouse_close.bmp", (1174, 259, 1275, 359), 20, 20, "mail_warehouse_close", ["mail_warehouse_anchor.bmp", "mail_warehouse_close.bmp"]):
            raise PendingError("mail warehouse X missing")
        require_observation(self.wait_template("mail_ready_anchor.bmp", (801, 199, 1101, 369), 5), "mail warehouse did not close")
        if not self.click_template(account, "mail_close.bmp", (1301, 249, 1401, 349), 20, 20, "mail_close", ["mail_ready_anchor.bmp", "mail_close.bmp"]):
            raise PendingError("mail X missing")
        require_observation(self.wait_main_after_close(account, 'mail_ready_anchor.bmp', (801,199,1101,369)), "mail page did not close")
        recovery.finish()

    def module_welfare(self, account: Account) -> None:
        required = ["welfare_toolbar.bmp", "welfare_close.bmp", "welfare_online_tab.bmp",
                    "welfare_online_tab_inactive.bmp", "welfare_online_anchor.bmp"]
        cards = range(1, 4)
        required.extend(f"welfare_{kind}_{i}.bmp" for kind in ("claim", "claimed") for i in cards)
        self.ensure_assets(required)
        self.prepare_main(account, clear_notifications=False)
        require_click(self, account, "welfare_toolbar.bmp", (1551,69,1711,169), 26, 24,
                      "welfare_toolbar", ["anchor_top_menu.bmp"], missing="welfare toolbar missing")
        close_roi, online_roi = (1301,219,1451,369), (451,319,751,469)
        require_observation(self.wait_template("welfare_close.bmp", close_roi, 8), "welfare page did not open")
        if not visible(self, "welfare_online_anchor.bmp", online_roi):
            # Look for the inactive tab with the yellow marker before the older, text-only version.
            tabs = (("welfare_online_tab_inactive.bmp", "welfare_online_tab"),
                    ("welfare_online_tab.bmp", "welfare_online_tab_legacy"))
            if not any(self.click_template(account, tab, (501,319,721,449), 58, 27, label, ["welfare_close.bmp"])
                       for tab, label in tabs):
                raise PendingError("welfare online-gift tab missing; paid page left untouched")
            require_observation(self.wait_template("welfare_online_anchor.bmp", online_roi, 8),
                                "welfare online-gift page timeout")

        def close(label, missing, stuck):
            require_click(self, account, "welfare_close.bmp", close_roi, 20, 20, label,
                          ["welfare_online_anchor.bmp"], missing=missing)
            require_observation(self.wait_until_main(5), stuck)

        def done(i):
            return self.state.action_status(account.name, f'welfare_claim_{i}') == 'done'

        def settled():
            return sum(done(i) for i in outstanding)

        request = getattr(self, 'training_request', None)
        request = request if isinstance(request, dict) and request.get('task') == 'welfare' else None
        if request is not None:
            before = set(request.setdefault('base_claims', [i for i in cards if done(i)]))
            outstanding = [i for i in cards if i not in before]
            frame = self.capture()
            request.update(available=sum(self.welfare_claim_enabled(i, frame) for i in outstanding),
                           quantity_state='verified')
            if request.get('scheduled') is None:
                request['scheduled'] = min(request['required'], request['available'] + settled())
            if getattr(self, 'navigator', None) is not None:
                self.navigator.save()

        not_ready = []
        for index, claim_roi in enumerate(WELFARE_CLAIM_ROIS, 1):
            if request is not None:
                request['settled'] = settled()
                if request['settled'] >= request['required']:
                    break
            if not self._claim_online_welfare_card(account, index, claim_roi):
                not_ready.append(index)
        if request is not None:
            close('welfare_training_close', '修行录在线福利收尾关闭按钮未确认', '修行录在线福利收尾尚未回村')
            request['settled'] = settled()
            return
        if not_ready:
            self.event("welfare_not_ready", account, cards=not_ready)
            close("welfare_close_not_ready", "在线福利页面关闭按钮未识别", "在线福利页面关闭后未确认主界面")
            raise WelfareNotReady(f"在线福利未到领取时间：奖励卡{not_ready}，本轮稍后再查")
        require_observation(self.welfare_claims_complete(account),
                            "daily online welfare did not positively verify all three claims")
        self.event("welfare_all_claims_verified", account, claims=3)
        close("welfare_close", "welfare X missing after rewards", "welfare page did not close")

    def _claim_online_welfare_card(self, account: Account, index: int, claim_roi) -> bool:
        claim_action = f"welfare_claim_{index}"
        claimed_name = f"welfare_claimed_{index}.bmp"
        # Every state check uses the same card-local ROI as its click.  A
        # neighbouring card can therefore never satisfy this card's
        # claimed gate, even though all three button bitmaps are similar.
        claimed = self.template(claimed_name, claim_roi)[0]
        status = self.state.action_status(account.name, claim_action)
        if status == "pending":
            if not claimed:
                raise PendingError(f"welfare claim {index} outcome unknown; will not repeat")
            self.commit_action(account, claim_action, "claimed template appeared after pending click")
            return True
        if status == "done":
            if not claimed:
                raise PendingError(f"welfare claim {index} ledger is done but card is not positively claimed")
            return True
        if claimed:
            # Reconcile a claim completed by an earlier version before
            # writing module completion; this is read-only evidence.
            self.commit_action(account, claim_action, "claimed template reconciled")
            return True
        if not self.welfare_claim_enabled(index):
            return False
        if not self.click_template(account, f"welfare_claim_{index}.bmp", claim_roi, 50, 16, claim_action, ["welfare_online_anchor.bmp"], irreversible=True):
            raise PendingError(f"welfare claim {index} state changed during click")
        if not self.wait_template(claimed_name, claim_roi, 5):
            raise PendingError(f"welfare claim {index} outcome unknown; will not repeat")
        self.commit_action(account, claim_action, "claimed template appeared")
        return True

    def _combat_action_name(self, mode: str, index: int) -> str:
        if mode == "arena":
            return f"arena_casual_battle_{index}"
        return f"survival_battle_step_{index}"

    @staticmethod
    def _valid_arena_cap(record):
        return (isinstance(record, dict) and type(record.get('maximum')) is int and record['maximum'] > 0
                and type(record.get('carried')) is int and record['carried'] >= 0
                and isinstance(record.get('origin_run'), str))

    def set_arena_attempt_cap(self, account: Account, maximum: int, *, carried: int = 0,
                              origin_run: str = '') -> None:
        """Persist a per-account limit for this run, including earlier starts.

        A continuation may carry starts from its original run. A cap can only
        become stricter within a run; preparing another arena goal cannot widen it.
        """
        cap = dict(maximum=maximum, carried=carried, origin_run=origin_run)
        require_observation(Scheduler._valid_arena_cap(cap), '竞技场本轮尝试上限无效，未发起战斗')
        caps = self.state.global_state.setdefault('arena_attempt_caps', {})
        require_observation(isinstance(caps, dict), '竞技场本轮尝试上限记录无效，未发起战斗')
        if account.name in caps:
            previous = caps[account.name]
            require_observation(Scheduler._valid_arena_cap(previous), '竞技场原尝试上限记录无效，未发起战斗')
            pending_if(previous['origin_run'] != origin_run, '竞技场尝试上限来源不一致，未发起战斗')
            cap.update(maximum=min(maximum, previous['maximum']), carried=max(carried, previous['carried']))
        caps[account.name] = cap
        self.state.save_global()

    def _arena_calendar_policy(self, account=None):
        from hyol_training_policy import arena_policy
        navigator = getattr(self,'_combat_navigators',{}).get(account.name) if account is not None else None
        navigator = navigator or getattr(self,'navigator',None)
        request = getattr(navigator,'training_request',None)
        selection = (request.get('stop_policy','auto') if isinstance(request,dict) and request.get('task')=='arena'
                     else getattr(self,'training_arena_stop_policy','auto'))
        return arena_policy(self.state.day,selection)

    def ensure_arena_run_cap(self, account: Account) -> None:
        """All arena goals share this account's three starts in the original run."""
        if getattr(self, 'arena_calendar_policy_enabled', False):
            policies = self.state.global_state.setdefault('arena_date_policies', {})
            policy = self._arena_calendar_policy(account)
            previous = policies.get(account.name)
            if previous is not None and previous != policy:
                compatible_legacy = (isinstance(previous,dict) and previous.get('version') == 2
                    and previous.get('execution_day') == policy['execution_day']
                    and previous.get('mode') == policy['mode']
                    and previous.get('fixed_battle_cap') is None)
                require_observation(compatible_legacy, '竞技场原执行日期策略变化，先恢复原动作再开始当天计划')
                # New display/selection metadata must not replace an existing
                # run's battle budget or block its unchanged original mode.
                self.event('arena_original_policy_preserved',account,
                           detail='沿用原运行同日竞技场结束条件，保留原目标与未决动作')
            if previous is None:
                policies[account.name] = policy
                self.state.save_global()
            return
        caps = self.state.global_state.get('arena_attempt_caps', {})
        require_observation(isinstance(caps, dict), '竞技场本轮尝试上限记录无效，未发起战斗')
        previous = caps.get(account.name)
        if account.name in caps:
            require_observation(isinstance(previous, dict), '竞技场原尝试上限记录无效，未发起战斗')
            origin = previous.get('origin_run')
            carried = previous.get('carried')
        else:
            origin = getattr(getattr(self, 'run_context', None), 'identifier', '')
            carried = 0
        self.set_arena_attempt_cap(account, ARENA_MAX_BATTLES_PER_RUN,
                                   carried=carried, origin_run=origin)

    def arena_attempts_remaining(self, account: Account) -> int:
        if getattr(self, 'arena_calendar_policy_enabled', False):
            return None  # Actual page quotas, rather than a fabricated battle allowance.
        actions = self.state.accounts.get(account.name, {}).get('actions', {})
        started = max(_arena_attempts(actions), default=0)
        return max(0, self._combat_limit('arena', account) - started)

    def _combat_limit(self, mode: str, account: Account | None = None) -> int:
        # A safety bound, never proof of score completion. Arena limits belong
        # to each account's request; the no-account form remains a compatibility
        # fallback for old callers and tests.
        if mode != "arena":
            return 20
        if getattr(self, 'arena_calendar_policy_enabled', False):
            # Compatibility methods use integer action indices. This ceiling is
            # never exposed as an available quota; tickets/goals stop each slot.
            return 2**31-1
        limit = getattr(self, "arena_attempt_limit", ARENA_MAX_ATTEMPTS)
        if account is not None:
            global_state = getattr(getattr(self, 'state', None), 'global_state', {})
            requested_limit = Scheduler._arena_request_for(self, account).get('attempt_limit')
            if type(requested_limit) is int and requested_limit >= 1:
                limit = requested_limit
            caps = global_state.get('arena_attempt_caps', {})
            require_observation(isinstance(caps, dict), '竞技场本轮尝试上限记录无效，未发起战斗')
            if account.name in caps:
                cap = caps[account.name]
                require_observation(Scheduler._valid_arena_cap(cap), '竞技场本轮尝试上限记录无效，未发起战斗')
                limit = min(limit, max(0, min(cap['maximum'], ARENA_MAX_BATTLES_PER_RUN)
                                       - cap['carried']))
        return min(limit, ARENA_MAX_BATTLES_PER_RUN)

    def _arena_victory_count(self, account: Account) -> int:
        return counted_wins(self.state.accounts.get(account.name, {}).get('actions', {}))

    def _arena_request_for(self, account):
        requests = getattr(getattr(self, 'state', None), 'global_state', {}).get('arena_requests', {})
        record = requests.get(account.name) if isinstance(requests, dict) else None
        return record if isinstance(record, dict) else {}

    def _arena_target_mode_for(self, account: Account) -> str:
        mode = self._arena_request_for(account).get('target_mode')
        return mode if mode in ('tickets', 'wins') else getattr(self, 'arena_target_mode', 'wins')

    def _arena_target_for(self, account: Account) -> int:
        target = self._arena_request_for(account).get('target')
        if type(target) is int and target >= 1:
            return target
        return int(getattr(self, 'arena_victory_target', ARENA_REQUIRED_WINS) or ARENA_REQUIRED_WINS)

    def _arena_goal_complete(self, account: Account) -> bool:
        if self._arena_target_mode_for(account) == 'tickets':
            record = self._arena_request_for(account)
            return record.get('status') == 'done' and tickets_empty(record)
        return self._arena_victory_confirmed(account)

    def _arena_victory_confirmed(self, account: Account) -> bool:
        """Return whether the configured *win-count* goal has positive evidence.

        Ticket-exhaustion mode deliberately does not use wins as its stop gate;
        each battle result is still recorded independently by attempt index.
        A generic result-confirm button is not a victory signal: the same
        result path can be followed by a defeat dialog. The legacy rank-up
        action records remain a one-time migration path.
        """
        if self._arena_target_mode_for(account) == 'tickets':
            return False
        target = self._arena_target_for(account)
        if self._arena_victory_count(account) >= target:
            return True
        return target == 1 and legacy_win(self.state.accounts.get(account.name, {}).get('actions', {}))

    @staticmethod
    def _pending_actions(actions, prefixes=('arena_daily_reward_claim_', 'arena_reward_claim_')):
        return any(key.startswith(prefixes) and isinstance(row, dict) and row.get('status') == 'pending'
                   for key, row in actions.items())

    def _arena_reward_claim_done(self, account: Account, index: int) -> bool:
        """Accept current and pre-change claim action names for resumption."""
        return (self.state.action_status(account.name, f"arena_daily_reward_claim_{index}") == "done"
                or self.state.action_status(account.name, f"arena_reward_claim_{index}") == "done")

    def _arena_reward_claim_pending(self, account: Account, index: int) -> bool:
        return (self.state.action_status(account.name, f"arena_daily_reward_claim_{index}") == "pending"
                or self.state.action_status(account.name, f"arena_reward_claim_{index}") == "pending")

    def _arena_daily_rewards_complete(self, account: Account) -> bool:
        account_state = getattr(self.state, 'accounts', {}).get(account.name, {})
        if not isinstance(account_state, dict):
            account_state = {}
        if Scheduler._pending_actions(account_state.get('actions', {})):
            return False
        if all(self._arena_reward_claim_done(account, index) for index in range(1, ARENA_DAILY_REWARD_CLAIMS + 1)):
            return True
        record = account_state.get('arena_daily_reward_exhaustion', {})
        return (isinstance(record, dict) and record.get('status') == 'verified'
                and record.get('account') == account.name
                and record.get('day') == self.state.day
                and record.get('run_id') == getattr(getattr(self, 'diagnostics', None), 'identifier', None)
                and type(record.get('observations')) is int
                and record['observations'] >= 2 and bool(record.get('evidence')))

    def _arena_daily_rows_exhausted(self, frame: Image.Image) -> bool:
        """Both explicit 'no challenge tasks' messages, never blank-row absence."""
        return (visible(self, 'arena_ready_anchor.bmp', (851,199,1451,449), frame)
                and all(visible(self, 'arena_daily_no_tasks_current.bmp', roi, frame, threshold=.98)
                        for roi in ((330,480,485,585), (330,600,485,710)))
                and not self._combat_active_visible('arena', frame)
                and not self._arena_victory_visible(frame) and not self._arena_defeat_visible(frame))

    def _arena_unfinished_tasks_visible(self, frame: Image.Image) -> bool:
        return (self._arena_reward_page_unobscured(frame)
                and visible(self, 'arena_condition_unmet.bmp',(301,469,541,829),frame,threshold=.98)
                and not visible(self, 'arena_reward_claim.bmp',(301,469,521,879),frame,threshold=.98))

    def _arena_difficulties_lowered_complete(self, account: Account) -> bool:
        return all(
            self._arena_reward_claim_done(account, index)
            or self.state.action_status(account.name, f"arena_lower_difficulty_{index}") == "done"
            for index in range(1, ARENA_DAILY_REWARD_CLAIMS + 1)
        )

    def _lower_arena_daily_tasks(self, account: Account) -> None:
        """Use only the two positively verified free difficulty reductions."""
        exhausted_action = "arena_free_difficulty_exhausted"
        if self._arena_daily_rewards_complete(account) or self.state.action_status(account.name, exhausted_action) == "done":
            return
        for index in range(1, ARENA_DAILY_REWARD_CLAIMS + 1):
            action = f"arena_lower_difficulty_{index}"
            if self._arena_reward_claim_done(account, index):
                continue
            status = self.state.action_status(account.name, action)
            if status == "done":
                continue
            pending_if(status == "pending", "arena difficulty reduction outcome unknown; refusing duplicate")
            hover_y = 520 if index == 1 else 650
            Win32.move(*self.screen_point(100, 500))
            self.event("arena_hover_overlay_cleared", account, index=index, x=100, y=500)
            self.wait_interruptible(1.0)
            self.content_guard(account, ["arena_ready_anchor.bmp"])
            Win32.move(*self.screen_point(440, hover_y))
            self.event("arena_task_hovered", account, index=index, x=440, y=hover_y)
            self.wait_interruptible(0.8)
            lower = "arena_lower_difficulty.bmp"
            if not self.click_template(account, lower, (301, 469, 521, 879), 32, 12,
                                       f"arena_lower_open_{index}", ["arena_ready_anchor.bmp", lower]):
                self.state.set_action(account.name, exhausted_action, "done", f"第{index}项每日任务未显示降低难度控件；不购买并继续竞技场")
                self.event("arena_free_difficulty_unavailable", account, index=index, action="skip_free_unavailable")
                return
            confirm = "arena_lower_confirm.bmp", (750, 520, 1000, 650)
            cancel = "arena_lower_cancel.bmp", (950, 540, 1200, 650)
            require_observation(self.wait_template(*confirm, 5), "arena difficulty reduction confirmation missing")
            expected_free = sum(self.state.action_status(account.name, f"arena_lower_difficulty_{prior}") != "done"
                                for prior in range(1, ARENA_DAILY_REWARD_CLAIMS + 1))
            frame = self.capture()
            actual_free = next((value for value in range(ARENA_DAILY_REWARD_CLAIMS, 0, -1)
                                if self.template(f"arena_free_remaining_{value}.bmp",
                                                 (850, 510, 950, 575), frame, threshold=0.90)[0]), 0)
            cancel_ok = self.template(*cancel, frame, threshold=0.90)[0]
            if not 0 < actual_free <= expected_free:
                label = f"arena_lower_cancel_{index}" if actual_free else f"arena_lower_cancel_exhausted_{index}"
                cancelled = cancel_ok and self.click_template(account, *cancel, 52, 17, label,
                                                              [confirm[0], cancel[0]], threshold=0.90)
                if actual_free:
                    raise PendingError(f"竞技场弹窗免费次数{actual_free}高于本地安全预期{expected_free}，已取消")
                require_observation(cancelled, "竞技场免费次数无法识别且取消控件缺失")
                self.state.set_action(account.name, exhausted_action, "done", "确认框未显示任何已登记免费次数，已取消且禁止付费")
                self.event("arena_free_difficulty_exhausted", account, index=index, expected=expected_free)
                return
            free_asset = f"arena_free_remaining_{actual_free}.bmp"
            if actual_free < expected_free:
                self.event("arena_free_count_reconciled", account, expected=expected_free, actual=actual_free, source="live_dialog")
            require_dismissal(self, account, *confirm, 52, 17, action, [confirm[0], free_asset],
                              irreversible=True, threshold=.90, missing="arena free difficulty confirmation disappeared",
                              stuck="arena difficulty confirmation remained; refusing duplicate")
            self.commit_action(account, action, f"第{index}项每日任务已确认使用免费降低难度；弹窗实测剩余{actual_free}")
            self.event("arena_difficulty_lowered", account, index=index, remaining=actual_free-1, target=action)
            if actual_free == 1:
                self.state.set_action(account.name, exhausted_action, "done", "本次免费降低后弹窗实测免费次数归零，禁止继续或付费")
                self.event("arena_free_difficulty_exhausted", account, index=index, expected=expected_free, after_confirm=True)
                return
            self.wait_interruptible(0.8)
        require_observation(self._arena_difficulties_lowered_complete(account), "竞技场每日两项任务未全部降低难度")
        if self.state.action_status(account.name, "arena_daily_difficulties_lowered") != "done":
            self.state.set_action(account.name, "arena_daily_difficulties_lowered", "done", "two free difficulty reductions verified")
        self.event("arena_daily_difficulties_lowered", account, count=ARENA_DAILY_REWARD_CLAIMS)

    def _next_arena_result_index(self, account: Account, battle_index: int, current: int) -> int:
        """Continue result-dialog numbering after a process restart."""
        account_state = self.state.accounts.get(account.name, {})
        actions = account_state.get("actions", {}) if isinstance(account_state, dict) else {}
        prefix = f"arena_result_confirm_{battle_index}_"
        largest = current
        for action, record in actions.items():
            if not str(action).startswith(prefix) or not isinstance(record, dict):
                continue
            pending_if(str(record.get("status", "")) == "pending", "arena result confirmation outcome unknown; refusing duplicate")
            try:
                largest = max(largest, int(str(action).rsplit("_", 1)[-1]))
            except ValueError:
                continue
        return largest + 1

    def _record_arena_victory(self, account: Account, index: int, detail: str) -> None:
        if self.state.action_status(account.name, "arena_victory_1") == "pending":
            raise PendingError("arena victory marker outcome unknown; refusing to overwrite it")
        attempt_action = f"arena_attempt_victory_{index}"
        previous = self.state.action_status(account.name, attempt_action)
        pending_if(previous == 'invalidated' or self._arena_attempt_defeat_confirmed(account, index),
                   '该场次已有判负凭据，不覆盖为胜利')
        if previous != "done":
            self.commit_action(account, attempt_action, detail)
        if self.state.action_status(account.name, "arena_victory_1") != "done":
            self.commit_action(account, "arena_victory_1", detail)
        if self._arena_difficulties_lowered_complete(account) and self.state.action_status(account.name, "arena_daily_victory") != "done":
            self.commit_action(account, "arena_daily_victory", f"两项任务降低难度后确认胜利：{detail}")
        self.event("arena_victory_confirmed", account, index=index, wins=self._arena_victory_count(account), target=self.arena_victory_target, detail=detail)

    def _arena_attempt_victory_confirmed(self, account: Account, index: int) -> bool:
        return (self.state.action_status(account.name, f"arena_attempt_victory_{index}") == "done"
                and not self._arena_attempt_defeat_confirmed(account, index))

    def _arena_attempt_defeat_confirmed(self, account: Account, index: int) -> bool:
        return any(self.state.action_status(account.name, key) == "done" for key in defeat_keys(index))

    def _arena_victory_visible(self, frame: Image.Image | None = None) -> bool:
        return self.template("arena_victory_banner.bmp", ARENA_VICTORY_ROI, frame, threshold=.90)[0]

    def _arena_defeat_visible(self, frame: Image.Image | None = None) -> bool:
        return self.template("arena_defeat_banner.bmp", (780,300,1150,650), frame, threshold=.90)[0]

    def _recover_arena_victory_from_evidence(self, account: Account, battle_index: int) -> bool:
        status = self.state.action_status(account.name, f'arena_attempt_victory_{battle_index}')
        if status == 'invalidated' or self._arena_attempt_defeat_confirmed(account, battle_index):
            return False
        if status == 'done':
            return True
        path = self._arena_result_evidence(account, battle_index, self._arena_victory_visible)
        if path is None:
            return False
        self._record_arena_victory(account, battle_index, f"已保存的结果页明确显示胜利：{path.name}")
        self.event("arena_victory_recovered", account, index=battle_index, target="arena_victory_1", evidence=str(path))
        return True

    def _recover_arena_defeat_from_evidence(self, account: Account, battle_index: int) -> bool:
        if self._arena_attempt_defeat_confirmed(account, battle_index):
            return True
        path = self._arena_result_evidence(account, battle_index, self._arena_defeat_visible)
        if path is None:
            return False
        action = f"arena_attempt_defeat_{battle_index}"
        self.state.set_action(account.name, action, "done", f"已保存的结果页明确显示失败：{path.name}")
        self.event("arena_defeat_recovered", account, index=battle_index, target=action, evidence=str(path))
        return True

    @staticmethod
    def _arena_result_evidence(account, battle_index, visible):
        """Only the requested glyph on a guarded pre-click image proves the result."""
        folder = EVIDENCE_DIR / date.today().isoformat() / slug(account.name)
        pattern = f"*_before_arena_result_confirm_{battle_index}_*.jpg"
        for path in sorted(folder.glob(pattern), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                with Image.open(path) as evidence:
                    if visible(evidence):
                        return path
            except (OSError, ValueError):
                continue
        return None

    def _next_combat_index(self, account: Account, mode: str) -> int:
        limit = self._combat_limit(mode, account)
        if mode == "survival":
            actions = self.state.accounts.get(account.name, {}).get("actions", {})
            attempts = {int(key.removeprefix("survival_battle_step_")): record
                        for key, record in actions.items()
                        if key.startswith("survival_battle_step_")
                        and key.removeprefix("survival_battle_step_").isdigit()}
            pending = min((i for i, record in attempts.items() if record.get("status") == "pending"), default=None)
            if pending is not None:
                return pending
            return max((index for index, record in attempts.items()
                        if record.get("status") == "done"), default=0) + 1
        if mode == "arena":
            # A pending battle page owns the shared lease even if the rewards look complete.
            calendar = getattr(self, 'arena_calendar_policy_enabled', False)
            actions = self.state.accounts.get(account.name, {}).get('actions', {})
            attempts = _arena_attempts(actions, self.check_stop if calendar else None)
            pending = [i for i, status in attempts.items() if status == "pending"]
            pending_if(pending and max(pending) > limit, '原竞技场未决场次超出本轮限额，保留原场并禁止新开')
            if pending:
                return min(pending)
            if not calendar:
                # Legacy stores can resolve a status from outside the local action dict.
                for index in range(1, limit + 1):
                    if self.state.action_status(account.name, self._combat_action_name(mode, index)) == "pending":
                        return index
            if self._arena_goal_complete(account) and self._arena_daily_rewards_complete(account):
                return limit + 1
            if calendar:
                # Work is bounded by the contiguous prefix, even with a 2**31 ceiling.
                index = 1
                while index <= limit and attempts.get(index) == 'done':
                    self.check_stop()
                    index += 1
                return index
        for index in range(1, limit + 1):
            if self.state.action_status(account.name, self._combat_action_name(mode, index)) != "done":
                return index
        return limit + 1

    def _battle_hud_visible(self, frame: Image.Image) -> bool:
        """Two independent battle controls prove observation may continue."""
        return (self.template("survival_battle_hud_left_current.bmp",
                              (410, 200, 520, 255), frame, threshold=.98)[0]
                and self.template("survival_battle_hud_right_current.bmp",
                                  (1390, 200, 1520, 255), frame, threshold=.98)[0])

    def _combat_active_visible(self, mode: str, frame: Image.Image | None = None) -> bool:
        frame = frame or self.capture()
        # These controls belong to the shared battle shell, including arena.
        # A skill tooltip can cover Auto for many frames. This only recognizes
        # an active battle; it cannot prove Auto, a result, or a completed fight.
        if self._battle_hud_visible(frame):
            return True
        if mode == "arena" and self._arena_waiting_battle_visible(frame):
            return True
        if mode == "arena":
            probes = (
                ("arena_matching_anchor.bmp", (601, 349, 1201, 751)),
                ("arena_loading_anchor.bmp", ARENA_LOADING_ROI),
                ("arena_battle_frame_anchor.bmp", (250, 80, 500, 300)),
                *BATTLE_AUTO_PROBES,
                ("arena_victory_banner.bmp", ARENA_VICTORY_ROI),
                ("arena_defeat_banner.bmp", (780, 300, 1150, 650)),
                ("arena_result_confirm.bmp", (651, 449, 1151, 829)),
                ("arena_rankup_confirm.bmp", (801, 600, 1101, 760)),
                ("arena_defeat_confirm.bmp", (801, 580, 1101, 760)),
                ("arena_rankdown_banner.bmp", (700, 220, 1250, 430)),
                ("arena_rankdown_confirm.bmp", (800, 600, 1150, 760)),
            )
        elif mode == "ranking":
            # Ranking can be safely revisited after its end-battle click while
            # the result dialog is still open. These anchors validate that
            # pending state instead of waiting for identity text hidden by it.
            probes = (
                ("ranking_page.bmp", (790, 95, 1080, 195)),
                ("ranking_battle_anchor.bmp", (1400, 205, 1510, 251)),
                ("ranking_end_battle.bmp", (1410, 850, 1550, 980)),
                ("ranking_result_confirm.bmp", (860, 640, 1060, 710)),
                ("ranking_result_stats.bmp", (890, 605, 1035, 653)),
                ("ranking_power_warning.bmp", (790, 505, 1130, 560)),
            )
        else:
            probes = (
                ("survival_fight_start.bmp", (751, 169, 1151, 419)),
                ("survival_fight_start_core.bmp", (751, 169, 1151, 419)),
                *BATTLE_AUTO_PROBES,
                ("survival_result_confirm.bmp", (701, 519, 1151, 819)),
                ("survival_reward_result_confirm.bmp", (701, 569, 1151, 819)),
            )
        if any_visible(self, frame, probes):
            return True
        if mode != "arena":
            return False
        full = not plain_templates(self, frame)
        ranked = visible(self, "arena_ranked_button_current.bmp", (521, 719, 851, 919), frame)
        casual = (full or not ranked) and visible(self, "arena_casual_button_current.bmp", (760, 719, 1050, 919), frame)
        task_state = (full or ranked or casual) and any_visible(self, frame, (
            ("arena_condition_unmet.bmp", (301, 469, 541, 829)),
            ("arena_reward_claim.bmp", (301, 469, 521, 879))))
        return (ranked or casual) and task_state

    def _arena_waiting_battle_visible(self, frame: Image.Image) -> bool:
        """Recognize the dark '等待战斗中' queue overlay without clicking it."""
        if frame.width != 1920 or frame.height < 1032:
            return False
        title = rgb_region(frame, (800, 460, 1100, 530), np.float32)
        green = ((title[:, :, 1] > title[:, :, 0] * 1.15)
                 & (title[:, :, 1] > title[:, :, 2] * 1.10)
                 & (title[:, :, 1] > 85)).sum()
        if green < 900 or rgb_region(frame, (300, 150, 1600, 900), np.float32).mean() >= 80:
            return False
        # Dark forest maps also satisfy the color heuristic. Require the
        # independent fixed queue title before blocking navigation.
        store = getattr(self, 'templates', None) or TemplateStore(.94)
        return store.match(frame, ASSETS/'arena_waiting_title_current.bmp',
                           (790,455,1100,545), .94)[0]

    def _combat_ready_visible(self, mode: str, frame: Image.Image | None = None) -> bool:
        frame = frame or self.capture()
        if mode == "arena":
            from hyol_identity_overlays import inspect_arena_entry_notice
            if inspect_arena_entry_notice(self, frame) is not None:
                return False
            title = visible(self, "arena_ready_anchor.bmp", (851, 199, 1451, 449), frame)
            ranked = visible(self, "arena_ranked_button_current.bmp", (521, 719, 851, 919), frame)
            # Scored/adapted probes retain the full diagnostic sequence.
            full = not plain_templates(self, frame)
            casual = (full or not ranked) and visible(self, "arena_casual_button_current.bmp", (760, 719, 1050, 919), frame)
            current_fight = (full or title and not (ranked or casual)) and visible(
                self, "arena_battle_button_current.bmp", (650, 770, 920, 875), frame, threshold=.98)
            task_state = (full or not title and (ranked or casual)) and any_visible(self, frame, (
                ("arena_condition_unmet.bmp", (301, 469, 541, 829)),
                ("arena_reward_claim.bmp", (301, 469, 521, 879))))
            # The title can remain during battle transitions; require a live
            # mode control or the strictly matched current-page fight button.
            return ((ranked or casual) and (title or task_state)) or (title and current_fight)
        if mode == "ranking":
            return (visible(self, "ranking_page.bmp", (790, 95, 1080, 195), frame, threshold=.95)
                    and self.template("ranking_counter_label.bmp", (1470, 153, 1586, 184),
                                      frame, threshold=.95)[0])
        return visible(self, "survival_anchor.bmp", (201, 69, 601, 419), frame)

    def switch_account_for_combat(self, account: Account, mode: str, running: bool) -> Image.Image:
        """Switch to a combat slot with a page-specific positive gate.

        A battle scene hides the normal top-left identity strip.  Once the
        six-tab mapping has been bound, a running slot may therefore switch by
        its fixed chrome position only when a battle/result anchor is visible;
        an arbitrary tab is never accepted.  Ready pages still prefer the
        normal strict identity check and fall back to a ready-page anchor only
        after that check has failed.
        """
        def bound(frame, event="combat_account_bound", **fields):
            self.active = account
            self._record_tab_binding(account)
            self.event(event, account, mode=mode, **fields)
            return frame

        if getattr(self, 'run_context', None):
            account = self.run_context.resolve(self, account)
        self._validate_tab_binding(account)
        current_only = getattr(self, "current_account_only", None) == account.name
        if current_only:
            # The standalone client deliberately never changes a tab.  The
            # account was identified on the currently visible page before the
            # combat loop, so a fixed tab coordinate and chrome click would
            # only create a false block when the user arranged tabs differently.
            frame = self.capture()
            pending_if(login_prompt(self, frame), "account is offline and requires manual login; content clicks disabled")
            if running:
                deadline = time.monotonic() + 12
                main_samples = 0
                while not (self._combat_active_visible(mode, frame) or self._combat_ready_visible(mode, frame)):
                    # A standalone retry can start after the battle has already
                    # returned to the village. Let the pending-attempt reconciler
                    # inspect that page; this gate never awards a win or starts a fight.
                    if mode == "arena" and self.generic_current_tab_x is not None:
                        if not self._generic_current_tab_is_active(frame):
                            raise PendingError("current tab changed during arena recovery; content clicks disabled")
                        main_samples = main_samples + 1 if self.main_ready(frame) else 0
                        if main_samples >= 3:
                            self.active = account
                            evidence = self.save_raw_evidence(frame, account, "arena_resume_main", "verified")
                            self.event("arena_resume_main_verified", account, evidence=str(evidence), samples=main_samples)
                            return frame
                    if time.monotonic() >= deadline:
                        raise PendingError(f"running {mode} slot has no positive battle/page anchor")
                    self.event("combat_transition_wait", account, mode=mode)
                    self.wait_interruptible(0.4)
                    frame = self.capture()
            elif not (self._combat_ready_visible(mode, frame) or self._combat_active_visible(mode, frame)):
                if self.generic_current_tab_x is not None and self.main_ready(frame):
                    self.active = account
                    self.event("generic_current_main_verified", account, mode=mode)
                    return frame
                ok, scores = self.verify_identity(account, frame)
                if not ok:
                    raise PendingError(f"combat page/identity gate missing for {account.name}: scores={scores}")
            return bound(frame, running=running, tab_click_suppressed=True)
        context = getattr(self, 'run_context', None)
        if context and context.binding and not context.probing:
            # Full-client battle/result modals hide the in-game identity strip.
            # The bound tab-title mask authorizes observation/switching only;
            # subsequent content clicks still require fresh page and identity gates.
            return context.select(self, account,
                                  allow_hidden=running, allow_transition=running, combat_mode=mode)
        if not running:
            if (getattr(self, 'active', None) == account
                    and self._saved_tab_mapping().get(account.name) == account.tab_x):
                frame = self.capture()
                if (self.healthy(frame) and self.tab_is_visually_active(account, frame)
                        and self._combat_ready_visible(mode, frame)):
                    self.event('combat_account_bound_by_page', account, mode=mode,
                               repeated_tab_click=False)
                    return frame
            self.chrome_click(account.tab_x, 10, f"combat_switch:{mode}:{account.name}", account)
            self.wait_interruptible(1)
            frame = self.capture()
            for _ in range(5):
                if self.healthy(frame) and self.tab_is_visually_active(account, frame):
                    if self._combat_ready_visible(mode, frame) or self._combat_active_visible(mode, frame):
                        return bound(frame, "combat_account_bound_by_page", repeated_tab_click=False)
                    ok, scores = self.verify_identity(account, frame)
                    if ok:
                        return bound(frame, running=False)
                    self.event("combat_identity_wait", account, mode=mode, detail=f"scores={scores}")
                self.wait_interruptible(0.8)
                frame = self.capture()
            raise PendingError(f"combat page/identity gate missing for {account.name}")
        same_selected_tab = False
        if (getattr(self, "active", None) == account
                and self._saved_tab_mapping().get(account.name) == account.tab_x):
            frame = self.capture()
            try:
                selected_x = self._generic_active_tab_x(frame)
            except PendingError:
                selected_x = -1
            if (abs(selected_x - account.tab_x) <= 20
                    and self.tab_is_visually_active(account, frame)):
                pending_if(login_prompt(self, frame), "account is offline and requires manual login; content clicks disabled")
                if self.healthy(frame) and (self._combat_active_visible(mode, frame)
                                           or self._combat_ready_visible(mode, frame)):
                    self.event("combat_account_bound", account, mode=mode, running=True,
                               tab_click_suppressed=True)
                    return frame
                same_selected_tab = True
        if not same_selected_tab:
            self.chrome_click(account.tab_x, 10, f"combat_switch:{mode}:{account.name}", account)
            self.wait_interruptible(1.0)
            frame = self.capture()
        # Flash and the browser tab highlight do not always repaint in the same
        # frame.  A single sample produced false visual-gate failures even
        # though the requested tab was visibly active.  Wait only for chrome
        # paint stability; no game-content click is made here.
        for _ in range(4):
            if self.tab_is_visually_active(account, frame) and (same_selected_tab or self.healthy(frame)):
                break
            self.wait_interruptible(0.4)
            frame = self.capture()
        else:
            raise PendingError(f"combat tab visual gate failed for {account.name}")
        pending_if(login_prompt(self, frame), "account is offline and requires manual login; content clicks disabled")
        deadline = time.monotonic() + 12
        while not (self.healthy(frame) and (self._combat_active_visible(mode, frame)
                                           or self._combat_ready_visible(mode, frame))):
            if same_selected_tab and (not self.tab_is_visually_active(account, frame)
                    or abs(self._generic_active_tab_x(frame) - account.tab_x) > 20):
                raise PendingError("current combat tab changed during transition; content clicks disabled")
            ok, scores = self.verify_identity(account, frame)
            if ok and self.healthy(frame):
                break
            if time.monotonic() >= deadline:
                evidence = self.save_raw_evidence(frame, account, "combat_transition_unknown", "pending")
                self.event("combat_transition_unknown", account, mode=mode,
                           evidence=str(evidence), tab_click_suppressed=same_selected_tab)
                raise PendingError(f"running {mode} slot has no positive battle/page anchor: scores={scores}")
            pending_if(login_prompt(self, frame), "account went offline during battle transition")
            self.event("combat_transition_wait", account, mode=mode)
            self.wait_interruptible(0.4)
            frame = self.capture()
        return bound(frame, running=True, tab_click_suppressed=same_selected_tab)

    def _arena_pending_attempt_is_stale(self, account: Account, index: int) -> bool:
        record = self.state.action_record(account.name, self._combat_action_name("arena", index))
        updated_at = str(record.get("updated_at", ""))
        try:
            started = datetime.fromisoformat(updated_at)
        except ValueError:
            return False
        now = datetime.now(started.tzinfo) if started.tzinfo else datetime.now()
        return now - started >= timedelta(seconds=ARENA_STALE_PENDING_SECONDS)

    def _claim_arena_tasks(self, account: Account) -> None:
        # The two visible rows refresh after a claim. They are not the daily
        # reward limit: observed October 8 pages still have claims after #2.
        actions = self.state.accounts.get(account.name, {}).get('actions', {})
        pending_if(Scheduler._pending_actions(actions), "arena daily reward claim outcome unknown; refusing duplicate")
        # Free-difficulty confirmation can leave the cursor over a ninja card.
        # Clear its preview before observing reward rows and the arena title;
        # otherwise the unchanged tooltip can consume the whole watchdog wait.
        from hyol_identity_overlays import clear_hover_preview
        clear_hover_preview(self)
        claim_index = 1
        while self._arena_reward_claim_done(account, claim_index):
            claim_index += 1
        claims_sent = 0
        watchdog = BattleWatchdog(mode='arena')
        while claims_sent < 12:
            frame = self.capture()
            frame = self._dismiss_arena_entry_notices(account, frame)
            check_battle_watchdog(self, watchdog, account, frame, 'arena_rewards', mode='arena')
            match = self.template("arena_reward_claim.bmp", (301, 469, 521, 879), frame)
            if not match[0]:
                ready_before = visible(self, 'arena_ready_anchor.bmp', (851,199,1451,449), frame)
                self.wait_interruptible(.2)
                confirmed = self.capture()
                if (ready_before and visible(self, 'arena_ready_anchor.bmp', (851,199,1451,449), confirmed)
                        and not visible(self, 'arena_reward_claim.bmp', (301,469,521,879), confirmed)):
                    if (self._arena_daily_rows_exhausted(frame)
                            and self._arena_daily_rows_exhausted(confirmed)):
                        evidence = self.save_raw_evidence(confirmed, account, 'arena_daily_rows_exhausted', 'verified')
                        self.state.accounts[account.name]['arena_daily_reward_exhaustion'] = dict(
                            status='verified', account=account.name, day=self.state.day,
                            run_id=self.diagnostics.identifier, observations=2, evidence=str(evidence),
                            claim_clicks_inferred=0)
                        self.state.save_account(account.name)
                        self.event('arena_daily_rewards_exhausted_verified', account, observations=2,
                                   evidence=str(evidence), claim_clicks_inferred=0)
                    break
                continue
            action = f"arena_daily_reward_claim_{claim_index}"
            x, y = match[2], match[3]
            local = (x - 3, y - 3, x + 78, y + 34)
            if not self.click_template(account, "arena_reward_claim.bmp", local, 32, 12,
                                       action, ["arena_ready_anchor.bmp", "arena_reward_claim.bmp"],
                                       irreversible=True,
                                       frame_predicate=lambda fresh: self._arena_reward_page_unobscured(fresh)):
                self.wait_interruptible(.4)
                continue
            claims_sent += 1
            deadline = time.monotonic() + 5
            absent_frames = 0
            while time.monotonic() < deadline:
                after = self.capture()
                current = self.template("arena_reward_claim.bmp", local, after)
                ready = visible(self, "arena_ready_anchor.bmp", (851, 199, 1451, 449), after)
                absent_frames = absent_frames + 1 if ready and not current[0] else 0
                if absent_frames >= 2:
                    self.commit_action(account, action, "task-local claim control absent on two ready frames")
                    self.event(
                        "arena_daily_reward_claimed",
                        account,
                        claim_index=claim_index,
                        claims=ARENA_DAILY_REWARD_CLAIMS,
                        target=action,
                    )
                    break
                self.wait_interruptible(0.2)
            else:
                raise PendingError("arena reward claim did not change; refusing duplicate")
            claim_index += 1
            while self._arena_reward_claim_done(account, claim_index):
                claim_index += 1
        else:
            raise PendingError("arena reward claim sequence exceeded safe bound")
        if self._arena_daily_rewards_complete(account):
            claims = sum(self._arena_reward_claim_done(account, index)
                         for index in range(1, ARENA_DAILY_REWARD_CLAIMS + 1))
            if self.state.action_status(account.name, "arena_daily_rewards") != "done":
                self.state.set_action(account.name, "arena_daily_rewards", "done",
                    "two left-side daily reward claims verified" if claims == ARENA_DAILY_REWARD_CLAIMS
                    else "both daily task rows explicitly exhausted on two ready frames; no claim inferred")
            self.event("arena_daily_rewards_verified", account, claims=claims, target="arena_daily_rewards")

    def _arena_reward_page_unobscured(self, frame: Image.Image) -> bool:
        from hyol_identity_overlays import inspect_arena_entry_notice
        return (inspect_arena_entry_notice(self, frame) is None
                and self._combat_ready_visible('arena', frame))

    def recheck_arena_rewards(self, account: Account) -> None:
        """Sweep refreshed rows after an older completed run, without another battle."""
        actions = self.state.accounts.get(account.name,{}).get('actions',{})
        if pending_arena(actions):
            raise PendingError('原竞技场动作未决，领奖复查不能绕过原结果对账')
        pending_if(self._arena_request_for(account).get('status') == 'done' and not self._arena_goal_complete(account),
                   '原竞技场目标与胜场或战令凭据不一致，保留原请求')
        self._open_arena(account, "arena_reward_recheck_entry", "竞技场领奖复查入口未确认", "竞技场领奖复查页面未确认")
        self._claim_arena_tasks(account)
        self._close_arena(account, "竞技场领奖复查后未确认主界面", "arena_reward_recheck_close", "竞技场领奖复查关闭控件未确认")
        self.event('arena_completed_run_rewards_rechecked',account)

    def _dismiss_arena_entry_notices(self, account: Account, frame: Image.Image) -> Image.Image:
        from hyol_identity_overlays import inspect_arena_entry_notice, dismiss_identity_overlays
        notice = inspect_arena_entry_notice(self, frame)
        if notice is None:
            return frame
        if notice[0].startswith('blocked_'):
            evidence = self.save_raw_evidence(frame, account, 'arena_entry_notice_unconfirmed', 'pending')
            raise PendingError(f'竞技场提示的确认按钮未核实，保留原场次；证据={evidence}')
        # The same informational rank-up can reappear when the lobby opens.
        # Its own tab/session-bound receipt must not settle or create a battle.
        frame = dismiss_identity_overlays(self, account, frame, only_kind=notice[0])
        self.event('arena_entry_notice_acknowledged', account, kind=notice[0],
                   battle_credit=False, task_credit=False)
        return frame

    def _wait_arena_entry(self, account: Account, seconds: float = 12) -> bool:
        """Drain recognized entry notices before waiting for the lobby title."""
        from hyol_identity_overlays import inspect_arena_entry_notice
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.check_stop()
            frame = self._dismiss_arena_entry_notices(account, self.capture())
            if (inspect_arena_entry_notice(self, frame) is None
                    and visible(self, 'arena_ready_anchor.bmp', (851,199,1451,449), frame)):
                return True
            self.wait_interruptible(.2)
        evidence = self.save_raw_evidence(self.capture(), account, 'arena_entry_timeout', 'pending')
        self.event('arena_entry_timeout', account, evidence=str(evidence), seconds=seconds)
        return False

    def _wait_arena_ready_content(self, account: Account, seconds: float = 12) -> None:
        """Continue on two stable content frames, including delayed entry notices."""
        from hyol_identity_overlays import clear_hover_preview
        clear_hover_preview(self)
        started = time.monotonic()
        stable = 0
        while time.monotonic() - started < seconds:
            self.check_stop()
            frame = self._dismiss_arena_entry_notices(account, self.capture())
            ready = self._combat_ready_visible('arena', frame)
            tokens = self._arena_token_count(frame)
            stable = stable + 1 if ready and tokens is not None else 0
            if stable >= 2:
                self.event('arena_content_ready', account, seconds=round(time.monotonic()-started,3))
                return
            self.wait_interruptible(.2)
        raise PendingError('arena content or token count did not stabilize')

    def _arena_tickets_exhausted_on_page(self, account: Account, *, samples: int = 3) -> bool:
        """Require repeated positive ready-page observations of a zero ticket count."""
        for sample in range(samples):
            frame = self.capture()
            require_observation(self._combat_ready_visible('arena', frame), '竞技场页面未确认，不能判断战令是否归零')
            tokens = self._arena_token_count(frame)
            pending_if(tokens is None, '战令剩余次数无法唯一识别，禁止误入休闲战斗')
            if tokens > 0:
                return False
            if sample + 1 < samples:
                self.wait_interruptible(0.25)
        self.event('arena_tickets_exhausted_verified', account, remaining=0, samples=samples)
        return True

    def _arena_token_count(self, frame: Image.Image) -> int | None:
        matches = [count for count in range(4) if self.template(
            f'arena_tokens_remaining_{count}.bmp', (975,295,1070,340), frame, threshold=.98)[0]]
        return matches[0] if len(matches) == 1 else None

    def _prepare_arena_slot(self, slot: CombatSlot) -> None:
        account = slot.account
        slot.next_index = self._next_combat_index(account, "arena")
        finishing = slot.next_index > self._combat_limit("arena", account)
        action = None if finishing else self._combat_action_name("arena", slot.next_index)
        if not finishing and self.state.action_status(account.name, action) == "pending":
            slot.running = True
            slot.victory_confirmed = self._recover_arena_victory_from_evidence(account, slot.next_index)
            slot.defeat_confirmed = self._recover_arena_defeat_from_evidence(account, slot.next_index)
            if slot.defeat_confirmed:
                slot.victory_confirmed = False
            frame = self.switch_account_for_combat(account, "arena", running=True)
            if self._combat_active_visible("arena", frame):
                return
            if self._combat_ready_visible("arena", frame):
                if self._arena_attempt_victory_confirmed(account, slot.next_index):
                    detail = "arena page visible after positively recorded victory"
                elif self._arena_attempt_defeat_confirmed(account, slot.next_index):
                    detail = "arena page visible after positively confirmed defeat"
                else:
                    slot.running = False
                    raise PendingError("arena pending battle returned without a positive victory marker")
                self.commit_action(account, action, detail)
                slot.running = False
                slot.next_index = self._next_combat_index(account, "arena")
                return
            # A settled battle can return to the main map with a reversible
            # side panel (most often the friends panel) covering the right
            # main-page anchor.  Identity has already been positively verified
            # by ``switch_account_for_combat``.  Close only a known,
            # template-matched overlay, then re-evaluate the normal main-page
            # and stale-attempt gates; never treat the identity match alone as
            # proof that the battle ended.
            if self.recover_known_page(account, frame):
                frame = self.capture()
            if self.main_ready(frame) and (slot.victory_confirmed or slot.defeat_confirmed):
                outcome = "main page visible after positively recorded victory" if slot.victory_confirmed else "main page visible after positively confirmed defeat"
                self.commit_action(account, action, outcome)
                slot.running = False
                slot.next_index = self._next_combat_index(account, "arena")
                self.event(
                    "combat_battle_reconciled_from_main",
                    account,
                    mode="arena",
                    index=int(action.rsplit("_", 1)[-1]),
                    victory=slot.victory_confirmed,
                )
                # Identity rebinding may close a settled arena page through
                # its verified X.  Re-enter through the normal guarded path
                # so the next attempt/reward phase still has page anchors.
                return self._prepare_arena_slot(slot)
            if self.main_ready(frame):
                # The village proves where the account is now, not the result
                # of an earlier battle. Age and a date change never authorize
                # committing that action or opening its replacement.
                evidence = self.save_raw_evidence(
                    frame, account, "arena_unresolved_attempt_on_main", "pending")
                self.event(
                    "arena_unresolved_attempt_on_main", account, mode="arena",
                    index=slot.next_index, victory=False,
                    stale=self._arena_pending_attempt_is_stale(account, slot.next_index),
                    evidence=str(evidence),
                )
                slot.running = False
                raise PendingError(f"原竞技场战斗结果未确认；当前主界面不作为结算依据，保留断点：{evidence}")
            raise PendingError("arena battle outcome unknown; refusing duplicate start")
        frame = self.switch_account_for_combat(account, "arena", running=False)
        frame = self._dismiss_arena_entry_notices(account, frame)
        if not self._combat_ready_visible("arena", frame):
            if finishing:
                self._open_arena(account, "arena_toolbar_resume", "arena toolbar missing while resuming rewards",
                                 timeout="arena reward-resume page timeout", resume=True)
            else:
                self._open_arena(account)
        if finishing:
            # A previous process can leave only the reward/close phase.
            self._finish_arena_slot(slot)
            return
        self._claim_arena_tasks(account)
        self._lower_arena_daily_tasks(account)
        self.event("combat_slot_prepared", account, mode="arena", next_index=slot.next_index)

    def _open_arena(self, account, action="arena_toolbar", missing="arena toolbar missing",
                    timeout="arena page timeout", *, resume=False):
        # The title precedes the battle controls. Resume only waits for the
        # reward list, while a new attempt needs the full ready-content check.
        self.prepare_main(account, clear_notifications=False)
        target = "arena_toolbar_core.bmp", (1201, 69, 1501, 169)
        self.ensure_activity_toolbar(account, *target)
        require_click(self, account, *target, 22, 22, action, ["anchor_top_menu.bmp"], missing=missing)
        require_observation(self._wait_arena_entry(account), timeout)
        if resume:
            self.wait_interruptible(3)
        else:
            self._wait_arena_ready_content(account)

    def _close_arena(self, account, timeout, action=None, missing="竞技场关闭控件视觉匹配失败"):
        require_click(self, account, "survival_close.bmp", (1550, 60, 1700, 200), 20, 20,
                      action or "arena_close", ["arena_ready_anchor.bmp", "survival_close.bmp"],
                      threshold=.84, anchor_threshold=.84, missing=missing)
        require_observation(self.wait_until_main(12), timeout)

    def _click_arena_mode_when_stable(self, account: Account, action: str, seconds: float = 30) -> str | None:
        """Select ranked with positive tickets. Require a stable single skin at zero."""
        from hyol_identity_overlays import clear_hover_preview
        clear_hover_preview(self)
        deadline = time.monotonic() + seconds
        controls = {
            "ranked": ("arena_ranked_button_current.bmp", (521, 719, 851, 919), (88, 29), {}),
            "casual": ("arena_casual_button_current.bmp", (760, 719, 1050, 919), (88, 29), {}),
            "ready": ("arena_ready_anchor.bmp", (851, 199, 1451, 449), None, {}),
            "current_fight": ("arena_battle_button_current.bmp", (650, 770, 920, 875), (95, 36), dict(threshold=.98)),
        }
        current_fight_frames = 0
        previous = frame = None
        while time.monotonic() < deadline:
            self.check_stop()
            frame = self.capture()
            matches = {key: self.template(name, roi, frame, **checks)
                       for key, (name, roi, _, checks) in controls.items()}
            tokens = self._arena_token_count(frame)
            last_observation = {"tokens": tokens, **{
                key: dict(matched=hit[0], score=round(hit[1], 4)) for key, hit in matches.items()}}
            mode = None
            if matches["ready"][0]:
                if matches["ranked"][0] and tokens is not None and tokens > 0:
                    mode = "ranked"
                elif matches["casual"][0] and tokens == 0:
                    mode = "casual"
                elif matches["current_fight"][0] and tokens == 0 and not matches["ranked"][0]:
                    mode = "current_fight"
            current_fight_frames = current_fight_frames + 1 if mode == previous else 1
            previous = mode
            stable = current_fight_frames >= 3
            if mode == "casual" or (mode == "current_fight" and stable):
                if self._arena_target_mode_for(account) == 'tickets' and stable:
                    self.event('arena_tickets_exhausted_verified', account, remaining=0, samples=current_fight_frames)
                    return 'tickets_exhausted'
            if mode == "ranked" or (mode and stable):
                if mode == "casual":
                    evidence = self.save_raw_evidence(frame, account, "arena_ranked_unavailable", "verified")
                    self.event("arena_ranked_unavailable", account,
                               evidence=str(evidence), observations=current_fight_frames)
                name, roi, offset, checks = controls[mode]
                if self.click_template(account, name, roi, *offset, action, [controls["ready"][0], name],
                                       irreversible=True, **checks,
                                       frame_predicate=lambda fresh, expected=tokens: self._arena_token_count(fresh) == expected):
                    selected = "current_arena_page" if mode == "current_fight" else mode
                    self.event("arena_battle_mode_selected", account, battle_mode=selected, target=action)
                    return selected
                # A stale click guard resets the full observation window.
                current_fight_frames = 0
                if mode == "ranked":
                    self.event("arena_mode_revalidation_wait", account, battle_mode="ranked",
                               detail="排位按钮点击前刷新，重新核对战令可用状态")
            self.wait_interruptible(0.4)
        if frame is not None:
            evidence = self.save_raw_evidence(frame, account, "arena_mode_unstable", "pending")
            self.event("arena_mode_unstable", account, action=action,
                       observations=last_observation, evidence=str(evidence))
        return None

    def _combat_progress_watchdog(self, slot: CombatSlot, frame: Image.Image) -> None:
        """Keep the 30s freeze rule; include the matching/loading clocks."""
        if slot.mode == 'arena' and (
                self._arena_victory_visible(frame) or self._arena_defeat_visible(frame)
                or visible(self, 'arena_result_confirm.bmp', (651,449,1151,829), frame)):
            return  # Settle positive results before observing a completed static page.
        phase = ('matching' if slot.mode == 'arena' and (
            visible(self, 'arena_matching_anchor.bmp', (601,349,1201,751), frame, threshold=.98)
            or visible(self, 'arena_waiting_title_current.bmp', (790,455,1100,545), frame, threshold=.98))
            else 'battle')
        if phase == 'battle' and slot.mode == 'arena' and self.template(
                'arena_loading_anchor.bmp', ARENA_LOADING_ROI, frame, threshold=.98)[0]:
            phase = 'loading'
        check_combat_slot_watchdog(self, slot, frame, sampling_phase=phase)

    def _start_arena_slot(self, slot: CombatSlot) -> None:
        account = slot.account
        if slot.running or slot.complete:
            return
        if slot.next_index > self._combat_limit("arena", account):
            self._finish_arena_slot(slot)
            return
        self._claim_arena_tasks(account)
        if self._arena_victory_confirmed(account):
            self._finish_arena_slot(slot)
            return
        self._lower_arena_daily_tasks(account)
        if (self._arena_target_mode_for(account) == 'tickets'
                and self._arena_tickets_exhausted_on_page(account)):
            self._finish_arena_slot(slot)
            return
        # Move away from the opponent cards so their hover tooltip cannot
        # cover the casual button, then wait for that exact visual target.
        Win32.move(*self.screen_point(100, 500))
        self.wait_interruptible(0.25)
        action = self._combat_action_name("arena", slot.next_index)
        status = self.state.action_status(account.name, action)
        if status == "pending":
            slot.victory_confirmed = self._recover_arena_victory_from_evidence(account, slot.next_index)
            frame = self.capture()
            if self._combat_active_visible("arena", frame):
                slot.running = True
                return
            if self._combat_ready_visible("arena", frame):
                if self._arena_victory_confirmed(account):
                    self.commit_action(account, action, "arena page visible after positively recorded victory")
                    slot.next_index += 1
                    return
                raise PendingError("arena pending battle returned without a positive victory marker")
            raise PendingError("arena battle outcome unknown; refusing duplicate start")
        if status == "done":
            if not self._arena_victory_confirmed(account):
                raise PendingError("arena battle is recorded but no positive victory was confirmed")
            slot.next_index += 1
            return
        # The opponent list and casual button repaint after result dialogs and
        # reward claims.  Require a successful guarded revalidation, while
        # allowing a transient frame replacement to retry without any click.
        pending_if(pending_arena(self.state.accounts.get(account.name, {}).get('actions', {})),
                   '原竞技场动作未结清，禁止新开战斗')
        battle_mode = self._click_arena_mode_when_stable(account, action)
        if battle_mode == 'tickets_exhausted':
            self._finish_arena_slot(slot)
            return
        if battle_mode is None:
            if self._arena_victory_confirmed(account):
                self._finish_arena_slot(slot)
                return
            raise PendingError("arena ranked/casual battle button did not stabilize before the required victory")
        slot.victory_confirmed = False
        slot.defeat_confirmed = False
        slot.start_confirmed = False
        slot.start_requested_at = time.monotonic()
        slot.progress_phase = ""
        slot.progress_changed_at = 0.0
        slot.battle_watchdog = BattleWatchdog.from_config(getattr(self, 'config', {}), started_at=time.monotonic())
        slot.battle_watchdog_index = slot.next_index
        # The guarded mode click is already write-ahead logged. Do not wait up
        # to 30 seconds on this account before issuing the other accounts'
        # starts; confirm matching/loading/battle on the periodic poll pass.
        slot.running = True
        slot.poll_phase = 'opening'
        slot.next_poll_at = time.monotonic() + arena_poll_interval(slot)
        self.event('combat_battle_start_requested', account, mode='arena', index=slot.next_index,
                   battle_mode=battle_mode, next_check_seconds=arena_poll_interval(slot))
        return

    def _arena_opening_actions(self, account, index):
        action_record = getattr(self.state, 'action_record', None)
        parent = action_record(account.name, self._combat_action_name('arena', index)) if callable(action_record) else {}
        operation = parent.get('operation_id') if isinstance(parent, dict) else None
        token = '_' + hashlib.sha256(str(operation).encode('utf-8')).hexdigest()[:10] if operation else ''
        return f'arena_opening_{index}{token}_skill2', f'arena_opening_{index}{token}_auto', operation

    def _arena_opening_inputs_recorded(self, account, index):
        skill, auto, _operation = Scheduler._arena_opening_actions(self, account, index)
        required = (skill, auto) if getattr(self, 'arena_second_skill', False) else (auto,)
        return all(self.state.action_status(account.name, action) in ('pending', 'done')
                   for action in required)

    def _arena_opening_once(self, account, index, frame):
        """Write ahead before each opening input; a pending input is never resent."""
        from hyol_identity_overlays import clear_hover_preview
        # A ready page is also accepted by the broad account/page binding
        # probe. It is not an active fight, even after opening inputs were sent.
        if self._combat_ready_visible('arena', frame):
            return False
        if (getattr(self, 'state', None) is not None
                and Scheduler._arena_opening_inputs_recorded(self, account, index)):
            return (Scheduler._battle_hud_visible(self, frame)
                    or (visible(self, 'arena_battle_frame_anchor.bmp', VIEW, frame)
                        and (visible(self, 'battle_auto_off.bmp', BATTLE_AUTO_ROI, frame)
                             or self._battle_auto_on_visible(frame))))
        if self._arena_victory_visible(frame) or self._arena_defeat_visible(frame):
            return False
        known=(Scheduler._battle_hud_visible(self,frame)
               or visible(self, 'arena_battle_frame_anchor.bmp',VIEW,frame))
        if known and not (visible(self, 'battle_auto_off.bmp',BATTLE_AUTO_ROI,frame)
                          or self._battle_auto_on_visible(frame)) and clear_hover_preview(self):
            frame=self.capture()
        if not ((Scheduler._battle_hud_visible(self,frame)
                 or visible(self, 'arena_battle_frame_anchor.bmp', VIEW, frame))
                and (visible(self, 'battle_auto_off.bmp', BATTLE_AUTO_ROI, frame)
                     or self._battle_auto_on_visible(frame))):
            return False
        if any(visible(self, name, roi, frame) for name, roi in (
                ('arena_result_confirm.bmp', (651,449,1151,829)),
                ('arena_defeat_confirm.bmp', (801,580,1101,760)),
                ('arena_rankup_confirm.bmp', (801,600,1101,760)))):
            return False
        skill, auto, operation = Scheduler._arena_opening_actions(self, account, index)
        changed = False
        if getattr(self, 'arena_second_skill', False) and self.state.action_status(account.name, skill) == 'new':
            if not visible(self, 'arena_skill2_key.bmp', (890,920,920,950), frame, threshold=.96):
                return False  # Wait for the skill HUD to paint; no fallback clicks.
            self.click_point(account, 904, 909, skill, ['arena_battle_frame_anchor.bmp'],
                             irreversible=True, frame_predicate=lambda f:
                             visible(self, 'arena_skill2_key.bmp', (890,920,920,950), f, threshold=.96)
                             and not self._arena_victory_visible(f) and not self._arena_defeat_visible(f))
            self.commit_action(account, skill, '本场第二技能已发送一次；不再次点击')
            changed = True
            clear_hover_preview(self)
            frame = self.capture()
        if self.state.action_status(account.name, auto) == 'new':
            changed = True
            if (self._battle_auto_on_visible(frame)
                    or self.state.action_status(account.name, f'battle_auto_{index}') in ('pending', 'done')):
                self.state.set_action(account.name, auto, 'done', '自动已开启或已有发送记录，不切换')
            elif visible(self, 'battle_auto_off.bmp', BATTLE_AUTO_ROI, frame):
                if not self.click_template(account, 'battle_auto_off.bmp', BATTLE_AUTO_ROI, 29,29,
                                           auto, ['arena_battle_frame_anchor.bmp', 'battle_auto_off.bmp'],
                                           irreversible=True):
                    return False
                self.commit_action(account, auto, '本场自动已发送一次；轮询/恢复不再次点击')
        if changed:
            self.event('arena_opening_observed', account, index=index, skill_action=skill,
                       auto_action=auto, battle_operation_id=operation)
        return self._combat_active_visible('arena', frame)

    def _confirm_arena_dialog(self, account, label, control, *, result):
        if result:
            require_dismissal(self, account, *control, 64, 19, label, [control[0]], irreversible=True,
                              missing="arena result confirmation disappeared",
                              seconds=3, stuck="arena result confirmation remained; refusing duplicate")
            self.commit_action(account, label, "arena result confirmation disappeared")
        else:
            require_dismissal(self, account, *control, 70, 28, label, [control[0]], missing="arena defeat confirmation disappeared",
                              stuck="arena defeat confirmation remained after click")

    def _poll_arena_slot(self, slot: CombatSlot) -> None:
        account = slot.account
        frame, slot.observation_frame = slot.observation_frame, None
        captured_at = getattr(frame, '_hyol_captured_at', None)
        if (frame is None or frame is not getattr(self, '_last_frame', None)
                or getattr(self, 'active', None) != account
                or not isinstance(captured_at, (int, float))
                or not 0 <= time.monotonic()-captured_at <= .5):
            frame = self.capture()
        else:
            self.check_stop()
        if visible(self, 'arena_trial_notice_title_current.bmp',(780,270,1190,390),frame,threshold=.98):
            slot.poll_phase = 'settlement'
            from hyol_identity_overlays import dismiss_identity_overlays
            dismiss_identity_overlays(self,account,frame,only_kind='arena_trial_notice')
            return
        self._combat_progress_watchdog(slot, frame)
        matching = (visible(self, "arena_matching_anchor.bmp", (601, 349, 1201, 751), frame)
                    or self._arena_waiting_battle_visible(frame))
        loading = self.template("arena_loading_anchor.bmp", ARENA_LOADING_ROI, frame)[0]
        if (matching or loading or self._battle_hud_visible(frame)) and not slot.start_confirmed:
            slot.start_confirmed = True
            self.event('combat_battle_started', account, mode='arena', index=slot.next_index,
                       phase='matching' if matching else 'loading' if loading else 'battle_hud')
        if matching:
            slot.poll_phase = 'matching'
            return
        if loading:
            slot.poll_phase = 'loading'
            return
        # Do not return merely because the battle frame is visible: the auto
        # control appears inside that frame and must be handled immediately.
        # Result dialogs still take precedence over the auto badge, because the
        # badge can remain painted behind a victory/defeat modal.
        victory = self._arena_victory_visible(frame)
        if self._arena_defeat_visible(frame):
            slot.poll_phase = 'settlement'
            slot.defeat_confirmed, slot.victory_confirmed = True, False
            action = f"arena_attempt_defeat_{slot.next_index}"
            if self.state.action_status(account.name, action) != "done":
                self.state.set_action(account.name, action, "done", "竞技场结果页明确显示失败")
            self.event("arena_defeat_confirmed", account, index=slot.next_index, target=action, variant="result_banner")
        elif victory and not slot.defeat_confirmed:
            slot.poll_phase = 'settlement'
            self._record_arena_victory(account, slot.next_index, "竞技场结果页明确显示胜利")
            slot.victory_confirmed = True
        result = "arena_result_confirm.bmp", (651, 449, 1151, 829)
        defeat = "arena_defeat_confirm.bmp", (801, 580, 1101, 760)
        if visible(self, *result, frame):
            slot.poll_phase = 'settlement'
            slot.result_index = self._next_arena_result_index(account, slot.next_index, slot.result_index)
            label = f"arena_result_confirm_{slot.next_index}_{slot.result_index}"
            Scheduler._confirm_arena_dialog(self, account, label, result, result=True)
            return
        if visible(self, *defeat, frame):
            slot.poll_phase = 'settlement'
            defeat_action = f"arena_defeat_confirm_{slot.next_index}"
            pending_if(self.state.action_status(account.name, defeat_action) == "pending",
                       "arena defeat confirmation outcome unknown; refusing duplicate")
            Scheduler._confirm_arena_dialog(self, account, defeat_action, defeat, result=False)
            self.state.set_action(account.name, defeat_action, "done", "defeat dialog disappeared; no victory recorded")
            slot.defeat_confirmed = True
            self.event("arena_defeat_confirmed", account, index=slot.next_index, target=defeat_action)
            return
        rankdown_button = None
        if visible(self, "arena_rankdown_banner.bmp", (700,220,1250,430), frame, threshold=.98):
            rankdown_button = next((asset for asset in
                ('arena_rankdown_confirm.bmp','arena_rankdown_confirm_idle_current.bmp')
                if visible(self, asset,(800,600,1150,760),frame,threshold=.98)),None)
        if rankdown_button:
            slot.poll_phase = 'settlement'
            defeat_action = f"arena_rankdown_confirm_{slot.next_index}"
            if self.state.action_status(account.name, defeat_action) == "pending":
                raise PendingError("arena rank-down confirmation outcome unknown; refusing duplicate")
            require_click(self, account, rankdown_button, (800, 600, 1150, 760), 62, 15,
                          defeat_action, ["arena_rankdown_banner.bmp", rankdown_button],
                          irreversible=True, threshold=.98, anchor_threshold=.98, frame_predicate=lambda fresh: visible(self, 'arena_rankdown_banner.bmp',(700,220,1250,430),fresh,threshold=.98),
                          missing="arena rank-down confirmation disappeared")
            if not self.wait_absent("arena_rankdown_banner.bmp", (700, 220, 1250, 430), 5, threshold=0.90):
                raise PendingError("arena rank-down result remained after confirmation")
            self.commit_action(account, defeat_action, "战斗失败页已明确确认")
            from hyol_identity_overlays import clear_hover_preview
            clear_hover_preview(self)
            attempt_action = f"arena_attempt_victory_{slot.next_index}"
            if self.state.action_status(account.name, attempt_action) == "done":
                self.state.set_action(account.name, attempt_action, "invalidated", "subsequent rank-down result proved this attempt was a defeat")
            slot.victory_confirmed = False
            slot.defeat_confirmed = True
            self.event("arena_defeat_confirmed", account, index=slot.next_index, target=defeat_action, variant="rank_down")
            return
        rankup_processed = False
        for rankup_index in range(1, 9):
            if rankup_index > 1:
                frame = self.capture()
            rankup = self.template("arena_rankup_confirm.bmp", (801, 600, 1101, 760), frame)
            if not rankup[0]:
                break
            rankup_processed = True
            slot.poll_phase = 'settlement'
            label = f"arena_rankup_confirm_{slot.next_index}_{rankup_index}"
            if self.state.action_status(account.name, label) == "pending":
                raise PendingError("arena rank-up confirmation outcome unknown; refusing duplicate")
            if self.state.action_status(account.name, label) == "done":
                self.wait_interruptible(0.35)
                continue
            if not self.click_template(account, "arena_rankup_confirm.bmp", (801, 600, 1101, 760), 70, 28, label, ["arena_rankup_confirm.bmp"], irreversible=True):
                raise PendingError("arena rank-up confirmation disappeared")
            require_observation(self.wait_absent("arena_rankup_confirm.bmp", (801,600,1101,760), 3), "竞技场确认发送后按钮仍在，保留本次未决确认，不重复点击")
            self.commit_action(account, label, NOTICE_ONLY)  # A rank-up acknowledgement is not used as victory proof.
            self.wait_interruptible(0.35)
        else:
            raise PendingError("arena rank-up confirmation sequence did not settle")
        if rankup_processed:
            frame = self.capture()
        try:
            if self._arena_opening_once(account, slot.next_index, frame):
                slot.poll_phase = ('active' if Scheduler._arena_opening_inputs_recorded(
                    self, account, slot.next_index) else 'opening')
                return
        except SafetyError:
            frame = self.capture()
            if self._combat_active_visible('arena', frame):
                self.event('arena_auto_control_temporarily_occluded', account, index=slot.next_index)
                slot.poll_phase = 'opening'
                return
            raise
        if self._battle_auto_on_visible(frame):
            # A result banner can remain behind an unrecognized confirmation.
            # Its repeated presence is not proof that this attempt finished.
            check_combat_slot_watchdog(self, slot, frame)
            slot.poll_phase = 'active'
            return
        if self._combat_ready_visible("arena", frame):
            action = self._combat_action_name("arena", slot.next_index)
            status = self.state.action_status(account.name, action)
            slot.victory_confirmed = not slot.defeat_confirmed and self._arena_attempt_victory_confirmed(account, slot.next_index)
            if not slot.victory_confirmed and not slot.defeat_confirmed:
                if not slot.start_confirmed:
                    # A just-clicked battle can briefly leave the ready-page
                    # controls visible while the matching overlay is painting.
                    # Keep polling this slot without treating that transition
                    # frame as an unknown result or quarantining it after 6s.
                    if slot.start_requested_at is None:
                        slot.start_requested_at = time.monotonic()
                    elapsed = time.monotonic() - slot.start_requested_at
                    if elapsed < 30:
                        self.event('combat_battle_start_transition_pending', account,
                                   mode='arena', index=slot.next_index,
                                   elapsed_seconds=round(elapsed, 2), timeout_seconds=30)
                        slot.poll_phase = 'opening'
                        return
                raise PendingError("arena returned without a positively confirmed victory or defeat; no matching/loading/battle page or result was confirmed; refusing duplicate start")
            if status == "pending":
                outcome = "returned to arena page after positively confirmed victory" if slot.victory_confirmed else "returned to arena page after confirmed defeat"
                self.commit_action(account, action, outcome)
            elif status != "done":
                raise PendingError("arena returned without a recorded battle start")
            slot.running = False
            slot.poll_phase = 'ready'
            slot.result_index = 0
            completed_index = slot.next_index
            slot.next_index = self._next_combat_index(account, "arena")
            slot.victory_confirmed = False
            slot.defeat_confirmed = False
            slot.start_confirmed = False
            slot.start_requested_at = None
            slot.pending_checks = 0
            slot.next_poll_at = 0.0
            self.event(
                "combat_battle_finished",
                account,
                mode="arena",
                index=completed_index,
                victory=self._arena_attempt_victory_confirmed(account, completed_index),
            )
            return
        check_combat_slot_watchdog(self, slot, frame)
        slot.poll_phase = 'opening'

    def _finish_arena_slot(self, slot: CombatSlot) -> None:
        if slot.complete:
            return
        account = slot.account
        if (slot.next_index > self._combat_limit('arena', account)
                and not self._arena_goal_complete(account)):
            self._defer_arena_slot_at_limit(slot)
            return
        target_mode = self._arena_target_mode_for(account)
        if not visible(self, "arena_ready_anchor.bmp", (851, 199, 1451, 449)):
            raise PendingError("arena completion page is not positively visible")
        if target_mode == 'tickets':
            require_observation(self._arena_tickets_exhausted_on_page(account), '竞技场战令次数尚未归零，不能判定完成')
        else:
            slot.victory_confirmed = self._arena_victory_confirmed(account)
            require_observation(slot.victory_confirmed, "竞技场尚未确认胜利，保持待处理")
        # Always inspect the current rows, even when older claims #1/#2 are done.
        self._claim_arena_tasks(account)
        if target_mode == 'tickets' and not self._arena_daily_rewards_complete(account):
            quota_frame = self.capture()
            if self._arena_unfinished_tasks_visible(quota_frame):
                self.wait_interruptible(.2)
                quota_frame = self.capture()
                if self._arena_unfinished_tasks_visible(quota_frame):
                    proof = self.save_raw_evidence(quota_frame,account,'arena_zero_tickets_unfinished_tasks','verified')
                    self.state.accounts[account.name]['arena_quota_pending_rewards'] = dict(
                        tickets_exhausted=True,unfinished_tasks_observed=True,evidence=str(proof),
                        day=self.state.day,observed_at=now_iso())
                    self.state.save_account(account.name)
                    self._defer_arena_slot_at_limit(slot,tickets_exhausted=True,rewards_checked=True,
                        reason='战令已用尽，但仍有每日任务条件未满足；本号停止战斗并回村，未计领奖')
                    return
        reward_deadline = time.monotonic() + 10
        while time.monotonic() < reward_deadline and not self._arena_daily_rewards_complete(account):
            self._claim_arena_tasks(account)
            if self._arena_daily_rewards_complete(account):
                break
            self.wait_interruptible(0.5)
        if not self._arena_daily_rewards_complete(account):
            if slot.next_index > self._combat_limit('arena', account):
                self._defer_arena_slot_at_limit(slot)
                return
            raise PendingError("竞技场左侧每日两项奖励尚未全部确认领取")
        pending_if(pending_arena(self.state.accounts.get(account.name, {}).get('actions', {})),
                   '竞技场动作仍待核实，不能结清原请求')
        self._close_arena(account, "arena page did not close through a verified X")
        slot.complete = True
        requests = self.state.global_state.setdefault('arena_requests', {})
        request = requests.get(account.name)
        if isinstance(request, dict):
            request.update(status='done', completed_at=now_iso(), target_mode=target_mode)
            request['tickets_exhausted'] = target_mode == 'tickets'
            if target_mode == 'tickets':
                request['ticket_count_at_completion'] = 0
            self.state.save_global()
        claims = sum(self._arena_reward_claim_done(account, index)
                     for index in range(1, ARENA_DAILY_REWARD_CLAIMS + 1))
        rewards_detail = ('two daily reward claims verified' if claims == ARENA_DAILY_REWARD_CLAIMS
                          else 'both daily task rows explicitly exhausted; no additional claim inferred')
        detail = ('ranked tickets exhausted' if target_mode == 'tickets'
                  else f'{self._arena_target_for(account)} arena victories') + '; ' + rewards_detail
        self.state.set_module(account.name, "arena", "done", detail)
        self.event("combat_module_done", account, mode="arena", target_mode=target_mode,
                   wins=self._arena_victory_count(account), target=self._arena_target_for(account),
                   tickets_exhausted=target_mode == 'tickets', claims=claims,
                   daily_rows_exhausted=claims < ARENA_DAILY_REWARD_CLAIMS)

    def _defer_arena_slot_at_limit(self, slot: CombatSlot, *, tickets_exhausted=False,
                                  rewards_checked=False, reason=None) -> None:
        """Close a settled round without reporting an unmet win/ticket goal done."""
        account = slot.account
        actions = self.state.accounts.get(account.name, {}).get('actions', {})
        pending_if(slot.running or Scheduler._pending_actions(actions, 'arena_casual_battle_'),
                   '竞技场原战斗尚未结算，保留凭据并禁止新开')
        pending_if(tickets_exhausted and Scheduler._pending_actions(actions, 'arena_'),
                   '竞技场仍有原操作未决，战令归零不能代替结果核实')
        require_observation(visible(self, 'arena_ready_anchor.bmp', (851, 199, 1451, 449)), '竞技场限额收尾页面尚未核实')
        if not rewards_checked:
            self._claim_arena_tasks(account)
        label = 'arena_tickets_exhausted_pending_close' if tickets_exhausted else 'arena_run_limit_close'
        self._close_arena(account, '竞技场限额收尾尚未核实回村', label, '竞技场限额收尾关闭控件未核实')
        home_evidence=str(self.save_raw_evidence(self.capture(),account,'arena_quota_home','verified'))
        detail = reason or '竞技场每账号每轮最多3场，未完成目标保留下次继续'
        request = self.state.global_state.get('arena_requests', {}).get(account.name)
        if isinstance(request, dict):
            request.update(status='quota_exhausted' if tickets_exhausted else 'limited',
                           round_limited_at=now_iso(), home_returned=True,home_evidence=home_evidence)
            if tickets_exhausted:request.update(tickets_exhausted=True,ticket_count_at_completion=0,rewards_pending=True)
            self.state.save_global()
        self.state.set_module(account.name, 'arena', 'pending', detail)
        self.state.add_pending(account.name, 'arena', detail)
        slot.complete = True
        self.event('arena_tickets_exhausted_rewards_pending' if tickets_exhausted else 'arena_run_limit_reached',
                   account, maximum=None if getattr(self,'arena_calendar_policy_enabled',False) else ARENA_MAX_BATTLES_PER_RUN,
                   wins=self._arena_victory_count(account), home_returned=True, evidence=home_evidence, detail=detail)

    def _observe_survival_pending_page(self, slot: CombatSlot, frame: Image.Image) -> bool:
        """A ready page is progress evidence, never an invented battle outcome."""
        from copy import deepcopy
        account, index = slot.account, slot.next_index
        if not self._combat_ready_visible('survival', frame):
            return False
        action = self._combat_action_name('survival', index)
        original = self.state.accounts[account.name].get('actions', {}).get(action, {})
        observed_scores = []
        for sample in range(3):
            if (not self._combat_ready_visible('survival', frame)
                    or self._combat_active_visible('survival', frame)
                    or not self._survival_page_identity_verified(account, frame)):
                return False
            observed_scores.append(self._survival_observed_score(frame))
            if sample < 2:
                self.wait_interruptible(.35)
                frame = self.capture()
        evidence = self.save_raw_evidence(frame, account, 'survival_pending_progress', 'observed')
        candidates = grade_candidates(frame, self.templates, ASSETS)
        score = observed_scores[-1] if len(set(observed_scores)) == 1 else None
        observations = self.state.accounts[account.name].setdefault('survival_resume_observations', {})
        observations[action] = dict(original_pending=deepcopy(original), score=score,
                                    grades=candidates, evidence=str(evidence), observed_at=now_iso())
        self.state.save_account(account.name)
        self.event('survival_pending_progress_observed', account, index=index,
                   score=score, grades=candidates, evidence=str(evidence), outcome='unknown')
        # A confirmed result close is not proof of point progress. Membership
        # starts at 80/220 for some accounts, so compare this exact run's score
        # baseline against the stable current page instead of counting fights.
        label = f'survival_result_confirm_{index}'
        confirmation = self.state.accounts[account.name].get('actions', {}).get(label, {})
        prior, evidence_key = self._survival_attempt_evidence(account, action)
        baseline = prior.get(evidence_key, {}).get('score_before')
        progressed = (type(baseline) is int and type(score) is int
                      and 0 <= baseline < score <= 220
                      and original.get('status') == 'pending'
                      and not original.get('checkpoint_conflict')
                      and not confirmation.get('checkpoint_conflict'))
        operation = original.get('operation_id')
        expected = operation[:-len(action)] + label if isinstance(operation, str) and operation.endswith(':' + action) else None
        if (progressed and expected and confirmation.get('status') == 'done'
                and confirmation.get('operation_id') == expected):
            self.commit_action(account, action, f'原结算完成且生存积分增加：{baseline}->{score}')
            slot.running = False
            return True
        start = self.state.accounts[account.name].get('actions', {}).get(f'{action}_start', {})
        expected_start = operation + '_start' if expected else None
        if (progressed and expected and confirmation.get('status') == 'pending'
                and confirmation.get('operation_id') == expected
                and start.get('status') == 'done'
                and start.get('operation_id') == expected_start
                and not start.get('checkpoint_conflict')):
            self.commit_action(account, label, "原结算已关闭；三帧实名页面及积分增加已核实")
            self.commit_action(account, action, f"中断后从生存积分对账：{baseline}->{score}")
            slot.running = False
            return True
        slot.running = False
        return False

    def _prepare_survival_slot(self, slot: CombatSlot) -> None:
        account = slot.account
        slot.next_index = self._next_combat_index(account, "survival")
        action = self._combat_action_name("survival", slot.next_index) if slot.next_index <= self._combat_limit("survival") else None
        if action is not None and self.state.action_status(account.name, action) == "pending":
            slot.running = True
            frame = self.switch_account_for_combat(account, "survival", running=True)
            if self._combat_active_visible("survival", frame):
                return
            if self._observe_survival_pending_page(slot, frame) is True:
                return self._prepare_survival_slot(slot)
            start_label = f"{action}_start"
            action_record = self.state.action_record(account.name, action)
            legacy_selection_only = not (isinstance(action_record, dict) and action_record.get('before_evidence'))
            if (self.main_ready(frame)
                    and self.state.action_status(account.name, start_label) == "new"
                    and legacy_selection_only):
                # Only legacy reversible opponent-selection records without a
                # write-ahead click receipt may be cleared on the main page.
                # A real start click with before-evidence is never replayed.
                self.state.set_action(account.name, action, "new", "legacy opponent selection expired before audited fight start")
                self.event("survival_selection_reconciled_without_start", account, index=slot.next_index)
                slot.running = False
                return self._prepare_survival_slot(slot)
            raise PendingError("survival battle outcome unknown; refusing duplicate start")
        frame = self.switch_account_for_combat(account, "survival", running=False)
        reward_result_was_visible = False
        if self.template("survival_reset_confirm_yes.bmp", (701, 469, 1151, 719), frame, threshold=0.92)[0]:
            if self.template("survival_complete_220.bmp", (751, 769, 1151, 1031), frame, threshold=0.98)[0]:
                self._ensure_survival_reset(account)
            elif self.template("survival_score_0.bmp", (751, 769, 1151, 1031), frame)[0]:
                self._cancel_premature_survival_reset(account)
            else:
                raise PendingError("生存演习当前进度不明确，禁止确认或取消重置")
        elif self.template("survival_reward_result_confirm.bmp", (701, 569, 1151, 819), frame)[0]:
            reward_result_was_visible = True
            self.claim_survival_rewards(account)
        else:
            # Keep an already-open survival page and its visible checkpoint.
            if not visible(self, "survival_anchor.bmp", (201, 69, 601, 419), frame):
                self.prepare_main(account)
                self._open_verified_survival(account)
            self._migrate_survival_direct_flow_state(account)
        if (
            reward_result_was_visible
            and self.state.action_status(account.name, "survival_reset") == "pending"
            and visible(self, "survival_complete_220.bmp", (751, 769, 1151, 1031), threshold=0.98)
        ):
            # A reward result modal proven visible before preparation means the
            # previous background reset click could not reach the reset button.
            # The unchanged strict 220/220 page after closing that modal proves
            # no reset transition happened, so retrying the reset is safe.
            self.state.set_action(account.name, "survival_reset", "new", "奖励结果弹窗遮挡了重置，页面仍为220/220")
            self.state.set_action(account.name, "survival_reset_confirm_yes", "new", "重置未进入确认阶段")
            self.event("survival_reset_reconciled_blocked_by_reward_modal", account)
        slot.next_index = self._next_combat_index(account, "survival")
        score_deadline = time.monotonic() + 20
        score, score_full = None, False
        roi = (751, 769, 1151, 1031)
        while time.monotonic() < score_deadline:
            page = self.capture()
            readings = ((0, self.template("survival_score_0.bmp", roi, page)[0]),
                        (20, self._survival_score_twenty_visible(page)),
                        (80, visible(self, "survival_score_80.bmp", roi, page)),
                        (140, visible(self, "survival_score_140.bmp", roi, page, threshold=.98)),
                        (160, visible(self, "survival_score_160.bmp", roi, page, threshold=.98)))
            score = 200 if self._survival_score_two_hundred_visible(page) else next(
                (value for value, matched in readings if matched), None)
            score_full = self._survival_full_score_visible(page)
            if score is not None or score_full:
                break
            self.wait_interruptible(1)
        if score == 0 and self.state.action_status(account.name, "survival_reset") == "pending":
            self.commit_action(account, "survival_reset", "重置后页面稳定为0/220")
            if self.state.action_status(account.name, "survival_reset_confirm_yes") == "pending":
                self.commit_action(account, "survival_reset_confirm_yes", "确认弹窗已消失且页面稳定为0/220")
            self.state.set_action(account.name, "survival_second_run_started", "done", "首轮完成后的重置已由0/220确认")
            self.event("survival_reset_reconciled_from_zero", account)
        if (
            self.state.action_status(account.name, "survival_reset") == "done"
            and self.state.action_status(account.name, "survival_second_run_started") == "new"
        ):
            self.state.set_action(account.name, "survival_second_run_started", "done", "兼容本日旧版已先重置的实机状态")
        # Score checkpoints describe the page, not historical battle counts.
        # Preserve every old action and resume only the next audited attempt.
        if score_full:
            self._finish_survival_slot(slot)
            return
        self.event("survival_score_observed", account, score=score)
        require_observation(visible(self, "survival_anchor.bmp", (201, 69, 601, 419)), "生存页面未确认，禁止选择副本")
        self.event("combat_slot_prepared", account, mode="survival", next_index=slot.next_index)

    def _survival_glyphs(self, name):
        path = ASSETS / name
        store = getattr(self, 'templates', None)
        if _standard_store(store):
            return store.load(path) > 155
        with Image.open(path) as image:
            return np.asarray(image.convert('L')) > 155

    @staticmethod
    def _same_score_strip(actual, reference, left, right):
        if actual.shape != reference.shape:
            return False
        changed = actual != reference
        changed[:, left:right] = False
        size = changed.size - changed[:, left:right].size
        return size > 0 and (size - np.count_nonzero(changed)) / size >= .985

    def _survival_score_twenty_visible(self, frame: Image.Image | None = None) -> bool:
        """Recognize 20/220 from the current scoreboard font, not the old C badge."""
        frame = frame or self.capture()
        roi = (751, 769, 1151, 1031)
        _matched, score, x, y = self.template("survival_score_80.bmp", roi, frame, threshold=0)
        if score < .90 or x < 0 or y < 0:
            return False
        eighty = Scheduler._survival_glyphs(self, 'survival_score_80.bmp')
        two_twenty = Scheduler._survival_glyphs(self, 'survival_complete_220.bmp')
        actual = np.asarray(frame.crop((x, y, x + 196, y + 37)).convert('L')) > 155
        # 80 and 20 share the suffix and surrounding text. Compare the first
        # glyph against both digits, with an independent margin over eight.
        if not Scheduler._same_score_strip(actual, eighty, 103, 117):
            return False
        digit = actual[6:31, 105:117]
        two = np.mean(digit == two_twenty[6:31, 92:104])
        eight = np.mean(digit == eighty[6:31, 105:117])
        return bool(two >= .92 and two > eight + .08)

    def _survival_full_score_visible(self, frame: Image.Image | None = None) -> bool:
        frame = frame or self.capture()
        ok, _, x, y = self.template('survival_complete_220.bmp', (751,769,1151,1031), frame, threshold=.98)
        if not ok:
            return False
        reference = Scheduler._survival_glyphs(self, 'survival_complete_220.bmp')[6:31, 90:133]
        actual = np.asarray(frame.crop((x + 90, y + 6, x + 133, y + 31)).convert('L')) > 155
        return bool(actual.shape == reference.shape and np.mean(actual == reference) >= .98)

    def _cancel_premature_survival_reset(self, account: Account) -> None:
        require_dismissal(self, account, "survival_reset_confirm_no.bmp", (701, 469, 1151, 719), 39, 13,
                          "survival_cancel_premature_reset", ["survival_reset_confirm_no.bmp"], threshold=.92,
                          missing="首轮未完成，无法取消生存演习重置", seconds=8, stuck="生存演习重置取消结果未知")
        self.state.set_action(account.name, "survival_reset", "new", "首轮未完成，已取消提前重置")
        self.state.set_action(account.name, "survival_reset_confirm_yes", "new", "首轮未完成，未确认重置")
        self.event("survival_premature_reset_cancelled", account)

    def _survival_partial_score(self, frame):
        if self._survival_score_twenty_visible(frame):
            return 20
        if self._survival_score_two_hundred_visible(frame):
            return 200
        for value in (80, 140, 160):
            if visible(self, f'survival_score_{value}.bmp', (751,769,1151,1031), frame, threshold=.98):
                return value
        return None

    def _survival_score_two_hundred_visible(self, frame):
        """Recognize 200/220 using the enrolled zero glyph, never as full score."""
        if visible(self, 'survival_score_200.bmp', (751,769,1151,1031), frame, threshold=.98):
            return True
        _ok, score, x, y = self.template('survival_complete_220.bmp',
            (751, 769, 1151, 1031), frame, threshold=0)
        if score < .90 or x < 0 or y < 0:
            return False
        reference = Scheduler._survival_glyphs(self, 'survival_complete_220.bmp')
        h, w = reference.shape
        actual = np.asarray(frame.crop((x, y, x+w, y+h)).convert('L')) > 155
        return bool(Scheduler._same_score_strip(actual, reference, 105, 118)
                    and np.mean(actual[6:31, 105:118] == reference[6:31, 118:131]) >= .98)

    def _survival_observed_score(self, frame: Image.Image) -> int | None:
        """Read actual points, including membership-start 80/220.

        The displayed score is a checkpoint, not a count of completed fights.
        A separate reset action determines the round, never the starting score.
        """
        if self._survival_full_score_visible(frame):
            return 220
        if self._survival_score_two_hundred_visible(frame):
            return 200
        if self._survival_score_twenty_visible(frame):
            return 20
        roi = (751, 769, 1151, 1031)
        for score in (140, 160, 80, 0):
            if visible(self, f"survival_score_{score}.bmp", roi, frame, threshold=.98):
                return score
        return None

    def _survival_page_identity_verified(self, account: Account, frame: Image.Image) -> bool:
        """A full-screen page retains only this run's verified tab custody."""
        if self.verify_identity(account, frame)[0]:
            return True
        from hyol_run_context import RunContext
        from hyol_checkpoints import current_identity_mask
        context = getattr(self, 'run_context', None)
        if not isinstance(context, RunContext) or not context.binding:
            return False
        binding = context.binding
        if (binding['mapping'].get(account.index) != self.state.aliases.get(account.name, account.name)
                or self.active != account
                or self._saved_tab_mapping().get(account.name) != account.tab_x
                or not context.layout_matches(frame)
                or self._generic_active_tab_x(frame) != account.tab_x
                or not self.healthy(frame)
                or not self._combat_ready_visible('survival', frame)
                or self._combat_active_visible('survival', frame)
                or int(current_identity_mask(frame, self.templates).sum()) >= 50):
            return False  # A visible but different role must never use hidden-page custody.
        try:
            context.check_window(self)
        except PendingError:
            return False
        reference = binding['frames'].get(account.index)
        if reference is None or binding['centers'][account.index-1] != account.tab_x:
            return False
        def title_mask(image, x):
            return np.asarray(image.crop((x-48,5,x+24,30)).convert('L')) < 105
        previous, current = title_mask(reference, account.tab_x), title_mask(frame, account.tab_x)
        if previous.any() or current.any():
            return mask_f1(previous, current) >= .70
        # One observed tab can have no title text. Treat that only as a unique
        # chrome feature within the same six-role binding, never as identity alone.
        return sum(not title_mask(image, binding['centers'][slot-1]).any()
                   for slot, image in binding['frames'].items()) == 1

    def _survival_attempt_evidence(self, account: Account, action: str):
        from hyol_run_context import RunContext
        context = getattr(self, 'run_context', None)
        if isinstance(context, RunContext):
            pending_if(Path(self.state.directory).resolve() != context.directory.resolve(), '生存账本不属于当前运行，禁止绑定操作凭据')
            record = self.state.accounts[account.name]
            scope = f'survival:{context.identifier}:{account.account_id}'
            pending_if(record.get('survival_operation_scope', scope) != scope, '生存操作编号属于其他运行或账号，保留原记录')
            record['survival_operation_scope'] = scope
        run = 2 if self.state.action_status(account.name, "survival_second_run_started") == "done" else 1
        observations = self.state.accounts[account.name].setdefault("survival_attempt_observations", {})
        return observations, f"run_{run}:{action}"

    def reconcile_survival_partial_reset(self, account, frame):
        """Prove a reset from its own before image and remaining 1 -> 0, never score alone."""
        if self.state.action_status(account.name, 'survival_reset') != 'pending':
            return False
        if (not self.template('survival_anchor.bmp', (201,69,601,419), frame, threshold=.92)[0]
                or not self._survival_page_identity_verified(account, frame)
                or self._survival_partial_score(frame) is None
                or self._survival_reset_remaining(frame) != 0):
            return False
        actions = self.state.accounts.get(account.name, {}).get('actions', {})
        if pending_survival(actions):
            return False
        record = self.state.action_record(account.name, 'survival_reset')
        if record.get('checkpoint_conflict'):
            return False
        paths = [Path(record['before_evidence'])] if record.get('before_evidence') else []
        if not paths:
            # Older versions logged before-image paths without putting them in
            # the ledger. Only the original operation's timestamp may select one.
            # Pure directory discovery: no progress index or reader is created.
            from hyol_task_progress import discover_log_roots
            try:
                stamp = datetime.fromisoformat(record['updated_at'])
            except (ValueError, KeyError):
                return False
            for logs in dict.fromkeys((LOGS, *discover_log_roots(ROOT))):
                folder = logs/'scheduler_evidence'/self.state.day/slug(account.name)
                for path in folder.glob('*_before_survival_reset.jpg'):
                    try:
                        at = datetime.strptime(path.name[:13], '%H%M%S_%f').time()
                        observed = stamp.replace(hour=at.hour, minute=at.minute, second=at.second, microsecond=at.microsecond)
                        if 0 <= (stamp-observed).total_seconds() <= 5:
                            paths.append(path)
                    except ValueError:
                        continue
        paths = list(dict.fromkeys(paths))
        if len(paths) != 1 or not paths[0].is_file():
            return False
        with Image.open(paths[0]) as image:
            before = image.convert('RGB')
        if not (self._survival_page_identity_verified(account, before)
                and self._survival_full_score_visible(before)
                and self._survival_reset_remaining(before) == 1
                and any(visible(self, name, (1151,769,1451,1031), before, threshold=.98)
                        for name in ('survival_final_claimed.bmp','survival_final_claimed_current.bmp'))):
            return False
        after = self.save_raw_evidence(frame, account, 'survival_partial_reset', 'verified')
        self.state.accounts[account.name]['actions']['survival_reset'].setdefault('before_evidence', str(paths[0]))
        self.state.save_account(account.name)
        self.commit_action(account, 'survival_reset', '原重置前220/220已领奖、剩余1次；当前部分积分且剩余0次')
        if self.state.action_status(account.name, 'survival_reset_confirm_yes') == 'pending':
            self.commit_action(account, 'survival_reset_confirm_yes', '原重置剩余次数1→0已确认')
        self.event('survival_partial_reset_reconciled', account, before_evidence=str(paths[0]),
                   evidence=str(after), score=self._survival_partial_score(frame),
                   detail='只对账原重置，不补记任何战斗次数或胜负')
        return True

    def _survival_reset_remaining(self, frame):
        roi = (851,769,1251,1031)
        zero = any(visible(self, name,roi,frame,threshold=.98) for name in
                   ('survival_reset_zero_text.bmp','survival_reset_zero_current.bmp'))
        one = visible(self, 'survival_reset.bmp',roi,frame,threshold=.98)
        if zero == one:
            return None
        return 0 if zero else 1

    def _stable_survival_reset_remaining(self):
        first = self._survival_reset_remaining(self.capture())
        self.wait_interruptible(.2)
        second = self._survival_reset_remaining(self.capture())
        pending_if(first is None or first != second, '生存免费重置剩余次数未连续确认，保留原进度，不重置或按零次完成')
        return second

    def _ensure_survival_reset(self, account: Account) -> None:
        reset_action = "survival_reset"
        confirm_action = "survival_reset_confirm_yes"
        if self.reconcile_survival_partial_reset(account, self.capture()) is True:
            return
        confirm_visible = visible(self, "survival_reset_confirm_yes.bmp", (701, 469, 1151, 719), threshold=0.92)
        if confirm_visible:
            # Builds before direct-flow v2 incorrectly committed the reset by
            # seeing the unchanged 0/220 text behind this blocking modal.
            if self.state.action_status(account.name, reset_action) != 'pending':
                self.state.set_action(account.name, reset_action, "pending", "等待确认重置生存演习")
            pending_if(self.state.action_status(account.name, confirm_action) == "pending", '生存重置确认已发送但结果仍未知，保留原确认，不重复点击')
            require_click(self, account, "survival_reset_confirm_yes.bmp", (701, 469, 1151, 719), 38, 13,
                          confirm_action, ["survival_reset_confirm_yes.bmp"],
                          irreversible=True, threshold=0.92,
                          missing="生存演习重置确认按钮消失")
            if not self.wait_absent("survival_reset_confirm_yes.bmp", (701, 469, 1151, 719), 8, threshold=0.92):
                raise PendingError("生存演习重置确认结果未知")
            # A membership account may restart at 80/220, not 0/220.
            # The recorded full-score/claimed before image and reset-counter
            # drop from 1 to 0 are required before accepting a partial score.
            if self.reconcile_survival_partial_reset(account, self.capture()) is True:
                return
        elif self.state.action_status(account.name, confirm_action) == "pending":
            require_observation(visible(self, "survival_score_0.bmp", (751, 769, 1151, 1031)), "生存演习重置确认结果未知")

        if self.state.action_status(account.name, reset_action) == "done":
            return
        new_reset = self.state.action_status(account.name, reset_action) == "new"
        if new_reset:
            pending_if(self._stable_survival_reset_remaining() != 1, '生存免费重置次数不是1，未发送重置')
            require_click(self, account, "survival_reset.bmp", (851, 769, 1251, 1031), 66, 18,
                          reset_action, ["survival_anchor.bmp"],
                          irreversible=True,
                          missing="生存演习重置状态不可用")
            if self.wait_template("survival_reset_confirm_yes.bmp", (701, 469, 1151, 719), 8, threshold=0.92):
                return self._ensure_survival_reset(account)
        # A completed run can reset without a modal. Require a stable zero
        # or the original source image and counter proof of a partial score.
        if not self.wait_template("survival_score_0.bmp", (751, 769, 1151, 1031), 8):
            if self.reconcile_survival_partial_reset(account, self.capture()) is True:
                return
            if new_reset:
                raise PendingError("生存演习重置后既无确认弹窗也未稳定为0/220")
            raise PendingError("生存演习重置后未确认0/220或有来源的会员初始积分，禁止重复重置")
        if new_reset:
            self.commit_action(account, reset_action, "完成态重置后页面直接稳定为0/220")
            self.event("survival_reset_committed_without_modal", account)
            return
        if self.state.action_status(account.name, confirm_action) == "pending":
            self.commit_action(account, confirm_action, "确认按钮消失且0/220已显示")
        self.commit_action(account, reset_action, "重置确认完成且0/220已显示")

    def _open_verified_survival(self, account: Account) -> None:
        """Open the current direct toolbar entry and require the real page title.

        The former daily-practice route now opens 忍者考试 in the live client,
        whose first-row artwork is similar enough to the old survival replay to
        produce a false match.  The direct toolbar icon plus the 生存演习 title
        anchor is the current two-factor entry proof.
        """
        self.ensure_activity_toolbar(account, "survival_toolbar_current_core.bmp", (1120,69,1320,169))
        require_click(self, account, "survival_toolbar_current_core.bmp", (1120, 69, 1320, 169), 13, 22,
                      "survival_direct_entry", ["anchor_top_menu.bmp"],
                      threshold=0.92,
                      missing="生存演习顶部入口未识别")
        require_observation(self.wait_template("survival_anchor.bmp", (201, 69, 601, 419), 12), "生存演习页面标题未确认")

    def ensure_activity_toolbar(self, account: Account, target: str, roi: tuple[int, int, int, int]) -> None:
        frame = self.capture()
        if self.template(target, roi, frame, threshold=.92)[0]:
            return
        require_observation(self.main_ready(frame), '活动入口未见且主界面未确认，禁止展开菜单')
        expand_roi = (1665,69,1710,135)
        if not visible(self, 'toolbar_expand_current.bmp', expand_roi, frame, threshold=.95):
            evidence = self.save_raw_evidence(frame, account, 'activity_toolbar_unknown', 'pending')
            raise PendingError(f'活动入口和折叠菜单按钮均未确认；画面={evidence}')
        require_dismissal(self, account, 'toolbar_expand_current.bmp', expand_roi, 11, 25, 'activity_toolbar_expand',
                          ['anchor_top_menu.bmp', 'toolbar_expand_current.bmp'], threshold=.95,
                          missing='活动菜单展开按钮点击前已变化', seconds=8, stuck='活动菜单展开后未确认变化，禁止重复点击')
        if not self.wait_template(target, roi, 8, threshold=.92):
            raise PendingError(f'活动菜单展开后未确认入口：{target}')
        self.event('activity_toolbar_expanded', account, target=target)

    def _migrate_survival_direct_flow_state(self, account: Account) -> None:
        """Verify the direct entry without rewriting historical battle evidence."""
        marker = "survival_direct_entry_v2"
        if self.state.action_status(account.name, marker) == "done":
            return
        # Entry verification does not invalidate settled or pending battles.
        # Old logs remain available for reconciliation; route markers are ignored.
        self.state.set_action(account.name, marker, "done", "生存演习顶部入口及页面标题均已确认")
        self.event("survival_direct_flow_verified", account)

    def _select_highest_survival_grade(self, account: Account, index: int) -> dict | None:
        """Wait briefly for overlays to clear, then require a stable grade/counter."""
        deadline = time.monotonic() + getattr(self, "survival_selection_timeout", 30.0)
        signature = None
        last_error = "生存副本等级或次数未完整识别"
        while True:
            frame = self.content_guard(account, ["survival_anchor.bmp"])
            if self._survival_full_score_visible(frame):
                return None
            candidates = grade_candidates(frame, self.templates, ASSETS)
            try:
                if {item["grade"] for item in candidates} != {item[0] for item in SURVIVAL_GRADES}:
                    raise ValueError("生存副本等级未完整识别，不能确认最高可挑战等级")
                current = choose_grade(candidates)
                if current is None:
                    raise ValueError("生存未满分且无已核实可挑战副本")
            except ValueError as exc:
                if str(exc) != last_error:
                    self.event('survival_grade_read_pending', account, index=index,
                               detail=str(exc), grades=candidates)
                last_error = str(exc)
                signature = None
            else:
                current_signature = tuple(current[key] for key in ("grade", "x", "y", "remaining"))
                if current_signature == signature:
                    break
                signature, selected = current_signature, current
            if time.monotonic() >= deadline:
                evidence = self.save_raw_evidence(frame, account, "survival_selection_unknown", "pending")
                raise PendingError(f"{last_error}；画面={evidence}")
            self.wait_interruptible(.4)
        # A narrow ROI prevents matching another card of the same grade.
        x, y = selected["x"], selected["y"]
        with Image.open(ASSETS / selected["template"]) as badge:
            width, height = badge.size
        require_click(self, account, selected["template"], (x - 2, y - 2, x + width + 2, y + height + 2), width // 2, height // 2,
                      f"survival_select_step_{index}", ["survival_anchor.bmp"],
                      threshold=.95,
                      missing="生存最高级副本点击前已变化")
        self.event("survival_highest_grade_selected", account, index=index, **selected)
        return selected

    def _start_survival_slot(self, slot: CombatSlot) -> None:
        account = slot.account
        if slot.running or slot.complete:
            return
        if slot.next_index > self._combat_limit("survival"):
            self._finish_survival_slot(slot)
            return
        action = self._combat_action_name("survival", slot.next_index)
        status = self.state.action_status(account.name, action)
        if status == "pending":
            if self._combat_active_visible("survival"):
                slot.running = True
                return
            raise PendingError(f"{action} has an unknown prior outcome; refusing duplicate battle")
        if status == "done":
            slot.next_index += 1
            return
        if any(self.state.action_status(account.name, label) in ('pending', 'done')
               for label in (action + '_start', f'survival_result_confirm_{slot.next_index}')):
            raise PendingError('生存原开战或结算凭据仍存在，禁止覆盖积分基线或再次开战')
        actions = self.state.accounts[account.name].get('actions', {})
        pending_if(Scheduler._pending_actions(actions, ('survival_reset','survival_claim_','survival_reward_result_confirm')),
                   '生存重置或奖励动作仍未决，禁止选择下一场或覆盖本轮积分基线')
        # VIP accounts may begin at 80/220; an initial nonzero score is normal.
        # Record the observed point baseline before selecting an opponent.
        before_frame = self.content_guard(account, ['survival_anchor.bmp'])
        before_score = self._survival_observed_score(before_frame)
        if before_score is None:
            evidence = self.save_raw_evidence(before_frame, account, "survival_before_score_unknown", "pending")
            raise PendingError(f"生存开战前积分不明确，保留本场：{evidence}")
        selected = self._select_highest_survival_grade(account, slot.next_index)
        if selected is None:
            self._finish_survival_slot(slot)
            return
        if not self.wait_template("survival_fight_start_core.bmp", (751, 169, 1151, 419), 30, threshold=0.92):
            raise PendingError("survival fight-start state unknown; battle remains pending")
        observations, key = self._survival_attempt_evidence(account, action)
        observations[key] = dict(score_before=before_score, grade=selected['grade'],
                                 remaining_before=selected['remaining'], observed_at=now_iso())
        self.state.save_account(account.name)
        slot.start_requested_at = time.monotonic()
        slot.battle_watchdog = BattleWatchdog.from_config(getattr(self, 'config', {}), started_at=slot.start_requested_at)
        slot.battle_watchdog_index = slot.next_index
        self._click_survival_fight_start(slot)
        slot.start_confirmed = True
        slot.running = True
        # Yield to the next account immediately after the guarded start action.
        # Speed is verified and set to x2 on this slot's next poll, so a slow
        # speed-control repaint cannot delay other accounts' battle starts.
        self.event("combat_battle_started", account, mode="survival", index=slot.next_index)

    def _click_survival_fight_start(self, slot: CombatSlot) -> None:
        account = slot.account
        action = self._combat_action_name("survival", slot.next_index)
        label = f"{action}_start"
        status = self.state.action_status(account.name, action)
        if status == "pending" and self.state.action_status(account.name, label) == "new":
            action_record = self.state.action_record(account.name, action)
            legacy_selection_only = not (isinstance(action_record, dict) and action_record.get('before_evidence'))
            if legacy_selection_only:
                # Older versions used this action key for reversible opponent
                # selection. Only that record, without a write-ahead click receipt,
                # may be cleared from the positively visible start page.
                self.state.set_action(account.name, action, "new", "fight-start visible; legacy selection pending cleared")
                self.event("survival_selection_reconciled_without_start", account, index=slot.next_index)
                status = "new"
        pending_if(status == "pending", "survival fight-start outcome unknown; refusing duplicate start")
        pending_if(status == "done", "survival returned to fight-start after a recorded start; result is unknown")
        require_dismissal(self, account, "survival_fight_start_core.bmp", (751, 169, 1151, 419), 60, 27,
                          action, ["survival_fight_start_core.bmp"], irreversible=True, threshold=.92,
                          missing="survival fight-start button missing",
                          seconds=1.5, stuck="survival fight-start click sent; transition still pending, refusing duplicate")
        self.state.set_action(account.name, label, "done", "fight-start control disappeared and battle transition began")

    def _reconcile_survival_start_transition(self, slot: CombatSlot, frame: Image.Image) -> bool:
        """Confirm a delayed start from fresh bound battle/result evidence without input."""
        account = slot.account
        action = self._combat_action_name('survival', slot.next_index)
        label = action + '_start'
        original = self.state.action_record(account.name, action)
        if (not isinstance(original, dict) or original.get('status') != 'pending'
                or not original.get('before_evidence')
                or self.state.action_status(account.name, label) == 'done'):
            return False
        positive = (self._battle_hud_visible(frame) or self.template(
            'survival_result_confirm.bmp', (701,519,1151,819), frame, threshold=.98)[0])
        if not positive:
            return False
        fresh = self._content_guard_once(account, (
            'survival_battle_hud_left_current.bmp', 'survival_result_confirm.bmp'), .98)
        if not (self._battle_hud_visible(fresh) or self.template(
                'survival_result_confirm.bmp', (701,519,1151,819), fresh, threshold=.98)[0]):
            return False
        if not self.verify_identity(account, fresh)[0]:
            from hyol_run_context import RunContext
            context = getattr(self, 'run_context', None)
            if (not isinstance(context, RunContext) or not context.binding
                    or self.active != account or not context.layout_matches(fresh)
                    or context.binding['mapping'].get(account.index) != self.state.aliases.get(account.name, account.name)
                    or self._saved_tab_mapping().get(account.name) != account.tab_x
                    or self._generic_active_tab_x(fresh) != account.tab_x):
                raise PendingError('延迟开战画面缺少本运行账号与当前标签的唯一绑定')
            context.check_window(self)
        observations, key = self._survival_attempt_evidence(account, action)
        row = self.state.accounts[account.name]
        scope = row.get('survival_operation_scope')
        run = 2 if self.state.action_status(account.name, 'survival_second_run_started') == 'done' else 1
        expected = (f'{scope}:run_{run}:{action}' if scope else
                    f"{row.get('continuation_scope')}:{action}")
        start = self.state.action_record(account.name, label)
        if (not (scope or row.get('continuation_scope')) or original.get('operation_id') != expected
                or original.get('checkpoint_conflict') or start.get('checkpoint_conflict')
                or (start.get('operation_id') and start['operation_id'] != expected + '_start')
                or type(observations.get(key, {}).get('score_before')) is not int):
            raise PendingError('延迟生存开战凭据与本账号、本轮积分基线不一致')
        self.state.set_action(account.name, label, 'done', '后续轮询已从新鲜战斗或结果画面确认原开战转场')
        slot.start_confirmed = True
        self.event('survival_delayed_start_verified', account, index=slot.next_index,
                   duplicate_click=False)
        return True

    def _poll_survival_slot(self, slot: CombatSlot, frame: Image.Image | None = None) -> None:
        account = slot.account
        frame = frame or self.capture()
        if self.template("survival_fight_start_core.bmp", (751, 169, 1151, 419), frame, threshold=0.92)[0]:
            action = self._combat_action_name("survival", slot.next_index)
            start_label = f"{action}_start"
            action_record = self.state.action_record(account.name, action)
            click_may_have_been_sent = (
                isinstance(action_record, dict) and bool(action_record.get('before_evidence'))
            ) or self.state.action_status(account.name, start_label) in ('pending', 'done') or slot.start_confirmed
            if click_may_have_been_sent:
                if slot.start_requested_at is None:
                    slot.start_requested_at = time.monotonic()
                elapsed = time.monotonic() - slot.start_requested_at
                if elapsed < 30:
                    last_notice = getattr(slot, 'last_start_transition_event_at', 0.0)
                    if not last_notice or time.monotonic() - last_notice >= 5:
                        self.event('survival_battle_start_transition_pending', account,
                                   index=slot.next_index, elapsed_seconds=round(elapsed, 2),
                                   timeout_seconds=30, duplicate_click=False)
                        slot.last_start_transition_event_at = time.monotonic()
                    # This is a cooperative scheduler: do not sleep here.
                    # Returning lets the caller poll other accounts while this
                    # tab's start transition is still pending.
                    return
                raise PendingError('生存开战点击已发送，但30秒内未确认离开开战页；保留待处理，不重复点击')
            self._click_survival_fight_start(slot)
            slot.start_confirmed = True
            self.event("combat_battle_started", account, mode="survival", index=slot.next_index, resumed=True)
            return
        self._reconcile_survival_start_transition(slot, frame)
        # Check the result modal before the background battle badge.  This is
        # important on the shared client where the auto badge can outlive the
        # fight-result repaint by one or more frames.
        if visible(self, "survival_result_confirm.bmp", (701, 519, 1151, 819), frame):
            label = f"survival_result_confirm_{slot.next_index}"
            result_status = self.state.action_status(account.name, label)
            pending_if(result_status == "pending", "survival result confirmation outcome unknown; refusing duplicate")
            pending_if(result_status == "done", "生存原场结算已核实但按钮再次出现；保留原完成记录，不重复点击")
            action = self._combat_action_name("survival", slot.next_index)
            if self.state.action_status(account.name, action) != "pending":
                raise PendingError(f"{action} has no pending battle start to commit")
            if not self.click_template(account, "survival_result_confirm.bmp", (701, 519, 1151, 819), 63, 18, label, ["survival_result_confirm.bmp"], irreversible=True):
                raise PendingError("survival result confirmation disappeared")
            if not self.wait_absent("survival_result_confirm.bmp", (701, 519, 1151, 819), 10):
                raise PendingError("survival result confirmation remained; outcome is pending")
            if not self.wait_template("survival_anchor.bmp", (201, 69, 601, 419), 10):
                raise PendingError("survival page did not return after result")
            action = self._combat_action_name("survival", slot.next_index)
            if self.state.action_status(account.name, action) != "pending":
                raise PendingError(f"{action} has no pending battle start to commit")
            observations, key = self._survival_attempt_evidence(account, action)
            baseline = observations.get(key, {}).get('score_before')
            # The score can repaint after the dialog disappears. Observe, do not
            # repeat the result click or the fight if the score is still stale.
            score_after = None
            deadline = time.monotonic() + 4
            stable = 0
            while time.monotonic() < deadline:
                fresh = self.capture()
                observed = self._survival_observed_score(fresh)
                if (type(baseline) is int and type(observed) is int
                        and 0 <= baseline < observed <= 220
                        and self._combat_ready_visible('survival', fresh)
                        and self._survival_page_identity_verified(account, fresh)):
                    stable = stable + 1 if observed == score_after else 1
                    score_after = observed
                    if stable >= 2:
                        break
                else:
                    stable = 0
                self.wait_interruptible(.35)
            if stable < 2:
                evidence = self.save_raw_evidence(self.capture(), account,
                                                  f"survival_step_{slot.next_index}_score_unverified", "pending")
                raise PendingError(f"生存结算未证实积分增加：原积分={baseline}，当前={score_after}；"
                                   f"本场保持待续，不重复开战；{evidence}")
            self.commit_action(account, label, "result closed; point increase independently confirmed")
            self.commit_action(account, action, f"survival score confirmed: {baseline}->{score_after}")
            self.reconcile_survival_finished_speed_controls(account)
            slot.running = False
            slot.next_index += 1
            slot.start_confirmed = False
            slot.start_requested_at = None
            self.event("combat_battle_finished", account, mode="survival", index=slot.next_index - 1)
            return
        ensure_speed = getattr(self, "_ensure_survival_battle_x2", None)
        if callable(ensure_speed):
            ensure_speed(slot, frame)
        self._combat_progress_watchdog(slot, frame)
        if visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame):
            if not self.click_template(account, "battle_auto_off.bmp", BATTLE_AUTO_ROI, 29, 29, f"survival_battle_auto_{slot.next_index}", ["battle_auto_off.bmp"]):
                raise PendingError("survival auto-battle control disappeared")
            if not self._wait_battle_auto_on(5):
                # The control can be hidden by a skill animation immediately
                # after the click.  Auto is reversible: keep the battle
                # running and re-observe on the next round-robin pass instead
                # of turning a healthy fight into an unknown result.
                self.event("survival_auto_enable_recheck", account, index=slot.next_index)
            return
        self.wait_interruptible(0.4)

    def reconcile_survival_result_confirmations(self, account: Account) -> None:
        """Repair legacy orphan confirmations only from committed battle records."""
        for step in range(1, self._combat_limit("survival") + 1):
            label = f"survival_result_confirm_{step}"
            action = self._combat_action_name("survival", step)
            if (self.state.action_status(account.name, label) == "pending"
                    and self.state.action_status(account.name, action) == "done"
                    and self.state.action_status(account.name, action + "_start") == "done"):
                self.commit_action(account, label, "旧版结算确认补记：同关开战及结算返回均已有完成记录")
        self.reconcile_survival_finished_speed_controls(account)

    def reconcile_survival_finished_speed_controls(self, account: Account) -> int:
        """Expire an unverified UI toggle only after its exact battle settled.

        Expired is not a successful x2 observation. Preserve the pending input
        and its evidence, and never use this path for starts, rewards or resets.
        """
        from copy import deepcopy
        from hyol_run_context import RunContext
        context = getattr(self, 'run_context', None)
        if not isinstance(context, RunContext):
            return 0
        data = self.state.accounts.get(account.name, {})
        actions = data.get('actions', {})
        observations = data.get('survival_attempt_observations', {})
        scope = data.get('survival_operation_scope')
        if not scope or not isinstance(actions, dict) or not isinstance(observations, dict):
            return 0
        # Snapshot only possible speed inputs. An idle check needs no disk I/O.
        pending = [(key, row) for key, row in actions.items() if isinstance(row, dict)
                   and row.get('status') == 'pending' and key.startswith('survival_run_')]
        if not pending or Path(self.state.directory).resolve() != context.directory.resolve():
            return 0
        if scope != f'survival:{context.identifier}:{account.account_id}':
            return 0
        changed = 0
        for key, row in pending:
            match = re.fullmatch(r'survival_run_([12])_battle_speed_x2_([1-9][0-9]*)', key)
            if not match:
                continue
            run, step = match.groups()
            names = (f'survival_battle_step_{step}', f'survival_battle_step_{step}_start',
                     f'survival_result_confirm_{step}')
            parents = [actions.get(name, {}) for name in names]
            records = [row, *parents]
            if any(not isinstance(record, dict) or record.get('origin') or record.get('checkpoint_conflict')
                   for record in records):
                continue
            prefix = f'{scope}:run_{run}:'
            if row.get('operation_id') != prefix + key or any(
                    record.get('status') != 'done' or record.get('operation_id') != prefix + name
                    for name, record in zip(names, parents)):
                continue
            points = re.fullmatch(r'survival score confirmed: ([0-9]+)->([0-9]+)', str(parents[0].get('detail', '')))
            observed = observations.get(f'run_{run}:{names[0]}', {})
            if (not points or not isinstance(observed, dict) or type(observed.get('score_before')) is not int
                    or observed['score_before'] != int(points[1])
                    or not 0 <= int(points[1]) < int(points[2]) <= 220):
                continue
            try:
                sent = datetime.fromisoformat(row['updated_at'])
                settled = datetime.fromisoformat(parents[0]['updated_at'])
                if sent > settled or sent.date().isoformat() != self.state.day or settled.date() != sent.date():
                    continue
                evidence = {name: str(record['before_evidence']) for name, record in
                            ((key, row), (names[0], parents[0]), (names[2], parents[2]))}
                if not all(Path(path).is_file() for path in evidence.values()):
                    continue
            except (KeyError, TypeError, ValueError, OSError):
                continue
            original = deepcopy(row)
            self.state.set_action(account.name, key, 'expired', '原二倍速效果未知；同账号同轮同场开战、积分增加及结算已核实，按钮已失效，禁止重试')
            actions[key].update(speed_verified=False, original_pending=original,
                resolution=dict(reason='parent_battle_completed', parents={name: deepcopy(record)
                                for name, record in zip(names, parents)}, evidence=evidence))
            self.state.save_account(account.name)
            self.event('survival_speed_observation_expired', account, action=key,
                       operation_id=original['operation_id'], speed_verified=False, evidence=evidence)
            changed += 1
        return changed

    def _finish_survival_slot(self, slot: CombatSlot) -> None:
        if slot.complete:
            return
        account = slot.account
        if not visible(self, "survival_anchor.bmp", (201, 69, 601, 419)):
            raise PendingError("survival completion page is not positively visible")
        if not self.wait_template("survival_complete_220.bmp", (751, 769, 1151, 1031), 8, threshold=0.98):
            frame = self.capture()
            evidence = self.save_raw_evidence(frame, account, "survival_score_before_completion", "pending")
            _, score, _, _ = self.template("survival_complete_220.bmp", (751, 769, 1151, 1031), frame, threshold=0)
            self.event("survival_score_unverified", account, score=round(score, 4), evidence=str(evidence))
            raise PendingError(f"survival score is not positively 220; evidence={evidence}")
        if not self._survival_full_score_visible():
            evidence = self.save_raw_evidence(self.capture(), account, 'survival_full_digits_unverified', 'pending')
            raise PendingError(f'生存220分数字未严格确认；画面={evidence}')
        actions = self.state.accounts[account.name].get('actions', {})
        pending_if(pending_survival(actions), '生存仍有未决开战或结算，禁止领奖、重置或覆盖原动作')
        self.claim_survival_rewards(account)
        self.reconcile_survival_result_confirmations(account)
        if self.state.action_status(account.name, "survival_second_run_started") != "done":
            reset_exhausted = self._stable_survival_reset_remaining() == 0
            if reset_exhausted:
                self.close_survival(account)
                slot.complete = True
                self.state.set_module(account.name, "survival", "done", "满分领奖、重置次数0且已回村")
                self.event('combat_module_done', account, mode='survival', reset_exhausted=True)
                return
            self._ensure_survival_reset(account)
            archive_survival_round(self, account, self.event)
            slot.running = False
            slot.next_index = 1
            slot.start_confirmed = False
            slot.start_requested_at = None
            self.event("survival_second_run_started", account)
            return
        pending_if(self._stable_survival_reset_remaining() != 0, '生存第二轮完成后免费重置次数与原记录不一致，保留待核实')
        self.close_survival(account)
        slot.complete = True
        self.state.set_module(account.name, "survival", "done")
        self.event("combat_module_done", account, mode="survival")

    def run_combat_interleaved(self, mode: str) -> None:
        """Run arena or survival using a cooperative six-tab round robin.

        One OS thread and one foreground lease are retained.  The scheduler
        starts at most one battle per account, rotates to the next tab while
        those battles run, then polls result dialogs and starts the next round.
        This is the safe equivalent of concurrent starts for a shared window.
        """
        if mode not in ("arena", "survival"):
            raise ValueError(f"unsupported combat mode: {mode}")
        required = (
            [*ARENA_ASSETS, "arena_rankup_confirm.bmp", "arena_defeat_confirm.bmp", "arena_battle_frame_anchor.bmp", *AUTO_ASSETS]
            if mode == "arena"
            else [
                "survival_toolbar_current_core.bmp",
                "survival_anchor.bmp", "survival_close.bmp", "survival_reset.bmp", "survival_reset_confirm_yes.bmp", "survival_reset_confirm_no.bmp", "survival_score_0.bmp", "survival_score_80.bmp", "survival_score_140.bmp", "survival_score_160.bmp", "survival_score_200.bmp", "survival_complete_220.bmp",
                "survival_grade_ss.bmp", "survival_grade_s.bmp", "survival_grade_a_current.bmp", "survival_grade_b_current.bmp", "survival_grade_c.bmp", "survival_fight_start.bmp", "survival_fight_start_core.bmp", "survival_result_confirm.bmp",
                *AUTO_ASSETS, "battle_speed_x1.png", "battle_speed_x2.png", "survival_claim_all.bmp", "survival_claim_confirm_yes.bmp",
                "survival_reward_result_confirm.bmp", "survival_final_claimed.bmp",
            ]
        )
        self.ensure_assets(required)
        eligible_accounts = self.combat_eligible_accounts()
        if not eligible_accounts:
            raise PendingError(f"no online, positively identified account is available for {mode}")
        if mode == "arena":
            for account in eligible_accounts:
                self.ensure_arena_run_cap(account)
            self.arena_eligible_accounts = {account.name for account in eligible_accounts}
            skipped = [account.name for account in self.accounts if account.name not in self.arena_eligible_accounts]
            self.event("arena_unavailable_accounts_skipped", accounts=skipped, eligible=sorted(self.arena_eligible_accounts))
        slots = [CombatSlot(account, mode, next_index=self._next_combat_index(account, mode))
                 for account in eligible_accounts]
        for slot in slots:
            slot.complete = bool(self._account_module_complete(slot.account, mode))

        def prepare_and_start(slot, *, first=False):
            if first or slot.needs_prepare:
                if mode == "arena":
                    self._prepare_arena_slot(slot)
                else:
                    self._prepare_survival_slot(slot)
                if not first:
                    slot.needs_prepare = False
            # A journaled start is pollable immediately, before preparing the next tab.
            if not slot.complete and not slot.running:
                if mode == "arena":
                    self._start_arena_slot(slot)
                else:
                    self._start_survival_slot(slot)

        def schedule(slot):
            if slot.running:
                slot.next_poll_at = time.monotonic() + (arena_poll_interval(slot) if mode == 'arena' else .4)

        def failed(slot, exc, *, first=False):
            account, detail = slot.account, str(exc)
            if isinstance(exc, AccountOffline):
                slot.unavailable = True
                self.state.set_module(account.name, mode, 'pending', detail)
                self.event('combat_account_offline_skipped', account, mode=mode)
                return
            stalled = not first and isinstance(exc, BattleStalled)
            if stalled:
                slot.unavailable = True
            self.state.set_module(account.name, mode, 'pending', detail)
            self.state.add_pending(account.name, mode, detail)
            if stalled:
                self.event('combat_account_stalled_skipped', account, mode=mode, detail=detail)
                if getattr(self, '_task_observation', None):
                    raise exc  # The multi-solo owner must release its own observation.
                return
            fields = {} if first else dict(running=slot.running)
            self.event("combat_slot_pending", account, mode=mode, detail=detail, **fields)
            action = self._combat_action_name(mode, slot.next_index)
            if self.state.action_status(account.name, action) == 'pending':
                slot.running = True
                if mode == 'arena' and slot.start_requested_at is None:
                    slot.start_requested_at = time.monotonic()
            if not first:
                slot.pending_checks += 1
            if not slot.running:
                if self.active == account and not self.ensure_account_main_before_release(account, mode):
                    phase = 'preparation' if first else 'slot'
                    raise LeaseBlocked(f"{mode} {phase} did not return through a verified main page") from exc
                slot.needs_prepare = True
            if first:
                slot.pending_checks += 1
            slot.next_poll_at = time.monotonic() + (ARENA_POLL_INTERVAL_SECONDS if mode == 'arena' else .4)
            limit = ARENA_SLOT_PENDING_LIMIT if mode == 'arena' else SURVIVAL_SLOT_PENDING_LIMIT
            if slot.pending_checks >= limit:
                slot.unavailable = True
                self.event('combat_slot_quarantined_after_pending', account, mode=mode,
                           checks=slot.pending_checks, detail=detail)

        self.event("combat_interleaved_start", mode=mode, accounts=[slot.account.name for slot in slots])
        for slot in slots:
            if slot.complete:
                continue
            try:
                self.event('combat_slot_prepare_started', slot.account, mode=mode)
                prepare_and_start(slot, first=True)
                schedule(slot)
            except (PendingError, SafetyError) as exc:
                failed(slot, exc, first=True)
        pause_requested = False
        while any(not slot.complete and not slot.unavailable for slot in slots):
            self.check_stop()
            if self.pause_after_module.is_set():
                pause_requested = True
            progress = False
            poll_slots = sorted(slots, key=lambda item: item.next_poll_at) if mode == 'arena' else slots
            for slot in poll_slots:
                if slot.complete or slot.unavailable:
                    continue
                if mode in ('arena', 'survival') and time.monotonic() < slot.next_poll_at:
                    continue
                if pause_requested and not slot.running:
                    continue
                try:
                    frame = self.switch_account_for_combat(slot.account, mode, running=slot.running)
                    if not slot.running:
                        prepare_and_start(slot)
                    elif mode == "arena":
                        slot.observation_frame = frame
                        try:
                            self._poll_arena_slot(slot)
                        finally:
                            slot.observation_frame = None
                    else:
                        self._poll_survival_slot(slot)
                    if not slot.running and slot.next_index > self._combat_limit(mode, slot.account):
                        if mode == "arena":
                            self._finish_arena_slot(slot)
                        else:
                            self._finish_survival_slot(slot)
                    slot.pending_checks = 0
                    schedule(slot)
                    progress = True
                except (PendingError, SafetyError) as exc:
                    failed(slot, exc)
            if pause_requested and not any(slot.running and not slot.unavailable for slot in slots):
                raise PendingError(f"{mode} interleaved stage paused before completion")
            if not progress:
                due = [slot.next_poll_at for slot in slots
                       if not slot.complete and not slot.unavailable
                       and not (pause_requested and not slot.running)]
                delay = min(.4, max(.01, min(due)-time.monotonic())) if due else .4
                self.wait_interruptible(delay)
        if not all(self._account_module_complete(slot.account, mode) for slot in slots):
            if mode == 'arena':
                from hyol_arena_outcome import exhausted_record
                from hyol_errors import ArenaQuotaExhausted
                if all(self._account_module_complete(slot.account,mode) or exhausted_record(self,slot.account) for slot in slots):
                    raise ArenaQuotaExhausted('战令已用尽并回村；每日奖励条件未达成，继续后续任务')
            raise PendingError(f"{mode} interleaved stage unresolved")
        self.state.resolve_pending("global", mode)
        self.event("combat_interleaved_complete", mode=mode)

    def module_arena(self, account: Account) -> None:
        required = [
            *ARENA_ASSETS,
            "arena_loading_anchor.bmp", "arena_battle_frame_anchor.bmp", "arena_victory_banner.bmp", "arena_rankup_confirm.bmp", "arena_defeat_confirm.bmp",
            "arena_defeat_banner.bmp",
            "arena_rankdown_banner.bmp", "arena_rankdown_confirm.bmp",
            "arena_lower_difficulty.bmp", "arena_lower_confirm.bmp", "arena_lower_cancel.bmp",
            "arena_free_remaining_1.bmp", "arena_free_remaining_2.bmp",
            *AUTO_ASSETS,
        ]
        self.ensure_assets(required)
        self._open_arena(account)
        queue = "arena_matching_anchor.bmp", (601, 349, 1201, 751)
        ready = "arena_ready_anchor.bmp", (851, 199, 1451, 449)
        casual = "arena_casual_button_current.bmp", (760, 719, 1050, 919)
        result = "arena_result_confirm.bmp", (651, 449, 1151, 829)
        defeat = "arena_defeat_confirm.bmp", (801, 580, 1101, 760)
        rankup = "arena_rankup_confirm.bmp", (801, 600, 1101, 760)
        for battle_index in range(1, self._combat_limit("arena", account) + 1):
            if self._arena_victory_confirmed(account):
                break
            self._claim_arena_tasks(account)

            Win32.move(*self.screen_point(100, 500))
            self.wait_interruptible(0.25)
            if not visible(self, *casual):
                if not visible(self, "arena_condition_unmet.bmp", (301, 469, 541, 829)):
                    # No uncompleted task and no battle button means rewards are
                    # settled.  This is checked only after the 12-second load gate.
                    break
                raise PendingError("arena tasks remain but casual battle control is unavailable")

            action = f"arena_casual_battle_{battle_index}"
            status = self.state.action_status(account.name, action)
            matching = visible(self, *queue)
            if status in ("pending", "done"):
                # Matching overlays the ready page. A pending start also
                # requires a positive victory receipt before reconciliation.
                if not matching:
                    back = visible(self, *ready)
                    if status == "pending":
                        require_observation(back, "arena battle outcome unknown; refusing duplicate start")
                        require_observation(self._arena_victory_confirmed(account),
                                            "arena pending battle returned without a positive victory marker")
                        self.commit_action(account, action, "arena page visible after positively recorded victory")
                    if back:
                        continue
            else:
                require_click(self, account, *casual, 88, 29, action, ["arena_ready_anchor.bmp", casual[0]],
                              irreversible=True, missing="arena casual action unavailable")
                transition_deadline = time.monotonic() + 30
                while time.monotonic() < transition_deadline:
                    self.check_stop()
                    if visible(self, *queue) or not visible(self, *ready):
                        break
                    self.wait_interruptible(0.2)
                else:
                    raise PendingError("arena did not enter matching or battle; start remains pending")
            result_index = 0
            watchdog = BattleWatchdog.from_config(getattr(self, 'config', {}), started_at=time.monotonic())
            battle_deadline = watchdog.started_at + watchdog.max_seconds
            while time.monotonic() < battle_deadline:
                self.check_stop()
                frame = self.capture()
                if not any_visible(self, frame, (result, defeat, rankup)):
                    check_battle_watchdog(self, watchdog, account, frame,
                                         f'arena_battle_{battle_index}', mode='arena')
                # The arena-ready anchor remains visible behind the matching
                # dialog.  Never treat that background anchor as a completed
                # battle; wait for the modal to disappear first.
                if visible(self, *queue):
                    self.wait_interruptible(0.5)
                    continue
                if self._arena_opening_once(account, battle_index, frame):
                    self.wait_interruptible(.4)
                    continue
                if visible(self, *result):
                    result_index = self._next_arena_result_index(account, battle_index, result_index)
                    result_action = f"arena_result_confirm_{battle_index}_{result_index}"
                    if self.state.action_status(account.name, result_action) == "pending":
                        raise PendingError("arena result confirmation outcome unknown; refusing duplicate")
                    Scheduler._confirm_arena_dialog(self, account, result_action, result, result=True)
                    continue
                if visible(self, *defeat):
                    Scheduler._confirm_arena_dialog(self, account, f"arena_defeat_confirm_{battle_index}",
                                                     defeat, result=False)
                # Multiple rank-up prompts can replace one another. Each
                # click needs a fresh match and its own journal entry.
                for rankup_index in range(1, 9):
                    if not visible(self, *rankup):
                        break
                    rankup_action = f"arena_rankup_confirm_{battle_index}_{rankup_index}"
                    if self.state.action_status(account.name, rankup_action) == "pending":
                        raise PendingError("arena rank-up confirmation outcome unknown; refusing duplicate")
                    if self.state.action_status(account.name, rankup_action) == "done":
                        self._record_arena_victory(account, battle_index, "历史段位升级确认记录证明竞技场胜利")
                        self.wait_interruptible(0.35)
                        continue
                    require_click(self, account, *rankup, 70, 28,
                                  rankup_action, ["arena_rankup_confirm.bmp"],
                                  missing="arena rank-up confirmation disappeared")
                    self.commit_action(account, rankup_action, "rank-up confirmation matched and acknowledged; victory verified")
                    self._record_arena_victory(account, battle_index, "段位升级确认框已出现并完成确认")
                    self.wait_interruptible(0.35)
                else:
                    raise PendingError("arena rank-up confirmation sequence did not settle")
                # Auto can remain visible behind a result. Check dialogs first.
                if not self._battle_auto_on_visible() and visible(self, *ready):
                    require_observation(self._arena_victory_confirmed(account),
                                        "arena returned without a positive victory marker")
                    self.commit_action(account, action, "returned to arena page")
                    self._wait_arena_ready_content(account)
                    break
                self.wait_interruptible(0.5)
            else:
                raise PendingError("arena battle timeout")
        else:
            raise PendingError("arena configured one-win target was not positively completed")

        self._claim_arena_tasks(account)
        require_observation(self._arena_victory_confirmed(account), "arena has no positively confirmed victory")
        if not self._arena_daily_rewards_complete(account):
            raise PendingError("arena left-side daily rewards are not both positively claimed")
        self._close_arena(account, "arena page did not close")

    def module_survival(self, account: Account) -> None:
        original = self.accounts
        try:
            self.accounts = [account]
            self.run_combat_interleaved("survival")
        finally:
            self.accounts = original

    def run_survival_battle(self, account: Account, step: int) -> None:
        """Compatibility entry; use the shared audited selection/result flow."""
        slot = CombatSlot(account, "survival", next_index=step)
        self._start_survival_slot(slot)
        deadline = time.monotonic() + 600
        while slot.running and time.monotonic() < deadline:
            self.check_stop()
            self._poll_survival_slot(slot)
            self.wait_interruptible(.4)
        pending_if(slot.running, "survival battle timeout; battle action remains pending")

    def claim_survival_rewards(self, account: Account):
        run = 2 if self.state.action_status(account.name, "survival_second_run_started") == "done" else 1
        key, action = f"run_{run}", f"survival_claim_rewards_run_{run}"
        rows = self.state.accounts[account.name].setdefault('survival_reward_observations', {})
        status = self.state.action_status(account.name, action)
        if status == "done" and survival_reward_verified(rows.get(key)):
            self.event("survival_rewards_already_verified", account, target=action,
                       detail="本轮奖励已正向确认领取，重复调度只复用完成记录")
            return rows[key]

        result_roi, final_roi = (701, 569, 1151, 819), (1151, 769, 1451, 1031)
        result, yes = "survival_reward_result_confirm.bmp", "survival_claim_confirm_yes.bmp"

        def observe():
            # The result modal obscures both skins. Save the exact frame on
            # which the final state was visible, never a later repaint.
            frame = self.capture()
            reward_result_visible = self.template("survival_reward_result_confirm.bmp", result_roi, frame)[0]
            if not reward_result_visible and self.template("survival_final_claimed.bmp", final_roi, frame, threshold=0.92)[0]:
                return False, frame
            if not reward_result_visible and visible(self, 'survival_final_claimed_current.bmp', final_roi, frame, .98):
                return False, frame
            return reward_result_visible, None

        modal, final = observe()
        origin = ('reconciled' if status in ('done', 'pending') else 'preexisting' if modal or final else 'actual')
        if not final:
            pending_if(status == "done", "生存领奖记录缺少最终领取画面，保留原动作")
            if not modal:
                pending_if(status == "pending", "survival reward outcome unknown; refusing duplicate claim")
                require_click(self, account, "survival_claim_all.bmp", (1251, 819, 1501, 1031), 43, 14, action,
                              ["survival_complete_220.bmp"], irreversible=True, threshold=0.90, anchor_threshold=0.98,
                              missing="survival claim-all missing")
                confirm = (701, 469, 1151, 719)
                if self.wait_template(yes, confirm, 5):
                    require_click(self, account, yes, confirm, 52, 17, "survival_claim_yes", [yes],
                                  missing="survival claim confirmation disappeared")
                elif not visible(self, result, result_roi):
                    raise PendingError("survival claim produced neither confirmation nor reward result")
            require_observation(self.wait_template(result, result_roi, 20), "survival reward result missing")
            require_click(self, account, result, result_roi, 51, 17, f"survival_reward_result_confirm_run_{run}",
                          [result], missing="survival reward result confirmation disappeared")
            final = self._poll(8, lambda: observe()[1])
            require_observation(final, "survival claimed state missing")
            if origin != 'preexisting':
                self.commit_action(account, action, "final claimed state verified")
        elif status == 'pending':
            self.commit_action(account, action, "220分奖励箱已确认领取；当前220分页已显示最终领取态")
        prior = rows.get(key)
        if survival_reward_verified(prior) and (prior['origin'] != 'preexisting' or prior['origin'] == origin):
            return prior
        evidence = str(self.save_raw_evidence(final, account, 'survival_reward_'+origin, 'verified'))
        row = dict(claimed=True, origin=origin, evidence=evidence, observed_at=now_iso())
        save_ledger_row(rows, key, row, self.state.save_account, account.name)
        self.event('survival_reward_observed', account, round=run, origin=origin, evidence=evidence,
                   detail={'preexisting':'进入时奖励已经领取，不计本轮领取',
                           'reconciled':'原领取结果已核实，没有再次领取',
                           'actual':'本轮新领取及最终领取状态已核实'}[origin])
        return row

    def close_survival(self, account: Account) -> None:
        if not self.click_template(account, "survival_close.bmp", (1585, 77, 1685, 177), 20, 20, "survival_close", ["survival_anchor.bmp", "survival_close.bmp"]):
            raise PendingError("survival X missing")
        require_observation(self.wait_until_main(6), "survival page did not close through its verified X")

    def wait_main_after_close(self, account: Account, page: str, roi, seconds: float = 12) -> bool:
        """Observe a closed panel and two stable main frames without another click."""
        Win32.move(*self.screen_point(1100, 50))
        deadline = time.monotonic() + seconds
        stable = 0
        observations = {}
        frame = None
        while time.monotonic() < deadline:
            self.check_stop()
            frame = self.capture()
            observations = {
                "closed": not visible(self, page, roi, frame),
                "top": self.template("anchor_top_menu.bmp", (500,69,1500,189), frame)[1],
                "right": self.template("anchor_right_panel.bmp", (1569,289,1919,489), frame)[1],
                "main": self.main_ready(frame),
            }
            stable = stable + 1 if observations["closed"] and observations["main"] else 0
            # 20261106 ZCode: two consecutive verified frames (0.3s apart)
            # replace three; a late popup is still caught by every following
            # content_guard and anchor gate, which were unchanged.
            if stable >= 2:
                self.event("panel_closed_main_verified", account, panel=page, frames=stable)
                return True
            self.wait_interruptible(.3)
        evidence = self.save_raw_evidence(frame, account, "panel_close_unverified", "pending") if frame is not None else None
        self.event("panel_close_unverified", account, panel=page,
                   observations=observations, evidence=str(evidence or ""))
        return False

    def wait_until_main(self, seconds: float) -> bool | None:
        return self._poll(seconds, self.main_ready, expired=None)

    def model_page_view(self, frame: Image.Image | None = None) -> dict:
        """One-inference page observation for the YOLO fast edition.

        Read-only: the returned view never gates a click and never overrides
        a template decision; promotion of model-driven decisions still goes
        through the existing per-class validation gate (enabled_for).
        """
        from hyol_page_recognition import identify
        return identify(getattr(self, 'detector', None), frame or self.capture())

    def run_independent(self) -> None:
        modules: list[tuple[str, Callable[[Account], None]]] = [
            ("mail", self.module_mail),
            ("welfare", self.module_welfare),
        ]
        for account in self.available_accounts():
            for name, fn in modules:
                if self.check_pause_boundary():
                    raise PendingError("independent stage paused before completion")
                try:
                    self.run_module(account, name, fn)
                except LeaseBlocked as exc:
                    self.event("account_quarantined", account, module=name, detail=str(exc), action="no_further_tab_switch")
                    raise PendingError(f"{account.name} quarantined during {name}; automatic stage stopped") from exc
        unfinished = [
            f"{account.name}:{name}"
            for account in self.available_accounts()
            for name, _fn in modules
            if not self._account_module_complete(account, name)
        ]
        self._finish_stage("independent", "team", unfinished, "independent stage unresolved: ")

    def _finish_stage(self, stage, following, unfinished, prefix):
        if unfinished:
            detail = prefix + ", ".join(unfinished)
            self.state.add_pending("global", stage, detail)
            raise PendingError(detail)
        self.state.resolve_pending("global", stage)
        self.state.global_state["stage"] = following
        self.state.save_global()
        self.event("stage_complete", stage=stage)

    def run_accounts_module(self, name: str, fn: Callable[[Account], None]) -> None:
        eligible = self.available_accounts()
        eligible_names = {item.name for item in eligible}
        skipped = [account.name for account in self.accounts if account.name not in eligible_names]
        if skipped:
            self.event("module_unavailable_accounts_skipped", module=name, accounts=skipped, eligible=[item.name for item in eligible])
        for account in eligible:
            if self.check_pause_boundary():
                return
            try:
                self.run_module(account, name, fn)
            except AccountOffline as exc:
                self.state.set_module(account.name, name, 'pending', str(exc))
                self.event('module_account_offline_skipped', account, module=name)
                continue
            except LeaseBlocked as exc:
                self.event("account_quarantined", account, module=name, detail=str(exc), action="no_further_tab_switch")
                raise

    def run_post_team_combat(self) -> None:
        """Run solo combat only after all verified team leases are released.

        Each stage is a cooperative six-tab round robin: one battle is started
        per account before result polling resumes.  This keeps the shared
        foreground lease invariant while overlapping server wait time.
        """
        pending_if(self.check_pause_boundary(), "post-team combat paused before completion")
        # Keep the small dependency-injected unit doubles used by the legacy
        # safety tests working: production StateStore always exposes
        # ``action_status`` and therefore takes the interleaved path below.
        if not callable(getattr(self.state, "action_status", None)):
            for account in self.accounts:
                try:
                    self.run_module(account, "arena", self.module_arena)
                    self.run_module(account, "survival", self.module_survival)
                except LeaseBlocked as exc:
                    self.event("account_quarantined", account, module="combat", detail=str(exc), action="no_further_tab_switch")
                    raise PendingError(f"{account.name} quarantined during post-team combat; post-team stage stopped") from exc
            return
        for mode in ("arena", "survival"):
            if mode == "survival" and self.check_pause_boundary():
                raise PendingError("post-team combat paused before survival")
            try:
                self.run_combat_interleaved(mode)
            except LeaseBlocked as exc:
                raise PendingError("post-team combat quarantined; post-team stage stopped") from exc
            require_observation(self._accounts_module_complete(mode), f"post-team combat unresolved: {mode}")
        self.state.resolve_pending("global", "post_team_combat")

    def dissolve_team_after_activities(self, leader: Account) -> None:
        """Dissolve only after every configured leader activity is terminal."""
        if self.state.action_status(leader.name, "dissolve_team_after_activities") == "done":
            self.event("team_dissolve_skip_done", leader)
            return
        self.ensure_assets(["team_toolbar.bmp", "team_room_close.bmp", "team_dissolve_button.bmp"])
        frame = self.capture()
        if not self.main_ready(frame) or not wanted_task_list_is_empty(frame):
            raise PendingError("team activity task list is not positively empty; team retained")
        if not self.click_template(leader, "team_toolbar.bmp", (1685, 70, 1735, 120), 12, 11, "open_team_room_after_wanted", ["anchor_top_menu.bmp"]):
            raise PendingError("team toolbar immediately left of Friends is missing")
        require_observation(self.wait_template("team_room_close.bmp", (1200, 260, 1280, 340), 6), "team room did not open")
        if not self.click_template(leader, "team_dissolve_button.bmp", (1060, 315, 1160, 380), 25, 10, "dissolve_team_after_activities", ["team_room_close.bmp"], irreversible=True):
            raise PendingError("leader dissolve button missing; team retained")
        if self.wait_template("team_room_close.bmp", (1200, 260, 1280, 340), 3):
            raise PendingError("dissolve outcome unknown; refusing a second click")
        self.commit_action(leader, "dissolve_team_after_activities", "team room closed immediately after one dissolve click")

    def dissolve_team_after_wanted(self, leader: Account) -> None:
        """Compatibility wrapper retained for old callers; never called mid-flow."""
        self.dissolve_team_after_activities(leader)

    def read_power(self, account: Account) -> int:
        names = [f"account_power_digit_{digit}.bmp" for digit in range(10)]
        self.ensure_assets(names)
        self.switch_account(account)
        frame = self.capture()
        found: list[tuple[float, int, int]] = []
        for digit in range(10):
            template = ASSETS / names[digit]
            for score, x, _y in self.templates.find_all(frame, template, POWER_ROI):
                found.append((score, x, digit))
                self.event("power_digit", account, digit=digit, x=x, score=score)
        require_observation(found, "main power unreadable")
        try:
            digit_width = self.templates.load(ASSETS / names[0]).shape[1]
            min_gap = max(3, int(digit_width * 0.6))
        except (AttributeError, TypeError, IndexError):
            min_gap = 3
        found.sort(key=lambda row: (-row[0], row[1]))
        accepted: list[tuple[int, int]] = []
        for _score, x, digit in found:
            if any(abs(x - prior_x) <= min_gap for prior_x, _prior_digit in accepted):
                continue
            accepted.append((x, digit))
        accepted.sort()
        if not 2 <= len(accepted) <= 10:
            # A missing or duplicated digit silently shifts the value by an
            # order of magnitude; keep leader selection fail-closed instead.
            raise PendingError(f"main power digit count outside bounds: {len(accepted)}")
        text = "".join(str(digit) for _x, digit in accepted)
        return int(text)

    def select_team_leader(self, team: Team) -> str:
        powers = {name: self.read_power(self.by_name[name]) for name in team.members}
        leader = choose_leader(team.members, powers)
        self.state.global_state.setdefault("teams", {})[str(team.index)] = {"members": list(team.members), "powers": powers, "leader": leader}
        self.state.save_global()
        self.event("team_leader", team=team.index, leader=leader, powers=powers)
        return leader

    def verified_team_profile(self, team: Team) -> tuple[Account, list[Account], list[str], str, str]:
        leader_name = self.config.get(f"Team{team.index}VerifiedLeader", "")
        if leader_name not in team.members or leader_name not in self.by_name:
            raise PendingError(f"Team{team.index} verified leader is not configured")
        invitees = [self.by_name[name] for name in team.members if name != leader_name]
        row_templates = parse_csv(self.config.get(f"Team{team.index}FriendRowTemplates", ""))
        invite_leader_template = self.config.get(f"Team{team.index}InviteLeaderTemplate", "")
        # Keep the historical configuration key so existing enrolled BMPs and
        # ledgers remain resumable.  Its content is a positive template for
        # the configured team size, including a two-person bond team.
        member_template = self.config.get(f"Team{team.index}MemberTemplate", "") or self.config.get(
            f"Team{team.index}ThreeMemberTemplate", ""
        )
        expected_invitees = team.member_count - 1
        if expected_invitees not in (1, 2) or len(row_templates) != expected_invitees or not invite_leader_template or not member_template:
            raise PendingError(f"Team{team.index} verified {team.member_label} profile is incomplete")
        return self.by_name[leader_name], invitees, row_templates, invite_leader_template, member_template

    def open_team_room(self, leader: Account, label: str) -> None:
        core = "team_toolbar_core_current.bmp"
        if (ASSETS / core).is_file() and self.click_template(
                leader, core, (1685, 70, 1735, 120), 9, 6, label,
                ["anchor_top_menu.bmp"], threshold=.98, anchor_threshold=.98):
            return
        require_click(self, leader, "team_toolbar.bmp", (1685, 70, 1735, 120), 12, 11, label, ["anchor_top_menu.bmp"],
                      threshold=0.88, missing="team toolbar immediately left of Friends is missing")

    def select_team_create_type(self, team: Team, leader: Account) -> None:
        """Require the selected activity before the irreversible create step."""
        self._select_team_type(team, leader, existing=False)

    def ensure_team_room_type(self, team: Team, leader: Account) -> None:
        """Reconcile only the selector. Never recreate or invite from here."""
        self._select_team_type(team, leader, existing=True)
        self._close_verified_room(team, leader, "type_reconcile", "team-room X missing after type reconciliation",
                                  "team room did not close after type reconciliation", "team_room_group_type.bmp", timeout=6)

    def _close_verified_room(self, team, leader, reason, missing, failed, *anchors, timeout=5):
        close = "team_room_close.bmp"
        require_click(self, leader, close, (1200, 260, 1280, 340), 20, 20, f"team{team.index}_close_{reason}",
                      [close, *anchors], missing=missing)
        require_observation(self.wait_until_main(timeout), failed)

    def _open_verified_room(self, team, leader, reason, purpose):
        self.switch_account(leader)
        self.prepare_main(leader)
        self.open_team_room(leader, f"team{team.index}_open_{reason}")
        require_observation(self.wait_template("team_room_close.bmp", (1200,260,1280,340), 6),
                            f"team room did not open for {purpose}")

    def _select_team_type(self, team, leader, *, existing):
        requested = self.config.get(f"Team{team.index}Type", "group_instance")
        if requested != "group_instance":
            raise PendingError(f"unsupported Team{team.index}Type: {requested}")
        option = "team_create_group_option.bmp"
        if existing:
            menu, selected, anchor = "team_room_type_dropdown.bmp", "team_room_group_type.bmp", "team_room_close.bmp"
            self.ensure_assets([menu, option, selected, anchor])
            self._open_verified_room(team, leader, "type_reconcile", "type reconciliation")
            roi, offset, area = (1000,740,1250,830), (110,15), (1000,800,1300,950)
            opening, choosing = f"team{team.index}_open_room_type_dropdown", f"team{team.index}_select_existing_group_instance"
            context, failure = "existing team", "existing team 组队副本 selection was not verified"
        else:
            menu, selected, anchor = "team_create_type_dropdown.bmp", "team_create_group_type.bmp", "team_create_confirm.bmp"
            self.ensure_assets([menu, option, selected])
            roi, offset, area = (850,480,1120,560), (122,17), (850,525,1120,620)
            opening, choosing = f"team{team.index}_open_type_dropdown", f"team{team.index}_select_group_instance"
            context, failure = "team-create", "team-create 组队副本 selection was not verified"
        if self.template(selected, roi, threshold=.90)[0]:
            return
        require_click(self, leader, menu, roi, *offset, opening, [anchor], threshold=.90,
                      missing=f"{context} type dropdown missing")
        require_observation(self.wait_template(option, area, 4, threshold=.90), f"{context} 组队副本 option missing")
        require_click(self, leader, option, area, 60, 12, choosing, [anchor, option], threshold=.90,
                      missing=f"{context} 组队副本 option disappeared")
        require_observation(self.wait_template(selected, roi, 4, threshold=.90), failure)

    def _team_room_identity_assignment(
        self,
        frame: Image.Image,
        expected: list[Account],
    ) -> tuple[tuple[Account, ...], tuple[int, int]] | None:
        """Find two or three distinct configured identities in room member rows.

        ``team*_three_member_anchor.bmp`` is intentionally an exact visual
        asset, not a generic member-count signal.  For a two-person bond team,
        the same historical configuration key can point to a two-person
        capture.
        When one is missing, the same enrolled account identity strips can
        prove the fixed members before we create the asset.  Every row must
        have a clear winner; ambiguous or partial rows return ``None`` and
        remain non-actionable.
        """
        member_count = len(expected)
        if member_count not in (2, 3) or len({account.name for account in expected}) != member_count:
            return None
        paths = [account.identity_path for account in expected]
        if not all(path.exists() for path in paths):
            return None
        base_x, base_y = TEAM_ROOM_MEMBER_ORIGIN
        candidates = []
        # A positive margin forces a unique winner on each row. A repeated
        # winner or an ambiguous row rules out this entire offset.
        for dx in range(-4, 5, 2):
            for dy in range(-4, 5, 2):
                x, y = base_x + dx, base_y + dy
                winners, chosen = [], []
                for height in TEAM_ROOM_MEMBER_ROW_HEIGHTS[:member_count]:
                    roi = (x, y, x + TEAM_ROOM_MEMBER_SIZE[0], y + height)
                    scores = [self.templates.match(frame, path, roi, threshold=0.0)[1] for path in paths]
                    best = max(scores)
                    slot = scores.index(best)
                    if best < .50 or best - sorted(scores)[-2] < .035 or slot in winners:
                        break
                    winners.append(slot)
                    chosen.append(best)
                    y += height
                else:
                    candidates.append((float(sum(chosen)), tuple(expected[i] for i in winners), (x, base_y+dy)))
        if not candidates:
            return None
        total, assignment, origin = max(candidates, key=lambda row: (row[0], -abs(row[2][0] - base_x), -abs(row[2][1] - base_y)))
        self.event(
            "team_member_identity_assignment",
            team_members=[account.name for account in expected],
            assigned=[account.name for account in assignment],
            score=total,
            origin=origin,
        )
        return assignment, origin

    def capture_verified_three_member_template(
        self,
        team: Team,
        leader: Account,
        invitees: list[Account],
        template_name: str,
    ) -> bool:
        """Enroll a missing exact-member asset only after identity proof.

        This is a reversible room open/close probe.  It never starts an
        activity and never sends an invitation.  A failed identity assignment
        closes the room through its dedicated X and returns ``False`` so the
        caller can invite only the configured members; a successful assignment
        writes a lossless evidence frame and a fixed-size BMP for later exact
        replay.  The historical method name is retained for ledger and test
        compatibility; ``team`` may contain two bond members or three members.
        """
        target = ASSETS / template_name
        if target.exists():
            return True
        expected = [leader, *invitees]
        self._open_verified_room(team, leader, "template_enroll", "member-template enrollment")
        frame = self.capture()
        result = self._team_room_identity_assignment(frame, expected)
        if result is None:
            # Keep the historical evidence stem so old recovery tools can
            # still locate the probe; the event carries the actual member
            # count for two-person bond teams.
            evidence = self.save_raw_evidence(frame, leader, f"team{team.index}_three_member_probe", "probe")
            self._close_verified_room(team, leader, "template_enroll_empty", "team-room X missing after incomplete member-template probe",
                                      "team room did not close after incomplete member-template probe")
            self.event("team_three_member_template_pending", team=team.index,
                       members=[account.name for account in expected], member_count=team.member_count, evidence=str(evidence))
            return False
        assignment, origin = result
        if {account.name for account in assignment} != {account.name for account in expected}:
            raise PendingError("team-room identity assignment did not prove the configured members")
        evidence = self.save_raw_evidence(frame, leader, f"team{team.index}_member_template", "enroll")
        crop = frame.crop((origin[0], origin[1], origin[0] + TEAM_ROOM_MEMBER_SIZE[0], origin[1] + TEAM_ROOM_MEMBER_SIZE[1]))
        with BytesIO() as stream:
            crop.save(stream, format="BMP")
            atomic_bytes(target, stream.getvalue())
        self.templates.cache.pop(target, None)
        self.event("team_three_member_template_enrolled", team=team.index, members=[account.name for account in assignment],
                   member_count=team.member_count, path=str(target), evidence=str(evidence), origin=origin)
        self._close_verified_room(team, leader, "template_enroll", "team-room X missing after member-template enrollment",
                                  "team room did not close after member-template enrollment", template_name)
        return True

    def _team_activity_module(self, team: Team, spec: TeamActivitySpec) -> str:
        return f"team{team.index}_{spec.key}"

    def _team_activity_enabled(self, spec: TeamActivitySpec) -> bool:
        """Return whether this activity is in the current live run scope."""
        return spec.key != "rescue_jinchuriki" or self.rescue_enabled

    def _enabled_team_activity_specs(self) -> tuple[TeamActivitySpec, ...]:
        return tuple(spec for spec in TEAM_ACTIVITY_SPECS if self._team_activity_enabled(spec))

    def _deferred_team_activity_specs(self) -> tuple[TeamActivitySpec, ...]:
        return tuple(spec for spec in TEAM_ACTIVITY_SPECS if not self._team_activity_enabled(spec))

    @staticmethod
    def _team_activity_terminal(status: str) -> bool:
        return status in ("done", "done_no_reward")

    def _team_activity_status(self, team: Team, leader: Account, spec: TeamActivitySpec) -> str:
        return self.state.module_status(leader.name, self._team_activity_module(team, spec))

    def _set_team_activity_status(
        self,
        team: Team,
        leader: Account,
        spec: TeamActivitySpec,
        status: str,
        detail: str = "",
    ) -> None:
        self.state.set_module(leader.name, self._team_activity_module(team, spec), status, detail)
        record = self.state.global_state.setdefault("teams", {}).setdefault(str(team.index), {})
        record.update(members=list(team.members), member_count=team.member_count, leader=leader.name, updated_at=now_iso())
        activities = record.setdefault("activities", {})
        activities[spec.key] = {"status": status, "detail": detail, "updated_at": now_iso()}
        self.state.save_global()

    _TEAM_ROOM_ASSETS = (
        "team_toolbar.bmp", "team_create_button.bmp", "team_create_confirm.bmp", "friends_toolbar.bmp",
        "friends_panel_close.bmp", "friend_invite_team.bmp", "team_invite_accept_yes.bmp", "team_room_close.bmp",
        "team_dissolve_button.bmp", "team_create_type_dropdown.bmp", "team_create_group_option.bmp",
        "team_create_group_type.bmp", "team_room_type_dropdown.bmp", "team_room_group_type.bmp",
    )

    def _team_activity_required_assets(self) -> list[str]:
        """Return assets required to build and preserve a verified team.

        Activity-specific assets are checked immediately before that activity.
        This lets verified activities run while a later uncaptured activity
        remains pending, and deliberately keeps the team assembled for resume.
        """
        required = [
            *self._TEAM_ROOM_ASSETS,
            "team_instance_left_entry.bmp", "team_instance_participate.bmp", "team_instance_close.bmp",
            TEAM_BATTLE_START_TEMPLATE,
            TEAM_REWARD_RESULT_TEMPLATE,
            "battle_auto_off.bmp", "battle_auto_on.bmp", "battle_auto_on_current.bmp", "battle_auto_on_current_core.bmp",
            "market_coupon_icon.bmp", "team_member_reduced_confirm.bmp",
        ]
        return list(dict.fromkeys(required))

    def _team_assets_for_spec(self, spec: TeamActivitySpec) -> list[str]:
        required = list(spec.entry_templates)
        if spec.entry_navigation == "daily_limited":
            required.extend(("daily_practice_toolbar.bmp", "daily_practice_anchor.bmp", "daily_limited_tab.bmp"))
        # Reward-only tasks can prove no rewards without combat assets.
        if spec.reward_only:
            probes = spec.page_anchor, spec.no_reward_template, spec.close_template
        else:
            probes = (spec.page_anchor, spec.highest_unlocked, spec.free_template, spec.start_template,
                      spec.reward_pending, spec.result_confirm, spec.return_anchor, spec.close_template,
                      spec.leader_start_template, spec.participate_template)
        required.extend(filter(None, probes))
        # ``closed_template`` is an optional no-reward/closed-state hint. It
        # is consulted only when an entry is absent and must not block a
        # positively captured normal activity from running.
        if spec.runner == "wanted":
            required.extend(("daily_practice_anchor.bmp", "wanted_team_auto.bmp"))
        return list(dict.fromkeys(required))

    def _team_battle_start_visible(self, frame: Image.Image | None = None) -> bool:
        """Return whether the enrolled leader-only team start control is visible."""
        return visible(self, TEAM_BATTLE_START_TEMPLATE, TEAM_BATTLE_START_ROI, frame, threshold=.90)

    def _confirm_lobby_start(self, leader, action, base):
        require_dismissal(self, leader, TEAM_BATTLE_START_TEMPLATE, TEAM_BATTLE_START_ROI, 65, 23, action,
                          [TEAM_BATTLE_START_TEMPLATE], irreversible=True, threshold=.90,
                          missing=f"{base} leader battle-start control disappeared",
                          seconds=12, stuck=f"{base} leader battle-start control remained; outcome is pending")
        self.commit_action(leader, action, "leader battle-start control disappeared")

    def _team_result_template(self, frame: Image.Image | None = None) -> str | None:
        """Find a positively rendered team result acknowledgement button.

        Some clients reuse the arena skin for the team-result ``确认``
        button.  Prefer the dedicated team asset when it exists, and use the
        already enrolled arena skin only as a bounded visual fallback.
        """
        frame = frame or self.capture()
        for name in ("team_result_confirm.bmp", "arena_result_confirm.bmp"):
            if (ASSETS / name).exists() and visible(self, name, TEAM_BATTLE_RESULT_ROI, frame, threshold=.90):
                return name
        return None

    def _team_reward_result_visible(self, frame: Image.Image | None = None) -> bool:
        """Return whether the post-result team reward acknowledgement is visible."""
        return visible(self, TEAM_REWARD_RESULT_TEMPLATE, TEAM_REWARD_RESULT_ROI, frame, threshold=.90)

    def _strong_score_result_visible(self, frame: Image.Image | None = None) -> bool:
        frame = frame if frame is not None else self.capture()
        return (visible(self, 'strong_score_title_20261109.bmp', (780,230,1140,370), frame, threshold=.98)
                and visible(self, 'strong_score_confirm_core_20261109.bmp', (850,650,1060,730), frame, threshold=.98))

    def _ack_strong_score_result(self, team, leader, spec, attempt_index, frame):
        if spec.key != 'strong_approach':
            return False
        base = self._team_attempt_base(team, spec, attempt_index)
        reward, result = base + '_reward_confirm', base + '_result_confirm'
        action = base + '_score_confirm'
        status = self.state.action_status(leader.name, action)
        pending_if(status == 'pending', '原强者评分确认已发送但结果未核实，不重复点击')
        if not self._strong_score_result_visible(frame):
            return False
        pending_if(self.state.action_status(leader.name, result) != 'done', '评分页面缺少原胜利确认凭据，未点击')
        reward_status = self.state.action_status(leader.name, reward)
        if reward_status == 'pending':
            record = self.state.action_record(leader.name, reward)
            require_observation(Path(record.get('before_evidence', '')).is_file(), '原查看分数缺少发送前证据，不补记结果')
            evidence = self.save_raw_evidence(frame, leader, base + '_score_transition', 'verified')
            self.commit_action(leader, reward, '原查看分数已发送；其后独立评分标题与确定按钮已核实：' + str(evidence))
        elif reward_status != 'done':
            raise PendingError('评分页面缺少原查看分数凭据，未点击')
        pending_if(status == 'done', '评分确认已完成但原页面仍在，未重复点击')
        require_click(self, leader, 'strong_score_confirm_core_20261109.bmp', (850,650,1060,730), 24, 8,
                      action, ['strong_score_title_20261109.bmp','strong_score_confirm_core_20261109.bmp'],
                      irreversible=True, threshold=.98, anchor_threshold=.98, frame_predicate=lambda current: self._strong_score_result_visible(current),
                      missing='强者评分确认前页面变化，保留原动作')
        if not self.wait_absent('strong_score_title_20261109.bmp',(780,230,1140,370),8,threshold=.98):
            raise PendingError('强者评分确认已发送，评分页面仍未消失')
        self.commit_action(leader,action,'原强者评分标题已确认消失')
        return True

    def _ensure_strong_battle_x2(self, team, leader, spec, attempt_index, frame):
        """Set the owned strong battle to x2 once; uncertain toggles never repeat."""
        if spec.key != 'strong_approach' or not self._battle_hud_visible(frame):
            return False
        base = self._team_attempt_base(team, spec, attempt_index)
        pending_if(self.state.action_status(leader.name, base + '_start') not in ('pending','done'), '强者二倍速缺少本场原开战凭据，未点击')
        roi = (1260,890,1335,975)
        action = base + '_speed_x2'
        status = self.state.action_status(leader.name, action)
        if self.template('battle_speed_x2.png',roi,frame,threshold=.84)[0]:
            if status != 'done':
                proof = self.save_raw_evidence(frame,leader,action,'verified')
                if status == 'pending':
                    self.commit_action(leader,action,'原二倍速切换已正向核实x2：'+str(proof))
                else:
                    self.state.set_action(leader.name,action,'done','本场已显示x2，未点击速度按钮：'+str(proof))
                self.event('strong_battle_speed_x2_verified',leader,activity=spec.key,attempt=attempt_index,
                           evidence=str(proof),detail=f'强者第{attempt_index}场已确认二倍速x2')
            return False
        if not self.template('battle_speed_x1.png',roi,frame,threshold=.84)[0]:
            return False
        pending_if(status in ('pending','done'), '本场强者二倍速已有切换或完成凭据，但当前为x1；保留记录，不重复切换')
        if not self._battle_auto_on_visible(frame):
            return False
        require_click(self, leader, 'battle_speed_x1.png', roi, 14, 14,
                      action, ['battle_auto_on.bmp','battle_auto_on_current.bmp','battle_auto_on_current_core.bmp','battle_speed_x1.png'],
                      irreversible=True, threshold=.84, anchor_threshold=.90, frame_predicate=lambda current: self._battle_hud_visible(current) and self._battle_auto_on_visible(current) and self.template('battle_speed_x1.png', roi, current, threshold=0.84)[0],
                      missing='强者二倍速按钮点击前变化，未确认切换')
        require_observation(self.wait_template('battle_speed_x2.png',roi,3,threshold=.84), '强者二倍速切换已发送，但x2结果未核实，禁止重复切换')
        observed = getattr(self,'_last_frame',None)
        if observed is None or not self.template('battle_speed_x2.png',roi,observed,threshold=.84)[0]:
            observed = self.capture()
        require_observation(self.template('battle_speed_x2.png',roi,observed,threshold=.84)[0], '强者二倍速确认帧已变化，保留原切换凭据')
        proof = self.save_raw_evidence(observed,leader,action,'verified')
        self.commit_action(leader,action,'本场速度由x1切换并正向确认x2：'+str(proof))
        self.event('strong_battle_speed_x2_verified',leader,activity=spec.key,attempt=attempt_index,
                   evidence=str(proof),detail=f'强者第{attempt_index}场已开启二倍速x2')
        return True

    def _team_reward_zero_action(self, team: Team, spec: TeamActivitySpec) -> str:
        return f"team{team.index}_{spec.key}_reward_zero"

    def _team_activity_completion_verified(self, team: Team, leader: Account, spec: TeamActivitySpec) -> bool:
        if not self._team_activity_terminal(self._team_activity_status(team, leader, spec)):
            return False
        if spec.reward_counter_prefix:
            return self.state.action_status(leader.name, self._team_reward_zero_action(team, spec)) == "done"
        return True

    def _team_attempt_base(self, team: Team, spec: TeamActivitySpec, attempt_index: int) -> str:
        return f"team{team.index}_{spec.key}_attempt_{attempt_index}"

    def _next_team_attempt_index(self, team: Team, leader: Account, spec: TeamActivitySpec) -> int:
        limit = max(1, spec.reward_counter_max)
        for attempt_index in range(1, limit + 1):
            action = f"{self._team_attempt_base(team, spec, attempt_index)}_complete"
            if self.state.action_status(leader.name, action) != "done":
                return attempt_index
        return limit + 1

    def _read_team_reward_remaining(
        self,
        account: Account,
        spec: TeamActivitySpec,
        frame: Image.Image | None = None,
    ) -> int:
        """Read one enrolled reward-count digit and reject ambiguity.

        Counter glyphs are activity-specific because the strong-approach page
        renders a larger font than the group-instance page.  Missing digits
        deliberately leave the activity pending with a lossless screenshot;
        the runner never guesses a count or starts another battle blindly.
        """
        if not spec.reward_counter_prefix or spec.reward_counter_roi is None or spec.reward_counter_max <= 0:
            raise PendingError(f"{spec.label} reward counter is not configured")
        frame = frame or self.capture()
        # Strong-approach 3 and 5 have similar borders. The old .88
        # floor accepted an unenrolled 3 as 5 at .881 on a live frame.
        threshold = .96 if spec.key == 'strong_approach' else .88
        matches = []
        for digit in range(spec.reward_counter_max + 1):
            asset = ASSETS / f"{spec.reward_counter_prefix}{digit}.bmp"
            if asset.exists():
                ok, score, x, y = self.template(asset.name, spec.reward_counter_roi, frame, threshold=threshold)
                if ok:
                    matches.append((score, digit, x, y))
        matches.sort(reverse=True)
        if not matches or (len(matches) > 1 and matches[0][0] - matches[1][0] < 0.04):
            evidence = self.save_raw_evidence(frame, account, f"{spec.key}_reward_counter_unreadable", "pending")
            candidates = [{"digit": digit, "score": round(score, 4)} for score, digit, _, _ in matches]
            self.event("team_reward_counter_pending", account, activity=spec.key, candidates=candidates, evidence=str(evidence))
            raise PendingError(f"{spec.label}奖励次数无法正向识别，已保存证据：{evidence}")
        score, remaining, x, y = matches[0]
        self.event("team_reward_counter_verified", account, activity=spec.key, remaining=remaining,
                   maximum=spec.reward_counter_max, score=round(score, 4), x=x, y=y)
        return remaining

    def _finish_team_activity_at_zero(
        self,
        team: Team,
        leader: Account,
        spec: TeamActivitySpec,
        frame: Image.Image,
    ) -> None:
        action = self._team_reward_zero_action(team, spec)
        evidence = self.save_raw_evidence(frame, leader, action, "verified")
        detail = "奖励次数已正向识别为0"
        self.state.set_action(leader.name, action, "done", detail)
        self._set_team_activity_status(team, leader, spec, "done", detail)
        self.event("team_reward_zero_verified", leader, team=team.index, activity=spec.key, remaining=0, evidence=str(evidence))

    def _ensure_team_members_auto(
        self,
        team: Team,
        leader: Account,
        spec: TeamActivitySpec,
        attempt_index: int,
    ) -> None:
        """Switch every configured member tab and positively verify ``取消``.

        Team combat is rendered independently in each browser tab.  The
        leader's auto state therefore cannot stand in for the members.  A
        battle may continue only after every member tab shows one of the
        enrolled auto-on/``取消`` skins; an off state is clicked once and then
        rechecked.  Any member that cannot be proved remains pending.
        """
        verified = []
        base = self._team_attempt_base(team, spec, attempt_index)
        fields = dict(team=team.index, activity=spec.key, attempt=attempt_index)
        for member_name in team.members:
            member = self.by_name[member_name]
            frame = self.switch_account(member)
            action = f"{base}_auto_{slug(member.name)}"
            label = f"{spec.label}第{attempt_index}场 {member.name}"
            deadline = time.monotonic() + float(self.config.get("TeamMemberAutoWaitSeconds", str(TEAM_MEMBER_AUTO_WAIT_SECONDS)))
            while time.monotonic() < deadline:
                self.check_stop()
                frame = self.capture()
                if self._battle_auto_on_visible(frame):
                    self.state.set_action(member.name, action, "done", "战斗页面已显示取消，自动战斗开启")
                    evidence = self.save_raw_evidence(frame, member, f"{base}_auto_on", "verified")
                    self.event("team_member_auto_verified", member, **fields, display="取消", evidence=str(evidence))
                    verified.append(member.name)
                    break
                if visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame):
                    pending_if(self.state.action_status(member.name, action) == "pending", f"{label} 自动战斗结果未知")
                    require_click(self, member, "battle_auto_off.bmp", BATTLE_AUTO_ROI, 29, 29, action, ["battle_auto_off.bmp"],
                                  missing=f"{label} 自动按钮消失")
                    require_observation(self._wait_battle_auto_on(5), f"{label} 未显示取消")
                    continue
                if self._team_result_template(frame) or self._team_reward_result_visible(frame):
                    break
                self.wait_interruptible(0.2)
            if member.name not in verified:
                evidence = self.save_raw_evidence(frame, member, f"{base}_auto_unverified", "pending")
                self.event("team_member_auto_pending", member, **fields, evidence=str(evidence))
                raise PendingError(f"{spec.label}第{attempt_index}场未确认 {member.name} 显示取消")
        self.switch_account(leader)
        self.event("team_all_members_auto_verified", leader, **fields, members=verified, member_count=len(verified))

    def _team_members_auto_complete(self, team: Team, spec: TeamActivitySpec, attempt_index: int) -> bool:
        base = self._team_attempt_base(team, spec, attempt_index)
        return all(self.state.action_status(name, f"{base}_auto_{slug(name)}") == "done" for name in team.members)

    def _team_battle_frames(self, team, leader, spec, attempt, base, *, polling=False):
        """One observation per capture. Never carry a result over to a fresh frame."""
        unknown_since = time.monotonic()
        watchdog = BattleWatchdog.from_config(getattr(self, "config", {}), started_at=unknown_since)
        while True:
            self.check_stop()
            frame = self.capture()
            if spec.key != "group_instance" and (
                    self._ack_strong_score_result(team, leader, spec, attempt, frame)
                    or self._ensure_strong_battle_x2(team, leader, spec, attempt, frame)):
                continue
            result = self._team_result_template(frame)
            reward = None
            if not result or self.state.action_status(leader.name, f"{base}_result_confirm") == "done":
                reward = self._team_reward_result_visible(frame)
                if not reward or self.state.action_status(leader.name, f"{base}_reward_confirm") == "done":
                    check_battle_watchdog(self, watchdog, leader, frame, base, mode=spec.key)
            auto = self._battle_auto_on_visible(frame)
            if auto:
                unknown_since = time.monotonic()
            elif time.monotonic() - unknown_since >= 60:
                break
            yield frame, result, reward, auto
        if not polling:
            evidence = self.save_raw_evidence(frame, leader, f"{base}_timeout", "pending")
            self.event("team_battle_timeout", leader, team=team.index, activity=spec.key, evidence=str(evidence))
        raise PendingError(f"{base} battle timeout; activity remains pending")

    def _confirm_team_dialog(self, leader, base, result, reward, *, polling=False):
        """A result and a later reward are distinct irreversible actions."""
        if not result and not reward:
            return False
        kind = "result" if result else "reward"
        action = f"{base}_{kind}_confirm"
        status = self.state.action_status(leader.name, action)
        if status == "pending":
            raise PendingError(f"{base} {kind} confirmation outcome unknown; refusing duplicate")
        if status == "done":
            if not result:
                raise PendingError(f"{base} reward confirmation remained after the recorded click")
            return True
        if result:
            name, roi, timeout = result, TEAM_BATTLE_RESULT_ROI, 5
            dx, dy = (55, 18) if polling or result.startswith("team_") else (64, 19)
            options = {}
            detail = "team result confirmation disappeared"
        else:
            name, roi, timeout = TEAM_REWARD_RESULT_TEMPLATE, TEAM_REWARD_RESULT_ROI, 8
            dx, dy, options = 64, 19, {"threshold": .90}
            detail = "post-result team reward confirmation disappeared"
        if not self.click_template(leader, name, roi, dx, dy, action, [name], irreversible=True, **options):
            raise PendingError(f"{base} {kind} confirmation disappeared")
        if not self.wait_absent(name, roi, timeout, **options):
            suffix = " after click" if polling or not result else ""
            raise PendingError(f"{base} {kind} confirmation remained{suffix}")
        self.commit_action(leader, action, detail)
        return True

    def _credit_team_attempt(self, team, leader, spec, attempt, base, detail, *, daily=False):
        if (daily or spec.require_all_member_auto) and not self._team_members_auto_complete(team, spec, attempt):
            raise PendingError(f"{base} returned without all members showing 取消")
        self.state.set_action(leader.name, f"{base}_complete", "done", detail)
        remaining = "本日奖励次数" if daily else "奖励次数"
        self._set_team_activity_status(team, leader, spec, "running", f"第{attempt}场完成，等待{remaining}归零")
        self.event("team_activity_attempt_completed", leader, team=team.index, activity=spec.key,
                   attempt=attempt, member_count=team.member_count)

    def _team_returned(self, team, leader, spec, attempt, base, start_action, frame, *, polling=False):
        """Only a verified result and any required reward can credit the return."""
        def done(suffix):
            return self.state.action_status(leader.name, f"{base}_{suffix}_confirm") == "done"

        home = self.main_ready(frame) and done("result") and (
            not spec.require_reward_confirmation or done("reward"))
        if not home:
            if not spec.return_anchor or not visible(self, spec.return_anchor, TEAM_PAGE_ROI, frame):
                self.wait_interruptible(.4)
                return False
            if not done("result"):
                if not polling:
                    raise PendingError(f"{base} returned without a committed result confirmation")
                # Direct start can leave the catalogue visible during repaint.
                self.wait_interruptible(.4)
                return False
            if spec.require_reward_confirmation and not done("reward"):
                self.wait_interruptible(.4 if polling else .3)
                return False

        start = self.state.action_status(leader.name, start_action)
        if start == "pending":
            self.commit_action(leader, start_action, "leader activity returned after verified result")
        elif start != "done":
            raise PendingError(f"{base} returned without a recorded start")
        if spec.reward_counter_prefix:
            detail = "本场结果已确认并返回" if home else "本场结果已确认并返回活动页"
            self._credit_team_attempt(team, leader, spec, attempt, base, detail)
        else:
            self._set_team_activity_status(team, leader, spec, "done", f"{spec.label} leader activity completed")
            self.event("team_activity_done", leader, team=team.index, activity=spec.key, leader_only=True)
            if not home:
                self._close_team_activity_page(leader, spec)
        return True

    def _resume_team_instance_battle(self, team: Team, leader: Account, frame=None,
                                     start_action=None, attempt_index=None) -> None:
        """An instance starts at the lobby, without a separate catalogue receipt."""
        self._resume_team_battle(team, leader, TEAM_ACTIVITY_BY_KEY['group_instance'],
                                 frame, start_action, attempt_index, instance=True)

    def _resume_generic_team_battle(self, team: Team, leader: Account, spec: TeamActivitySpec,
                                    frame=None, start_action=None, attempt_index=None) -> None:
        self._resume_team_battle(team, leader, spec, frame, start_action, attempt_index, instance=False)

    def _team_attempt(self, team, leader, spec, attempt):
        if spec.reward_counter_prefix:
            attempt = attempt or self._next_team_attempt_index(team, leader, spec)
            return attempt, self._team_attempt_base(team, spec, attempt)
        return attempt or 1, f"team{team.index}_{spec.key}"

    def _resume_team_battle(self, team, leader, spec, frame, start_action, attempt, *, instance):
        """Reconcile the original start before any new lobby or auto input."""
        attempt, base = self._team_attempt(team, leader, spec, attempt)
        battle_start = f"{base}_battle_start"
        start = start_action or (battle_start if instance else f"{base}_start")
        if instance:
            battle_start = start
        frame = frame or self.capture()
        lobby = self._team_battle_start_visible(frame)
        status = self.state.action_status(leader.name, start)
        if lobby:
            if not instance:
                # A lobby confirms the catalogue action, never the lobby button.
                if status == "pending":
                    self.commit_action(leader, start, "activity start reached the verified leader battle lobby")
                elif status != "done":
                    raise PendingError(f"{base} leader battle lobby appeared without a recorded activity start")
                status = self.state.action_status(leader.name, battle_start)
            if status == "pending":
                if instance:
                    proof = self.save_raw_evidence(frame, leader, f"{base}_start_outcome_unknown", "pending")
                    self.event("team_battle_start_pending", leader, team=team.index, evidence=str(proof))
                raise PendingError(f"{base} battle-start outcome unknown; refusing duplicate")
            if status != "done":
                self._confirm_lobby_start(leader, battle_start, base)
        elif (status != "done" if instance else status == "new"):
            raise PendingError(f"{base} has no positively matched battle-start state")

        if spec.require_all_member_auto and not self._team_members_auto_complete(team, spec, attempt):
            self._ensure_team_members_auto(team, leader, spec, attempt)
        auto_action = f"{base}_battle_auto"
        for frame, result, reward, auto in self._team_battle_frames(team, leader, spec, attempt, base):
            if visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame):
                if instance or spec.require_all_member_auto:
                    raise PendingError(f"{base} leader auto battle became disabled after all-member verification")
                status = self.state.action_status(leader.name, auto_action)
                if status == "pending":
                    raise PendingError(f"{base} auto-battle outcome unknown; refusing duplicate")
                if status == "done":
                    raise PendingError(f"{base} auto-battle is still off after the recorded click")
                require_click(self, leader, "battle_auto_off.bmp", BATTLE_AUTO_ROI, 29, 29,
                              auto_action, ["battle_auto_off.bmp"], missing=f"{base} auto-battle control disappeared")
                require_observation(self._wait_battle_auto_on(5), f"{base} auto-battle was not positively enabled")
                self.state.set_action(leader.name, auto_action, "done", "leader auto-battle visibly enabled")
                self.event("team_auto_enabled", leader, team=team.index, activity=spec.key, leader_only=True)
                continue
            if not instance and auto and self.state.action_status(leader.name, auto_action) != "done":
                self.state.set_action(leader.name, auto_action, "done", "leader auto-battle already visibly enabled")
                self.event("team_auto_already_enabled", leader, team=team.index, activity=spec.key, leader_only=True)
                continue
            if self._confirm_team_dialog(leader, base, result, reward):
                continue
            if instance:
                if not visible(self, "team_instance_close.bmp", (1370,240,1460,330), frame):
                    self.wait_interruptible(.4)
                    continue
                if self.state.action_status(leader.name, start) != "done":
                    raise PendingError(f"{base} returned without a recorded battle start")
                self._credit_team_attempt(team, leader, spec, attempt, base, "本场结果已确认并返回副本选择页", daily=True)
                return
            if self._team_returned(team, leader, spec, attempt, base, start, frame):
                return

    def _visible_generic_activity(self, frame):
        return next((spec.key for spec in TEAM_ACTIVITY_SPECS
                     if spec.runner == "generic" and self._team_activity_visible(spec, frame)), None)

    def _team_activity_visible(self, spec: TeamActivitySpec, frame: Image.Image) -> bool:
        page, dialog = TEAM_PAGE_ROI, TEAM_BATTLE_RESULT_ROI
        probes = (
            (spec.page_anchor, page), (spec.result_confirm, dialog), (spec.return_anchor, page),
            (spec.leader_start_template, dialog), (spec.participate_template, (1050, 620, 1350, 740)),
            (TEAM_BATTLE_START_TEMPLATE, TEAM_BATTLE_START_ROI),
            (TEAM_REWARD_RESULT_TEMPLATE, TEAM_REWARD_RESULT_ROI),
            ("battle_auto_off.bmp", BATTLE_AUTO_ROI), ("battle_auto_on.bmp", BATTLE_AUTO_ROI),
            ("battle_auto_on_current.bmp", BATTLE_AUTO_ROI), ("battle_auto_on_current_core.bmp", BATTLE_AUTO_ROI),
        )
        for name, roi in probes:
            if name == "daily_participate.bmp":
                if self.active_template(name, roi, frame)[0]:
                    return True
            elif name and visible(self, name, roi, frame):
                return True
        return False

    def _close_team_activity_page(self, account: Account, spec: TeamActivitySpec) -> None:
        frame = self.capture()
        if self.main_ready(frame):
            return
        if not spec.close_template:
            raise PendingError(f"{spec.label} close control is not configured")
        require_click(self, account, spec.close_template, (1300, 280, 1420, 390) if spec.key == "strong_approach" else (1350, 180, 1750, 350), 20, 20,
                      f"team_activity_{spec.key}_close", [spec.page_anchor, spec.close_template],
                      missing=f"{spec.label} close control is missing")
        if not self.wait_until_main(8):
            raise PendingError(f"{spec.label} did not close through a verified X")

    def _retry_generic_start_after_same_page(
        self,
        team: Team,
        leader: Account,
        spec: TeamActivitySpec,
        frame: Image.Image,
    ) -> None:
        """An unchanged page cannot prove an earlier start was not received."""
        base = f"team{team.index}_{spec.key}"
        evidence = self.save_raw_evidence(frame, leader, f"{base}_start_unresolved", "pending")
        self.event("team_activity_start_pending", leader, team=team.index,
                   activity=spec.key, evidence=str(evidence))
        raise PendingError(f"{base} start outcome unknown; refusing duplicate; evidence={evidence}")

    def _poll_generic_team_activity(
        self,
        team: Team,
        leader: Account,
        spec: TeamActivitySpec,
        attempt_index: int | None = None,
    ) -> None:
        """Poll results on the leader tab after any required all-member auto gate."""
        attempt_index, base = self._team_attempt(team, leader, spec, attempt_index)
        start_action = f"{base}_start"
        final_start_action = f"{base}_leader_start"
        for frame, result, reward, auto in self._team_battle_frames(
                team, leader, spec, attempt_index, base, polling=True):
            if self._team_battle_start_visible(frame) or (spec.require_all_member_auto and (
                    visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame) or auto)):
                self._resume_generic_team_battle(team, leader, spec, frame=frame,
                                                 start_action=start_action, attempt_index=attempt_index)
                return
            if spec.leader_start_template and visible(self, spec.leader_start_template, (650, 400, 1250, 850), frame):
                if self.state.action_status(leader.name, final_start_action) == "pending":
                    raise PendingError(f"{base} leader-start outcome unknown; refusing duplicate")
                if self.state.action_status(leader.name, final_start_action) != "done":
                    require_dismissal(self, leader, spec.leader_start_template, (650, 400, 1250, 850), 55, 18, final_start_action,
                                      [spec.leader_start_template, spec.page_anchor], irreversible=True,
                                      missing=f"{base} leader-start control disappeared",
                                      stuck=f"{base} leader-start control remained after click")
                    self.commit_action(leader, final_start_action, "leader-only final start control disappeared")
                self.wait_interruptible(0.3)
                continue

            if visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame):
                require_click(self, leader, "battle_auto_off.bmp", BATTLE_AUTO_ROI, 29, 29,
                              f"{base}_auto", [spec.page_anchor, spec.result_confirm or spec.return_anchor or "battle_auto_off.bmp"],
                              missing=f"{base} auto control disappeared")
                if not self._wait_battle_auto_on(5):
                    raise PendingError(f"{base} auto mode was not positively enabled")
                continue

            # Direct polling requires the spec's own result at its normal
            # threshold. The more permissive lobby fallback is watchdog-only.
            name = spec.result_confirm
            result = name if name and visible(self, name, TEAM_BATTLE_RESULT_ROI, frame) else None
            if not result and reward is None:
                reward = self._team_reward_result_visible(frame)
            if self._confirm_team_dialog(leader, base, result, reward, polling=True):
                self.wait_interruptible(.3)
                continue
            if self._team_returned(team, leader, spec, attempt_index, base, start_action, frame, polling=True):
                return

    def open_strong_approach(self, team: Team, leader: Account, spec: TeamActivitySpec) -> None:
        if visible(self, spec.page_anchor, TEAM_PAGE_ROI):
            return
        self.prepare_main(leader)
        entries = (("strong_approach_entry_core.bmp", (1000, 69, 1450, 150), 17, 19),
                   (spec.entry_templates[0], (1000, 69, 1450, 165), 35, 20))
        for name, roi, dx, dy in entries:
            if self.click_template(leader, name, roi, dx, dy,
                                   f"team{team.index}_{spec.key}_entry", ["anchor_top_menu.bmp"]):
                if not self.wait_template(spec.page_anchor, TEAM_PAGE_ROI, 15):
                    raise PendingError(f"{spec.label}页面打开超时")
                self.event("strong_entry_verified", leader, template=name)
                return
        raise PendingError(f"{spec.label}入口不可用")

    def _strong_all_member_rewards_zero(self, team: Team, leader: Account, spec: TeamActivitySpec) -> bool:
        """Specialized team clients can require each selected member's counter."""
        return True

    def create_verified_team(self, team: Team, leader: Account) -> None:
        action = f"team{team.index}_create"
        if self.state.action_status(leader.name, action) == "done":
            return
        self.switch_account(leader)
        self.prepare_main(leader)
        self.open_team_room(leader, f"team{team.index}_open_create")
        require_observation(self.wait_template("team_create_button.bmp", (951, 650, 1301, 850), 6), "team-create page did not open")
        if not self.click_template(leader, "team_create_button.bmp", (951, 650, 1301, 850), 63, 16, f"team{team.index}_create_open", ["team_create_button.bmp"]):
            raise PendingError("team-create button missing")
        require_observation(self.wait_template("team_create_confirm.bmp", (751, 529, 1051, 729), 5), "team-create confirmation missing")
        self.select_team_create_type(team, leader)
        if not self.click_template(leader, "team_create_confirm.bmp", (751, 529, 1051, 729), 50, 16, action, ["team_create_confirm.bmp"], irreversible=True):
            raise PendingError("team-create confirmation disappeared")
        if self.wait_template("team_create_confirm.bmp", (751, 529, 1051, 729), 3):
            raise PendingError("team-create outcome unknown; refusing duplicate")
        self.commit_action(leader, action, "create confirmation disappeared")

    def invite_verified_member(
        self,
        team: Team,
        leader: Account,
        member: Account,
        row_template: str,
        invite_leader_template: str,
        scroll: bool,
    ) -> None:
        """Invite until success when a visible activity overlay blocked the click.

        Only the explicit ``invite_obstructed_retry`` signal is retried.  A
        delivered or otherwise unknown invitation remains pending and cannot
        be duplicated.
        """
        while True:
            try:
                return self._invite_verified_member_once(
                    team, leader, member, row_template, invite_leader_template, scroll
                )
            except PendingError as exc:
                if str(exc) != "invite_obstructed_retry":
                    raise
                self.check_stop()
                self.event("invite_retry_wait", member, team=team.index, leader=leader.name)
                self.wait_interruptible(0.5)

    def _invite_verified_member_once(
        self,
        team: Team,
        leader: Account,
        member: Account,
        row_template: str,
        invite_leader_template: str,
        scroll: bool,
    ) -> None:
        token = slug(member.name)
        invite_action = f"team{team.index}_invite_{token}"
        accept_action = f"team{team.index}_accept_{token}"
        if self.state.action_status(member.name, accept_action) == "done":
            return
        invite_status = self.state.action_status(leader.name, invite_action)
        if invite_status == "done":
            self.event("invite_already_sent", member, team=team.index, leader=leader.name)
        else:
            if invite_status == "pending":
                raise PendingError(f"invitation outcome unknown for {member.name}; refusing duplicate")
            self.switch_account(leader)
            self.prepare_main(leader)
            # The handshake glyph is the only toolbar asset with a stable
            # one-pixel Flash anti-aliasing drift between accounts.  Keep its
            # ROI and the main-page anchor guard unchanged, but allow the
            # observed 0.898 render while still rejecting unrelated icons.
            require_click(self, leader, "friends_toolbar.bmp", (1715, 70, 1770, 120), 12, 11,
                          f"team{team.index}_open_friends", ["anchor_top_menu.bmp"],
                          threshold=0.88,
                          missing="Friends toolbar immediately left of Mail is missing")
            close, panel = "friends_panel_close.bmp", (1870, 260, 1920, 350)
            require_observation(self.wait_template(close, panel, 5), "Friends panel did not open")
            # The lower-right activity notice is a known cause of missed friend
            # menu clicks.  Clear it while the Friends page is open as well as
            # on the main page, and verify its own X disappeared.
            self.clear_transient_notifications(leader, self.capture())
            # The Friends shell can report its close X before the account rows
            # finish painting.  Wait only for the configured exact row; this
            # is read-only and still fails closed when the row never appears.
            found = self.wait_template(row_template, (1715, 320, 1920, 900), 4)
            if not found and scroll:
                for _ in range(5):
                    self.content_guard(leader, ["friends_panel_close.bmp"])
                    Win32.wheel(*self.screen_point(1830, 550), -120, expected_hwnd=self.hwnd)
                    self.event("content_wheel", leader, target=f"find_friend:{member.name}", x=1830, y=550, delta=-120)
                    self.wait_interruptible(0.25)
                    if self.template(row_template, (1715, 320, 1920, 900))[0]:
                        found = True
                        break
            if not found:
                if self.click_template(leader, close, panel, 20, 20, f"team{team.index}_close_friends_missing_row", [close]):
                    require_observation(self.wait_absent(close, panel, 5), "Friends panel remained after missing-row cleanup")
                raise PendingError(f"configured friend row is missing for {member.name}")
            if not self.click_template(leader, row_template, (1715, 320, 1920, 900), 55, 18, f"team{team.index}_select_{member.name}", ["friends_panel_close.bmp"]):
                raise PendingError(f"friend row disappeared for {member.name}")
            self.clear_transient_notifications(leader, self.capture())
            if not self.wait_template("friend_invite_team.bmp", (1760, 350, 1920, 850), 4):
                raise PendingError(f"Invite Team menu missing for {member.name}")
            if not self.click_template(leader, "friend_invite_team.bmp", (1760, 350, 1920, 850), 30, 11, invite_action, ["friend_invite_team.bmp"], irreversible=True):
                raise PendingError(f"Invite Team menu disappeared for {member.name}")
            self.commit_action(leader, invite_action, f"single configured friend invitation sent to {member.name}")
            if not self.click_template(leader, close, panel, 20, 20, f"team{team.index}_close_friends", [close]):
                raise PendingError("Friends panel X missing before invited account switch")

        self.expected_invitation_members.add(member.name)
        self.switch_account(member, verify=False)
        self.active = member
        member_frame = self.capture()
        if not visible(self, "team_invite_accept_yes.bmp", (751, 500, 1051, 700), member_frame):
            # The invite dialog can be painted immediately after the lower
            # right notice.  Do not close or reclassify that notice while the
            # explicit accept control is already visible.
            self.clear_transient_notifications(member, member_frame)
        try:
            invite_wait_seconds = min(max(float(self.config.get("TeamInviteWaitSeconds", "30")), 15.0), 60.0)
        except (TypeError, ValueError):
            invite_wait_seconds = 30.0
        if not self.wait_template(invite_leader_template, (601, 350, 1301, 750), invite_wait_seconds):
            frame = self.capture()
            notice = visible(self, "activity_notice_anchor.bmp", (1680, 730, 1919, 930), frame, threshold=.50)
            notice_x = self._activity_notice_close_template(frame) is not None
            evidence = self.save_raw_evidence(frame, member, "team_invite_not_visible_after_wait", "pending")
            self.event("invite_not_visible_after_wait", member, team=team.index, leader=leader.name,
                       wait_seconds=invite_wait_seconds, notice=notice, notice_x=notice_x, evidence=str(evidence))
            if notice and notice_x and invite_status != "done":
                # A visible notice after the send is positive evidence that the
                # click was obstructed.  Re-open the leader path once the notice
                # is cleared; delivered/unknown sends remain pending.
                self.clear_transient_notifications(member, frame)
                self.state.set_action(leader.name, invite_action, "new", "send was visibly blocked by activity notice")
                self.event("invite_retry_after_overlay", member, team=team.index, leader=leader.name)
                # The overlay was positively visible and its own X was closed;
                # no invite click was delivered.  Let the wrapper retry the
                # complete verified path without growing the Python stack.
                raise PendingError("invite_obstructed_retry")
            suffix = "; prior invitation is not repeated" if invite_status == "done" else ""
            raise PendingError(f"invite from verified leader did not appear for {member.name}{suffix}")
        if not visible(self, "team_invite_accept_yes.bmp", (751, 500, 1051, 700)):
            raise PendingError(f"invite accept control missing for {member.name}")
        if self.state.action_status(member.name, accept_action) == "pending":
            raise PendingError(f"accept outcome unknown for {member.name}; refusing duplicate")
        if not self.click_template(member, "team_invite_accept_yes.bmp", (751, 500, 1051, 700), 50, 16, accept_action, [invite_leader_template, "team_invite_accept_yes.bmp"], irreversible=True):
            raise PendingError(f"invite accept control disappeared for {member.name}")
        if self.wait_template(invite_leader_template, (601, 350, 1301, 750), 4):
            raise PendingError(f"invite dialog remained after accept for {member.name}")
        self.commit_action(member, accept_action, f"accepted invitation from configured leader {leader.name}")
        self.expected_invitation_members.discard(member.name)

    def verify_three_member_team(self, team: Team, leader: Account, three_member_template: str) -> None:
        """Verify the configured team-size template before content clicks."""
        self._open_verified_room(team, leader, "verify", "member verification")
        if not visible(self, three_member_template, (650, 340, 1250, 800)):
            raise PendingError(f"Team{team.index} {team.member_label} template did not match; no activity start")
        self._close_verified_room(team, leader, "verified_room", "team-room X missing after member verification",
                                  "team room did not close after member verification", three_member_template)

    def reconcile_three_member_team(
        self,
        team: Team,
        leader: Account,
        invitees: list[Account],
        three_member_template: str,
    ) -> bool:
        """Reconcile a previously completed team without resending invites.

        A crash or a prior run can leave the UI with the configured members
        present while the per-action ledger only contains the leader's send
        record.  The exact room template is positive proof that all configured
        invitations arrived and were accepted, so it is safe to commit missing
        ledger entries without another invite/accept click.
        """
        self._open_verified_room(team, leader, "reconcile", "membership reconciliation")
        present = visible(self, three_member_template, (650, 340, 1250, 800))
        if not present:
            self._close_verified_room(team, leader, "reconcile_empty", "team-room X missing after empty membership reconciliation",
                                      "team room did not close after empty reconciliation")
            return False
        three = team.member_count == 3
        for member in invitees:
            token = slug(member.name)
            invite_action = f"team{team.index}_invite_{token}"
            accept_action = f"team{team.index}_accept_{token}"
            if self.state.action_status(leader.name, invite_action) != "done":
                proof = (f"exact three-member room proves invitation delivered to {member.name}" if three
                         else f"exact {team.member_label} room proves invitation delivered to {member.name}")
                self.commit_action(leader, invite_action, proof)
            if self.state.action_status(member.name, accept_action) != "done":
                proof = (f"exact three-member room proves {member.name} accepted" if three
                         else f"exact {team.member_label} room proves {member.name} accepted")
                self.commit_action(member, accept_action, proof)
        self.event("team_membership_reconciled", team=team.index, leader=leader.name, members=list(team.members), member_count=team.member_count)
        self._close_verified_room(team, leader, "reconcile", "team-room X missing after positive membership reconciliation",
                                  "team room did not close after positive reconciliation", three_member_template)
        return True

    def _rebuild_team_after_membership_loss(
        self,
        team: Team,
        leader: Account,
        invitees: list[Account],
    ) -> None:
        """Clear a positively detected stale team before rebuilding it.

        The team room probe has already proved that the configured members are
        absent.  If a one-person shell remains, dissolve that shell through
        its verified button, then reset only create/invite ledger entries.  A
        completed activity such as wanted is intentionally left done so resume
        continues at the next activity.
        """
        self._open_verified_room(team, leader, "rebuild", "stale-team rebuild")
        if visible(self, "team_dissolve_button.bmp", (1060, 315, 1160, 380)):
            action = f"team{team.index}_dissolve_stale_before_rebuild"
            if self.state.action_status(leader.name, action) == "pending":
                raise PendingError("stale team dissolution outcome unknown; refusing duplicate")
            if self.state.action_status(leader.name, action) == "done":
                # The button is still positively visible, proving the prior
                # click did not transition the room.  This is the only case in
                # which the already-recorded irreversible action is safely
                # retryable.
                self.state.set_action(leader.name, action, "new", "解散按钮仍可见，确认上次点击未生效，允许一次重试")
            if self.state.action_status(leader.name, action) != "done":
                require_click(self, leader, "team_dissolve_button.bmp", (1060, 315, 1160, 380), 25, 10,
                              action, ["team_room_close.bmp", "team_dissolve_button.bmp"],
                              irreversible=True,
                              missing="stale team dissolve button disappeared")
                if not self.wait_absent("team_dissolve_button.bmp", (1060, 315, 1160, 380), 8):
                    raise PendingError("stale team dissolve button remained after click")
                if not self.wait_absent("team_room_close.bmp", (1200, 260, 1280, 340), 8):
                    raise PendingError("stale team dissolution outcome unknown")
                self.commit_action(leader, action, "verified one-person stale team dissolved before rebuild")
        elif not visible(self, "team_create_button.bmp", (951, 650, 1301, 850)):
            raise PendingError("stale team room has neither dissolve nor create state")
        self.state.set_action(leader.name, f"team{team.index}_create", "new", "三人队伍成员缺失，已清理旧队伍后重建")
        for member in invitees:
            self.state.set_action(leader.name, f"team{team.index}_invite_{slug(member.name)}", "new", "旧队伍成员缺失，允许重新邀请")
            self.state.set_action(member.name, f"team{team.index}_accept_{slug(member.name)}", "new", "旧队伍成员缺失，允许重新接受邀请")
        if visible(self, "team_room_close.bmp", (1200, 260, 1280, 340)):
            self._close_verified_room(team, leader, "rebuild_room", "team-room X missing after stale-team rebuild",
                                      "stale-team room did not close before rebuild")
        self.event("team_rebuild_after_membership_loss", leader, team=team.index, members=list(team.members), member_count=team.member_count)

    def run_verified_group_instance(self, team: Team, leader: Account, target_count: int | None = None) -> None:
        self._run_reward_activity(team, leader, TEAM_ACTIVITY_BY_KEY["group_instance"], target_count, instance=True)

    def run_verified_strong_approach(self, team: Team, leader: Account, spec: TeamActivitySpec, target_count: int | None = None) -> None:
        self._run_reward_activity(team, leader, spec, target_count, instance=False)

    def _reward_battle_visible(self, frame):
        return (self._team_battle_start_visible(frame)
                or visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame)
                or self._battle_auto_on_visible(frame) or self._team_result_template(frame)
                or self._team_reward_result_visible(frame))

    def _reward_page(self, team, leader, spec, frame, instance):
        if instance:
            if visible(self, "team_instance_close.bmp", (1370, 240, 1460, 330), frame):
                return frame
            self.prepare_main(leader)
            require_click(self, leader, "team_instance_left_entry.bmp", (0, 220, 240, 340), 93, 14,
                          f"team{team.index}_open_group_instance", ["anchor_top_menu.bmp"], missing="左侧组队副本入口缺失")
            button, roi = "team_instance_participate.bmp", (1051, 569, 1351, 819)
            require_observation(self.wait_template(button, roi, 8), "组队副本参与按钮缺失")
            require_click(self, leader, button, roi, 51, 18, f"team{team.index}_instance_participate", [button],
                          missing="组队副本参与按钮消失")
            require_observation(self.wait_template("team_instance_close.bmp", (1370, 240, 1460, 330), 15), "组队副本选择页打开超时")
        elif visible(self, spec.page_anchor, TEAM_PAGE_ROI, frame):
            return frame
        else:
            self.open_strong_approach(team, leader, spec)
        return self.capture()

    def _close_reward_page(self, team, leader, spec, instance, *, zero):
        if not instance:
            return self._close_team_activity_page(leader, spec)
        suffix, reason = ("reward_zero", "奖励次数为0") if zero else ("selected_target", "已完成所选场数")
        require_click(self, leader, "team_instance_close.bmp", (1370, 240, 1460, 330), 20, 20,
                      f"team{team.index}_close_group_instance_{suffix}", ["team_instance_close.bmp"],
                      missing=f"组队副本{reason}，但关闭按钮缺失")
        require_observation(self.wait_until_main(8), f"组队副本{reason}，但未返回主界面")

    def _run_reward_activity(self, team, leader, spec, target_count, *, instance):
        """Resume the original attempt. Reaching a chosen count never proves zero rewards."""
        if self._team_activity_completion_verified(team, leader, spec):
            return
        period = "本日" if instance else "本周"
        if self._team_activity_terminal(self._team_activity_status(team, leader, spec)):
            self._set_team_activity_status(team, leader, spec, "running", f"旧完成记录缺少{period}奖励次数为0证据，重新核验")
        if instance:
            self.switch_account(leader)
            frame = self.capture()
        first_attempt = self._next_team_attempt_index(team, leader, spec)
        selected_stop_attempt = first_attempt + target_count if target_count is not None else None
        if instance:
            # A delayed instance counts toward the selected limit, but the event
            # reports only battles started after this initial reconciliation.
            if self._reward_battle_visible(frame):
                self._resume_team_instance_battle(team, leader, frame, attempt_index=first_attempt)
            first_attempt = self._next_team_attempt_index(team, leader, spec)
        for _ in range(spec.reward_counter_max + 1):
            if not instance:
                attempt_index = self._next_team_attempt_index(team, leader, spec)
            self.switch_account(leader)
            frame = self.capture()
            if not instance and self._reward_battle_visible(frame):
                self._poll_generic_team_activity(team, leader, spec, attempt_index=attempt_index)
                continue
            frame = self._reward_page(team, leader, spec, frame, instance)
            remaining = self._read_team_reward_remaining(leader, spec, frame)
            if instance:
                attempt_index = self._next_team_attempt_index(team, leader, spec)
                if attempt_index <= spec.reward_counter_max and self._resume_instance_return(
                        team, leader, spec, frame, attempt_index):
                    continue
            if remaining == 0:
                all_zero = instance or self._strong_all_member_rewards_zero(team, leader, spec)
                if not instance:
                    self.switch_account(leader)
                if all_zero:
                    self._close_reward_page(team, leader, spec, instance, zero=True)
                    self._finish_team_activity_at_zero(team, leader, spec, frame)
                    return
                if not visible(self, spec.page_anchor, TEAM_PAGE_ROI):
                    self.open_strong_approach(team, leader, spec)

            if not instance:
                attempt_index = self._next_team_attempt_index(team, leader, spec)
            if selected_stop_attempt is not None and attempt_index >= selected_stop_attempt:
                self._close_reward_page(team, leader, spec, instance, zero=False)
                self.event("team_selected_activity_target_complete", leader, team=team.index, activity=spec.key,
                           target_count=target_count, completed_count=attempt_index - first_attempt,
                           remaining_rewards=remaining, home_returned=True)
                return
            if attempt_index > spec.reward_counter_max:
                label = f"team{team.index}_{spec.key}_nonzero_after_limit"
                evidence = self.save_raw_evidence(frame, leader, label, "pending")
                raise PendingError(f"{spec.label}已完成{spec.reward_counter_max}场但{period}奖励次数仍为{remaining}：{evidence}")
            self._run_reward_attempt(team, leader, spec, frame, attempt_index, instance)
        raise PendingError(f"{spec.label}达到单次运行安全上限，{period}奖励次数仍未确认为0")

    def _resume_instance_return(self, team, leader, spec, frame, attempt):
        """A selection page alone cannot undo a sent card or settle an old fight."""
        base = self._team_attempt_base(team, spec, attempt)
        status = self.state.action_status
        card, battle, result, reward = (status(leader.name, f"{base}_{key}")
                                       for key in ("start", "battle_start", "result_confirm", "reward_confirm"))
        automatic = [status(name, f"{base}_auto_{slug(name)}") for name in team.members]
        if card == battle == result == reward == "new" and all(value == "new" for value in automatic):
            return False
        # Direct lobby entry may have no card. A reward dialog is optional.
        require_observation(card in ("new", "done") and battle == result == "done" and reward in ("new", "done")
                            and all(value == "done" for value in automatic),
                            f"组队副本第{attempt}场结果未知，拒绝重复开始")
        self._resume_team_instance_battle(team, leader, frame, attempt_index=attempt)
        return True

    def _run_reward_attempt(self, team, leader, spec, frame, attempt, instance):
        base = self._team_attempt_base(team, spec, attempt)
        action = f"{base}_start"
        status = self.state.action_status(leader.name, action)
        if instance:
            require_observation(status == "new", f"组队副本第{attempt}场结果未知，拒绝重复开始")
            require_click(self, leader, "team_instance_hard_card.bmp", (550, 300, 950, 650), 200, 130,
                          action, ["team_instance_close.bmp", "team_instance_hard_card.bmp"],
                          irreversible=True, missing="已验证的困难组队副本卡片缺失")
            require_observation(self.wait_absent("team_instance_close.bmp", (1370, 240, 1460, 330), 30), "组队副本未离开选择页，开始结果待处理")
            self.commit_action(leader, action, f"第{attempt}场已离开选择页并进入战斗")
        elif status in ("done", "pending"):
            if status == "pending" and visible(self, spec.start_template, (600, 500, 1450, 1000), frame, threshold=.90):
                evidence = self.save_raw_evidence(frame, leader, f"{base}_start_unresolved", "pending")
                raise PendingError(f"{spec.label}第{attempt}场进入战斗结果未知，禁止重复开战：{evidence}")
            self._poll_generic_team_activity(team, leader, spec, attempt_index=attempt)
            return
        else:
            roi = (600, 500, 1450, 1000)
            require_click(self, leader, spec.start_template, roi, 55, 18, action, [spec.page_anchor, spec.start_template],
                          irreversible=True, missing=f"{spec.label}第{attempt}场进入战斗按钮缺失")
            if not self.wait_absent(spec.start_template, roi, 12, threshold=.90):
                evidence = self.save_raw_evidence(self.capture(), leader, f"{base}_start_still_visible", "pending")
                raise PendingError(f"{spec.label}第{attempt}场点击后仍在原页，保留未决、不重复开战：{evidence}")
            self.commit_action(leader, action, "已离开强者挑战页面并进入战斗流程")
        self._set_team_activity_status(team, leader, spec, "running", f"第{attempt}场战斗进行中")
        if instance:
            self._resume_team_instance_battle(team, leader, self.capture(), attempt_index=attempt)
        else:
            self._poll_generic_team_activity(team, leader, spec, attempt_index=attempt)

    def run_generic_team_activity(self, team: Team, leader: Account, spec: TeamActivitySpec) -> None:
        """Run a generic activity; repeated battles also verify member auto tabs."""
        if spec.key == "strong_approach":
            self.run_verified_strong_approach(team, leader, spec)
            return
        if self._team_activity_completion_verified(team, leader, spec):
            return
        base = f"team{team.index}_{spec.key}"
        start_action = f"{base}_start"
        self.switch_account(leader)
        frame = self.capture()
        start_status = self.state.action_status(leader.name, start_action)
        result_status = self.state.action_status(leader.name, f"{base}_result_confirm")
        on_activity_page = self._team_activity_visible(spec, frame)
        if start_status == "pending" and on_activity_page:
            self._retry_generic_start_after_same_page(team, leader, spec, frame)
        if start_status in ("pending", "done") or result_status in ("pending", "done"):
            if not on_activity_page:
                raise PendingError(f"{base} has a recorded action but no positive activity page")
            self._poll_generic_team_activity(team, leader, spec)
            return

        if on_activity_page:
            self.event("team_activity_resume_page", leader, team=team.index, activity=spec.key, leader_only=True)
        elif not self._enter_team_activity(team, leader, spec, base):
            return
        frame = self._participate_if_offered(leader, spec, base, team.index)
        if spec.reward_only and not self._team_reward_available(team, leader, spec, base, frame):
            return

        if spec.direct_start:
            self.event("team_activity_direct_start", leader, team=team.index, activity=spec.key, leader_only=True)
        else:
            if not spec.highest_unlocked or not self.click_template(
                    leader, spec.highest_unlocked, (450, 150, 1500, 850), 45, 18,
                    f"{base}_highest_unlocked", [spec.page_anchor]):
                raise PendingError(f"{spec.label} highest unlocked difficulty is unreadable")
            if spec.free_template and not self.wait_template(spec.free_template, (600, 500, 1450, 1000), 8):
                raise PendingError(f"{spec.label} free-entry status is not verified")
            if visible(self, "market_coupon_icon.bmp", (500, 300, 1450, 1000)):
                raise SafetyError(f"{spec.label} displayed a currency option; refusing entry")

        roi = (600, 500, 1450, 1000)
        if not spec.start_template or not self.wait_template(spec.start_template, roi, 8):
            raise PendingError(f"{spec.label} start control is missing")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if self.click_template(leader, spec.start_template, roi, 55, 18, start_action,
                                   [spec.page_anchor, spec.start_template], irreversible=True):
                break
            self.wait_interruptible(0.3)
        else:
            raise PendingError(f"{spec.label} start control disappeared")
        self._set_team_activity_status(team, leader, spec, "running", f"{spec.label} start recorded; leader poll active")
        self._poll_generic_team_activity(team, leader, spec)

    def _skip_empty_activity(self, team, leader, spec, detail):
        self._set_team_activity_status(team, leader, spec, "done_no_reward", f"{spec.label} has no {detail} reward")
        self.event("team_activity_skip_no_reward", leader, team=team.index, activity=spec.key)
        return False

    def _enter_team_activity(self, team, leader, spec, base):
        self.prepare_main(leader)
        entry, anchor = spec.entry_templates[0], "anchor_top_menu.bmp"
        if spec.entry_navigation == "daily_limited":
            require_click(self, leader, "daily_practice_toolbar.bmp", (651, 69, 851, 169), 20, 20,
                          f"{base}_open_daily_practice", [anchor], missing=f"{spec.label} 日常任务入口不可用")
            anchor = "daily_practice_anchor.bmp"
            if not self.wait_template(anchor, (951, 119, 1501, 369), 8):
                raise PendingError(f"{spec.label} 日常任务页面未打开")
            require_click(self, leader, "daily_limited_tab.bmp", (500, 220, 1000, 340), 70, 24,
                          f"{base}_open_limited_activity", [anchor], missing=f"{spec.label} 限时活动标签不可用")
            if not self.wait_template(entry, VIEW, 8):
                raise PendingError(f"{spec.label} 限时活动入口未出现")
        if not self.click_template(leader, entry, VIEW, 35, 20, f"{base}_entry", [anchor]):
            if spec.reward_only and spec.closed_template and self.template(spec.closed_template, VIEW)[0]:
                return self._skip_empty_activity(team, leader, spec, "available")
            raise PendingError(f"{spec.label} entry is unavailable")
        if not self.wait_template(spec.page_anchor, TEAM_PAGE_ROI, 15):
            raise PendingError(f"{spec.label} page timeout")
        return True

    def _participate_if_offered(self, leader, spec, base, index):
        frame = self.capture()
        if spec.participate_template and self.active_template(spec.participate_template, (1050, 620, 1350, 740), frame)[0]:
            participate_action = f"{base}_participate"
            participate_status = self.state.action_status(leader.name, participate_action)
            if participate_status == "pending":
                raise PendingError(f"{base} 参与结果未知，为避免重复操作已停止")
            if participate_status == "done":
                raise PendingError(f"{base} 已记录参与但目录仍显示参与按钮，页面状态未知")
            if visible(self, "market_coupon_icon.bmp", (500, 300, 1450, 1000), frame):
                raise SafetyError(f"{base} 参与页面显示货币选项，拒绝进入")
            require_dismissal(self, leader, spec.participate_template, (1050, 620, 1350, 740), 51, 18,
                              participate_action, [spec.page_anchor, spec.participate_template], irreversible=True,
                              missing=f"{base} 参与按钮消失，结果未知", seconds=12, stuck=f"{base} 参与后页面未切换，结果未知")
            self.commit_action(leader, participate_action, "已确认队长免费参与并离开活动目录")
            self.event("team_activity_participated", leader, team=index, activity=spec.key, leader_only=True)
            self.wait_interruptible(0.5)
            frame = self.capture()
        return frame

    def _team_reward_available(self, team, leader, spec, base, frame):
        # A positive no-reward control must be checked before combat assets.
        empty = spec.no_reward_template and self.active_template(
            spec.no_reward_template, (1050, 620, 1350, 740), frame)[0]
        if not empty:
            if not spec.reward_pending or not (ASSETS / spec.reward_pending).exists():
                evidence = self.save_raw_evidence(frame, leader, f"{base}_reward_state_missing", "pending")
                raise PendingError(f"{spec.label} reward-state template is missing; reward status is unknown (evidence: {evidence})")
            empty = not visible(self, spec.reward_pending, TEAM_PAGE_ROI, frame)
        if empty:
            self._close_team_activity_page(leader, spec)
            return self._skip_empty_activity(team, leader, spec, "pending")
        if spec.required_member_count is not None and team.member_count != spec.required_member_count:
            detail = f"{spec.label}要求{spec.required_member_count}人队伍，当前为{team.member_count}人，未执行"
            evidence = self.save_raw_evidence(frame, leader, f"{base}_wrong_member_count", "pending")
            self._set_team_activity_status(team, leader, spec, "pending", detail)
            self.state.add_pending(f"Team{team.index}", spec.key, detail)
            self.event("team_activity_team_size_pending", leader, team=team.index, activity=spec.key,
                       member_count=team.member_count, required_member_count=spec.required_member_count,
                       evidence=str(evidence))
            raise PendingError(detail)
        assets = (spec.reward_pending, spec.highest_unlocked, spec.free_template, spec.start_template,
                  spec.result_confirm, spec.return_anchor, spec.close_template, spec.leader_start_template)
        self.ensure_assets(list(filter(None, assets)))
        return True

    def run_verified_wanted(self, team: Team, leader: Account) -> None:
        spec = TEAM_ACTIVITY_BY_KEY["wanted"]
        if self._team_activity_terminal(self._team_activity_status(team, leader, spec)):
            return
        action = f"team{team.index}_wanted_auto"
        if self.active != leader:
            self.switch_account(leader)
        if self.state.action_status(leader.name, action) == 'new':
            self.prepare_main(leader)
            if not self.click_template(leader, "daily_practice_toolbar.bmp", (651, 69, 851, 169), 20, 20, f"team{team.index}_daily_practice", ["anchor_top_menu.bmp"]):
                raise PendingError("daily-practice toolbar missing before wanted")
            if not self.wait_template("daily_practice_anchor.bmp", (951, 119, 1501, 369), 8):
                raise PendingError("daily-practice page timeout before wanted")
            if not self.click_template(leader, "daily_wanted_row.bmp", (451, 300, 1101, 800), 72, 24, f"team{team.index}_wanted_row", ["daily_practice_anchor.bmp"]):
                raise PendingError("wanted daily row missing")
            if not self.wait_template("daily_participate.bmp", (1051, 569, 1351, 819), 5):
                raise PendingError("wanted Participate button missing")
            if not self.click_template(leader, "daily_participate.bmp", (1051, 569, 1351, 819), 51, 18, f"team{team.index}_wanted_participate", ["daily_participate.bmp"]):
                raise PendingError("wanted Participate button disappeared")
            require_observation(self.wait_template("wanted_team_anchor.bmp", (500, 200, 1450, 850), 15), "team wanted page timeout")
            if not self.click_template(leader, "wanted_team_auto.bmp", (1050, 300, 1300, 500), 58, 17, action, ["wanted_team_anchor.bmp"], irreversible=True):
                raise PendingError("wanted Auto Complete button missing")
        else:
            self.event('wanted_pending_observation_resumed', leader, target=action,
                       detail='观察原自动链；不重复入口、自动或开战')
        deadline = time.monotonic() + 1200
        empty_stable = 0
        member_auto_verified = self._team_members_auto_complete(team, spec, 1)
        unknown_since = None
        battle_watchdog = None
        while time.monotonic() < deadline:
            self.check_stop()
            frame = self.capture()
            empty = None
            if self._combat_active_visible('arena', frame):
                if battle_watchdog is None:
                    battle_watchdog = BattleWatchdog.from_config(getattr(self, 'config', {}))
                check_battle_watchdog(self, battle_watchdog, leader, frame, action, mode="wanted")
                chain_visible = True
            else:
                home = self.main_ready(frame)
                result = self._team_result_template(frame) or self._team_reward_result_visible(frame)
                if home or result:
                    battle_watchdog = None
                empty = home and wanted_task_list_is_empty(frame)
                chain_visible = (result or empty or visible(self, 'wanted_running_anchor.bmp', (790,130,1110,230), frame)
                                 or home and visible(self, 'wanted_task_prefix_live.bmp', (1715,480,1910,550), frame, threshold=.98))
            if chain_visible:
                unknown_since = None
            elif unknown_since is None:
                unknown_since = time.monotonic()
            elif time.monotonic() - unknown_since >= 60:
                evidence = self.save_raw_evidence(frame, leader, 'wanted_chain_unverified', 'pending')
                self.event('wanted_pending', leader, evidence=str(evidence), detail='原自动链画面60秒未确认')
                raise PendingError('通缉原自动链未确认，保留未决动作，未重复启动')
            if team.member_count > 1 and not member_auto_verified and (
                visible(self, "battle_auto_off.bmp", BATTLE_AUTO_ROI, frame)
                or self._battle_auto_on_visible(frame)
            ):
                self._ensure_team_members_auto(team, leader, spec, 1)
                member_auto_verified = True
                frame = self.capture()
                empty = None  # A tab switch invalidates all earlier observations.
            if empty is None:
                empty = self.main_ready(frame) and wanted_task_list_is_empty(frame)
            if empty and self.verify_identity(leader, frame)[0]:
                empty_stable += 1
                if empty_stable >= 5:
                    pending_if(team.member_count > 1 and not member_auto_verified, "通缉已结束，但未逐一确认队员自动战斗；保留断点")
                    self.commit_action(leader, action, "automatic wanted chain reached a stably empty task list")
                    self._set_team_activity_status(team, leader, spec, "done", "wanted task row disappeared on verified main page")
                    self.event("wanted_task_row_disappeared", leader, team=team.index, stable_frames=empty_stable)
                    return
            else:
                empty_stable = 0
            self.wait_interruptible(3)
        raise PendingError("wanted automatic chain timeout; action remains pending")

    def run_verified_wanted_and_dissolve(self, team: Team, leader: Account) -> None:
        """Compatibility wrapper; dissolution is deferred until all activities finish."""
        self.run_verified_wanted(team, leader)

    def resolve_team_pending(self, team_index: int) -> None:
        """Resolve historical team pending rows after the full verified flow."""
        for scope, module in (
            (f"Team{team_index}", "verified_daily"),
            ("global", f"team{team_index}"),
        ):
            self.state.resolve_pending(scope, module)

    def run_verified_team_daily(self, team: Team) -> None:
        leader, invitees, row_templates, invite_leader_template, three_member_template = self.verified_team_profile(team)
        selected_mode = self.team_battle_targets is not None
        if selected_mode and not any(self.team_battle_targets.values()):
            self.selected_team_commands_done.add(team.index)
            self.event("team_selected_battles_complete", leader, team=team.index, targets=dict(self.team_battle_targets), team_preserved=True, content_clicks=0)
            return
        if not selected_mode and self._team_complete(team.index):
            self.resolve_team_pending(team.index)
            deferred = self._deferred_team_activity_specs()
            if deferred:
                self._finish_team_daily(team, leader, deferred, resolved=True)
            else:
                self.event("team_verified_daily_skip_done", team=team.index, leader=leader.name, member_count=team.member_count)
            return
        team_records = self.state.global_state.get("teams", {})
        previous_team = team_records.get(str(team.index), {}) if isinstance(team_records, dict) else {}
        if isinstance(previous_team, dict) and previous_team.get("status") == "dissolved_after_wanted":
            detail = f"Team{team.index} was dissolved before all team activities were implemented; manual rebuild required"
            self.state.add_pending(f"Team{team.index}", "verified_daily", detail)
            self.event("team_rebuild_required", team=team.index, leader=leader.name, detail=detail)
            return
        required = [*self._TEAM_ROOM_ASSETS, invite_leader_template, *row_templates, *self._team_activity_required_assets()]
        required = list(dict.fromkeys(required))
        try:
            self.ensure_assets(required)
        except PendingError as exc:
            detail = f"Team{team.index} preflight failed before content clicks: {exc}"
            self.state.add_pending(f"Team{team.index}", "verified_daily", detail)
            self.event("team_pending", team=team.index, leader=leader.name, member_count=team.member_count,
                       detail=detail, content_clicks=0)
            return
        self.create_verified_team(team, leader)
        # An active, identified battle must resume before any room interaction.
        self.switch_account(leader)
        leader_frame = self.capture()
        battle = self._team_battle_start_visible(leader_frame)
        activity = None if battle else next((spec for spec in self._enabled_team_activity_specs()
                                             if spec.runner == "generic" and self._team_activity_visible(spec, leader_frame)), None)
        resumed = battle or activity is not None
        if resumed:
            fields = dict(team=team.index, members=list(team.members), member_count=team.member_count)
            if battle:
                self.event("team_battle_membership_resume", leader, **fields, mapping_source="verified_team_battle_page")
            else:
                self.event("team_activity_membership_resume", leader, activity=activity.key, **fields,
                           mapping_source="verified_team_activity_page")
            reconciled = True
        else:
            # A missing bitmap may be enrolled only when every member is proven.
            enrolled = (ASSETS / three_member_template).exists() or self.capture_verified_three_member_template(
                team, leader, invitees, three_member_template)
            reconciled = enrolled and self.reconcile_three_member_team(team, leader, invitees, three_member_template)
        if not reconciled:
            if self.state.action_status(leader.name, f"team{team.index}_create") == "done":
                self._rebuild_team_after_membership_loss(team, leader, invitees)
                self.create_verified_team(team, leader)
            for index, (member, row_template) in enumerate(zip(invitees, row_templates)):
                self.invite_verified_member(team, leader, member, row_template, invite_leader_template, scroll=index > 0)
            if not self.capture_verified_three_member_template(team, leader, invitees, three_member_template):
                raise PendingError(f"Team{team.index} {team.member_label} identities were not verified after invitations")
        if not resumed:
            self.verify_three_member_team(team, leader, three_member_template)
            self.ensure_team_room_type(team, leader)
        active_specs = self._enabled_team_activity_specs()
        if selected_mode:
            active_specs = tuple(
                spec for spec in active_specs
                if spec.key in self.team_battle_targets and self.team_battle_targets[spec.key] > 0
            )
        deferred_specs = self._deferred_team_activity_specs()
        for spec in active_specs:
            try:
                self.ensure_assets(self._team_assets_for_spec(spec))
            except PendingError as exc:
                detail = f"Team{team.index} {spec.label}模板预检失败，队伍保持不解散：{exc}"
                self._set_team_activity_status(team, leader, spec, "pending", detail)
                self.state.add_pending(f"Team{team.index}", spec.key, detail)
                self.event("team_activity_pending_missing_assets", leader, team=team.index, activity=spec.key, detail=detail)
                raise PendingError(detail) from exc
            if spec.runner == "group_instance":
                self.run_verified_group_instance(team, leader, self.team_battle_targets.get(spec.key) if selected_mode else None)
            elif spec.runner == "wanted":
                self.run_verified_wanted(team, leader)
            elif spec.key == "strong_approach" and selected_mode:
                self.run_verified_strong_approach(team, leader, spec, self.team_battle_targets.get(spec.key))
            else:
                self.run_generic_team_activity(team, leader, spec)
            if not selected_mode and not self._team_activity_completion_verified(team, leader, spec):
                raise PendingError(f"Team{team.index} {spec.label}未达到奖励次数为0的完整完成条件")
        if selected_mode:
            self.selected_team_commands_done.add(team.index)
            self.event("team_selected_battles_complete", leader, team=team.index, targets=dict(self.team_battle_targets), team_preserved=True)
            return
        if not deferred_specs:
            self.dissolve_team_after_activities(leader)
            if self.state.action_status(leader.name, "dissolve_team_after_activities") != "done":
                raise PendingError(f"Team{team.index} dissolution was not positively verified")
        self._finish_team_daily(team, leader, deferred_specs)

    def _finish_team_daily(self, team, leader, deferred, *, resolved=False):
        """Publish one consistent activity ledger, retaining any deferred team."""
        summary = dict(team=team.index, leader=leader.name, member_count=team.member_count)
        status = ({"status": "deferred_activities", "deferred": [spec.key for spec in deferred]}
                  if deferred else {"status": "dissolved_after_activities"})
        self.state.global_state.setdefault("teams", {})[str(team.index)] = {
            "members": list(team.members), "member_count": team.member_count, "leader": leader.name,
            **status, "updated_at": now_iso(),
            "activities": {spec.key: dict(status=self._team_activity_status(team, leader, spec), updated_at=now_iso())
                           for spec in TEAM_ACTIVITY_SPECS},
        }
        self.state.save_global()
        if not resolved:
            self.resolve_team_pending(team.index)
        if deferred:
            self.event("team_verified_daily_deferred", **summary, deferred=status["deferred"].copy(), team_preserved=True)
        else:
            self.event("team_verified_daily_complete", **summary)

    def run_team_selection(self, team_index: int) -> None:
        team = next((item for item in self.teams if item.index == team_index), None)
        if team is None:
            raise ValueError(f"unknown team index: {team_index}")
        self.run_verified_team_daily(team)

    def run_team(self) -> None:
        for team in self.teams:
            if self.check_pause_boundary():
                raise PendingError("team stage paused before completion")
            self.run_team_selection(team.index)
        unfinished = [f"Team{team.index}" for team in self.teams if not self._team_complete(team.index)]
        self._finish_stage("team", "full", unfinished, "team stage unresolved: ")

    def current_market_cycle(self) -> str:
        now = datetime.now().strftime("%H:%M")
        current = "PRE08"
        for value in parse_csv(self.config.get("MarketRefreshTimes", "08:00,11:00,14:00,17:00,20:00,23:00")):
            if now >= value:
                current = value.replace(":", "")
        return current

    def market_offer_key(self, cycle: str, slot: int) -> str:
        return f"market_{date.today():%Y%m%d}_{cycle}_slot{slot}"

    def market_slot_rois(self) -> tuple[tuple[int, int, int, int], ...]:
        # Coordinates are relative to the trusted 1920x1032 client geometry.
        return (
            (621, 369, 886, 544),
            (871, 369, 1136, 544),
            (1121, 369, 1391, 544),
            (621, 539, 886, 714),
            (871, 539, 1136, 714),
            (1121, 539, 1391, 714),
        )

    def market_balance(self, frame: Image.Image, coupon: bool) -> int:
        # Leave room for five coupon digits and three ingot digits after the icons.
        roi = (220, 154, 300, 184) if coupon else (301, 154, 380, 184)
        return read_template_digits(frame, self.templates, ASSETS, "market_balance_digit_", roi, threshold=0.65, min_digits=1, max_digits=8)

    def market_price(self, frame: Image.Image, slot: tuple[int, int, int, int]) -> int:
        _x1, _y1, x2, _y2 = slot
        # Anchor to the coupon icon so a shifted card cannot include the ingot price.
        ok, _score, icon_x, icon_y = self.template("market_coupon_icon.bmp", slot, frame)
        require_observation(ok, "coupon icon disappeared before price read")
        roi = (icon_x + 25, icon_y - 2, min(x2, icon_x + 63), icon_y + 25)
        return read_template_digits(frame, self.templates, ASSETS, "market_price_digit_", roi, threshold=0.65, min_digits=1, max_digits=5)

    def market_purchase_prerequisites(self) -> None:
        self.ensure_assets(
            [
                "market_sold_out.bmp",
                "market_purchase_confirm_coupon.bmp",
                "market_stamina_potion.bmp",
                "market_coupon_icon.bmp",
                "market_buy_button.bmp",
                *[f"market_price_digit_{digit}.bmp" for digit in range(10)],
                *[f"market_balance_digit_{digit}.bmp" for digit in range(10)],
            ]
        )
        pending_if(self.market_currency != "coupon_only", "market purchase policy must remain coupon_only")
        if not self.allow_purchase or not self.market_direct_buy_verified:
            raise PendingError("market purchase is not enabled by a verified configuration")

    def find_exchange_store_notification(self, frame: Image.Image) -> dict[str, object] | None:
        """Locate the separate organization exchange-store notice.

        This is deliberately not used by the coupon-only black-market flow:
        the live ``兑换商店新进货了哦`` card opens an organization-points shop,
        not the black-market coupon modal.  It remains available as a
        diagnostic classifier so the two products cannot be conflated.
        """
        self.ensure_assets(["market_entry_icon_current.bmp", "market_entry_view_current.bmp"])
        icon_roi = MARKET_NOTICE_ROI
        icon_candidates = (
            ("market_entry_icon_current.bmp", 0.88),
        )
        for icon_name, icon_threshold in icon_candidates:
            icon_ok, icon_score, icon_x, icon_y = self.template(icon_name, icon_roi, frame, threshold=icon_threshold)
            if not icon_ok:
                continue
            # The button is immediately below the icon.  Search a generous
            # but still in-card ROI to allow the transient card's small slide.
            button_roi = (
                max(MARKET_NOTICE_ROI[0], icon_x - 35),
                max(MARKET_NOTICE_ROI[1], icon_y + 90),
                min(MARKET_NOTICE_ROI[2], icon_x + 180),
                min(MARKET_NOTICE_ROI[3], icon_y + 165),
            )
            button_ok, button_score, button_x, button_y = self.template(
                "market_entry_view_current.bmp",
                button_roi,
                frame,
                threshold=0.88,
            )
            if not button_ok:
                # The old View asset is a safe compatibility fallback for a
                # live animation frame; the icon-to-button geometry remains
                # the independent positive gate.
                button_ok, button_score, button_x, button_y = self.template(
                    "market_entry_view.bmp",
                    button_roi,
                    frame,
                    threshold=0.70,
                )
                button_name = "market_entry_view.bmp"
            else:
                button_name = "market_entry_view_current.bmp"
            if not button_ok:
                continue
            if not (
                abs(button_x - (icon_x + 8)) <= 55
                and 90 <= button_y - icon_y <= 145
            ):
                continue
            return {
                "anchor": icon_name,
                "anchor_score": icon_score,
                "anchor_x": icon_x,
                "anchor_y": icon_y,
                "view": button_name,
                "view_score": button_score,
                "view_x": button_x,
                "view_y": button_y,
            }
        return None

    def find_exchange_store_dialog_view(self, frame: Image.Image) -> dict[str, object] | None:
        """Find the first, reversible ``让我看看你的商品`` dialog option.

        On the current client the notification View control opens the NPC
        conversation before the market modal.  Require both the dialog's own
        close control and the first option text in their expected relationship
        before clicking; the second ``以后再说`` option is deliberately not
        enrolled and can never be selected by this path.
        """
        self.ensure_assets(["market_dialog_close_current.bmp", "market_dialog_view_option_current.bmp"])
        close_ok, close_score, close_x, close_y = self.template(
            "market_dialog_close_current.bmp",
            (1100, 350, 1250, 500),
            frame,
            threshold=0.88,
        )
        if not close_ok:
            return None
        option_ok, option_score, option_x, option_y = self.template(
            "market_dialog_view_option_current.bmp",
            (700, 500, 1150, 680),
            frame,
            threshold=0.88,
        )
        if not option_ok:
            return None
        if not (
            close_x - 500 <= option_x <= close_x - 200
            and close_y + 100 <= option_y <= close_y + 210
        ):
            return None
        return {
            "close": "market_dialog_close_current.bmp",
            "close_score": close_score,
            "close_x": close_x,
            "close_y": close_y,
            "option": "market_dialog_view_option_current.bmp",
            "option_score": option_score,
            "option_x": option_x,
            "option_y": option_y,
        }

    def advance_exchange_store_dialog(self, account: Account) -> None:
        """Advance the exchange-store conversation only when explicitly probed."""
        for _ in range(40):
            current = self.capture()
            if visible(self, "market_anchor.bmp", (651, 69, 1251, 319), current):
                return
            dialog = self.find_exchange_store_dialog_view(current)
            if dialog is not None:
                self.event(
                    "market_dialog_match",
                    account,
                    close=dialog["close"],
                    close_score=dialog["close_score"],
                    option=dialog["option"],
                    option_score=dialog["option_score"],
                    option_x=dialog["option_x"],
                    option_y=dialog["option_y"],
                )
                self.click_point(
                    account,
                    int(dialog["option_x"]) + 84,
                    int(dialog["option_y"]) + 14,
                    "black_market_dialog_view",
                    [str(dialog["close"]), str(dialog["option"])],
                    anchor_threshold=0.88,
                )
                return
            self.wait_interruptible(0.2)

    def record_market_offer(
        self,
        account: Account,
        cycle: str,
        slot_index: int,
        status: str,
        frame: Image.Image,
        **fields: object,
    ) -> Path:
        """Write a structured quote ledger row and its visual evidence."""
        key = self.market_offer_key(cycle, slot_index)
        evidence = self.save_evidence(frame, account, f"market_{cycle}_slot{slot_index}_quote", "quote")
        record: dict[str, object] = {
            "date": date.today().isoformat(),
            "cycle": cycle,
            "slot": slot_index,
            "item": "unknown",
            "currency": "unknown",
            "price": None,
            "coupon_before": None,
            "coupon_after": None,
            "ingot_before": None,
            "ingot_after": None,
            "status": status,
            "evidence": str(evidence),
        }
        record.update(fields)
        self.state.set_market_offer(account.name, key, record)
        return evidence

    def market_preconfirm_is_uncharged(
        self,
        frame: Image.Image,
        slot: tuple[int, int, int, int],
        quote: dict[str, object],
    ) -> tuple[bool, str]:
        """Retry only a missing dialog on the same card with an unchanged quote and balances."""
        confirm_roi = (800, 540, 950, 620)
        if self.template("market_purchase_confirm_coupon.bmp", confirm_roi, frame, threshold=0.60)[0]:
            return False, "purchase confirmation is visible but was not positively settled"
        if not self.template("market_anchor.bmp", (651, 69, 1251, 319), frame, threshold=0.90)[0]:
            return False, "black-market page is no longer visible"
        x1, y1, x2, _y2 = slot
        if not self.template("market_stamina_potion.bmp", (x1, y1, x2, y1 + 85), frame, threshold=0.90)[0]:
            return False, "the quoted stamina potion card is no longer visible"
        if not self.template("market_buy_button.bmp", slot, frame, threshold=0.65)[0]:
            return False, "the quoted purchase button is no longer visible"
        try:
            expected_price, expected_coupon, expected_ingot = (
                _market_number(quote[k]) for k in ("price", "coupon_before", "ingot_before"))
            current_price = self.market_price(frame, slot)
            current_coupon = self.market_balance(frame, True)
            current_ingot = self.market_balance(frame, False)
        except (KeyError, TypeError, ValueError, PendingError) as exc:
            return False, f"market quote could not be re-read: {exc}"
        if current_price != expected_price:
            return False, f"market price changed from {expected_price} to {current_price}"
        if current_coupon != expected_coupon or current_ingot != expected_ingot:
            return False, "coupon or ingot balance changed after the click"
        return True, "confirmation dialog absent and coupon/ingot balances unchanged"

    def process_market_slot(self, account: Account, cycle: str, slot_index: int, slot: tuple[int, int, int, int], frame: Image.Image) -> None:
        action = self.market_offer_key(cycle, slot_index)
        status = self.state.action_status(account.name, action)
        x1, y1, x2, y2 = slot
        pending_record = self.state.action_record(account.name, action) if status == "pending" else {}
        pending_detail = str(pending_record.get("detail", ""))
        known_no_click_pending = pending_detail.startswith("coupon insufficient for ")
        if known_no_click_pending:
            match = re.fullmatch(rf"coupon insufficient for {re.escape(action)}: "
                                 r"price=([1-9][0-9]{0,4}) coupon=(0|[1-9][0-9]{0,7})", pending_detail)
            known_no_click_pending = match is not None and int(match[1]) > int(match[2])
        pending_if(pending_record.get('checkpoint_conflict'), f"market offer {action} has conflicting receipts")
        offer = {"cycle": cycle, "slot": slot_index, "item": "体力药水（小）", "price": None, "currency": "coupon"}
        try:
            pending_quote = json.loads(pending_detail) if pending_detail.startswith("{") else None
        except json.JSONDecodeError:
            pending_quote = None
        if not isinstance(pending_quote, dict) or pending_quote.get("phase") != "awaiting_confirm":
            pending_quote = None

        def record(outcome, image, item="体力药水（小）", currency="coupon", **fields):
            return self.record_market_offer(account, cycle, slot_index, outcome, image,
                                            item=item, currency=currency, **fields)

        # A changed card cannot resolve an unknown charge. Only a recorded
        # pre-confirmation with unchanged balances can resume below.
        if status == "pending" and pending_quote is None and not known_no_click_pending:
            if visible(self, "market_sold_out.bmp", slot, frame):
                record("pending_unknown_sold_out", frame)
            elif not visible(self, "market_stamina_potion.bmp", (x1, y1, x2, y1 + 85), frame):
                record("pending_unknown_offer_missing", frame)
            raise PendingError(f"market offer {action} has unknown prior outcome; refusing duplicate")
        dialog_retry_count = 0
        if pending_quote is not None:
            self.market_purchase_prerequisites()
            if any(k in pending_quote and (type(pending_quote[k]) is not type(v) or pending_quote[k] != v)
                   for k, v in offer.items() if v is not None):
                raise PendingError(f"market offer {action} does not match the pending quote")
            try:
                dialog_retry_count = _market_number(pending_quote.get("dialog_retry_count", 0))
            except (TypeError, ValueError):
                raise PendingError(f"market offer {action} has an invalid confirmation retry ledger")
            pending_if(dialog_retry_count >= 2, f"market offer {action} confirmation did not appear after bounded retries; manual review required")
            unchanged, reason = self.market_preconfirm_is_uncharged(frame, slot, pending_quote)
            require_observation(unchanged, f"market offer {action} confirmation outcome unknown; {reason}")
            self.event("market_buy_confirmation_retry", account, cycle=cycle, slot=slot_index,
                       retry=dialog_retry_count + 1)
        if status == "done":
            self.event("market_offer_skip_done", account, cycle=cycle, slot=slot_index)
            return

        def skip(detail, outcome, item, event, currency="unknown"):
            self.state.set_action(account.name, action, "done", detail)
            record(outcome, frame, item, currency)
            self.event(event, account, cycle=cycle, slot=slot_index)

        if visible(self, "market_sold_out.bmp", slot, frame):
            return skip("sold_out_before_purchase", "sold_out", "unknown", "market_offer_sold_out")
        if not visible(self, "market_stamina_potion.bmp", (x1, y1, x2, y1 + 85), frame):
            return skip("no_stamina_potion_offer", "skipped_no_stamina_potion", "not_stamina_potion", "market_offer_skip_no_item")
        self.market_purchase_prerequisites()
        if known_no_click_pending:
            self.event("market_offer_recheck_known_insufficient", account, cycle=cycle, slot=slot_index)
        if not visible(self, "market_coupon_icon.bmp", (x1, y1, x2, y2), frame):
            return skip("skipped_stamina_potion_without_coupon_price", "skipped_non_coupon",
                        offer["item"], "market_offer_skip_non_coupon", "non_coupon")
        price = self.market_price(frame, slot)
        limit = getattr(self, 'market_max_price', 'none')
        if limit != 'none' and price > int(limit):
            raise PendingError(f"market price {price} exceeds MarketMaxPrice={limit}")
        coupon_before = self.market_balance(frame, True)
        ingot_before = self.market_balance(frame, False)
        quote = dict(price=price, coupon_before=coupon_before, ingot_before=ingot_before)
        if coupon_before < price:
            detail = f"coupon insufficient for {action}: price={price} coupon={coupon_before}"
            self.state.set_action(account.name, action, "pending", detail)
            record("pending_insufficient_coupon", frame, **quote)
            self.event("market_offer_skip_insufficient_coupon", account, cycle=cycle, slot=slot_index,
                       price=price, coupon=coupon_before)
            raise PendingError(detail)
        quote_evidence = record("pending", frame, **quote)
        offer["price"] = price
        awaiting = {"phase": "awaiting_confirm", **offer, **quote}

        def persist(ledger):
            detail = json.dumps({**ledger, "dialog_retry_count": dialog_retry_count}, ensure_ascii=False)
            self.state.set_action(account.name, action, "pending", detail)

        persist(awaiting)
        # The dimmed button pulses. Only a verified coupon-only delta settles the action.
        confirm_threshold = 0.78
        remaining_attempts = 2 - dialog_retry_count
        for attempt_index in range(remaining_attempts):
            require_click(self, account, "market_buy_button.bmp", (x1, y1 + 65, x2, y2), 52, 15,
                          action, ["market_anchor.bmp", "market_stamina_potion.bmp"],
                          irreversible=False,
                          missing=f"market buy button missing in slot {slot_index}")
            if self.wait_template("market_purchase_confirm_coupon.bmp", (551, 319, 1301, 869), 5, threshold=confirm_threshold):
                break
            current = self.capture()
            unchanged, reason = self.market_preconfirm_is_uncharged(current, slot, quote)
            if not unchanged:
                self.event("market_buy_confirmation_missing", account, cycle=cycle, slot=slot_index, detail=reason)
                raise PendingError(f"coupon purchase confirmation outcome unknown; {reason}")
            dialog_retry_count += 1
            persist(awaiting)
            record("pending_confirmation_missing", current, **quote, dialog_retry_count=dialog_retry_count)
            self.event("market_buy_confirmation_missing", account, cycle=cycle, slot=slot_index, retry=dialog_retry_count, detail="已确认余额未变化，允许有限重试")
            if attempt_index + 1 < remaining_attempts:
                self.wait_interruptible(0.4)
        else:
            raise PendingError("coupon purchase confirmation did not appear; balance unchanged and bounded retries exhausted")
        persist({"phase": "awaiting_settlement", **offer, **quote})
        require_click(self, account, "market_purchase_confirm_coupon.bmp", (551, 319, 1301, 869), 50, 16,
                      f"{action}_confirm", ["market_purchase_confirm_coupon.bmp"],
                      threshold=confirm_threshold,
                      missing="coupon purchase confirmation disappeared")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.check_stop()
            current = self.capture()
            if visible(self, "market_sold_out.bmp", slot, current):
                coupon_after = self.market_balance(current, True)
                ingot_after = self.market_balance(current, False)
                if coupon_after == coupon_before - price and ingot_after == ingot_before:
                    after_evidence = self.save_evidence(current, account, f"market_{cycle}_slot{slot_index}_purchased", "after")
                    balances = dict(coupon_before=coupon_before, coupon_after=coupon_after,
                                    ingot_before=ingot_before, ingot_after=ingot_after)
                    self.state.set_market_offer(account.name, action, {
                        "date": date.today().isoformat(), **offer, **balances,
                        "status": "purchased", "evidence": str(after_evidence), "quote_evidence": str(quote_evidence),
                    })
                    receipt = {**offer, **balances, "result": "purchased", "evidence": str(after_evidence)}
                    self.state.set_action(account.name, action, "done", json.dumps(receipt, ensure_ascii=False))
                    self.event("market_offer_purchased", account, cycle=cycle, slot=slot_index, price=price, **balances)
                    return
                raise PendingError("market purchase result appeared but coupon/ingot delta was not verified")
            self.wait_interruptible(0.3)
        raise PendingError("market purchase result not verified; pending preserved")

    def run_market_read_only(self, account: Account, purchase: bool = False, cycle: str | None = None) -> None:
        # Long-lived all-day recovery can intentionally process an earlier
        # refresh after the wall clock has advanced.  Keep the selected cycle
        # explicit so quote/action keys and settlement checks cannot drift to
        # the later current clock batch.
        cycle = cycle or self.current_market_cycle()
        module = f"market_{cycle}"
        pending_if(cycle == "PRE08", "no active market refresh batch before 08:00")
        if self.state.module_status(account.name, module) == "done":
            # A read-only probe is useful evidence but must never suppress a
            # later verified purchase in the same refresh batch.  Only a
            # completed coupon-only settlement is idempotently skippable.
            detail = str(self.state.accounts[account.name].get("modules", {}).get(module, {}).get("detail", ""))
            if not purchase or detail == "coupon-only offers settled":
                return
        self.switch_account(account)
        self.prepare_main(account)
        frame = self.capture()
        if not visible(self, "market_anchor.bmp", (651, 69, 1251, 319), frame):
            # If the player is already in South Konoha and the transient
            # notification has expired, the independently enrolled NPC label
            # is sufficient to open the market without another map round-trip.
            self.ensure_assets(["market_npc_label.bmp"])
            # The NPC can render over the right edge of the South Konoha map
            # (including beside the minimap).  Keep the search inside the game
            # viewport but include that edge; the exact label plus the later
            # market-anchor wait are the two positive gates.
            # Keep the fallback NPC search away from the lower-right
            # notification card, whose ``黑市商人`` title can otherwise look
            # like the map NPC label and redirect the click into the card.
            npc_roi = MARKET_NPC_ROI
            npc_ok, _npc_score, npc_x, npc_y = self.template("market_npc_label.bmp", npc_roi, frame, threshold=0.60)
            if npc_ok:
                # The label sits above the NPC's clickable hitbox.  The
                # historical fallback used a point roughly (28,55) below the
                # label; a lower (40,75) point is often occupied by another
                # player and silently leaves the page unchanged.
                timeout = "black-market page timeout after NPC entry"
            elif not self.template("leaf_map_south.bmp", (851, 519, 1101, 819), frame)[0]:
                require_click(self, account, "world_map_button.bmp", (1769, 69, 1839, 169), 7, 7, "market_world_map", ["anchor_top_menu.bmp"],
                              missing="world-map button missing before black-market check")
                require_observation(self.wait_template("world_map_training_field.bmp", (751, 719, 1051, 1031), 8), "world map timeout")
                require_click(self, account, "world_map_leaf_village.bmp", (601, 669, 851, 919), 28, 13, "market_leaf_village", ["world_map_training_field.bmp"],
                              missing="leaf-village map entry missing")
                require_observation(self.wait_template("leaf_map_south.bmp", (851, 519, 1101, 819), 8), "leaf-village submap timeout")
            if not npc_ok:
                timeout = "black-market page timeout"
                require_click(self, account, "leaf_map_south.bmp", (851, 519, 1101, 819), 14, 37, "market_leaf_village_south", ["leaf_map_south.bmp"],
                              missing="leaf-village south entry missing")
                require_observation(self.wait_until_main(90), "south Konoha load timeout")
                frame = self.capture()
                entry_ok, _score, card_x, card_y = self.template("market_entry.bmp", VIEW, frame)
                if entry_ok:
                    view_ok, _view_score, view_x, view_y = self.template("market_entry_view.bmp", (card_x + 55, card_y + 110, card_x + 155, card_y + 160), frame)
                    if not view_ok:
                        raise SafetyError("black-market card found but its View button was not verified in-card")
                    self.click_point(account, view_x + 36, view_y + 14, "black_market_entry_view", ["market_entry.bmp"])
                else:
                    # The notification is transient.  When it has already
                    # been dismissed, wait for the independently enrolled NPC
                    # label, then click only after the exact label is present.
                    self.wait_template("market_npc_label.bmp", npc_roi, 8, threshold=0.60)
                    frame = self.capture()
                    npc_ok, _npc_score, npc_x, npc_y = self.template("market_npc_label.bmp", npc_roi, frame, threshold=0.60)
                    if not npc_ok:
                        raise PendingError("black-market notification and NPC entry are both unavailable")
            if npc_ok:
                self.click_point(account, npc_x + 28, npc_y + 55, "black_market_npc_entry", ["market_npc_label.bmp"], anchor_threshold=0.60)
            require_observation(self.wait_template("market_anchor.bmp", (651, 69, 1251, 319), 90), timeout)
            frame = self.capture()
        if purchase:
            # Fail closed before iterating slots. Without this early preflight
            # a refreshed page containing no potion could be incorrectly
            # recorded as a completed purchase cycle while safety templates
            # were still missing.
            self.market_purchase_prerequisites()
        # Keep a lossless copy of the settled modal before any slot processing
        # or close click. JPEG evidence remains useful for the audit trail, but
        # PNG is required when enrolling small price/balance glyph templates.
        raw_evidence = self.save_raw_evidence(frame, account, f"market_{cycle}", "raw")
        matches = {}
        for name in ("market_entry.bmp", "market_entry_view.bmp", "market_anchor.bmp", "market_stamina_potion_any.bmp", "market_coupon_icon.bmp"):
            ok, score, x, y = self.template(name, VIEW, frame)
            matches[name] = {"ok": ok, "score": score, "x": x, "y": y}
        if purchase:
            for slot_index, slot in enumerate(self.market_slot_rois(), 1):
                self.process_market_slot(account, cycle, slot_index, slot, frame)
                frame = self.capture()
        evidence = self.save_evidence(frame, account, f"market_{cycle}", "purchase" if purchase else "readonly")
        if visible(self, "market_anchor.bmp", (651, 69, 1251, 319), frame):
            require_click(self, account, "market_close.bmp", (1301, 219, 1919, 369), 15, 15, "market_close_readonly", ["market_anchor.bmp"],
                          missing="black-market close control missing")
            require_observation(self.wait_until_main(8), "black-market page did not close")
        self.state.set_module(account.name, module, "done", "coupon-only offers settled" if purchase else "read-only initial screen")
        self.event("market_purchase_cycle_done" if purchase else "market_read_only", account, cycle=cycle, matches=matches, evidence=str(evidence), raw_evidence=str(raw_evidence), purchase_clicks=self.content_click_count if purchase else 0)

    def market_cycle_settled(self, account: Account, cycle: str) -> bool:
        """Require a settled module and no unresolved slot action for a cycle."""
        module = f"market_{cycle}"
        if self.state.module_status(account.name, module) != "done":
            return False
        accounts = getattr(self.state, "accounts", None)
        ledger = accounts.get(account.name, {}) if isinstance(accounts, dict) else {}
        detail = str(ledger.get("modules", {}).get(module, {}).get("detail", ""))
        if detail and detail != "coupon-only offers settled":
            return False
        prefix = f"market_{date.today():%Y%m%d}_{cycle}_slot"
        actions = ledger.get("actions", {}) if isinstance(ledger, dict) else {}
        return not any(str(key).startswith(prefix) and isinstance(row, dict) and str(row.get("status", "")) == "pending"
                       for key, row in actions.items())

    def managed_active_score(self, frame: Image.Image | None = None) -> float:
        """Return an edge-only score for the fixed ``托管中`` toolbar badge.

        A grayscale NCC against ``managed_active.bmp`` is overly dependent on
        the map pixels behind the badge.  The badge glyphs themselves are
        stable, so compare their edge masks in a small fixed search window.
        """
        path = ASSETS / "managed_active.bmp"
        if not path.exists():
            return 0.0
        frame = frame or self.capture()
        # Re-read both inputs. A single entry can also be reused across captures
        # when the pixels used by the 9 × 7 edge search are identical.
        raw = path.read_bytes()
        previous, reference, pixels, score = vars(self).get("_managed_badge", (None,) * 4)
        if raw != previous:
            with Image.open(BytesIO(raw)) as source:
                reference = source.convert("L")
            pixels = None
        region = frame.crop((891, 142, 899 + reference.width, 148 + reference.height)).convert("L")
        current = region.tobytes()
        if current != pixels:
            score = best_edge_f1(reference, region)
            self._managed_badge = raw, reference, current, score
        return score

    def run_managed_gate(self, account: Account) -> None:
        from hyol_managed import (CARD_ACTION, first_card_prompt_visible,
                                  confirm_first_card, reconcile_card_confirmation,
                                  stopped_panel_visible, active_observation)
        from hyol_network_retry import run as retry_network
        self.switch_account(account)
        if not (ASSETS / "managed_active.bmp").exists() or not (ASSETS / "managed_exit.bmp").exists():
            raise PendingError("managed_active.bmp and managed_exit.bmp are required")
        # The text is fixed in the top toolbar, but its map background changes
        # between accounts.  Match glyph edges (not the yellow map texture)
        # and retain the bitmap as an existence/safety asset requirement.
        stable_samples = 0
        for sample in range(10):
            if sample:
                self.wait_interruptible(0.3)
            frame = self.capture()
            if active_observation(self, frame)['active']:
                stable_samples += 1
        if stable_samples == 10:
            actions = self.state.accounts[account.name].get('actions', {})
            if Scheduler._pending_actions(actions, 'start_managed_network_'):
                retry_network(self, account, 'start_managed', '开始托管',
                              lambda: True, lambda: False, lambda _label: False)
            elif self.state.action_status(account.name, "start_managed") != "done":
                self.commit_action(account, "start_managed", "managed active was positively reconciled across ten consecutive samples")
        else:
            pending_if(stable_samples, "managed active recognition was not stable for ten consecutive samples; no start click made")
            require_observation(self.config.get("ManagedSafetyVerified", "0") == "1",
                                "managed state not active and ManagedSafetyVerified is not enabled; no managed click made")
            self.reconcile_survival_finished_speed_controls(account)
            unresolved = [key for key, value in self.state.accounts[account.name].get('actions', {}).items()
                          if isinstance(value, dict) and value.get('status') == 'pending'
                          and key not in ('start_managed', CARD_ACTION)
                          and not key.startswith('start_managed_network_')]
            if unresolved:
                raise PendingError('原操作结果尚未核实，不能开始托管：'+', '.join(unresolved))
            self.ensure_assets(["managed_mode_button.bmp", "managed_start_button.bmp"])
            if not first_card_prompt_visible(self, frame):
                if not stopped_panel_visible(self,frame):
                    self.prepare_main(account)
                    self.open_managed_panel_with_retry(account)
                from hyol_managed import preserve_existing_options
                preserve_existing_options(self, account)
            hits = 0
            def active_verified():
                nonlocal hits
                current = self.capture()
                if first_card_prompt_visible(self, current):
                    confirm_first_card(self, account, current)
                    hits = 0
                    return False
                hits = hits + 1 if active_observation(self,current)['active'] else 0
                return hits >= 10
            def start_ready():
                current = self.capture()
                return (not first_card_prompt_visible(self, current)
                        and not active_observation(self,current)['active']
                        and stopped_panel_visible(self, current))
            retry_network(self, account, 'start_managed', '开始托管', active_verified,
                          start_ready,
                          lambda label: self.click_template(account, 'managed_start_button.bmp', (651,619,1051,919),
                              50,12,label,['managed_start_button.bmp'],irreversible=True,
                              frame_predicate=lambda fresh: (not first_card_prompt_visible(self, fresh)
                                                             and stopped_panel_visible(self, fresh))))
        reconcile_card_confirmation(self, account)
        self.state.set_module(account.name, 'managed', 'done')

    def open_managed_panel_with_retry(self, account: Account) -> None:
        from hyol_network_retry import run as retry_network
        retry_network(self, account, 'managed_panel', '打开托管面板',
                      lambda: visible(self, 'managed_start_button.bmp', (651,619,1051,919)),
                      lambda: self.main_ready() and visible(self, 'managed_mode_button.bmp', (351,109,561,239)),
                      lambda label: self.click_template(account, 'managed_mode_button.bmp', (351,109,561,239),
                                                        12,11,label,['anchor_top_menu.bmp']))

    def exit_managed_for_market(self, account: Account) -> None:
        """Leave managed mode only through its verified exit control."""
        self.ensure_assets(["managed_active.bmp", "managed_exit.bmp"])
        self.switch_account(account)
        frame = self.capture()
        from hyol_managed import exit_visible_status
        if exit_visible_status(self, account, frame):
            return
        active = self.managed_active_score(frame) >= 0.70
        panel_roi = (750,190,1170,290)
        close_roi = (1320,230,1450,330)
        panel = (visible(self, 'managed_settings_title_current.bmp', panel_roi, frame, threshold=.98)
                 and visible(self, 'managed_settings_close_current.bmp', close_roi, frame, threshold=.98))
        if not active and not panel:
            return
        record = self.state.accounts[account.name].setdefault('managed_exit', {})
        record.update(status='pending', started_at=record.get('started_at', now_iso()))
        self.state.save_account(account.name)
        # ``退出托管`` is only rendered inside the托管 settings panel.  Open
        # that panel through its stable toolbar icon before looking for the
        # destructive exit control; searching the full page can otherwise
        # produce a false negative and leave the caller stuck in managed mode.
        self.ensure_assets(["managed_mode_button.bmp"])
        if not panel:
            require_click(self, account, "managed_mode_button.bmp", (351, 109, 561, 239), 12, 11,
                          "managed_panel_for_exit", ["anchor_top_menu.bmp"], missing="managed toolbar missing while exiting managed mode")
        exit_roi = (651, 619, 1251, 919)
        if active and not self.wait_template("managed_exit.bmp", exit_roi, 6):
            raise PendingError("managed exit control did not appear")
        if active and record.get('phase') != 'exit_requested':
            record.update(phase='exit_requested', requested_at=now_iso())
            self.state.save_account(account.name)
            require_click(self, account, "managed_exit.bmp", exit_roi, 20, 12,
                          "exit_managed_for_market", ["anchor_top_menu.bmp"], missing="managed exit control missing")
        # The current client leaves settings open after stopping. A restart
        # observes the original exit; it never repeats an unknown exit click.
        stopped = 0
        deadline = time.monotonic() + 12
        from hyol_managed import stopped_panel_visible
        while time.monotonic() < deadline:
            frame = self.capture()
            known = stopped_panel_visible(self, frame) or (
                self.main_ready(frame) and self.verify_identity(account, frame)[0])
            stopped = stopped + 1 if known and self.managed_active_score(frame) < .70 else 0
            if stopped == 3:
                break
            self.wait_interruptible(.35)
        pending_if(stopped != 3, '退出托管尚未三帧确认，保留原退出动作')
        record.update(phase='stopped_verified')
        self.state.save_account(account.name)
        frame = self.capture()
        if visible(self, 'managed_settings_title_current.bmp', panel_roi, frame, threshold=.98):
            require_click(self, account, 'managed_settings_close_current.bmp', close_roi, 18, 18,
                          'managed_exit_close_settings', ['managed_settings_title_current.bmp'], threshold=.98,
                          anchor_threshold=.98, missing='停止托管后设置页X未确认')
            require_observation(self.wait_absent('managed_settings_title_current.bmp', panel_roi, 5, threshold=.98),
                                '停止托管后设置页尚未关闭，不重复退出')
        require_observation(self.wait_until_main(12), "managed mode did not close through verified exit")
        record.update(status='done', phase='main_verified', finished_at=now_iso())
        self.state.save_account(account.name)
        self.event("managed_exited_for_market", account)

    def _run_full_order(self, include_recognize: bool = True) -> None:
        """Run each stage only after its predecessor is settled, for CLI and panel."""
        def start(name):
            pending_if(self.check_pause_boundary(), f"full flow paused before {name}")

        if include_recognize and not self.state.global_state.get("recognize_completed_at"):
            self.recognize_two_passes()
        start("market")
        cycle = self.current_market_cycle()
        if cycle == "PRE08":
            self.event("market_wait", cycle=cycle, reason="full_flow_before_first_refresh")
            raise PendingError("full flow market batch is not open before 08:00")
        # Pin the settled batch even when combat runs into the next refresh.
        self._full_market_cycle = cycle
        self.run_market_all()
        require_observation(self.command_is_complete(SchedulerCommand("market")),
                            "full flow halted after unresolved market module")
        start("managed warm-up")
        self.run_managed_then_main()
        require_observation(self._accounts_module_complete("managed"), "full flow halted after unresolved managed module")
        start("mail")
        self.run_accounts_module("mail", self.module_mail)
        require_observation(self._accounts_module_complete("mail"), "full flow halted after unresolved mail module")
        start("welfare")
        self.run_accounts_module("welfare", self.module_welfare)
        require_observation(self._accounts_module_complete("welfare"), "full flow halted after unresolved welfare module")
        for team_index in (1, 2):
            start(f"Team{team_index}")
            self.run_team_selection(team_index)
            require_observation(self._team_complete(team_index), f"full flow halted after unresolved Team{team_index}")
        start("arena")
        self.run_combat_interleaved("arena")
        require_observation(self._accounts_module_complete("arena"), "full flow halted after unresolved arena module")
        start("survival")
        self.run_combat_interleaved("survival")
        require_observation(self._accounts_module_complete("survival"), "full flow halted after unresolved survival module")

    def run_full(self) -> None:
        """Run the same full-flow order for CLI ``full`` and ``auto`` stages."""
        self._run_full_order(include_recognize=True)
        if not self.command_is_complete(SchedulerCommand("full")):
            detail = "full stage target scope is not complete"
            self.state.add_pending("global", "full", detail)
            raise PendingError(detail)
        self.state.global_state["stage"] = "all_day"
        self.state.save_global()
        self.state.resolve_pending("global", "full")
        self.event("stage_complete", stage="full")

    def run_all_day_once(self) -> bool:
        require_observation(self.allow_purchase and self.market_direct_buy_verified,
                            "all-day requires verified coupon-only market purchase configuration")
        latest_cycle = self.current_market_cycle()
        if latest_cycle == "PRE08":
            self.event("all_day_wait", cycle=latest_cycle, reason="before_first_refresh")
            return False
        cycle_state = self.state.global_state.setdefault("all_day_cycles", {})
        config = getattr(self, "config", {})

        def finished(batch):
            row = cycle_state.get(batch)
            return isinstance(row, dict) and row.get("status") == "done"

        # If an account was pending during an earlier refresh, catch it up
        # before touching a later batch.  This prevents a slow recovery around
        # 08:00 from silently skipping that batch once the clock reaches 11:00.
        for value in parse_csv(config.get("MarketRefreshTimes", "08:00,11:00,14:00,17:00,20:00,23:00")):
            cycle = value.replace(":", "")
            if cycle == latest_cycle or not finished(cycle):
                break
        else:
            cycle = latest_cycle
        self._all_day_cycle = cycle
        module = f"all_day_{cycle}"
        if cycle != latest_cycle:
            self.event("all_day_catch_up", cycle=cycle, latest_cycle=latest_cycle)
        if finished(cycle):
            complete = cycle == "2300"
            self.event("all_day_cycle_skip_done", cycle=cycle, settled=True)
            self.state.resolve_pending("global", module)
            if complete and not self.state.global_state.get("all_day_completed_at"):
                self.state.global_state["all_day_completed_at"] = now_iso()
                self.state.save_global()
            return complete
        account_failures = 0
        account_success: dict[str, bool] = {}
        for account in self.accounts:
            try:
                self.exit_managed_for_market(account)
                self.run_market_read_only(account, purchase=self.allow_purchase, cycle=cycle)
                self.run_managed_gate(account)
                self.state.resolve_pending(account.name, module)
                account_success[account.name] = True
            except (PendingError, SafetyError) as exc:
                account_failures += 1
                account_success[account.name] = False
                self.state.add_pending(account.name, module, str(exc))
                self.event("all_day_account_pending", account, cycle=cycle, detail=str(exc))
                # A failed market/exit path may leave a map, modal, or
                # settings panel open.  Do not release the account lease by
                # simply switching to the next tab.  Attempt only enrolled,
                # reversible X/toggle recovery; if the main-page gate cannot
                # be proved, quarantine the run and stop before any further
                # tab switch.
                if self.active == account and not self.ensure_account_main_before_release(account, f"all_day_{cycle}"):
                    detail = f"{account.name} all-day failure did not return through a verified main page"
                    self.state.add_pending(account.name, module, detail)
                    self.event("all_day_account_quarantined", account, cycle=cycle, detail=detail, action="no_further_tab_switch")
                    raise PendingError(detail)
            if self.check_pause_boundary():
                self.event("all_day_paused", cycle=cycle, after_account=account.name)
                return False
        settled = (all(account_success.get(account.name, False) for account in self.accounts)
                   and all(self.market_cycle_settled(account, cycle) for account in self.accounts)
                   and self._managed_complete(self.accounts))
        if settled:
            cycle_state[cycle] = {"status": "done", "updated_at": now_iso()}
            self.state.save_global()
            self.state.resolve_pending("global", module)
        self.event("all_day_cycle", cycle=cycle, settled=settled, failures=account_failures)
        if cycle == "2300" and settled:
            self.state.global_state["all_day_completed_at"] = now_iso()
            self.state.save_global()
            return True
        return False

    def run_all_day(self) -> None:
        if self.state.global_state.get("stage") != "all_day":
            self.state.global_state["stage"] = "all_day"
            self.state.save_global()
        interval = max(5, int(self.config.get("AllDayPollSeconds", "60")))
        while True:
            self.check_stop()
            if self.run_all_day_once():
                self.state.resolve_pending("global", "all_day")
                self.event("all_day_complete", reason="2300_cycle_and_all_accounts_managed")
                return
            if self.pause_after_module.is_set():
                raise PendingError("all-day paused after account cycle")
            self.wait_interruptible(interval)

    def run_market_all(self) -> None:
        purchase = self.allow_purchase and self.market_direct_buy_verified
        if not purchase:
            detail = "market purchase is disabled until coupon-only live verification completes"
            self.state.add_pending("global", "market", detail)
            self.event("market_pending", detail=detail, action="read_only_navigation", content_clicks=0)
        for account in self.accounts:
            if self.check_pause_boundary():
                return
            try:
                # Even when purchase is gated, navigate and capture a
                # read-only market screen so the button has an observable,
                # auditable effect instead of silently returning.
                self.run_market_read_only(account, purchase=purchase)
            except (PendingError, SafetyError) as exc:
                self.state.add_pending(account.name, "market", str(exc))
                self.event("market_pending", account, detail=str(exc))
                # A failed market selection may have left the shared window
                # on an unresolved page (for example an active battle or a
                # manual-login prompt).  Do not switch to the next tab after
                # that point; the command remains resumable and fail-closed.
                raise
        cycle = self.current_market_cycle()
        if cycle != "PRE08" and all(self.market_cycle_settled(account, cycle) for account in self.accounts):
            self.state.resolve_pending("global", "market")

    def run_managed_all(self) -> None:
        missing = [name for name in ("managed_active.bmp", "managed_exit.bmp") if not (ASSETS / name).exists()]
        if missing:
            detail = "missing managed safety assets: " + ",".join(missing)
            for account in self.accounts:
                self.state.set_module(account.name, "managed", "pending", detail)
                self.state.add_pending(account.name, "managed", detail)
                self.event("managed_pending", account, detail=detail, content_clicks=0)
            return
        for account in self.accounts:
            if self.check_pause_boundary():
                return
            try:
                self.run_managed_gate(account)
            except (PendingError, SafetyError) as exc:
                self.state.set_module(account.name, "managed", "pending", str(exc))
                self.state.add_pending(account.name, "managed", str(exc))
                self.event("managed_pending", account, detail=str(exc))
        if self._accounts_module_complete("managed"):
            self.state.resolve_pending("global", "managed")

    def run_managed_then_main(self) -> None:
        """Start managed mode, let it settle, then return every tab to main.

        The managed command itself remains useful as a standalone action and
        leaves accounts managed.  The full daily workflow uses this variant so
        black-market inspection is followed immediately by managed mode, then
        combat begins only after a bounded managed warm-up and verified exits.
        """
        self.run_managed_all()
        if not self._accounts_module_complete("managed"):
            unfinished = [account.name for account in self.accounts if self.state.module_status(account.name, "managed") != "done"]
            raise PendingError("managed warm-up unresolved: " + ", ".join(unfinished))
        seconds = max(0, int(self.config.get("ManagedWarmupSeconds", "20")))
        self.event("managed_warmup_start", seconds=seconds)
        if seconds:
            self.wait_interruptible(seconds)
        for account in self.accounts:
            pending_if(self.check_pause_boundary(), "managed warm-up paused before verified main return")
            self.exit_managed_for_market(account)
            if self.active != account or not self.ensure_account_main_before_release(account, "managed_warmup"):
                raise LeaseBlocked(f"{account.name} managed warm-up did not return through a verified main page")
        self.event("managed_warmup_complete", seconds=seconds)

    def _team_complete(self, team_index: int) -> bool:
        team = next((item for item in self.teams if item.index == team_index), None)
        if team is None:
            return False
        leader_name = self.config.get(f"Team{team_index}VerifiedLeader", "")
        if leader_name not in team.members or leader_name not in self.by_name:
            return False
        leader = self.by_name[leader_name]
        activities_done = all(self._team_activity_completion_verified(team, leader, spec)
                              for spec in self._enabled_team_activity_specs())
        # A deliberately deferred activity keeps the verified team room
        # assembled for a later resumable run; it must not make the
        # already completed daily activities appear unfinished.
        if self._deferred_team_activity_specs() or not activities_done:
            return activities_done
        return self.state.action_status(leader.name, "dissolve_team_after_activities") == "done"

    def _managed_complete(self, accounts):
        return all(self.state.module_status(account.name, "managed") == "done" for account in accounts)

    def _accounts_module_complete(self, module: str) -> bool:
        eligible = self.available_accounts()
        return bool(eligible) and all(self._account_module_complete(account, module) for account in eligible)

    def _account_module_complete(self, account: Account, module: str) -> bool:
        if self.state.module_status(account.name, module) != "done":
            return False
        if module == "arena":
            return (not pending_arena(self.state.accounts.get(account.name, {}).get('actions', {}))
                    and self._arena_goal_complete(account) and self._arena_daily_rewards_complete(account))
        if module == 'survival':
            # The module is marked done only after stable 220/220, reward
            # claim confirmation, and the verified close/home return.
            ledger = self.state.accounts.get(account.name, {})
            claimed = any(key.startswith('survival_claim_rewards')
                          and isinstance(value, dict)
                          and value.get('status') == 'done'
                          for key, value in ledger.get('actions', {}).items())
            observed = ledger.get('survival_reward_observations', {})
            return claimed or any(row.get('claimed') is True for row in observed.values() if isinstance(row,dict))
        return self._daily_receipts_complete(account, module)

    def _daily_receipts_complete(self, account, module):
        if module == 'mail' and hasattr(self.state, 'accounts'):
            return not pending_mail(self.state.accounts.get(account.name))
        return module != "welfare" or self.welfare_claims_complete(account)

    def command_is_complete(self, command: SchedulerCommand) -> bool:
        """Return true only when the command's entire target scope is settled."""
        if command.kind == "recognize":
            return bool(self.state.global_state.get("recognize_completed_at"))
        if command.kind == "arena" and self.arena_eligible_accounts is not None:
            return bool(self.arena_eligible_accounts) and all(
                self._account_module_complete(self.by_name[name], "arena")
                for name in self.arena_eligible_accounts
            )
        if command.kind in ("mail", "welfare", "arena", "survival"):
            return self._accounts_module_complete(command.kind)
        if command.team_index is not None:
            if self.team_battle_targets is not None:
                return command.team_index in self.selected_team_commands_done
            return self._team_complete(command.team_index)
        if command.kind == "market":
            cycle = self.current_market_cycle()
            if cycle == "PRE08" or not (self.allow_purchase and self.market_direct_buy_verified):
                return False
            eligible = self.available_accounts()
            return bool(eligible) and all(self.market_cycle_settled(account, cycle) for account in eligible)
        if command.kind == "managed":
            eligible = self.available_accounts()
            return bool(eligible) and self._managed_complete(eligible)
        if command.kind == "all_day":
            return bool(self.state.global_state.get("all_day_completed_at"))
        if command.kind == "full":
            cycle = self._full_market_cycle or self.current_market_cycle()
            eligible = self.available_accounts()
            independent = all(
                self._account_module_complete(account, module)
                for account in eligible
                for module in ("mail", "welfare", "arena", "survival")
            )
            market_done = bool(eligible) and self.allow_purchase and self.market_direct_buy_verified and cycle != "PRE08" and all(
                self.market_cycle_settled(account, cycle) for account in eligible
            )
            return (bool(eligible) and independent and self._team_complete(1) and self._team_complete(2)
                    and market_done and self._managed_complete(eligible))
        return False

    def _finish_command(self, command: SchedulerCommand, result: int, status: str, detail: str = "") -> int:
        self.command_summary(command, status, result, detail)
        return result

    def bind_current_account_only(self, name: str, tab_x: int) -> None:
        """Verify the already visible account without probing or clicking tabs."""
        if name not in self.by_name:
            raise PendingError(f"unknown test account: {name}")
        account = self.by_name[name]
        frame = self.capture()
        ok, scores = self.verify_identity(account, frame)
        battle_identity = f"accounts/{slug(name)}_battle_identity.bmp"
        if not ok and (ASSETS / battle_identity).exists():
            ok = (
                visible(self, battle_identity, (300, 250, 850, 650), frame, threshold=0.98)
                and self._combat_active_visible("arena", frame)
            )
        if not ok or not self.healthy(frame):
            raise PendingError(f"visible account does not positively match {name}: {scores}")
        pending_if(Win32.hit_test(self.hwnd, *self.screen_point(tab_x, 10)) != 1, "selected current tab position is not client content")
        _bind_verified_account(self, account, tab_x, scores)

    def bind_visible_account_only(self) -> Account:
        """Only bind a unique visible identity, with a stronger margin on the relaxed main-page path."""
        deadline = time.monotonic() + 8
        scores = {}
        while time.monotonic() < deadline:
            frame = self.capture()
            pending_if(login_prompt(self, frame), "current account is offline and requires manual login")
            scores = self.identity_scores(frame)
            if scores:
                ordered = sorted(scores.items(), key=lambda row: row[1], reverse=True)
                name, best = ordered[0]
                margin = best - (ordered[1][1] if len(ordered) > 1 else -1.0)
                threshold = self.identity_assignment_threshold
                detection = None
                if best >= threshold and margin >= max(self.identity_margin, 0.08):
                    detection = "visible_current_page"
                elif best >= max(0.72, threshold - 0.08) and margin >= 0.12 and self.main_ready(frame):
                    detection = "visible_current_main_with_strong_margin"
                if detection:
                    account = self.by_name[name]
                    return _bind_verified_account(self, account, account.tab_x, scores, detection=detection)
            self.event("visible_account_identity_wait", scores=scores)
            self.wait_interruptible(0.4)
        raise PendingError(f"当前画面无法唯一识别账号: scores={scores}")

    def _generic_tab_measurements(self, frame: Image.Image) -> list[tuple[float, float, int]]:
        """Measure selected-tab paint without reading a title or account name."""
        if getattr(self, 'automatic_accounts', False):
            candidates = sorted(set(parse_int_csv(self.config.get('TabXs',''))))
        elif getattr(self, "stage", None) == "multi_solo":
            candidates = sorted({account.tab_x for account in self.accounts
                                 if 50 <= account.tab_x <= 1800})
        else:
            candidates = sorted(set(parse_int_csv(self.config.get("TabXs", "180,310,445,590,730,860"))))
        cache = getattr(frame, '_hyol_observations', None)
        key = ('tab_measurements', tuple(candidates))
        if cache is not None and key in cache:
            return cache[key]
        measurements: list[tuple[float, float, int]] = []
        for x in candidates:
            patch = np.asarray(frame.crop((x - 12, 12, x + 13, 28)).convert("RGB"), dtype=np.float64)
            luminance = patch.mean(axis=2)
            measurements.append((float((luminance >= 245).mean()), float(np.median(luminance)), x))
        if cache is not None:
            cache[key] = measurements
        return measurements

    def _generic_active_tab_x(self, frame: Image.Image) -> int:
        measurements = sorted(self._generic_tab_measurements(frame), reverse=True)
        require_observation(measurements, "未找到可用的浏览器标签位置")
        best = measurements[0]
        second = measurements[1] if len(measurements) > 1 else (0.0, 0.0, -1)
        white_selected = best[0] >= 0.45 and best[0] - second[0] >= 0.25
        bright_selected = best[1] >= 235 and best[1] - second[1] >= 15
        require_observation(white_selected or bright_selected, "当前浏览器标签高亮无法唯一确认")
        return best[2]

    def _generic_current_tab_is_active(self, frame: Image.Image) -> bool:
        try:
            return self.generic_current_tab_x is not None and self._generic_active_tab_x(frame) == self.generic_current_tab_x
        except PendingError:
            return False

    def bind_generic_current_window(self, require_game_context: bool = True) -> Account:
        """Bind the visible tab without configured names or identity assets.

        Standalone task clients may bind before they normalize a known modal or
        task page.  In that case the selected browser-tab highlight is the
        lease, and every later content click still requires its page anchor.
        """
        frame = self.capture()
        if getattr(self,'automatic_accounts',False):
            from hyol_multi_solo import tab_close_positions, active_tab_centers
            markers = tab_close_positions(frame)
            self.wait_interruptible(.3)
            pending_if(markers != tab_close_positions(self.capture()), '当前窗口标签位置变化，未关联账号')
            self.config['TabXs'] = ','.join(map(str,active_tab_centers(markers)))
        offline = self.offline_dialog_visible(frame)
        if not offline and require_game_context and not (
            self.main_ready(frame) or self._combat_ready_visible("arena", frame) or self._combat_active_visible("arena", frame)
        ):
            raise PendingError("当前标签未确认游戏主界面、竞技场页面或进行中的战斗")
        tab_x = self._generic_active_tab_x(frame)
        candidates = sorted(set(parse_int_csv(self.config.get("TabXs", "180,310,445,590,730,860"))))
        slot_index = candidates.index(tab_x) + 1
        name = f"当前窗口标签{slot_index}"
        account = Account(slot_index, name, tab_x)
        if offline:
            evidence = self.save_raw_evidence(frame, account, 'offline_dialog_unbound_role', 'pending')
            self.event('account_disconnected_skipped', tab_slot=slot_index, evidence=str(evidence),
                       identity='unconfirmed', detail='中央掉线弹窗；只按标签跳过，不关联角色旧断点')
            raise AccountOffline(account, str(evidence))
        self.accounts = [account]
        self.by_name = {name: account}
        self.teams = []
        # Anonymous tab numbers are not account identities across client restarts.
        # Keep resumable records inside this specific browser process lifetime.
        pid = Win32.pid(self.hwnd)
        handle = Win32.kernel32.OpenProcess(Win32.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        require_observation(handle, '无法核实浏览器会话，不能载入匿名标签断点')
        try:
            creation, end, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
            if not Win32.kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(end), ctypes.byref(kernel), ctypes.byref(user)):
                raise PendingError('无法读取浏览器会话起点，不能混用旧标签断点')
        finally:
            Win32.kernel32.CloseHandle(handle)
        directory = self.shared_state_directory / f'window_{pid}_{self.hwnd}_{creation.value:x}'
        self.state = StateStore([name], directory=directory,
                                restore_history=getattr(self, 'run_context', None) is None)
        self.account_logs = {name: JsonlLogger(LOGS / "accounts" / f"{slug(name)}.jsonl")}
        self.current_account_only = name
        self.generic_current_tab_x = tab_x
        self.joint_identity_bound = set()
        self.active = account
        self._capture_account = account
        self._capture_binding_probe = False
        self.event("generic_current_window_bound", account, tab_slot=slot_index, tab_x=tab_x, tab_clicks=0)
        from hyol_checkpoints import bind_current_identity, guard_legacy_local_unresolved
        if getattr(self,'automatic_accounts',False):
            account = bind_current_identity(self,account)
            guard_legacy_local_unresolved(self)
            return account
        guard_legacy_local_unresolved(self)
        return bind_current_identity(self, account)

    def prepare_additional_arena_request(self, account: Account, wins: int, *, target_mode: str = 'wins') -> None:
        if target_mode not in ('tickets', 'wins'):
            raise ValueError('竞技场结束条件须为战令归零或指定胜场')
        record = self.state.global_state.get("arena_requests", {}).get(account.name, {})
        actions = self.state.accounts.get(account.name, {}).get("actions", {})
        training = getattr(self, 'training_request', None)
        training_id = training.get('id') if isinstance(training, dict) and training.get('task') == 'arena' else None
        new_goal = (not record or record.get("status") == "done" or record.get('target_mode', 'wins') != target_mode
                    or training_id and record.get('training_request_id') != training_id)
        if new_goal or target_mode == 'wins' and record.get('requested_wins') != wins:
            pending_if(pending_arena(actions), '原竞技场动作尚未结清，禁止用新目标覆盖原请求')
        last_attempt = max(_arena_attempts(actions), default=0)
        current_wins = self._arena_victory_count(account)
        self.ensure_arena_run_cap(account)
        self.arena_target_mode = target_mode
        requests = self.state.global_state.setdefault("arena_requests", {})
        if record and new_goal:
            from copy import deepcopy
            self.state.global_state.setdefault('arena_request_history', {}).setdefault(account.name, []).append(deepcopy(record))
        if new_goal:
            record = {
                "status": "running", "target_mode": target_mode, "requested_wins": wins,
                "base_wins": current_wins,
                "target": current_wins + wins,
                "attempt_limit": last_attempt + (wins if target_mode == 'wins' else 0) + ARENA_MAX_ATTEMPTS,
                "tickets_exhausted": False,
                "created_at": now_iso(),
                "training_request_id": training_id,
            }
            requests[account.name] = record
        else:
            previous_requested = int(record.get("requested_wins", wins))
            previous_target = int(record.get("target", current_wins + previous_requested))
            base_wins = int(record.get("base_wins", max(0, previous_target - previous_requested)))
            record["base_wins"] = base_wins
            if target_mode == 'wins' and previous_requested != wins:
                record.update(
                    requested_wins=wins, target=base_wins + wins,
                    attempt_limit=max(int(record.get("attempt_limit", 0)), last_attempt + wins + ARENA_MAX_ATTEMPTS),
                    updated_at=now_iso(),
                )
                self.event("arena_request_updated", account, previous_requested_wins=previous_requested,
                           requested_wins=wins, target=record["target"])
            else:
                record.update(requested_wins=wins, target_mode=target_mode,
                              attempt_limit=max(int(record.get("attempt_limit", 0)),
                                                last_attempt + (wins if target_mode == 'wins' else 0) + ARENA_MAX_ATTEMPTS))
        self.arena_victory_target = int(record["target"])
        self.arena_attempt_limit = int(record["attempt_limit"])
        self.state.save_global()
        remaining = max(0, self.arena_victory_target - current_wins)
        detail = (f"本轮目标为战令剩余次数归零；指定胜场{wins}仅在辅助模式生效"
                  if target_mode == 'tickets'
                  else f"目标新增{record['requested_wins']}场胜利，尚需{remaining}场")
        if getattr(self, 'arena_calendar_policy_enabled', False):
            detail += '；'+self._arena_calendar_policy(account)['label']
        else:
            detail += '；每账号每轮最多3场，未完成目标下次继续'
        self.event("arena_request_ready", account, target_mode=target_mode, target=self.arena_victory_target,
                   requested_wins=record["requested_wins"], remaining_wins=remaining, detail=detail)

    def _acquire_runtime(self, lease, scope):
        try:
            acquired = lease.acquire()
        except OSError as exc:
            detail = f"shared-window runtime lease unavailable: {exc}"
            self.event("runtime_lease_error", scope=scope, detail=detail)
        else:
            if acquired:
                self.event("runtime_lease_acquired", scope=scope)
                self.start_f12_monitor()
                return None
            detail = "another scheduler owns the shared-window runtime lease"
            self.event("runtime_lease_blocked", scope=scope, detail=detail)
        return detail

    def _release_runtime(self, lease, scope):
        self.stop.set()
        lease.release()
        self.event("runtime_lease_released", scope=scope)

    def execute_command(self, command: SchedulerCommand) -> int:
        """Run one finite panel command under this scheduler's single lease."""
        self.command_kind = command.kind
        self.command_started_at = now_iso()
        self._full_market_cycle = None
        self.arena_victory_target = command.arena_victory_target
        self.team_battle_targets = (
            {
                "group_instance": int(command.group_instance_count or 0),
                "strong_approach": int(command.strong_approach_count or 0),
            }
            if command.team_index is not None
            and (command.group_instance_count is not None or command.strong_approach_count is not None)
            else None
        )
        lease = ForegroundRuntimeLease()
        try:
            detail = self._acquire_runtime(lease, "command")
            if detail:
                return self._finish_command(command, 2, "pending", detail)
            self.bind_window(
                wait=command.current_account is None,
                timeout_seconds=15 if command.arena_additional_victories else None,
            )
            self.event("command_start", command=command.kind, readonly_preflight=command.readonly_preflight)
            if command.kind != "recognize":
                if command.generic_current_window:
                    visible = self.bind_generic_current_window()
                    self.prepare_additional_arena_request(visible, command.arena_victory_target)
                elif command.current_account is not None:
                    self.bind_current_account_only(command.current_account, command.current_tab_x)
                    if command.arena_additional_victories:
                        self.prepare_additional_arena_request(self.by_name[command.current_account], command.arena_victory_target)
                elif command.arena_additional_victories and command.kind == "arena":
                    visible = self.bind_visible_account_only()
                    self.prepare_additional_arena_request(visible, command.arena_victory_target)
                elif command.team_index is not None:
                    team = next((item for item in self.teams if item.index == command.team_index), None)
                    if team is None:
                        raise PendingError(f"unknown team index: {command.team_index}")
                    # A team command only operates on its configured leader
                    # and members.  Rebinding that bounded scope allows an
                    # unrelated white tab to remain quarantined without ever
                    # switching to it; a complete saved map is still required
                    # before this shortcut is permitted.
                    self.rebind_tabs_by_identity(team.members)
                else:
                    # Only operate on positively identified online accounts.
                    self.rebind_tabs_by_identity(skip_unavailable=True)
            if command.kind == "recognize":
                self.recognize_two_passes()
            elif command.kind == "mail":
                self.run_accounts_module("mail", self.module_mail)
            elif command.kind == "welfare":
                self.run_accounts_module("welfare", self.module_welfare)
            elif command.kind == "arena":
                self.run_combat_interleaved("arena")
            elif command.kind == "survival":
                self.run_combat_interleaved("survival")
            elif command.team_index is not None:
                self.run_team_selection(command.team_index)
            elif command.kind == "market":
                self.run_market_all()
            elif command.kind == "managed":
                self.run_managed_all()
            elif command.kind == "all_day":
                self.run_all_day()
            elif command.kind == "full":
                self._run_full_order(include_recognize=True)
            if not self.command_is_complete(command):
                detail = f"{command.kind} finished with unresolved module or action state"
                self.state.add_pending("global", command.kind, detail)
                self.event("command_pending", command=command.kind, detail=detail)
                return self._finish_command(command, 2, "pending", detail)
            self.state.resolve_pending("global", command.kind)
            if command.arena_additional_victories:
                request_account = command.current_account or self.current_account_only
                if request_account and request_account in self.state.global_state.get("arena_requests", {}):
                    record = self.state.global_state["arena_requests"][request_account]
                    record.update(status="done", completed_at=now_iso())
                    self.state.save_global()
            self.event("command_complete", command=command.kind, clicks=self.click_count, content_clicks=self.content_click_count)
            return self._finish_command(command, 0, "complete")
        except (PendingError, LeaseBlocked, SafetyError) as exc:
            self.state.add_pending("global", command.kind, str(exc))
            self.event("command_pending", command=command.kind, detail=str(exc))
            return self._finish_command(command, 2, "pending", str(exc))
        except KeyboardInterrupt:
            self.event("scheduler_stopped", reason="F12_or_keyboard_interrupt", command=command.kind)
            return self._finish_command(command, 130, "stopped", "F12_or_keyboard_interrupt")
        except Exception as exc:
            self.event("command_pending", command=command.kind, detail=f"{type(exc).__name__}: {exc}")
            return self._finish_command(command, 3, "error", f"{type(exc).__name__}: {exc}")
        finally:
            self.event("command_exit", command=command.kind, clicks=self.click_count, content_clicks=self.content_click_count)
            self._release_runtime(lease, "command")

    def run(self) -> int:
        lease = ForegroundRuntimeLease()
        try:
            detail = self._acquire_runtime(lease, "stage")
            if detail:
                self.event("stage_pending", stage=self.stage, detail=detail)
                return 2
            self.bind_window(wait=True)
            self.event("scheduler_start", stage=self.stage, enroll=self.enroll, no_content_clicks=self.no_content_clicks, accounts=[a.name for a in self.accounts])
            # A direct non-recognize CLI stage (especially the long-lived
            # all-day monitor) must not trust a stale tab map.  Rebind is
            # chrome-only and therefore safe before any game-content action;
            # ``auto`` already performs the same probe in recognize_two_passes.
            if self.stage not in ("recognize", "auto"):
                self.rebind_tabs_by_identity()
            if self.stage in ("recognize", "auto"):
                while True:
                    try:
                        self.recognize_two_passes()
                        break
                    except PendingError as exc:
                        self.state.add_pending("global", "recognize", str(exc))
                        self.event("recognize_wait", detail=str(exc))
                        if self.stage == "recognize":
                            raise
                        self.wait_interruptible(max(5, int(self.config.get("PendingRetryMinutes", "10")) * 60))
                if self.stage == "recognize":
                    self.state.resolve_pending("global", "recognize")
                    return 0
            for stage in ("independent", "team", "full", "all_day"):
                if self.stage in (stage, "auto"):
                    getattr(self, "run_" + stage)()
            return 0
        except PendingError as exc:
            self.state.add_pending("global", self.stage, str(exc))
            self.event("stage_pending", stage=self.stage, detail=str(exc))
            return 2
        except KeyboardInterrupt:
            self.event("scheduler_stopped", reason="F12_or_keyboard_interrupt")
            return 130
        finally:
            self.event("scheduler_exit", clicks=self.click_count, content_clicks=self.content_click_count)
            self._release_runtime(lease, "stage")


class AlternateScheduler(Scheduler):
    """Keep adapter-specific skins for both scored matches and yes/no observations."""
    def template(self, name, roi=VIEW, frame=None, threshold=None):
        return self._resolve_template(super().template, name, roi, frame, threshold)


# Capture the originals once so class-level overrides also bypass fast paths.
_NATIVE_TEMPLATE = Scheduler.template
_NATIVE_ALTERNATE = AlternateScheduler.template
_NATIVE_MATCH = Scheduler._match_template
_NATIVE_STORE_MATCH = TemplateStore.match


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="火影忍者OL六标签共享窗口日常调度器")
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--stage", choices=("recognize", "independent", "team", "full", "all_day", "auto"), default="auto")
    parser.add_argument("--enroll", action="store_true", help="重新采集六标签身份模板；只点击微端标签栏")
    parser.add_argument("--no-content-clicks", action="store_true", help="禁止游戏内容点击，标签切换仍允许")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = read_config(args.config)
    try:
        scheduler = Scheduler(config, args.stage, args.enroll, args.no_content_clicks)
        return scheduler.run()
    except (ValueError, SafetyError) as exc:
        print(f"CONFIG_OR_SAFETY_ERROR: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())

