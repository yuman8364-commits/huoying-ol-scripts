"""Per-worker timings; exclusive time avoids adding nested call durations."""
from __future__ import annotations
import functools
import threading
import time
from types import FunctionType
from weakref import WeakKeyDictionary

_active_meters = threading.local()
_measured_templates = WeakKeyDictionary()
_hooks = {}
_labels = {'match': 'recognition', '_lookup': 'recognition',
           '_visible_template': 'template', '_coordinate_template': 'template'}
_lock = threading.RLock()


def _dispatcher(call, label, owned, meters):
    """Share one wrapper per method, including class and module methods."""
    @functools.wraps(call)
    def measured(*args, **kwargs):
        stack = getattr(_active_meters, 'items', None)
        if stack:
            meter = stack[-1]
            if meter in meters:
                return meter._measure(call, label, args, kwargs)
        elif owned and (borrowed := meters[-1:]):
            # Keep the helper thread's stack mutable for later workers.
            _active_meters.items = borrowed
            try:
                return borrowed[0]._measure(call, label, args, kwargs)
            finally:
                del borrowed[0]
        return call(*args, **kwargs)
    return measured


def template_method(method):
    """Only our registered wrappers are transparent. Never trust arbitrary __wrapped__."""
    if type(method) is FunctionType:
        return _measured_templates.get(method)
    return getattr(method, '__func__', None)


class PerformanceMeter:
    def __init__(self, scheduler):
        self.rows, self.originals = {}, []
        self.scheduler, self.scopes = scheduler, {}
        self.context = threading.local()
        self.lock = threading.RLock()
        with _lock:
            self._stack = vars(_active_meters).setdefault('items', [])
            try:
                self._install(scheduler)
            except BaseException:
                self.close()
                raise
            self._stack.append(self)

    def _install(self, scheduler):
        import hyol_scheduler as hs
        calls = [(scheduler, name) for name in (
            'capture', 'template', 'switch_account', 'switch_account_for_combat',
            'wait_interruptible', 'click_template', 'click_point', 'save_raw_evidence')]
        # Native match() and presence() both run the same bitmap lookup.
        store = scheduler.templates
        calls.append((store, '_lookup' if hs._standard_store(store) else 'match'))
        if isinstance(scheduler, hs.Scheduler):
            calls.extend((scheduler, name) for name in ('_visible_template', '_coordinate_template'))
        # Task and pipeline ledgers also call this directly, without going
        # through StateStore. The active-meter gate counts each physical write
        # once when a team worker hands off to its nested solo worker.
        calls.append((hs, 'atomic_json'))
        if hasattr(scheduler,'state'):
            # Discovery and handoff replace StateStore instances. Observe the
            # class methods so later ledgers remain counted by the active worker.
            for name in ('save_account','save_global'):
                owner=type(scheduler.state) if hasattr(type(scheduler.state),name) else scheduler.state
                calls.append((owner,name))
        if hasattr(scheduler,'log'):
            calls.append((scheduler.log, 'write'))
        for owner, name in calls:
            key = id(owner), name
            if key not in _hooks:
                original = getattr(owner, name)
                owned = owner is scheduler or owner is store or owner is getattr(scheduler, 'log', None)
                meters = []
                wrapper = _dispatcher(original, _labels.get(name, name), owned, meters)
                if name == 'template':
                    _measured_templates[wrapper] = template_method(original)
                local = name in vars(owner)
                setattr(owner, name, wrapper)
                _hooks[key] = original, local, wrapper, meters
            _hooks[key][-1].append(self)
            self.originals.append((owner, name))

    def _measure(self, call, label, args, kwargs):
        stack = getattr(self.context, 'stack', None)
        if stack is None:
            stack = self.context.stack = []
        inherited = stack[-1][1] if stack else None
        switching = label in ('switch_account', 'switch_account_for_combat')
        active = ((args[0] if args else kwargs.get('account')) if switching
                  else getattr(self.scheduler, 'active', None))
        account = getattr(active, 'name', None)
        navigator = getattr(self.scheduler, 'navigator', None)
        task = self.scheduler.__dict__.get('_performance_task') or getattr(navigator, 'current', None)
        scope = (account if isinstance(account, str) else 'unbound',
                 task if isinstance(task, str) and task else 'unscoped')
        if inherited is not None:
            # A capture before the tab changes still belongs to the
            # requested switch, rather than the previous active tab.
            scope = (scope[0], inherited[1]) if switching else inherited
        started, entry = time.perf_counter(), [0.0, scope if switching else inherited]
        stack.append(entry)
        try:
            return call(*args, **kwargs)
        finally:
            elapsed = time.perf_counter() - started
            stack.pop()
            if stack:
                stack[-1][0] += elapsed
            exclusive = max(0.0, elapsed - entry[0])
            with self.lock:
                for rows in (self.rows, self.scopes.setdefault(scope, {})):
                    row = rows.get(label)
                    if row is None:
                        row = rows[label] = {'calls': 0, 'seconds': 0.0, 'exclusive_seconds': 0.0}
                    row['calls'] += 1
                    row['seconds'] += elapsed
                    row['exclusive_seconds'] += exclusive

    @staticmethod
    def _report(rows):
        return {name: {key: round(value,6) if isinstance(value,float) else value
                       for key,value in row.items()} for name,row in rows.items()}

    def snapshot(self):
        with self.lock:
            return self._report(self.rows)

    def close(self):
        with _lock:
            for owner, name in reversed(self.originals):
                key = id(owner), name
                original, local, wrapper, meters = _hooks[key]
                meters.remove(self)
                if not meters:
                    del _hooks[key]
                    if getattr(owner, name, None) is wrapper:
                        if local:
                            setattr(owner, name, original)
                        else:
                            delattr(owner, name)
            self.originals.clear()
            if self in self._stack:
                self._stack.remove(self)

    def scope_snapshot(self):
        with self.lock:
            return [dict(account=account, task=task, operations=self._report(rows))
                for (account,task),rows in sorted(self.scopes.items())]
