"""Shared native Tk progress browser; reads files and opens user-selected evidence."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3

from hyol_ui_common import browse_table, button, choice, packed_frame, sync_rows, tk, ttk
from hyol_task_progress import ProgressReader, TASK_LABELS, local_day, task_status_text


class ProgressView(ttk.Frame if ttk else object):
    _labels = None
    _detail_text = ''

    def __init__(self, master, root, *, reader=None, current_only=False, auto_refresh=True):
        super().__init__(master, padding=4)
        self.reader = reader or ProgressReader(root)
        self.current_only = current_only
        self.current_run_id = None
        self.snapshot = {'rows': []}
        self.selection = None
        self.run_ids = {}
        self.day = tk.StringVar(value=local_day())
        self.run = tk.StringVar(value='今日累计')
        self.note = tk.StringVar(value='只读浏览；查看进度不会点击游戏。')
        controls = packed_frame(self)
        ttk.Label(controls, text='日期').pack(side='left')
        self.days = choice(controls, self.day, 12, side='left', padx=4)
        self.runs = choice(controls, self.run, 28, side='left', padx=4)
        if current_only:
            for widget in controls.winfo_children():
                widget.pack_forget()
            ttk.Label(controls, text='本轮运行').pack(side='left')
        button(controls, '刷新', self.refresh, side='left')
        button(controls, '打开截图', self.open_evidence, side='right')
        self.days.bind('<<ComboboxSelected>>', self._change_day)
        self.runs.bind('<<ComboboxSelected>>', lambda _e: self.refresh())
        table = packed_frame(self, fill='both', expand=True, pady=4)
        self.tree = browse_table(table, horizontal=True)
        self._sync_columns()
        self.tree.bind('<ButtonRelease-1>', self._select)
        self.detail = tk.Text(self, height=4, wrap='word', state='disabled', font=('Microsoft YaHei UI', 9))
        self.detail.pack(fill='x')
        ttk.Label(self, textvariable=self.note, wraplength=1000).pack(anchor='w', pady=(3, 0))
        self.refresh()
        # A parent already polling this same snapshot can own the refresh timer.
        self._timer = self.after(2000, self._tick) if auto_refresh else None

    def destroy(self):
        # __init__ may fail before reader/_timer exist; closing must stay safe.
        timer = getattr(self, '_timer', None)
        if timer is not None:
            try:
                self.after_cancel(timer)
            except tk.TclError:
                pass
        self._timer = None
        reader = getattr(self, 'reader', None)
        if reader is not None:
            reader.close()
        super().destroy()

    def _change_day(self, _event=None):
        self.run.set('今日累计')
        self.refresh()

    def set_run(self, identifier):
        self.current_run_id = identifier
        self.day.set(local_day())
        self.selection = None
        self.snapshot = {'rows': []}
        self._set_detail('')
        self.refresh()

    def _sync_columns(self):
        labels = tuple(TASK_LABELS.items())
        if labels == self._labels:
            return
        x = self.tree.xview() if self._labels is not None else ()
        titles = dict(label='标签', health='账号状态', **TASK_LABELS)
        self.tree.configure(columns=tuple(titles))
        for column, text in titles.items():
            self.tree.heading(column, text=text)
            width = 112 if column == 'mail' else 100 if column == 'health' else 72
            self.tree.column(column, width=width, minwidth=60, stretch=False)
        if x:
            self.tree.xview_moveto(x[0])
        self._labels = labels

    def _tick(self):
        # A cancelled or already destroyed widget must not re-arm itself.
        try:
            alive = bool(self.winfo_exists())
        except tk.TclError:
            alive = False
        if alive:
            self.refresh()
            self._timer = self.after(2000, self._tick)

    def refresh(self):
        try:
            if self.current_only:
                snapshot = (self.reader.load(self.day.get(), self.current_run_id) if self.current_run_id else
                            dict(rows=[], runs=[], updated_at='', warnings=[]))
                run_id = self.current_run_id
            else:
                self.days.configure(values=self.reader.days())
                run_id = self.run_ids.get(self.run.get())
                snapshot = self.reader.load(self.day.get(), run_id)
            self.run_ids = {f'{stamp[11:19]}  {identifier[-8:]}': identifier
                            for identifier, stamp in snapshot['runs']}
            # A selected run stays selectable even while its log is being written.
            if run_id:
                self.run_ids[self.run.get()] = run_id
            self.runs.configure(values=('今日累计', *self.run_ids))
            self.snapshot = snapshot
            self._sync_columns()
            rows = {}
            for row in snapshot['rows']:
                tasks = row['tasks']
                statuses = (task_status_text(key, tasks[key]) if key in tasks else '—' for key in TASK_LABELS)
                rows[str(row['index'])] = (row['label'], row['health'], *statuses)
            sync_rows(self.tree, rows)
            updated = snapshot['updated_at'] or '暂无记录'
            warning = '；'.join(snapshot['warnings'][:2])
            self.note.set(f'最近记录：{updated}  |  {warning or "只读浏览；标签位置以所选运行的核验记录为准。"}')
            if self.selection:
                self._show_detail(*self.selection)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            self.note.set('待刷新，保留已有显示：' + str(exc))

    def _select(self, event):
        key = self.tree.identify_row(event.y)
        column = self.tree.identify_column(event.x)
        if not key or not column:
            return
        task = self.tree.column(column, 'id')
        if task in TASK_LABELS:
            self.selection = (int(key), task)
            self._show_detail(*self.selection)

    def _show_detail(self, index, task):
        row = next((row for row in self.snapshot['rows'] if row['index'] == index), None)
        if row is None or task not in TASK_LABELS or task not in row['tasks']:
            self.selection = None
            return self._set_detail('')
        rec = row['tasks'][task]
        lines = [f'{row["label"]} · {row.get("account") or "身份待核实"} · {TASK_LABELS[task]} · {task_status_text(task, rec)}']
        fields = dict(completed='已核实轮次/次数', verified_battles='已核实战斗总数',
                      verified_first_round_battles='已归档首轮战斗', verified_current_round_battles='当前轮战斗',
                      remaining='剩余次数', verified_wins='已确认新增胜场',
                      requested_wins='目标胜场', phase='当前阶段', task_completed='任务确认',
                      home_returned='回村确认', followup_check_due='仍需生存补跑', finished_at='完成时间')
        lines.append('  '.join(f'{label}：{("是" if rec[key] else "否") if isinstance(rec[key], bool) else rec[key]}'
                              for key, label in fields.items()
                              if key in rec and not (task in ('arena', 'survival') and key == 'completed')))
        if rec['pending_actions']:
            lines.append('未决动作：' + '、'.join(rec['pending_actions']))
        if rec['last_error']:
            lines.append('原因：' + rec['last_error'])
        for key, label in (('verified_results','已核实结果'), ('verified_claims','已核实领奖')):
            if rec.get(key):
                lines.append(label+'：'+'、'.join(rec[key]))
        for event in rec.get('events', [])[-4:]:
            lines.append(f'{str(event.get("ts", ""))[11:19]} {event.get("event", "")} {event.get("detail", "")}')
        if rec['evidence_paths']:
            lines.append('截图：' + rec['evidence_paths'][-1])
        self._set_detail('\n'.join(lines))

    def _set_detail(self, text):
        if self._detail_text == text:
            return
        self.detail.configure(state='normal')
        self.detail.delete('1.0', 'end')
        self.detail.insert('end', text)
        self.detail.configure(state='disabled')
        self._detail_text = text

    def open_evidence(self):
        if not self.selection:
            self.note.set('请先点击要检查的任务单元格。')
            return
        index, task = self.selection
        row = next((row for row in self.snapshot['rows'] if row['index'] == index), None)
        if row:
            for value in reversed(row['tasks'][task]['evidence_paths']):
                path = Path(value)
                if path.suffix.lower() in ('.png', '.jpg', '.jpeg') and path.is_file():
                    os.startfile(str(path))
                    return
        self.note.set('该环节尚无可打开的本地截图，原记录保留。')
