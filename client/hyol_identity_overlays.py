"""Reveal a hidden identity by closing only positively recognized UI overlays."""
import hashlib
import time
import uuid

import hyol_scheduler as hs


def _trial_notice_fingerprint(frame):
    mask = hs.identity_text_mask(frame.crop((875,630,1080,658)),threshold=210)
    return hashlib.sha256(mask.tobytes()).hexdigest() if int(mask.sum()) >= 30 else None


def _same_pending_notice(s, row, expected):
    if expected[0] != 'arena_trial_notice':
        return True
    fingerprint = row.get('notice_fingerprint')
    if fingerprint is None:
        from PIL import Image
        try:
            with Image.open(row['before_evidence']) as before:
                observed = inspect(s,before.convert('RGB'))
            if observed and observed[0] == 'arena_trial_notice':
                fingerprint = observed[7]
        except (KeyError,OSError):
            return True
    return fingerprint is None or fingerprint == expected[7]


def clear_hover_preview(s):
    """Move off a tooltip into the live-proven empty arena area; no clicks."""
    if (getattr(s,'no_content_clicks',True) or getattr(s,'_identity_observation_only',False)
            or not isinstance(getattr(s,'hwnd',None),int) or not s.hwnd):
        return False
    s.ensure_window()
    s.check_input_pause()
    if hs.Win32.foreground()!=s.hwnd:
        raise hs.SafetyError('清除悬浮说明前游戏窗口失去前台，未移动鼠标')
    hs.Win32.move(*s.screen_point(550,200))
    s.wait_interruptible(.2)
    return True


_NOTICE_X = 'login_update_notice_close_core_current.bmp'
_LOBBY_X = (1585,77,1685,177)
_ARENA_BUTTONS = (('arena_ranked_button_current.bmp',(521,719,851,919)),
                  ('arena_casual_button_current.bmp',(760,719,1050,919)))
_PROMPT = (600,350,1300,800)
# A positive anchor requires its matching control. Preserve the first visible
# layer even if its close button is missing, never falling through to another.
_SHELLS = (
    ('daily_practice', ('daily_practice_title_core_20261029.bmp',(1100,150,1260,260)),
     _NOTICE_X, (1370,200,1460,280), (12,12)),
    ('recharge_activity', ('interference_recharge_title_20261022.bmp',(900,235,1250,325)),
     'interference_recharge_close_20261022.bmp', (1290,285,1350,350), (13,14)),
    ('public_team_room', ('team_public_room_title_current.bmp',(900,230,1100,315)),
     'team_room_close.bmp', (1360,250,1450,340), (20,20), ('team_create_button.bmp',(951,650,1301,850))),
    ('hot_spring_exit_prompt', ('hot_spring_leave_prompt_text.bmp',_PROMPT),
     'hot_spring_leave_confirm.bmp', _PROMPT, (45,22)),
    ('home_exit_prompt', ('home_leave_prompt_text.bmp',_PROMPT),
     'hot_spring_leave_confirm.bmp', _PROMPT, (45,22)),
    ('hot_spring', ('hot_spring_title_current.bmp',(780,230,1100,430)),
     'hot_spring_panel_close.bmp', (550,70,1650,450), (20,20)),
    ('story_instance', ('story_instance_title_current.bmp',(750,230,1000,320)),
     'story_instance_close_current.bmp', (1380,250,1480,330), (18,18),
     ('story_instance_elite_current.bmp',(960,240,1160,320))),
    ('training_record', ('training_record_title.bmp',(390,120,770,280)),
     'training_record_close.bmp',(1350,215,1420,290),(14,14)),
    ('black_market', ('market_anchor.bmp',(651,69,1251,319)),
     'market_close.bmp',(1301,219,1919,369),(15,15)),
    ('welfare', ('welfare_title_current.bmp',(1120,230,1320,380)),
     'welfare_close_current.bmp',(1320,250,1450,350),(15,15)),
    ('mail', ('mail_ready_anchor.bmp',(801,199,1101,369)),
     'mail_close.bmp',(1300,230,1420,350),(15,15)),
)


def _control(s, frame, kind, name, roi, offset, *, valid=True, check_battle=False, trial=False, fallback=None):
    match = hs.locate_template(s, name, roi, frame, .98)
    if not match[0] and fallback:
        name, offset = fallback
        match = hs.locate_template(s, name, roi, frame, .98)
    extra = (_trial_notice_fingerprint(frame),) if trial else ()
    if not valid or not match[0] or (trial and extra[0] is None) or (check_battle and s._battle_hud_visible(frame)):
        return ('blocked_'+kind,)
    return kind, name, roi, *offset, match[2], match[3], *extra


