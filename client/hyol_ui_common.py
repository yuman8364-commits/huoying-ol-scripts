"""Shared native Tk controls. Only the UI thread reads or changes Tk variables."""
from __future__ import annotations

import json
import os
import queue
import threading
from time import strftime

try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:
    # CLI runners remain usable on Python installations without Tcl/Tk.
    tk = ttk = None

SOLO_LABELS = {
    'mail': '邮件', 'welfare': '在线福利', 'ranking': '排位赛', 'survival': '生存演习',
    'quiz': '忍者测验', 'arena': '竞技场', 'weekend': '周末（拼图＋达摩）',
    'treasure': '挖宝（每号5分钟）', 'daruma': '达摩', 'puzzle': '忍者拼图（三难度）',
    'training_record': '修行录目标', 'escort': '押镖（两次点券＋一次铜币）',
    'anniversary': '周年庆签到', 'grocery': '杂货屋（请在新版桌面设置）',
}
BOND_STOPS = {'一直打': 'endless', '打5次': 'battles', '5场胜利': 'wins'}


def theme(parent, name='vista'):
    style = ttk.Style(parent)
    if name in style.theme_names():
        style.theme_use(name)
    return style


def packed(widget, **layout):
    widget.pack(**layout)
    return widget


def packed_frame(parent, title=None, *, padding=None, width=None, fill='x', **layout):
    options = {'padding': padding, 'width': width}
    options = {k: v for k, v in options.items() if v is not None}
    frame = ttk.Frame(parent, **options) if title is None else ttk.LabelFrame(parent, text=title, **options)
    if fill is not None:
        layout['fill'] = fill
    return packed(frame, **layout)


def flags(options, defaults):
    return {task: tk.BooleanVar(value=task in defaults) for task in options}


def checked(variables):
    return tuple(key for key, variable in variables.items() if variable.get())


def checkboxes(parent, variables, labels, *, columns=0, command=None, tasks=False, **layout):
    controls = []
    for index, (key, variable) in enumerate(variables.items()):
        options = {'command': command} if command else {}
        if key == 'grocery':
            options['state'] = 'disabled'
        elif tasks and key in SOLO_LABELS:
            options['state'] = 'normal'
        check = ttk.Checkbutton(parent, text=labels[key], variable=variable, **options)
        if columns:
            check.grid(row=index // columns, column=index % columns, sticky='w', **layout)
        else:
            check.pack(**layout)
        controls.append(check)
    return controls


def task_grid(parent, variables, labels, *, padx, pady, columns=3, command=None):
    checkboxes(parent, variables, labels, columns=columns, command=command, tasks=True, padx=(0, padx), pady=pady)


def choice(parent, variable, width, values=None, *, label=None, **layout):
    if label is not None:
        ttk.Label(parent, text=label).pack(side='left')
    options = {'values': tuple(values)} if values is not None else {}
    return packed(ttk.Combobox(parent, textvariable=variable, state='readonly', width=width, **options), **layout)


def count_field(parent, label, variable, maximum):
    ttk.Label(parent, text=label).pack(side='left')
    return packed(ttk.Spinbox(parent, from_=1, to=maximum, width=6, textvariable=variable), side='left')


def browse_table(parent, *, horizontal=False):
    tree = ttk.Treeview(parent, show='headings', height=6, selectmode='browse')
    tree.grid(row=0, column=0, sticky='nsew')
    parent.rowconfigure(0, weight=1)
    parent.columnconfigure(0, weight=1)
    vertical = ttk.Scrollbar(parent, orient='vertical', command=tree.yview)
    vertical.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=vertical.set)
    if horizontal:
        bar = ttk.Scrollbar(parent, orient='horizontal', command=tree.xview)
        bar.grid(row=1, column=0, sticky='ew')
        tree.configure(xscrollcommand=bar.set)
    return tree


