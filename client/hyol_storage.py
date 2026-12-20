"""Checkpoint storage and append-only logging, independent of task dispatch."""
from __future__ import annotations
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import threading
import time
import warnings
from hyol_errors import PendingError


def save_ledger_row(rows, key, value, save, *args):
    """Publish one receipt or restore the exact previous row on write failure."""
    previous = rows.get(key, ...)
    rows[key] = value
    try:
        save(*args)
    except BaseException:
        if previous is ...:
            del rows[key]
        else:
            rows[key] = previous
        raise
    return value


def read_record(path, *, missing=...):
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except FileNotFoundError:
        return {} if missing is ... else missing
    except (OSError, ValueError) as exc:
        raise PendingError(f'原断点无法核验，保留原文件：{path}') from exc
    if not isinstance(value, dict):
        raise PendingError(f'原断点格式异常，保留原文件：{path}')
    return value


def _scheduler():
    # The compatibility facade remains the source of configurable paths and
    # instrumentation hooks (atomic_json/clock); no Scheduler is constructed.
    import hyol_scheduler
    return hyol_scheduler


class JsonlLogger:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.last_error = ""
        self._handle = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.last_error = str(exc)

    def close(self) -> None:
        # 20261106 ZCode: a persistent append handle replaces the per-event
        # open/flush/close chain.  Windows sharing flags still allow external
        # readers to tail the file; the retry path below covers external
        # exclusive locks, and any write error drops back to reopening.
        with self.lock:
            if self._handle is not None and not self._handle.closed:
                try:
                    self._handle.close()
                except OSError:
                    pass
            self._handle = None

    def _fallback(self, payload: str, exc: OSError) -> None:
        self.last_error = str(exc)
        fallback = Path(tempfile.gettempdir()) / "HYOL_diagnostics" / self.path.name
        try:
            fallback.parent.mkdir(parents=True, exist_ok=True)
            with fallback.open("a", encoding="utf-8") as handle:
                handle.write(payload)
            self.last_error += f"; fallback={fallback}"
        except OSError as fallback_exc:
            self.last_error += f"; fallback failed={fallback_exc}"
        try:
            warnings.warn(self.last_error, RuntimeWarning)
        except Exception:
            pass

    def write(self, event: str, **fields: object) -> None:
        row = {"ts": _scheduler().now_iso(), "event": event, **fields}
        payload = json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
        # Logging is observational and must never abort a scheduler ``finally``
        # block (which would otherwise skip lease release and its final summary).
        with self.lock:
            for attempt in range(3):
                try:
                    if self._handle is None or self._handle.closed:
                        self._handle = self.path.open("a", encoding="utf-8", newline="\n")
                    self._handle.write(payload)
                    self._handle.flush()
                    return
                except OSError as exc:
                    self.last_error = str(exc)
                    try:
                        if self._handle is not None and not self._handle.closed:
                            self._handle.close()
                    except OSError:
                        pass
                    self._handle = None
                    if attempt == 2:
                        self._fallback(payload, exc)
                        return
                    time.sleep(0.05)


