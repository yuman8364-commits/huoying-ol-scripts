"""Shared Tk diagnostic controls; background work delivers results through a queue."""
import os
from datetime import datetime
import tkinter as tk
import queue
import threading
from tkinter import TclError, ttk, messagebox

from hyol_diagnostics import Diagnostics, export_from_scheduler


def add_diagnostic_controls(parent, root, get_scheduler):
    bar = ttk.Frame(parent)
    bar.pack(fill='x', pady=4)
    events = queue.Queue()
    operation = {'busy': False}

    def export():
        if operation['busy']:
            return
        operation['busy'] = True
        button.configure(state='disabled')
        scheduler = get_scheduler()
        def worker():
            try:
                path = export_from_scheduler(scheduler, {'reason': 'user export'}) if scheduler else Diagnostics(root).export(summary={'reason': 'client not started; no run attached'})
                events.put((bool(path), str(path) if path else '文件写入失败'))
            except Exception as exc:
                events.put((False, str(exc)))
        threading.Thread(target=worker, name='HYOL-diagnostic-export', daemon=True).start()

    def poll():
        try:
            ok, message = events.get_nowait()
            operation['busy'] = False
            button.configure(state='normal')
            (messagebox.showinfo if ok else messagebox.showerror)('诊断包', message, parent=parent.winfo_toplevel())
        except queue.Empty:
            pass
        except TclError:
            return  # the bar was destroyed while a result was pending
        bar.after(150, poll)

    def open_logs():
        folder = root / 'logs'
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)
        except OSError as exc:
            messagebox.showerror('日志目录', str(exc), parent=parent.winfo_toplevel())

    button = ttk.Button(bar, text='导出诊断包', command=export)
    button.pack(side='left')
    ttk.Button(bar, text='打开日志目录', command=open_logs).pack(side='left', padx=8)
    def safe_return():
        if operation['busy']:
            return
        operation['busy'] = True
        button.configure(state='disabled')
        def worker():
            try:
                from hyol_navigation import manual_return
                events.put((True, manual_return(root)))
            except Exception as exc:
                events.put((False, str(exc)))
        # daemon=False on purpose: a click flow already sent to the game must
        # run to its own bounded end even if the window closes mid-way.
        threading.Thread(target=worker, name='HYOL-safe-return', daemon=False).start()
    ttk.Button(bar, text='安全返回木叶村', command=safe_return).pack(side='left')
    bar.after(150, poll)
    return bar


class TaskWindow(tk.Tk):
    """One foreground worker, with queue updates handled on the Tk thread."""
    def add_runner_controls(self, parent, root, width, padding=0):
        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=padding)
        self.start_button = ttk.Button(controls, text="开始 / 继续", command=self.start)
        self.start_button.pack(side="left")
        ttk.Button(controls, text="停止", command=self.stop).pack(side="left", padx=12)
        ttk.Label(parent, textvariable=self.status, wraplength=width).pack(anchor="w", pady=8)
        add_diagnostic_controls(parent, root, lambda: self.runner.scheduler if self.runner else None)
        self.log = tk.Text(parent, state="disabled", wrap="word")
        self.log.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(150, self.drain)

    def set_running(self, running):
        self.start_button.configure(state="disabled" if running else "normal")

    def launch(self, status):
        self.set_running(True)
        self.status.set(status)
        self.iconify()
        self.worker = threading.Thread(target=self.runner.run, daemon=False)
        self.worker.start()

    def stop(self):
        if self.runner:
            self.runner.scheduler.stop.set()

    def close(self):
        if self.worker and self.worker.is_alive():
            self.stop()
            self.after(200, self.close)
        else:
            self.destroy()

    def drain(self):
        try:
            while True:
                event = self.events.get_nowait()
                name = event.get("event", "")
                if self.log_event(name):
                    self.log.configure(state="normal")
                    self.log.insert("end", f"{datetime.now():%H:%M:%S} {event.get('detail') or name}\n")
                    self.log.see("end")
                    self.log.configure(state="disabled")
                self.update_status(name, event)
                if name == "daily_summary":
                    self.set_running(False)
                    self.deiconify()
        except queue.Empty:
            pass
        self.after(150, self.drain)