def inspect_arena_entry_notice(s, frame):
    """Recognize informational arena dialogs independently of the obscured lobby."""
    title = hs.visible(s, 'arena_season_notice_title_20261101.bmp', (830,310,1090,390), frame, .98)
    body = hs.visible(s, 'arena_season_notice_body_20261101.bmp', (825,375,1130,435), frame, .98)
    if title or body:
        return _control(s, frame, 'arena_season_notice', 'arena_season_notice_confirm_20261101.bmp',
                        (890,675,1040,735), (40,10), valid=title and body)
    if hs.visible(s, 'arena_rankup_notice_body_20261031.bmp', (800,360,1150,430), frame, .98):
        return _control(s, frame, 'arena_rankup_notice', 'arena_rankup_notice_confirm_core_20261031.bmp',
                        (875,650,1030,725), (32,11))
    if hs.visible(s, 'arena_trial_notice_title_current.bmp', (780,270,1190,390), frame, .98):
        return _control(s, frame, 'arena_trial_notice', 'arena_trial_notice_close_current.bmp',
                        (1190,290,1290,390), (11,11), trial=True)
    return None


def inspect_bond_shell(s, frame):
    """Recognize only finished points and the idle lobby for leaving Bond."""
    partial = False
    for stamp, body_roi, label_roi in (('20261031',(850,395,1090,455),(870,565,1030,640)),
                                       ('20261030',(835,365,1070,430),(870,545,1000,610))):
        body = hs.visible(s, f'bond_points_body_{stamp}.bmp', body_roi, frame, .98)
        points = hs.visible(s, f'bond_points_label_{stamp}.bmp', label_roi, frame, .98)
        if body or points:
            partial = True
            result = _control(s, frame, 'bond_points_result', 'bond_points_close_core_20261030.bmp',
                              (1190,285,1290,390), (12,12), valid=body and points)
            if result[0]=='bond_points_result':
                return result
    if partial:
        return ('blocked_bond_points',)
    ready = hs.visible(s, 'bond_ready_anchor.bmp',(1000,200,1500,450),frame,.98)
    match = hs.visible(s, 'bond_match_battle.bmp',(650,700,1050,900),frame,.98)
    if not (ready and match):
        return None
    if s._battle_hud_visible(frame) or hs.any_visible(s, frame, (
            ('arena_matching_anchor.bmp',(601,349,1201,751)), ('arena_loading_anchor.bmp',hs.ARENA_LOADING_ROI)), .98):
        return ('blocked_bond_lobby',)
    result = _control(s, frame, 'bond_idle_lobby', _NOTICE_X, (1550,80,1700,165), (12,12))
    return result if result[0]=='bond_idle_lobby' else ('blocked_bond_lobby',)