class StateStore:
    def __init__(self, accounts: list[str], directory: Path | None = None, aliases: dict[str, str] | None = None,
                 *, restore_history: bool = True, execution_day: str | None = None):
        self.directory = directory if directory is not None else _scheduler().STATE_DIR
        self.restore_history = restore_history
        self.aliases = aliases or {}
        if execution_day is None:
            from hyol_run_context import current_run
            context=current_run()
            if (context is not None and Path(self.directory).resolve().is_relative_to(context.directory.resolve())):
                execution_day=getattr(context,'execution_day',None)
        self.day = execution_day if execution_day is not None else date.today().isoformat()
        try:
            if type(self.day) is not str or date.fromisoformat(self.day).isoformat()!=self.day:
                raise ValueError('invalid date')
        except (TypeError,ValueError) as exc:
            raise PendingError('原运行执行日期无效，保留断点') from exc
        self.path = self.directory / f"{self.day}.json"
        self.account_paths = {name: self.directory / self.day / f"{_scheduler().slug(self.aliases.get(name, name))}.json" for name in accounts}
        self.global_state = self._load(self.path, {"date": self.day, "stage": "recognize", "pending": [], "teams": {}, "tab_map": {}})
        self.accounts = {
            name: self._load(path, {"date": self.day, "account": self.aliases.get(name, name), "modules": {}, "pending": []})
            for name, path in self.account_paths.items()
        }
        from hyol_checkpoints import CheckpointError, restore_actions
        try:
            if restore_history:
                restore_actions(self)
        except CheckpointError as exc:
            raise PendingError(str(exc)) from exc

    @staticmethod
    def _load(path: Path, default: dict) -> dict:
        from hyol_checkpoints import CheckpointError, read_checkpoint
        try:
            value = read_checkpoint(path)
        except CheckpointError as exc:
            raise PendingError(str(exc)) from exc
        if value and value.get('date') != default['date']:
            raise PendingError(f'断点日期与文件不一致：{path}')
        return value or default

    @staticmethod
    def _save(path, data):
        hs = _scheduler()
        save_ledger_row(data, 'updated_at', hs.now_iso(), hs.atomic_json, path, data)

    def save_global(self) -> None:
        self._save(self.path, self.global_state)

    def _write_account(self, name, data):
        self._save(self.account_paths[name], data)

    def save_account(self, name: str) -> None:
        self._write_account(name, self.accounts[name])

    def _save_row(self, name, table, key, row):
        account = self.accounts[name]
        if table in account:
            save_ledger_row(account[table], key, row, self.save_account, name)
        else:
            save_ledger_row(account, table, {key: row}, self.save_account, name)

    def module_status(self, name: str, module: str) -> str:
        return str(self.accounts[name].get("modules", {}).get(module, {}).get("status", "new"))

    def set_module(self, name: str, module: str, status: str, detail: str = "") -> None:
        row = dict(status=status, detail=detail, updated_at=_scheduler().now_iso())
        self._save_row(name, "modules", module, row)
        # A read-only market probe cannot resolve a pending purchase.
        if status == "done" and (not module.startswith("market_") or detail == "coupon-only offers settled"):
            self.resolve_pending(name, module)

    def _pending(self, scope, module, detail=...):
        for i, row in enumerate(self.global_state.get("pending", ())):
            if (isinstance(row, dict) and row.get("scope") == scope and row.get("module") == module
                    and row.get("status") not in ("resolved", "cleared")
                    and (detail is ... or row.get("detail") == detail)):
                yield i

    def add_pending(self, scope: str, module: str, detail: str, retry_at: datetime | None = None) -> None:
        if next(self._pending(scope, module, detail), None) is not None:
            return
        when = retry_at or datetime.now().astimezone() + timedelta(minutes=10)
        item = dict(scope=scope, module=module, detail=detail, status="pending",
                    created_at=_scheduler().now_iso(), retry_at=when.isoformat(timespec="seconds"))
        rows = [*self.global_state.get("pending", ()), item]
        save_ledger_row(self.global_state, "pending", rows, self.save_global)

    def resolve_pending(self, scope: str, module: str, detail: str | None = None) -> int:
        """Keep every audit entry. Publish resolved rows only after a successful save."""
        matches = list(self._pending(scope, module, ... if detail is None else detail))
        if matches:
            rows = self.global_state["pending"].copy()
            now = _scheduler().now_iso()
            for index in matches:
                rows[index] = dict(rows[index], status="resolved", resolved_at=now)
            save_ledger_row(self.global_state, "pending", rows, self.save_global)
        return len(matches)

    def unresolved_pending_count(self, since: str | None = None) -> int:
        return sum(1 for row in self.global_state.get("pending", ())
                   if isinstance(row, dict) and row.get("status") not in ("resolved", "cleared")
                   and (since is None or str(row.get("created_at", "")) >= since))

    def action_status(self, name: str, action: str) -> str:
        return str(self.accounts[name].get("actions", {}).get(action, {}).get("status", "new"))

    def action_record(self, name: str, action: str) -> dict[str, object]:
        value = self.accounts[name].get("actions", {}).get(action, {})
        return dict(value) if isinstance(value, dict) else {}

    def set_action(self, name: str, action: str, status: str, detail: str = "") -> None:
        rows = self.accounts[name].get("actions", {})
        row = self._action_row(rows, name, action, status, detail)
        if status == 'done' and row.get('origin'):
            from hyol_checkpoints import resolve_action
            resolve_action(self, name, action, detail, save_receipt=lambda: self._save_row(name, "actions", action, row))
        else:
            self._save_row(name, "actions", action, row)

    def _action_row(self, actions, name, action, status, detail):
        previous = actions.get(action, {})
        if previous.get('checkpoint_conflict'):
            from hyol_checkpoints import _action_views, read_resolutions
            resolutions = read_resolutions(self.directory)
            if any(row.get('status') == 'pending' and row.get('origin', {}).get('token') not in resolutions
                   for row in _action_views(previous)[1:]):
                raise PendingError('动作存在多个未决来源，单次结果不能结清全部原动作：' + action)
        if previous.get('origin') and status == 'new':
            raise PendingError('跨日未决动作不能重置：' + action)
        row = dict(status=status, detail=detail, updated_at=_scheduler().now_iso())
        if previous.get('origin'):
            row['origin'] = previous['origin']
        if status != 'new' and previous.get('before_evidence'):
            row['before_evidence'] = previous['before_evidence']
        account = self.accounts[name]
        scope = account.get('continuation_scope')
        survival = action.startswith('survival_') and account.get('survival_operation_scope')
        if survival and status != 'new':
            marker = 'survival_second_run_started'
            second = row if action == marker else actions.get(marker, {})
            run = 2 if second.get('status') == 'done' else 1
            row['operation_id'] = previous.get('operation_id', f'{survival}:run_{run}:{action}')
        elif scope and not survival:
            row['operation_id'] = previous.get('operation_id', scope+':'+action)
        return row

    def set_market_offer(self, name: str, key: str, record: dict[str, object]) -> None:
        """Persist one date/batch/slot market quote without erasing old actions."""
        value = dict(record)
        value.setdefault("key", key)
        value["updated_at"] = _scheduler().now_iso()
        self._save_row(name, "market_offers", key, value)


