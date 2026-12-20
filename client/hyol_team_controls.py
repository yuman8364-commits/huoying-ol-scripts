"""Per-account automatic combat and the captain's x2 control."""
import time
import hyol_scheduler as hs

SPEED_ROI = (1260,890,1335,975)
AUTO_ANCHORS = list(hs.AUTO_ASSETS)


def request_auto(s, account, action, **checks):
    return s.click_template(account, 'battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, 29, 29, action,
                            ['battle_auto_off.bmp'], **checks)


def team_result(s, frame, *, sealed=False, probe_both=True):
    # Team settlement probes both overlays. Independent mode stops at a result.
    result = s._team_result_template(frame)
    if sealed and hs.visible(s, 'sealed_victory.bmp', (790,330,1160,630), frame):
        result = 'team_result_confirm.bmp'
    reward = (probe_both or not result) and s._team_reward_result_visible(frame)
    return result, result or (hs.TEAM_REWARD_RESULT_TEMPLATE if reward else None)


def member_names(values):
    return isinstance(values, (list, tuple)) and all(isinstance(name, str) and name for name in values)


def same_named_members(current, expected):
    return (member_names(current) and member_names(expected) and len(current) == len(expected)
            and len(set(current)) == len(current) and set(current) == set(expected))


def bound_members(s, names, missing):
    accounts = {s._bound_identity_names.get(a.index): a for a in s.accounts}
    hs.pending_if(any(name not in accounts for name in names), missing)
    return accounts


def observation_frames(s, count=3, interval=.35, *, first=..., check_stop=False, read=None):
    """Read one fresh frame per observation. Never wait after cancellation or early exit."""
    for index in range(count):
        if index and interval is not None:
            s.wait_interruptible(interval)
        if check_stop:
            s.check_stop()
        if not index and first is not ...:
            yield first
        else:
            yield s.capture() if read is None else read()


def captain_proof(driver, frame, label, phase='verified'):
    return str(driver.scheduler.save_raw_evidence(frame, driver.account, label, phase))


def managed_verified(rec):
    return (isinstance(rec, dict) and rec.get('status') == 'done' and rec.get('task_completed') is True
            and bool(rec.get('evidence')) and not rec.get('followup_check_due'))


def combat_visible(s, frame):
    return s._battle_auto_on_visible(frame) or hs.visible(s, 'battle_auto_off.bmp',hs.BATTLE_AUTO_ROI,frame)


def finished_visible(s, frame, task=None):
    return (s._team_result_template(frame) or s._team_reward_result_visible(frame)
            or s.template('group_return_game_current.bmp',(1110,750,1380,890),frame,threshold=.90)[0]
            or task=='bond'
            and hs.visible(s, 'bond_points_body_20261030.bmp',(835,365,1070,430),frame,threshold=.98)
            and hs.visible(s, 'bond_points_label_20261030.bmp',(870,545,1000,610),frame,threshold=.98))


def bond_member_loading_visible(s, frame):
    return (hs.visible(s, 'bond_member_loading_wait_20261030.bmp',(800,425,1130,485),frame,threshold=.98)
            and hs.visible(s, 'bond_member_loading_bar_20261030.bmp',(720,525,990,600),frame,threshold=.98))


def member_loading_visible(s, frame):
    from PIL import Image
    if not isinstance(frame,Image.Image):
        return False
    return (hs.visible(s, 'team_member_loading_text_20261104.bmp',(800,350,1140,440),frame,threshold=.98)
            and hs.visible(s, 'team_member_loading_bar_20261104.bmp',(600,510,1340,590),frame,threshold=.98))


def defer_preinput_loading(owner, driver, control, member, name, task, battle, base, action, before):
    """A vanished auto target on a proven loading page authorizes observation only."""
    s=owner.scheduler
    if type(before) is not int or s.content_click_count!=before or s.state.action_status(member.name,action)!='new':
        return False
    s.ensure_window()
    frame=s.capture()
    if s._generic_active_tab_x(frame)!=member.tab_x or not member_loading_visible(s,frame):
        return False
    wait=control.setdefault('member_loading_waits',{}).setdefault(name,dict(started_at=time.time()))
    hs.pending_if(time.time()-wait['started_at']>120, '该账号原战斗加载120秒仍未完成：'+str(member.index))
    wait['evidence']=str(s.save_raw_evidence(frame,member,base+'_member_loading','observed'))
    control['all_members_checked']=False
    driver.next_poll_seconds=1
    owner.save()
    s.event('pipeline_member_auto_transition_wait',member,task=task,battle=battle,
            evidence=wait['evidence'],content_clicks=0,battle_credit=False,
            detail='自动按钮点击前已转入本场加载页；确认未发出输入，保留原战斗和自动状态等待')
    return True