def sync_rows(tree, rows):
    """Update immutable row values by stable ID without replacing selected items."""
    previous = vars(tree).get('_rendered_rows')
    if previous is None:
        previous = dict.fromkeys(tree.get_children())
    reordered = tuple(previous) != tuple(rows)
    if not reordered and previous == rows:
        return
    # Recover from an interrupted redraw by checking the actual children next time.
    tree._rendered_rows = None
    restore = reordered and bool(previous) and bool(rows)
    if restore:
        x, y = tree.xview(), tree.yview()
    removed = previous.keys() - rows.keys()
    if removed:
        tree.delete(*removed)
    for key, values in rows.items():
        if key not in previous:
            tree.insert('', 'end', iid=key, values=values)
        elif previous[key] != values:
            tree.item(key, values=values)
    if restore:
        tree.set_children('', *rows)
        if x:
            tree.xview_moveto(x[0])
        if y:
            tree.yview_moveto(y[0])
    tree._rendered_rows = rows.copy()


def scrolled_log(parent, *, bar_first=False, vertical=False, **options):
    log = tk.Text(parent, state='disabled', **options)
    bar = ttk.Scrollbar(parent, command=log.yview, **({'orient': 'vertical'} if vertical else {}))
    log.configure(yscrollcommand=bar.set)
    if bar_first:
        bar.pack(side='right', fill='y')
        log.pack(fill='both', expand=True)
    else:
        log.pack(side='left', fill='both', expand=True)
        bar.pack(side='right', fill='y')
    return log


def _write_lines(log, lines, trim):
    # Match the old 800-line limit, dropping at most 100 lines per message,
    # including messages with embedded newlines and oversized tracebacks.
    removed = 0
    if trim:
        end = int(log.index('end-1c').split('.')[0])
        for line in lines:
            end += line.count('\n') + 1
            if end > 800:
                removed += 100
                end -= 100
    log.configure(state='normal')
    log.insert('end', '\n'.join(lines) + '\n')
    if removed:
        log.delete('1.0', f'{removed + 1}.0')
    log.see('end')
    log.configure(state='disabled')


def append_line(log, message, *, timestamp=False, trim=False):
    line = strftime('%H:%M:%S') + '  ' + str(message) if timestamp else message
    _write_lines(log, (line,), trim)


def queued(events):
    try:
        while True:
            yield events.get_nowait()
    except queue.Empty:
        return