def _native_store(store):
    return type(store) is StateStore and getattr(store.set_action, '__func__', None) is _SET_ACTION


def save_input_intent(store, name, action, evidence):
    """The first durable pending record must already identify its before image."""
    change = action, 'pending', 'written before click'
    if _native_store(store):
        row = store.accounts[name].get('actions', {}).get(action, {})
        if row.get('checkpoint_conflict'):
            raise PendingError('动作存在未处理的历史冲突，保留原始凭据：' + action)
        _commit_local(store, name, [change], (action, str(evidence)))
    else:
        store.set_action(name, *change)
        if isinstance(store.action_record(name, action), dict):
            store.accounts[name]['actions'][action]['before_evidence'] = str(evidence)
            store.save_account(name)


def save_local_transition(store, name, changes):
    """Commit a local transition once. Never batch independent input intents."""
    native = _native_store(store)
    if native:
        account = store.accounts[name]
        actions = account.get('actions', {})
        # Origin resolutions use a separate file. Check all reset keys before
        # attempting any of them, even when a resolution needs its own commit.
        for key, status, _ in changes:
            if actions.get(key, {}).get('origin'):
                if status == 'new':
                    raise PendingError('跨日未决动作不能重置：' + key)
                native = False
    if not native:
        for change in changes:
            store.set_action(name, *change)
        return
    _commit_local(store, name, changes)


def _commit_local(store, name, changes, proof=None):
    account = store.accounts[name]
    staged = dict(account.get('actions', {}))
    for change in changes:
        staged[change[0]] = store._action_row(staged, name, *change)
    if proof:
        staged[proof[0]]['before_evidence'] = proof[1]
    candidate = dict(account, actions=staged)
    store._write_account(name, candidate)
    # Existing runners can still hold the original actions dictionary.
    account.setdefault('actions', {}).update(staged)
    account['updated_at'] = candidate['updated_at']


_SET_ACTION = StateStore.set_action