def inspect(s, frame):
    from hyol_navigation import content_loading_visible
    if content_loading_visible(s, frame):
        return ('blocked_content_loading',)
    # Rank notices also contain "积分". Their full arena-specific body must
    # take priority over a partial Bond points-label match on the same frame.
    arena_notice = inspect_arena_entry_notice(s, frame)
    if arena_notice is not None:
        return arena_notice
    bond=inspect_bond_shell(s,frame)
    if bond is not None:return bond
    from hyol_quiz import result_visible
    if result_visible(s,frame):
        # A quiz result can still contain an unclaimed reward. Only its own
        # task handler may reconcile it; identity discovery must not close it.
        return ('blocked_quiz_finished',)
    title = hs.visible(s, 'login_update_notice_title_current.bmp', (900,380,1230,490), frame, .98)
    body = hs.visible(s, 'login_update_notice_body_current.bmp', (760,550,1040,640), frame, .98)
    # Custom adapters retain their full diagnostic probe sequence.
    plain = hs.plain_templates(s, frame)
    if title or body or not plain:
        notice = _control(s, frame, 'update_notice', _NOTICE_X, (1350,415,1425,490), (12,12), valid=title and body)
        if title or body:
            return notice
    for kind, anchor, button, roi, offset, *secondary in _SHELLS:
        if not hs.visible(s, *anchor, frame, .98):
            if not plain and kind in ('training_record','black_market','welfare','mail'):
                s.template(button, roi, frame, threshold=.98)
            continue
        if secondary and not hs.any_visible(s, frame, secondary, .98):
            continue
        # Only the verified welfare title authorizes its alternative opaque X.
        return _control(s, frame, kind, button, roi, offset, check_battle=kind == 'story_instance',
                        fallback=(_NOTICE_X, (12,12)) if kind == 'welfare' else None)
    if hs.visible(s, 'survival_anchor.bmp',(201,69,601,419),frame,.95):
        # A stopped run can leave the full-screen map covering the name.
        # Close the ready map only; battle/result controls keep it blocked.
        blocked = hs.any_visible(s, frame, (
            ('survival_result_confirm.bmp',(701,519,1151,819)),
            ('survival_reward_result_confirm.bmp',(701,569,1151,819)),
            ('survival_fight_start.bmp',(751,169,1151,419)),
            ('survival_fight_start_core.bmp',(751,169,1151,419))), .98)
        if s._battle_hud_visible(frame) or blocked:
            return ('blocked_survival_lobby',)
        return _control(s, frame, 'survival_lobby', 'market_close.bmp', _LOBBY_X, (15,15),
                        fallback=('survival_close.bmp', (15,15)))
    if hs.visible(s, 'arena_ready_anchor.bmp',(851,199,1451,449),frame,.98):
        blocked = hs.any_visible(s, frame, (
            ('arena_matching_anchor.bmp',(601,349,1201,751)),
            ('arena_loading_anchor.bmp',hs.ARENA_LOADING_ROI),
            ('arena_result_confirm.bmp',(651,449,1151,829)),
            ('arena_defeat_confirm.bmp',(801,580,1101,760)),
            ('arena_rankup_confirm.bmp',(801,600,1101,760)),
            ('arena_rankdown_banner.bmp',(700,220,1250,430))), .98)
        waiting=getattr(s,'_arena_waiting_battle_visible',None)
        hud=getattr(s,'_battle_hud_visible',None)
        if blocked or (callable(waiting) and waiting(frame)) or (callable(hud) and hud(frame)):
            return ('blocked_arena_lobby',)
        return _control(s, frame, 'arena_lobby', 'market_close.bmp', _LOBBY_X, (15,15),
                        valid=hs.any_visible(s, frame, _ARENA_BUTTONS, .98))
    # Preparation and identity discovery share the same positively enrolled
    # shell pairs, including a ninja screen covering the role name. Keep the
    # existing overlay journal, tab custody and fresh click guard for these
    # closes too, so restarting preparation cannot resend an unknown X.
    from hyol_navigation import preparation_blocked, preparation_panel
    panel = preparation_panel(s, frame)
    if panel is not None:
        if preparation_blocked(s, frame):
            return ('blocked_preparation_result',)
        anchor, _anchor_roi, button, close_roi = panel
        close = s.template(button, close_roi, frame, threshold=.98)
        return ('preparation_panel_'+anchor.removesuffix('.bmp'), button, close_roi,
                17, 17, close[2], close[3])
    if (hs.visible(s, 'friends_panel_title_20261029.bmp',(1730,280,1840,340),frame,.98)
            or hs.visible(s, 'friends_panel_title_core_20261030.bmp',(1730,280,1840,340),frame,.98)):
        if preparation_blocked(s,frame):return ('blocked_friends_panel',)
        roi = (1840,260,1920,350)
        return _control(s, frame, 'friends_panel', 'friends_panel_close.bmp', roi, (15,15),
                        fallback=('friends_panel_close_core_20261030.bmp', (10,10)))
    return None


