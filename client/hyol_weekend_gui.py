"""Double-click current-account weekend activity window."""
from __future__ import annotations

import threading

from hyol_daily_tasks import DailyRunner
from hyol_ui_common import ActivityWindow, button, packed, tk, ttk
from hyol_weekend import is_weekend
from tools.preflight_live import run as preflight_live


class WeekendApp(ActivityWindow):
    log_prefix = ('puzzle_', 'daruma_', 'weekend_', 'daily_task_')
    close_message = '任务正在运行；按 F12 保存断点后再关闭。'
    complete_message = '三个拼图难度已领奖、达摩归零并已回村。'
    pending_message = '周末任务待续；保留未决拼图、领奖及达摩断点。'
    preflight_message = '游戏预检未通过：{}'

    def __init__(self):
        super().__init__('火影OL周末任务', '600x360', '自动识别当前账号的周末活动；仅周六、周日运行。')
        self.resizable(False, False)
        box = self.body('周末任务', 17)
        ttk.Label(box, text='自动识别：忍者拼图（三个难度）＋达摩挑战。').pack(anchor='w', pady=(9, 3))
        ttk.Label(box, text='每天完成简单、普通、困难并领奖，达摩奖励归零及回村后才完成。F12 急停。',
                  wraplength=550).pack(anchor='w')
        self.start_button = button(box, '开始 / 继续', self.start, anchor='w', pady=(15, 7))
        ttk.Label(box, textvariable=self.status, wraplength=550).pack(anchor='w')
        self.log = packed(tk.Text(box, height=9, width=69, state='disabled'), fill='both', expand=True, pady=(8, 0))

    def append(self, line):
        super().append(line)

    def run_worker(self) -> None:
        try:
            if not is_weekend():
                return self.finished('今天不是周六或周日；未识别游戏，周末任务已跳过。')
            self.run_checked(preflight_live(), '预检通过，核实当前账号、三个拼图难度及达摩次数。',
                             DailyRunner, 'weekend', generic_current_window=True)
        except Exception as exc:
            self.finished(f'运行待处理：{type(exc).__name__}: {exc}')

    def event_message(self, name, payload):
        return f'{name}: {payload.get("detail", payload.get("remaining", ""))}'


if __name__ == '__main__':
    WeekendApp().mainloop()
