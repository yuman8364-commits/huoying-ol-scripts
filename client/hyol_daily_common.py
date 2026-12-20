"""Checks shared by single-account, multi-account and training runs."""


from hyol_network_retry import RETRY_NUMBERS

_MAIL_PREFIX = 'mail_claim_all_network_'


def mail_claim_key(key):
    return key == 'mail_claim_all' or key.startswith(_MAIL_PREFIX)


def pending_mail_action(key, row):
    if not isinstance(key, str):
        return True
    if not (mail_claim_key(key) or key.startswith('mail_capacity_claim_')):
        return False
    return (not isinstance(row, dict) or row.get('status') not in ('new', 'done')
            or bool(row.get('checkpoint_conflict'))
            or (key.startswith(_MAIL_PREFIX) and key[len(_MAIL_PREFIX):] not in RETRY_NUMBERS))


def mail_recovery_pending(ledger):
    recovery = ledger.get('inventory_recovery')
    return 'inventory_recovery' in ledger and (not isinstance(recovery, dict) or recovery.get('status') != 'done')


def pending_mail(ledger):
    """An empty inbox cannot settle an interrupted transfer."""
    if not isinstance(ledger, dict) or mail_recovery_pending(ledger):
        return True
    actions = ledger.get('actions', {})
    return not isinstance(actions, dict) or any(pending_mail_action(k, v) for k, v in actions.items())


def ranking_verified(record):
    remaining = record.get('remaining')
    return record.get('zero_verified') is True and type(remaining) is int and remaining == 0


def task_evidence_verified(task, rec):
    """Receipt required to reuse an action even when the trip home is pending."""
    if task == 'ranking':
        return ranking_verified(rec)
    if task == 'daruma':
        from hyol_daruma_task import verified
        return verified(rec)
    if task == 'escort':
        from hyol_escort import verified
        return verified(rec)
    return True


def task_complete(task, rec, *, final=True, game_day=None):
    """A completed task must be backed by a settled receipt, including any special claims."""
    from hyol_checkpoints import complete
    if not complete(rec) or rec.get('followup_check_due'):
        return False
    if task == 'anniversary':
        from hyol_anniversary import request_satisfied
        return request_satisfied(rec)
    if final and task in ('puzzle', 'weekend'):
        from hyol_puzzle import weekend_verified
        return weekend_verified(rec, day=game_day, require_daruma=task == 'weekend')
    if final and task == 'training_record':
        return rec.get('all_goals_complete') is True
    return task_evidence_verified(task, rec)


def missing_activity_proof(task, rec):
    # A historical aggregate cannot authorize either a successful skip or a fresh action.
    if (task in ('weekend', 'puzzle', 'anniversary', 'daruma', 'training_record')
            and rec.get('task_completed') is True and rec.get('home_returned') is True):
        return not task_complete(task, rec if rec.get('status') == 'done' else dict(rec, status='done'))
    return False


SOLO_DEFAULTS = dict(training_arena_stop_policy='auto', arena_second_skill=False, grocery_items=())


def solo_options(source):
    return {key: getattr(source, key, default) for key, default in SOLO_DEFAULTS.items()}


def copy_solo_options(source, target):
    for key, value in solo_options(source).items():
        setattr(target, key, value)


def prohibit_purchase(scheduler):
    scheduler.config['AllowMarketPurchase'] = '0'
    scheduler.config['MarketDirectBuyVerified'] = '0'
    # The managed gate still verifies settings and active frames.
    scheduler.config['ManagedSafetyVerified'] = '1'
    scheduler.allow_purchase = scheduler.market_direct_buy_verified = False


def configure_scheduler(scheduler, options):
    copy_solo_options(options, scheduler)
    prohibit_purchase(scheduler)
    scheduler.daily_observation_enabled = True
    # A later scheduler must not re-enable focus changes from the persisted INI.
    scheduler.config['AutoForeground'] = '0'
    scheduler.auto_foreground = False


def run_with_task_deadline(runner, task):
    """Use a bounded task's own deadline in place of the idle pixel detector."""
    scheduler = runner.scheduler
    scope = getattr(scheduler, '_task_observation', None)
    scheduler._task_observation = None
    try:
        return task(runner)
    finally:
        if isinstance(scope, tuple):
            scope[2].reference = scope[2].changed_at = None
        scheduler._task_observation = scope


def checkpoint(runner, record, **fields):
    """Commit exactly one transition before starting the next action."""
    record.update(fields)
    runner.save()


def pending(runner, record, detail, **fields):
    checkpoint(runner, record, status='pending', **fields, last_error=detail)


def skip_closed_activity(runner, task, record, *, home_verified=False):
    if task != 'anniversary' or record.get('availability', {}).get('status') != 'not_open':
        return False
    if not home_verified:
        runner.return_to_main()
    checkpoint(runner, record, status='skipped', task_completed=False, home_returned=True, last_error='')
    return True


def pending_action_tasks(actions, account_name, routes):
    """Visit the ledger once, retaining task priority and receipt check order."""
    if not isinstance(actions, dict):
        return
    pending = [(key, row) for key, row in actions.items()
               if isinstance(row, dict) and row.get('status') == 'pending']
    if not pending:
        return
    from hyol_manual_continuation import quarantined_external_action
    for task, prefixes in routes:
        if any(key.startswith(prefixes) and not quarantined_external_action(row, account_name)
               for key, row in pending):
            yield task


def at_leaf(s, frame, account=None):
    from hyol_navigation import LEAF_NAME_ROI
    return (s.main_ready(frame) and (account is None or s.verify_identity(account, frame)[0])
            and s.template('leaf_village_name_current.bmp', LEAF_NAME_ROI, frame, threshold=.92)[0])
