"""An exhausted, settled arena request is distinct from an unknown battle."""
import re


_WIN = re.compile(r'arena_attempt_victory_([1-9][0-9]*)')
_RANK = re.compile(r'arena_rankup_confirm_([1-9][0-9]*)_[1-9][0-9]*')
NOTICE_ONLY = 'post-battle confirmation disappeared; not used as victory proof'


def defeat_keys(index):
    return (f'arena_attempt_defeat_{index}', f'arena_defeat_confirm_{index}', f'arena_rankdown_confirm_{index}')


def _done(actions, key):
    row = actions.get(key)
    return isinstance(row, dict) and row.get('status') == 'done'


def defeated(actions, index):
    return any(_done(actions, key) for key in defeat_keys(index))


def counted_wins(actions, candidates=None):
    return sum(1 for key in (actions if candidates is None else candidates)
               if (match := _WIN.fullmatch(key)) and _done(actions, key) and not defeated(actions, match[1]))


def legacy_win(actions):
    # An aggregate marker was written together with the per-attempt win.
    # It cannot resurrect that same result after a rank-down invalidation.
    if any(_WIN.fullmatch(key) for key in actions):
        return False
    return _done(actions, 'arena_victory_1') or any(
        (match := _RANK.fullmatch(key)) and _done(actions, key) and actions[key].get('detail') != NOTICE_ONLY
        and not defeated(actions, match[1]) for key in actions)


def pending_arena(actions):
    return any(key.startswith(('arena_', 'daily_arena_')) and isinstance(row, dict)
               and row.get('status') == 'pending' for key, row in actions.items())


def exhausted_record(scheduler, account):
    state=scheduler.state
    request=state.global_state.get('arena_requests',{}).get(account.name,{})
    data=getattr(state,'accounts',{}).get(account.name,{})
    return exhausted_evidence(getattr(state,'day',''),request,data)


def tickets_empty(request):
    # Only older completed requests omitted the counter. A boolean is never a count.
    count = request.get('ticket_count_at_completion', 0 if request.get('status') == 'done' else None)
    return request.get('tickets_exhausted') is True and type(count) is int and count == 0


def exhausted_evidence(day, request, data):
    """Read old or current receipts without changing their original evidence."""
    if not day:return None
    actions=data.get('actions',{})
    proof=data.get('arena_quota_pending_rewards',{})
    if (request.get('status')!='quota_exhausted' or not tickets_empty(request)
            or request.get('home_returned') is not True
            or proof.get('unfinished_tasks_observed') is not True or not proof.get('evidence')
            or proof.get('day')!=day
            or pending_arena(actions)):
        return None
    settled={int(m[1]) for k,v in actions.items() if (m:=re.fullmatch(r'arena_casual_battle_(\d+)',k)) and v.get('status')=='done'}
    losses = {i for i in settled if defeated(actions, i)}
    wins = sum(_done(actions, f'arena_attempt_victory_{i}') for i in settled - losses)
    return dict(status='pending',task_completed=False,home_returned=True,completed=len(settled),
                verified_battles=len(settled),verified_wins=wins,verified_defeats=len(losses),
                tickets_remaining=0,rewards_pending=True,followup_check_due=False,
                outcome='quota_exhausted',outcome_label='战令已用尽',
                last_error='战令已用尽并回村；每日奖励条件未达成，继续后续任务',
                quota_evidence=proof['evidence'],home_evidence=request.get('home_evidence',''))
