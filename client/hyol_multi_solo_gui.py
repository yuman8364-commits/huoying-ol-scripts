"""Double-click GUI for the existing-window multi-account solo runner."""
from __future__ import annotations

import json
import threading
import traceback
from datetime import datetime

import hyol_scheduler as hs
from hyol_daily_tasks import DEFAULT_SOLO_OPTIONS, SOLO_OPTIONS, FORMATION_LABELS
from hyol_multi_solo import MultiSoloRunner
from hyol_ui_common import (ActivityWindow, SOLO_LABELS, button, checked, choice, count_field, flags,
                            packed, packed_frame, task_grid, tk, ttk)
from tools.preflight_live import run as preflight_live
from hyol_progress_view import ProgressView
from hyol_run_context import RunContext


# Preserve the standalone dictionary's historical order for external consumers.
TASK_LABELS = {task: SOLO_LABELS[task] for task in (
    'mail', 'welfare', 'ranking', 'survival', 'quiz', 'arena', 'weekend', 'daruma',
    'puzzle', 'training_record', 'escort', 'treasure', 'anniversary', 'grocery',
)}


def record_gui_error(exc: BaseException) -> str:
    """Keep worker tracebacks when pythonw has no visible stderr."""
    hs.LOGS.mkdir(parents=True, exist_ok=True)
    path = hs.LOGS / 'multi_solo_gui_errors.jsonl'
    detail = {
        'at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'error_type': type(exc).__name__,
        'detail': str(exc),
        'traceback': traceback.format_exc(),
    }
    with path.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps(detail, ensure_ascii=False) + '\n')
    return str(path)


def _count(value, label, maximum):
    try:
        count = int(value.strip())
    except ValueError as exc:
        raise ValueError(f"{label}请输入整数") from exc
    if not 1 <= count <= maximum:
        raise ValueError(f"{label}须在1到{maximum}之间")
    return count


def parse_account_count(value: str, candidate_count: int) -> int:
    return _count(value, "账号数量", candidate_count)


def parse_arena_wins(value: str) -> int:
    return _count(value, "竞技场追加胜场", hs.ARENA_MAX_ATTEMPTS)


class MultiSoloApp(ActivityWindow):
    log_prefix = 'multi_solo_'
    close_message = '脚本正在运行；需要停止时按 F12，结束本轮后再关闭。'
    complete_message = '所选账号任务已核实完成。'
    pending_message = '本轮有待处理项；详情见本轮进度和运行日志。'
    preflight_message = '预检未通过：游戏窗口不健康或只读检查异常；未执行任务点击。'

    def __init__(self):
        super().__init__('火影OL多账号单人脚本', '1060x850', '选择账号数量和任务，然后点击开始。', (900, 700))
        self.resizable(True, True)
        config = hs.read_config(hs.ROOT/'HYOL_Daily.ini')
        self.automatic_accounts = config.get('AccountDiscovery','automatic') == 'automatic'
        self.candidate_count = 6 if self.automatic_accounts else len(hs.parse_csv(config.get('TabAccountNames','')))
        self.count = tk.StringVar(value=str(min(6, self.candidate_count)))
        self.arena_wins = tk.StringVar(value="5")
        self.managed_enabled = tk.BooleanVar(value=True)
        self.formation = tk.StringVar(value='保持不变')
        self.task_vars = flags(SOLO_OPTIONS, DEFAULT_SOLO_OPTIONS)
        frame = self.body('多账号单人日常', 16)
        ttk.Label(frame, text='自动识别当前窗口最多6个账号；无需预先配置账号名单。'
                  if self.automatic_accounts else f'已配置{self.candidate_count}个候选账号。').pack(anchor="w", pady=(8,12))
        line = packed_frame(frame, anchor='w')
        count_field(line, '本轮最多运行账号数：', self.count, max(1, self.candidate_count))
        ttk.Label(frame, text="选择任务：").pack(anchor="w", pady=(14, 4))
        task_line = packed_frame(frame, fill=None, anchor='w')
        task_grid(task_line, self.task_vars, TASK_LABELS, columns=4, padx=16, pady=3)
        arena_line = packed_frame(frame, fill=None, anchor='w', pady=(12, 0))
        count_field(arena_line, '每账号本次竞技场追加胜场：', self.arena_wins, hs.ARENA_MAX_ATTEMPTS)
        formation_line = packed_frame(frame, fill=None, anchor='w', pady=(8, 0))
        choice(formation_line, self.formation, 26, FORMATION_LABELS, label='阵容：', side='left')
        self.managed_control = packed(ttk.Checkbutton(frame, text='最后进入托管', variable=self.managed_enabled),
                                      anchor='w', pady=(8, 0))
        ttk.Label(frame, text="所选任务和领奖确认、回木叶后按选项进入托管。F12 急停。",
                  foreground="#555555").pack(anchor="w", pady=(14, 8))
        self.start_button = button(frame, '开始运行', self.start, anchor='w')
        ttk.Label(frame, textvariable=self.status, wraplength=535).pack(anchor="w", pady=(12, 6))
        history = packed(ttk.Notebook(frame), fill='both', expand=True)
        self.progress_view = ProgressView(history, hs.ROOT, current_only=True)
        history.add(self.progress_view, text='完成情况')
        logbox = ttk.Frame(history)
        history.add(logbox, text='运行日志')
        self.log = packed(tk.Text(logbox, height=9, width=68, state='disabled'), fill='both', expand=True)

    def task_args(self):
        try:
            count = parse_account_count(self.count.get(), self.candidate_count)
            tasks = checked(self.task_vars)
            if not tasks:
                raise ValueError("请至少选择一项任务")
            wins = parse_arena_wins(self.arena_wins.get()) if "arena" in tasks else 5
        except ValueError as exc:
            self.status.set(str(exc))
            return
        self.run_context = RunContext.create(hs.ROOT)
        self.progress_view.set_run(self.run_context.identifier)
        self.status.set("正在只读检查游戏窗口……")
        return count, tasks, wins, self.managed_enabled.get(), FORMATION_LABELS[self.formation.get()], self.run_context

    def run_worker(self, count: int, tasks: tuple[str, ...], arena_wins: int = 5,
                   managed_enabled: bool = True, formation: str = 'keep', run_context=None):
        context = run_context or RunContext.create(hs.ROOT)
        lease = hs.ForegroundRuntimeLease()
        try:
            hs.require_observation(lease.acquire(), '已有脚本占用游戏窗口')
            context.begin()
            with context.activate():
                check = preflight_live()
            self.run_checked(check, f'预检通过，开始识别最多 {count} 个账号。', MultiSoloRunner, tasks,
                             account_count=count, arena_wins=arena_wins, arena_target_mode='wins',
                             formation=formation, managed_enabled=managed_enabled, run_context=context)
        except BaseException as exc:
            message = f'启动或运行失败：{type(exc).__name__}: {exc}'
            try:
                self.finished(f'{message}；诊断日志：{record_gui_error(exc)}')
            except Exception:
                self.finished(message)
        finally:
            context.stop.set()
            lease.release()

    def event_message(self, name, payload):
        return f"{payload.get('account', '')} {name}: {payload.get('detail', '')}"


if __name__ == "__main__":
    MultiSoloApp().mainloop()