def dismiss_identity_overlays(s, account, frame=None, *, only_kind=None, frame_predicate=None):
    """Acknowledge UI only; never identify an account or settle a task/result."""
    from hyol_accounts import _tab_title_mask, _same_tab_title, _result_frames, _observed_close, game_session_token
    from hyol_checkpoints import read_checkpoint
    frame = frame if frame is not None else s.capture()
    if s.no_content_clicks or getattr(s, '_identity_observation_only', False):
        return frame
    if hs.any_visible(s, frame, _ARENA_BUTTONS, .98) and clear_hover_preview(s):
        frame=s.capture()
    initial = inspect(s,frame)
    if initial is None or (only_kind is not None and initial[0] != only_kind):
        return frame
    title_mask = _tab_title_mask(frame, account.tab_x)
    title_hash = hashlib.sha256(title_mask.tobytes()).hexdigest()
    path = s.shared_state_directory/'identity_overlay_cleanup.json'
    nontrial_layers = 0
    preparation_layers = 0
    current = initial
    for layer in range(8):
        # The first frame and the confirmed post-close frame have already
        # been classified. All three guards below still run independently.
        expected = current if hs.plain_templates(s, frame) else inspect(s, frame)
        if expected is None or (only_kind is not None and expected[0] != only_kind):
            return frame
        if expected[0].startswith('preparation_panel_'):
            preparation_layers += 1
            hs.require_observation(preparation_layers <= 6, '普通面板超过六层，保留待核实')
        elif expected[0] != 'arena_trial_notice':
            nontrial_layers += 1
            hs.require_observation(nontrial_layers <= 3, '身份遮挡页面超过三层，保留待核实')
        if expected[0].startswith('blocked_'):
            hs.require_observation(expected[0] != 'blocked_content_loading', '资源加载遮罩仍在进行，未点击下层关闭按钮')
            raise hs.PendingError('身份遮挡页面标题已确认，但其独立关闭X未确认；未点击下层窗口')
        def require(current):
            observed = inspect(s,current)
            same_close = (observed is not None and len(observed)==len(expected)
                          and observed[:5]==expected[:5]
                          and abs(observed[5]-expected[5])<=8 and abs(observed[6]-expected[6])<=8
                          and (expected[0] != 'arena_trial_notice' or observed[7] == expected[7]))
            if (s.offline_dialog_visible(current)
                    or s._generic_active_tab_x(current) != account.tab_x
                    or not _same_tab_title(title_mask, _tab_title_mask(current,account.tab_x))
                    or not same_close
                    or (frame_predicate is not None and not frame_predicate(current))):
                evidence = str(s.save_raw_evidence(current,account,'identity_overlay_changed','pending'))
                s.event('identity_overlay_changed',account,expected=expected,observed=observed,
                        selected_tab=s._generic_active_tab_x(current),expected_tab=account.tab_x,
                        title_score=hs.mask_f1(title_mask[:21],_tab_title_mask(current,account.tab_x)[:21]),
                        evidence=evidence,content_clicks=0)
                raise hs.PendingError('身份遮挡页面或当前标签变化，未点击关闭；证据='+evidence)
        for frame in _result_frames(s, frame):
            require(frame)
        records = read_checkpoint(path)
        session = game_session_token(s)
        held = any(row.get('status') == 'pending' and row.get('session') == session
                   and row.get('tab_x') == account.tab_x and row.get('title_hash') == title_hash
                   and row.get('kind') == expected[0] and _same_pending_notice(s,row,expected)
                   for row in records.values())
        hs.require_observation(not held, '原身份遮挡X关闭请求尚未核实，不重复点击')
        identifier = uuid.uuid4().hex
        before = str(s.save_raw_evidence(frame,account,'identity_overlay_'+expected[0],'before'))
        row = dict(status='pending',kind=expected[0],session=session,tab_x=account.tab_x,
                   title_hash=title_hash,before_evidence=before,started_at=hs.now_iso(),
                   battle_credit=False,task_credit=False,identity='unconfirmed',
                   notice_fingerprint=expected[7] if expected[0] == 'arena_trial_notice' else None)
        records[identifier] = row
        hs.atomic_json(path,records)
        with _observed_close(s, account, require, '身份遮挡关闭仅允许当前已观察标签'):
            if not s.click_template(account,expected[1],expected[2],expected[3],expected[4],
                    'identity_overlay_close_'+identifier,[expected[1]],threshold=.98,anchor_threshold=.98):
                records = read_checkpoint(path)
                records[identifier] = dict(row,status='not_sent',detail='点击接口正向确认未发送输入')
                hs.atomic_json(path,records)
                raise hs.PendingError('身份遮挡页面关闭X点击前变化，原请求保留')
        deadline = time.monotonic()+12
        stable = 0
        replacement_notice = None
        while time.monotonic() < deadline:
            s.check_stop()
            s.wait_interruptible(.35)
            frame = s.capture()
            if (s.offline_dialog_visible(frame) or s._generic_active_tab_x(frame) != account.tab_x
                    or not _same_tab_title(title_mask,_tab_title_mask(frame,account.tab_x))):
                raise hs.PendingError('关闭后标签或在线状态变化，关闭凭据保留')
            current = inspect(s,frame)
            replaced_trial = (expected[0] == 'arena_trial_notice' and current is not None
                              and current[0] == expected[0] and current[7] != expected[7])
            if replaced_trial:
                stable = stable+1 if replacement_notice == current[7] else 1
                replacement_notice = current[7]
            else:
                stable = stable+1 if current is None or current[0] != expected[0] else 0
                replacement_notice = None
            if stable == 3:
                after = str(s.save_raw_evidence(frame,account,'identity_overlay_'+expected[0],'verified'))
                records = read_checkpoint(path)
                hs.require_observation(records.get(identifier) == row, '遮挡关闭凭据被并发更新，保留待核实')
                records[identifier] = dict(row,status='done',evidence=after,finished_at=hs.now_iso(),
                                           main_ready=s.main_ready(frame))
                hs.atomic_json(path,records)
                s.event('identity_overlay_closed',account,kind=expected[0],evidence=after,
                        receipt=identifier,identity='unconfirmed',battle_credit=False,task_credit=False)
                break
        else:
            raise hs.PendingError('身份遮挡X已发送，页面关闭未连续确认；不重复点击')
    remaining = current if hs.plain_templates(s,frame) else inspect(s,frame)
    if remaining is not None and (only_kind is None or remaining[0] == only_kind):
        raise hs.PendingError('已确认通知超过八层，保留待核实')
    return frame
