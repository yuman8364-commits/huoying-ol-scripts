"""Bounded, visually guarded retries for user-authorized network failures."""
import time

from hyol_errors import PendingError

RETRY_NUMBERS = ('1', '2', '3')


def read_chain(s, account, label):
    """Validate the entire target before mutating its budget or confirming a result."""
    ledger = s.state.accounts[account.name]
    if (not isinstance(ledger, dict) or not isinstance(actions := ledger.get('actions', {}), dict)
            or not isinstance(records := ledger.get('network_retries', {}), dict)):
        raise PendingError('网络重试断点格式异常：' + label)
    numbered, conflicts = {}, []
    prefix = label + '_network_'
    for key, row in actions.items():
        if not isinstance(key, str):
            raise PendingError('动作标识格式异常：' + label)
        if key != label and not key.startswith(prefix):
            continue
        if not isinstance(row, dict) or row.get('status') not in ('new', 'pending', 'done'):
            raise PendingError('网络重试动作格式异常，保留断点：' + label)
        if row.get('checkpoint_conflict'):
            conflicts.append(key)
        if key != label:
            suffix = key[len(prefix):]
            if suffix not in RETRY_NUMBERS:
                raise PendingError('原网络重试链超过安全预算，保留断点：' + label)
            if row['status'] != 'new':
                numbered[int(suffix)] = row
    if conflicts:
        s.event('network_retry_conflict', account, target=label, conflicts=conflicts)
        raise PendingError('动作存在多个未决来源，领取/重试前停止并保留原预算：' + ', '.join(conflicts))
    rec = records.get(label, {})
    if label in records and (not isinstance(rec, dict) or type(rec.get('attempts')) is not int
                             or not 0 <= rec['attempts'] <= 3):
        raise PendingError('网络重试预算格式异常，保留断点：' + label)
    return ledger, rec, numbered


def run(s, account, label, title, succeeded, ready, click):
    ledger, rec, numbered = read_chain(s, account, label)
    attempts = rec.get('attempts') or int(s.state.action_status(account.name, label) == 'pending')
    if not rec:
        ledger.setdefault('network_retries', {})[label] = rec
    rec['attempts'] = max(attempts, max(numbered, default=0))
    day = getattr(s.state, 'day', None)
    if isinstance(day, str):
        rec.setdefault('source_day', day)
    started = time.monotonic()
    last_click = started if rec['attempts'] else started - 10
    while time.monotonic() - started < 45:
        s.check_stop()
        if succeeded():
            s.commit_action(account, label, title + '结果已正向确认')
            for number in range(1, rec['attempts'] + 1):
                attempt_label = f'{label}_network_{number}'
                if s.state.action_status(account.name, attempt_label) == 'pending':
                    s.commit_action(account, attempt_label, '重试链最终结果已确认')
            rec['verified'] = True
            s.state.save_account(account.name)
            return
        if time.monotonic() - last_click >= 10:
            if rec['attempts'] >= 3:
                break
            if ready():
                # Persist BEFORE input; interruption cannot reset the click budget.
                rec['attempts'] += 1
                rec['verified'] = False
                s.state.save_account(account.name)
                s.event('daily_network_retry', account, target=label, attempt=rec['attempts'],
                        detail=f'{title}：第{rec["attempts"]}/3次点击，间隔至少10秒')
                if not click(f'{label}_network_{rec["attempts"]}'):
                    raise PendingError('游戏报错：' + title + '按钮在复核时消失，已停止')
                last_click = time.monotonic()
        s.wait_interruptible(.5)
    s.save_raw_evidence(s.capture(), account, label + '_network_failed', 'pending')
    raise PendingError(f'游戏报错：{title}点击{rec["attempts"]}/3次后仍未确认结果（最多等待45秒）')