def _combat_auto(s, frame, task):
    if not finished_visible(s, frame, task):
        if s._battle_auto_on_visible(frame):
            return True
        if hs.visible(s, 'battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, frame):
            return False
    return None


def _record_auto(owner, control, name, member, frame, label, *, ended=False, requested=False, **status):
    proof = str(owner.scheduler.save_raw_evidence(frame, member, label, 'observed' if ended else 'verified'))
    if ended:
        row = dict(auto_on=None, battle_ended=True, finished_evidence=proof)
        if requested:
            row['enable_requested'] = True
    else:
        row = dict(auto_on=True, evidence=proof)
    row['at'] = hs.now_iso()
    control['members'][name] = row
    control.update(status)
    owner.save()
    return proof


def ensure_bond_captain(owner, driver, rec, frame):
    s,account=owner.scheduler,driver.account
    auto = _combat_auto(s, frame, 'bond')
    if auto is None:
        return frame
    battle=rec.get('completed',0)+1
    name=s._bound_identity_names.get(account.index)
    hs.pending_if(not name or name!=driver.slot.get('owner',name), '羁绊队长身份未绑定')
    control=rec.setdefault('combat_controls',{}).setdefault(str(battle),dict(members={}))
    control.update(scope='captain',leader_speed_policy='not_available',all_members_checked=False)
    if not auto:
        action=f'pipeline_{owner.record["id"]}_bond_{battle}_auto_'+hs.slug(name)
        hs.pending_if(s.state.action_status(account.name,action)!='new', '队长原自动开启尚未核实，不重复切换')
        hs.require_observation(request_auto(s, account, action), '队长自动战斗控件变化')
        if not s._wait_battle_auto_on(5):
            frame=s.capture()
            if finished_visible(s,frame,'bond'):
                proof = _record_auto(owner, control, name, account, frame, f'bond_{battle}_captain_finished_after_auto',
                                     ended=True, requested=True, captain_checked=True, captain_auto=False, captain_finished=True)
                s.event('pipeline_bond_captain_finished_after_auto_request',account,battle=battle,evidence=proof,
                        detail='自动开启复核期间本场已结束；仅记录真实结算，不推定自动已开')
                return frame
            raise hs.PendingError('队长自动战斗开启尚未确认')
        s.commit_action(account,action,'队长自动战斗开启已确认')
        frame=s.capture()
    if control['members'].get(name,{}).get('auto_on') is not True:
        proof = _record_auto(owner, control, name, account, frame, f'bond_{battle}_captain_auto',
                             captain_auto=True, captain_checked=True)
        s.event('pipeline_bond_captain_auto_verified',account,battle=battle,evidence=proof,
                detail='仅检查队长，不切换队员')
    return frame


def ensure(owner, driver, task, rec, frame):
    s, leader = owner.scheduler, driver.account
    if task=='bond':return ensure_bond_captain(owner,driver,rec,frame)
    auto = _combat_auto(s, frame, task)
    if auto is None:
        return frame
    members = driver.slot.get('members', ())
    missing = '全员自动检查缺少对应账号标签，不以队长代替队员'
    hs.require_observation(members, missing)
    bound = bound_members(s, members, missing)
    battle = rec.get('completed',0)+1
    base = f'pipeline_{owner.record["id"]}_{task}_{battle}'
    control = rec.setdefault('combat_controls',{}).setdefault(str(battle),dict(members={}))
    speed_available = task != 'arena'
    known = control.get('members',{})
    remaining = [name for name in members if known.get(name, {}).get('auto_on') is not True
                 and known.get(name, {}).get('battle_ended') is not True]
    x2 = speed_available and s.template('battle_speed_x2.png', SPEED_ROI, frame, threshold=.84)[0]
    if not remaining and auto and (not speed_available or x2):
        return frame  # Same battle: inspect only the captain, no member tab visits.
    if speed_available and not x2:
        hs.require_observation(s.template('battle_speed_x1.png',SPEED_ROI,frame,threshold=.84)[0], '队长战斗速度未知，未确认x2')
        action=base+'_leader_speed_x2'
        hs.pending_if(s.state.action_status(leader.name,action)=='pending', '队长原x2切换仍未决，不重复切换')
        hs.require_click(s, leader, 'battle_speed_x1.png', SPEED_ROI, 14, 14, action, AUTO_ANCHORS,
                         threshold=.84, anchor_threshold=.90, missing='队长x1控件变化，x2待核实')
        hs.require_observation(s.wait_template('battle_speed_x2.png',SPEED_ROI,5,threshold=.84), '队长x2切换已发送，但尚未确认')
        s.commit_action(leader,action,'已确认队长战斗速度x2')
        frame=s.capture()
        auto = None  # The speed change replaced the captain's frame.
    if speed_available:
        control['leader_x2_evidence']=str(s.save_raw_evidence(frame,leader,base+'_leader_x2','verified'))
        s.event('pipeline_leader_x2_verified',leader,task=task,battle=battle,
                evidence=control['leader_x2_evidence'])
    else:
        control['leader_speed_policy']='not_available'
    owner.save()
    deferred=False
    try:
        leader_name=s._bound_identity_names.get(leader.index)
        if leader_name not in remaining and not (auto if auto is not None else s._battle_auto_on_visible(frame)):
            remaining.insert(0,leader_name)
        for name in remaining:
            member=bound[name]
            frame=s.switch_account(member,verify=False)
            deadline=time.monotonic()+20
            while True:
                s.check_stop()
                if s._battle_auto_on_visible(frame):
                    evidence = _record_auto(owner, control, name, member, frame, base+'_auto_on')
                    s.event('pipeline_member_auto_verified',member,task=task,battle=battle,evidence=evidence)
                    break
                if hs.visible(s, 'battle_auto_off.bmp',hs.BATTLE_AUTO_ROI,frame):
                    action=base+'_auto_'+hs.slug(name)
                    hs.pending_if(s.state.action_status(member.name,action)=='pending', '该账号原自动战斗开启仍未决：'+str(member.index))
                    before=getattr(s,'content_click_count',None)
                    try:
                        sent = request_auto(s, member, action)
                    except (hs.SafetyError,hs.PendingError):
                        if defer_preinput_loading(owner,driver,control,member,name,task,battle,base,action,before):
                            deferred=True
                            break
                        raise
                    hs.require_observation(sent, '自动战斗按钮变化：'+str(member.index))
                    if not s._wait_battle_auto_on(5):
                        frame=s.capture()
                        if finished_visible(s,frame,task):
                            _record_auto(owner, control, name, member, frame, base+'_finished_after_auto_request',
                                         ended=True, requested=True)
                            break
                        raise hs.PendingError('该账号自动战斗未确认开启：'+str(member.index))
                    s.commit_action(member,action,'已确认该账号自动战斗开启')
                elif control['members'].get(name, {}).get('auto_on') is True:
                    break  # Same battle; keep the member's previously verified auto proof.
                elif finished_visible(s,frame,task):
                    _record_auto(owner, control, name, member, frame, base+'_finished_before_auto_observation', ended=True)
                    break
                elif member_loading_visible(s, frame):
                    wait=control.setdefault('member_loading_waits',{}).setdefault(name,dict(started_at=time.time()))
                    wait['evidence']=str(s.save_raw_evidence(frame,member,base+'_member_loading','observed'))
                    control['all_members_checked']=False
                    owner.save()
                    hs.pending_if(time.time()-wait['started_at']>120, '该账号原羁绊战斗加载120秒仍未完成：'+str(member.index))
                    driver.next_poll_seconds=3
                    deferred=True
                    s.event('pipeline_member_auto_loading_wait',member,task=task,battle=battle,
                            evidence=wait['evidence'],detail='等待该成员原战斗加载；尚未确认其自动状态')
                    break
                elif time.monotonic()>=deadline:
                    control.setdefault('member_unverified',{})[name]=dict(evidence=str(s.save_raw_evidence(
                        frame,member,base+'_auto_unverified','pending')),at=hs.now_iso())
                    owner.save()
                    raise hs.PendingError('该账号20秒内尚未确认自动战斗：'+str(member.index))
                s.wait_interruptible(.35)
                frame=s.capture()
            if deferred:
                break
        all_auto=all(control['members'].get(name,{}).get('auto_on') is True for name in members)
        control.update(all_members_auto=all_auto,all_members_checked=not deferred,checked_at=hs.now_iso())
        owner.save()
        if not deferred:
            s.event('pipeline_all_members_auto_verified' if all_auto else 'pipeline_all_members_checked',leader,task=task,battle=battle,
                    member_count=len(members),members=list(members))
    finally:
        frame=s.switch_account(leader,verify=False)
    return frame