def read_record(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def set_controls(running, *widgets, readonly=(), stop=None):
    state = 'disabled' if running else 'normal'
    for widget in widgets:
        widget.configure(state=state)
    for widget in readonly:
        widget.configure(state='disabled' if running else 'readonly')
    if stop is not None:
        stop.configure(state='normal' if running else 'disabled')


def button(parent, text, command, *, disabled=False, style=None, **layout):
    options = {'style': style} if style else {}
    if disabled:
        options['state'] = 'disabled'
    return packed(ttk.Button(parent, text=text, command=command, **options), **layout)


def preflight_ok(check):
    return check.get('status') == 'ready' and check.get('healthy') is True and check.get('content_clicks') == 0


def failure_detail(detail, messages):
    raw = str(detail or '未返回具体原因')
    for token, message in messages:
        if token in raw:
            return message + '\n原始诊断：' + raw
    return raw


def launch(window, target, *args, name=None):
    # Publish the non-daemon thread before starting it. Only pass snapshots of Tk values.
    window.worker = threading.Thread(target=target, args=args, name=name, daemon=False)
    window.worker.start()


class EventWindow(tk.Tk if tk else object):
    interval = 150
    timestamp_gap = ''
    trim = False
    _batch = None

    def __init__(self, title, geometry=None, minimum=None):
        if tk is None:
            raise RuntimeError('图形界面需要安装 Python 的 Tcl/Tk 组件。')
        super().__init__()
        self.title(title)
        if geometry:
            self.geometry(geometry)
        if minimum:
            self.minsize(*minimum)
        self.events = queue.SimpleQueue()

    def append(self, message):
        line = (strftime('%H:%M:%S') + self.timestamp_gap if self.timestamp_gap else '') + str(message)
        if self._batch is None:
            append_line(self.log, line, trim=self.trim)
        else:
            self._batch.append(line)

    def dispatch(self, callback):
        # One unexpected event handler error must not permanently freeze the
        # UI event pump. Keep event order and cross into Tcl once per batch.
        self._batch = []
        try:
            for event in queued(self.events):
                self.handle_event(event)
        finally:
            lines, self._batch = self._batch, None
            self.after(self.interval, callback)
            if lines:
                _write_lines(self.log, lines, self.trim)


class WorkerWindow(EventWindow):
    def __init__(self, title, geometry, status, minimum=None):
        super().__init__(title, geometry, minimum)
        self.worker = None
        self.status = tk.StringVar(value=status)
        self.protocol('WM_DELETE_WINDOW', self.close)
        self.after(self.interval, self.drain)

    def drain(self):
        self.dispatch(self.drain)

    def body(self, title, size, padding=18):
        frame = packed_frame(self, padding=padding, fill='both', expand=True)
        ttk.Label(frame, text=title, font=('Microsoft YaHei UI', size, 'bold')).pack(anchor='w')
        return frame

    @property
    def working(self):
        return self.worker and self.worker.is_alive()

    def start(self):
        if not self.working:
            self.start_task()

    def close(self):
        if self.working:
            self.close_running()
        else:
            self.destroy()

    def event_sink(self, event):
        self.events.put(('event', event))


class ActivityWindow(WorkerWindow):
    """Weekend and multi-account tasks report (kind, payload) pairs."""
    interval = 200

    def task_args(self):
        return ()

    def start_task(self):
        args = self.task_args()
        if args is not None:
            self.start_button.configure(state='disabled')
            launch(self, self.run_worker, *args)

    def finished(self, message):
        self.events.put(('finished', message))

    def run_checked(self, check, status, runner, *args, **options):
        if not preflight_ok(check):
            return self.finished(self.preflight_message.format(check.get('reason', check.get('status'))))
        self.events.put(('status', status))
        result = runner(*args, **options, event_sink=self.event_sink).run()
        self.finished(self.complete_message if result == 0 else self.pending_message)

    def handle_event(self, event):
        kind, payload = event
        if kind == 'event':
            name = str(payload.get('event', ''))
            if name.startswith(self.log_prefix):
                self.append(self.event_message(name, payload))
        else:
            self.status.set(str(payload))
            if kind == 'finished':
                self.append(str(payload))
                self.start_button.configure(state='normal')

    def close_running(self):
        self.status.set(self.close_message)


class ManagedClient(WorkerWindow):
    """Daily and six-tab runners use the scheduler stop flag and daily_summary."""
    timestamp_gap = ' '
    log_prefix = ()
    status_events = ()

    def __init__(self, title, geometry, status, heading, intro, wrap, **layout):
        super().__init__(title, geometry, status)
        from hyol_client_tools import add_diagnostic_controls
        from hyol_scheduler import ROOT
        self.runner = None
        self.managed_enabled = tk.BooleanVar(value=True)
        body = self.body(heading, 20, padding=16)
        ttk.Label(body, text=intro, wraplength=wrap).pack(anchor='w', pady=8)
        self.build_options(body)
        controls = packed_frame(body, **layout)
        self.start_button = button(controls, '开始 / 继续', self.start, side='left')
        button(controls, '停止', self.stop, side='left', padx=12)
        ttk.Label(body, textvariable=self.status, wraplength=wrap).pack(anchor='w', pady=8)
        add_diagnostic_controls(body, ROOT, lambda: self.runner.scheduler if self.runner else None)
        self.log = packed(tk.Text(body, state='disabled', wrap='word'), fill='both', expand=True)

    def _set_running(self, running):
        set_controls(running, self.start_button)

    def start_task(self):
        try:
            self.runner = self.make_runner()
        except (ValueError, tk.TclError) as exc:
            self.status.set(str(exc))
            return
        self._set_running(True)
        self.status.set(self.running_status)
        self.iconify()
        launch(self, self.runner.run)

    def stop(self):
        if self.runner:
            self.runner.scheduler.stop.set()

    def close_running(self):
        self.stop()
        self.after(200, self.close)

    def handle_event(self, event):
        name = event.get('event', '')
        if name in self.log_events or self.log_prefix and name.startswith(self.log_prefix):
            self.append(event.get('detail') or name)
        if name in self.status_events:
            self.status.set(str(event.get('detail', name)))
        if name == 'daily_summary':
            self.status.set(self.summary_message(event))
            self._set_running(False)
            self.deiconify()


class StandaloneClient(WorkerWindow):
    """Arena and Bond keep their own validation, runners and event vocabulary."""
    timestamp_gap = '  '
    new_round = None
    scheduler = None
    event_prefix = ''
    count_state = 'normal'
    show_diagnostics = False

    def __init__(self):
        super().__init__(f'火影OL {self.task_name}独立客户端 {self.version}', '850x660+40+90', '就绪', (750, 560))
        self.init_target()
        self.result = tk.StringVar(value=self.initial_message)
        self.summary = {}
        self.build_ui()
        previous = self.previous_result()
        if previous is not None:
            self.result.set('上次结果：' + str(previous.get('message', '无记录')))

    def build_ui(self):
        from hyol_client_tools import add_diagnostic_controls
        from hyol_scheduler import ROOT
        theme(self)
        outer = self.body(self.heading, 19)
        ttk.Label(outer, text=self.intro, wraplength=790).pack(anchor='w', pady=(8, 3))
        ttk.Label(outer, text=self.hint, wraplength=790).pack(anchor='w')
        controls = packed_frame(outer, pady=15)
        self.count = packed(self.target_control(controls), side='left', padx=(0, 16))
        self.start_button = button(controls, '开始 / 继续' + self.task_name, self.start, side='left', ipadx=20, ipady=7)
        if self.new_round is not None:
            ttk.Checkbutton(controls, text='开始新一轮', variable=self.new_round).pack(side='left', padx=10)
        ttk.Label(controls, text='F12 立即停止').pack(side='right')
        ttk.Label(outer, textvariable=self.status, font=('Microsoft YaHei UI', 12, 'bold')).pack(anchor='w')
        result_box = packed_frame(outer, '本轮结果 / 失败原因', padding=10, pady=10)
        ttk.Label(result_box, textvariable=self.result, wraplength=760, justify='left').pack(fill='x')
        log_box = packed_frame(outer, '任务过程', padding=5, fill='both', expand=True)
        self.log = scrolled_log(log_box, bar_first=True, wrap='word', height=12, font=('Microsoft YaHei UI', 10))
        footer = packed_frame(outer, pady=(10, 0))
        add_diagnostic_controls(footer, ROOT, lambda: getattr(self, 'last_scheduler', self.scheduler))
        button(footer, '打开本地日志', self.open_logs, side='left')
        ttk.Label(footer, text=f'独立运行，无需Codex或Python安装  |  {self.version}').pack(side='right')

    def start_task(self):
        try:
            target = self.read_target()
        except (tk.TclError, ValueError, KeyError):
            self.status.set('未开始')
            self.result.set(self.invalid_target)
            return
        set_controls(True, self.start_button, self.count)
        self.status.set(self.running_status)
        self.result.set(self.running_message)
        self.summary = {}
        self.append(self.start_message)
        action = self.prepare_worker(target)

        def run():
            result = 3
            try:
                result = action()
            except BaseException as exc:
                self.events.put({'event': self.event_prefix + 'client_error', 'detail': f'{type(exc).__name__}: {exc}'})
            finally:
                self.events.put({'event': self.event_prefix + 'client_finished', 'result': result})

        launch(self, run, name=self.thread_name)

    def handle_event(self, event):
        name = event.get('event')
        label = self.labels.get(name)
        if label:
            self.append(label(event) if callable(label) else label)
        elif name == self.event_prefix + 'client_error':
            self.summary = {'detail': event.get('detail', '')}
        elif name == self.event_prefix + 'command_summary':
            self.summary = event
        elif name == self.event_prefix + 'client_finished':
            self.finish(event.get('result'))

    def finish(self, result):
        import hyol_scheduler as hs
        ok = result == 0
        message = self.result_message(ok)
        self.status.set('完成，可以再次开始' if ok else self.failed_status)
        report = self.show_diagnostics and self.summary.get('diagnostic_path')
        self.result.set(message + '\n诊断包：' + report if report else message)
        self.append(message)
        hs.atomic_json(self.result_path(), dict(result=result, message=message, summary=self.summary,
                                                ts=hs.now_iso(), version=self.version))
        self.start_button.configure(state='normal')
        self.count.configure(state=self.count_state)

    def open_logs(self):
        from hyol_scheduler import LOGS
        LOGS.mkdir(parents=True, exist_ok=True)
        os.startfile(LOGS)

    def close_running(self):
        self.iconify()
