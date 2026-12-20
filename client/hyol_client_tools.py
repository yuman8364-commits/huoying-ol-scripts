"""Shared Tk diagnostic controls; background work delivers results through a queue."""
import os
import queue
import threading
from tkinter import TclError, ttk, messagebox

from hyol_diagnostics import Diagnostics, export_from_scheduler


def add_diagnostic_controls(parent, root, get_scheduler):
    bar = ttk.Frame(parent)
    bar.pack(fill='x', pady=4)
    events = queue.SimpleQueue()
    busy = False

    def launch(*, export):
        nonlocal busy
        if busy:
            return
        busy = True
        button.configure(state='disabled')

        def worker():
            try:
                if export:
                    path = (export_from_scheduler(scheduler, {'reason': 'user export'}) if scheduler else
                            Diagnostics(root).export(summary={'reason': 'client not started; no run attached'}))
                    events.put((bool(path), str(path) if path else '文件写入失败'))
                else:
                    from hyol_navigation import manual_return
                    events.put((True, manual_return(root)))
            except Exception as exc:
                events.put((False, str(exc)))

        # A dispatched return must run to its bounded end even if the window closes.
        try:
            scheduler = get_scheduler() if export else None
            name = 'HYOL-diagnostic-export' if export else 'HYOL-safe-return'
            threading.Thread(target=worker, name=name, daemon=export).start()
        except Exception as exc:
            events.put((False, str(exc)))
        bar.after(150, poll)

    def poll():
        nonlocal busy
        try:
            ok, message = events.get_nowait()
            busy = False
            button.configure(state='normal')
            (messagebox.showinfo if ok else messagebox.showerror)('诊断包', message, parent=parent.winfo_toplevel())
        except queue.Empty:
            bar.after(150, poll)
        except TclError:
            pass  # The bar was destroyed while a result was pending.

    def open_logs():
        folder = root / 'logs'
        try:
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(folder)
        except OSError as exc:
            messagebox.showerror('日志目录', str(exc), parent=parent.winfo_toplevel())

    button = ttk.Button(bar, text='导出诊断包', command=lambda: launch(export=True))
    button.pack(side='left')
    ttk.Button(bar, text='打开日志目录', command=open_logs).pack(side='left', padx=8)
    ttk.Button(bar, text='安全返回木叶村', command=lambda: launch(export=False)).pack(side='left')
    return bar
