"""Current-window execution uses the selected browser tab, without role OCR."""
import hashlib


def enabled(context):
    return getattr(context, 'current_tab_only', False) is True


def install(s, context):
    import hyol_scheduler as hs
    row = context.binding
    if not row or row.get('selection_mode') != 'current_tab' or len(row['mapping']) != 1:
        raise hs.PendingError('当前标签的运行记录不完整')
    context.check_window(s)
    slot, owner = next(iter(row['mapping'].items()))
    account = hs.Account(slot, owner, row['centers'][slot - 1])
    s.accounts, s.by_name = [account], {owner: account}
    s.state = hs.StateStore([owner], directory=context.directory, restore_history=False,
                           execution_day=context.execution_day)
    s.available_account_names = s.joint_identity_bound = {owner}
    s.config['TabXs'] = ','.join(map(str, row['centers']))
    s.state.global_state.update(tab_map={owner: account.tab_x},
                               verified_solo_tab_map={owner: account.tab_x})
    s.state.save_global()
    s.current_account_only, s.generic_current_tab_x = owner, account.tab_x
    s.active, s._capture_account = account, account
    s._capture_binding_probe, s._verified_current_mask = False, None
    s._current_tab_selection = dict(owner=owner, slot=slot, tab_x=account.tab_x,
                                    centers=tuple(row['centers']), hwnd=context.hwnd, pid=context.pid)
    s.account_logs = {owner: hs.JsonlLogger(hs.LOGS / 'accounts' / (hs.slug(owner) + '.jsonl'))}
    return account


def verify(s, account, frame):
    """Validate the selected window/tab; do not inspect the account name strip."""
    import hyol_scheduler as hs
    from hyol_multi_solo import tab_close_positions, active_tab_centers
    row = getattr(s, '_current_tab_selection', None)
    if not isinstance(row, dict) or account.name != row['owner'] or account.tab_x != row['tab_x']:
        return False, {}
    context = getattr(s, 'run_context', None)
    if context:
        context.check_window(s)
    if (s.hwnd != row['hwnd'] or hs.Win32.pid(s.hwnd) != row['pid']
            or hs.Win32.foreground() != s.hwnd or hs.Win32.game_windows() != [s.hwnd]
            or getattr(frame, '_hyol_chrome_only', False)):
        return False, {}
    try:
        selected = (tuple(active_tab_centers(tab_close_positions(frame))) == row['centers']
                    and s._generic_active_tab_x(frame) == row['tab_x'])
    except (hs.PendingError, hs.SafetyError):
        return False, {}
    return bool(selected), {account.name: 1.0} if selected else {}


def select(s, account):
    import hyol_scheduler as hs
    s.check_stop()
    frame = s.capture()
    if not verify(s, account, frame)[0]:
        raise hs.PendingError('当前游戏窗口或选中标签已变化，未切换其他标签')
    if s.offline_dialog_visible(frame):
        raise hs.AccountOffline(account, '当前标签已掉线')
    s.active = account
    s.event('current_tab_selected', account, detail='按当前选中标签执行，不读取账号昵称')
    return frame


def prepare(s, scope):
    import hyol_scheduler as hs
    from hyol_accounts import game_session_token
    from hyol_checkpoints import read_checkpoint
    from hyol_multi_solo import tab_close_positions, active_tab_centers
    from hyol_navigation import return_to_leaf
    from hyol_preparation import prepare_home_startup, hide_first_world
    context = s.run_context
    if scope['scope'] != 'current' or not enabled(context):
        raise hs.SafetyError('当前标签执行范围无效')
    frame = s.capture()
    markers = tab_close_positions(frame)
    centers = tuple(active_tab_centers(markers))
    s.config['TabXs'] = ','.join(map(str, centers))
    active = s._generic_active_tab_x(frame)
    for _ in range(2):
        s.wait_interruptible(.15)
        fresh = s.capture()
        if tab_close_positions(fresh) != markers or s._generic_active_tab_x(fresh) != active:
            raise hs.PendingError('开始时当前标签布局变化，未发送游戏操作')
        frame = fresh
    slot = centers.index(active) + 1
    token = game_session_token(s)
    path = context.directory / 'current_tab.json'
    previous = read_checkpoint(path)
    if previous and (previous.get('session_token') != token or previous.get('slot') != slot
                     or tuple(previous.get('centers', ())) != centers):
        raise hs.PendingError('原轮的窗口或标签已变化，保留原动作记录')
    owner = previous.get('owner')
    if not owner:
        # A retry of a former name-based current-window run keeps its ledger
        # owner. The saved key is bookkeeping, not a new nickname comparison.
        refs = read_checkpoint(context.directory / 'account_identities.json')
        old_map = s.state.global_state.get('tab_map', {})
        candidates = [name for name, x in old_map.items() if x == active]
        owner = (candidates[0] if len(candidates) == 1 else next(iter(refs)) if len(refs) == 1
                 else 'tab_' + hashlib.sha256((token + ':' + str(slot)).encode()).hexdigest()[:24])
    hs.atomic_json(path, dict(selection_mode='current_tab', session_token=token, slot=slot,
                              centers=list(centers), owner=owner))
    context.remember(centers, {slot: owner}, {}, {slot: frame}, {}, {})
    context.binding.update(selection_mode='current_tab', prepared_leaf_verified=False)
    account = install(s, context)
    row = dict(tab_index=slot, account=owner, status='pending', leaf_verified=False,
               preparation_attempts=1, navigation_clicks=0, selection_mode='current_tab',
               before_evidence=str(s.save_raw_evidence(frame, account, 'prepare_current_tab', 'pending')))
    s._preparation_rows = {slot: row}
    before = s.content_click_count
    try:
        if not s.healthy(frame):
            raise hs.PendingError('当前标签游戏画面尚未加载')
        if s.offline_dialog_visible(frame):
            raise hs.AccountOffline(account, '当前标签已掉线')
        frame = prepare_home_startup(s, account, frame, row)
        if return_to_leaf(s, account, allow_pending_navigation=True) is not True:
            raise hs.PendingError('当前标签回木叶村尚未确认')
        proof = s.state.accounts[owner]['navigation']['return_leaf']
        row.update(status='ready', leaf_verified=True, evidence=proof['evidence'],
                   samples=list(proof.get('samples', ())))
        hide_first_world(s, account, s.capture(), row)
        context.binding.update(prepared_leaf_verified=True,
            prepared_accounts={owner: dict(evidence=row['evidence'], samples=row['samples'])})
    except hs.AccountOffline as exc:
        row.update(status='offline', reason=str(exc))
    except hs.PendingError as exc:
        row.update(status='pending', reason=str(exc))
    except hs.SafetyError as exc:
        row.update(status='blocked', reason=str(exc))
        raise
    finally:
        row['navigation_clicks'] = s.content_click_count - before
        s.event('preparation_account_result', account, **{k: v for k, v in row.items()
                if k not in ('account', 'tab_index')})
    return [row]
