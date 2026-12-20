"""Two-person Bond follow-up, using the pipeline's lease and named ledger."""
import time

import hyol_scheduler as hs
from hyol_team_controls import bound_members, captain_proof, observation_frames, request_auto, same_named_members, team_result
from hyol_checkpoints import complete
from hyol_bond import ACTIVE_PHASES, BondRunner, BOND_READY_ROI, BOND_RESULT_ROI, points_overlay

CLOSE = 'login_update_notice_close_core_current.bmp'
CLOSE_ROI = (1550, 80, 1700, 165)


def battle_limit(goal):
    return goal['target'] if goal['mode'] == 'battles' else 99


def bond_request(run_id, slot, goal, *, status):
    return dict(status=status, phase='ready', completed=0, requested=battle_limit(goal), goal=goal,
                run_id=run_id, owner=slot['owner'], members=list(slot['members']), verified_results=[])


def verified(rec, slot, requested, goal=None):
    from hyol_bond_goals import observation_verified
    names, owner = slot.get('members'), slot.get('owner')
    if (not complete(rec) or rec.get('phase') != 'done' or not rec.get('evidence')
            or not same_named_members(rec.get('members'), names) or len(names) != 2
            or owner not in names or rec.get('owner') != owner):
        return False
    default = dict(mode='battles', target=requested)
    goal = goal or default
    completed, results = rec.get('completed'), rec.get('verified_results', [])
    limit = battle_limit(goal)
    subjects = (owner,) if rec.get('observation_scope') == 'captain' else names
    home = rec.get('member_home_evidence')
    progress_ok = (type(completed) is int and 0 <= completed <= limit
                   and (completed == limit if goal['mode'] == 'battles' else observation_verified(rec, subjects, goal)))
    return (type(requested) is int and 1 <= requested <= 99 and isinstance(results, list)
            and rec.get('goal', default) == goal
            and type(rec.get('requested')) is int and rec['requested'] == limit
            and progress_ok and len(results) == completed
            and (goal['mode'] == 'battles' or isinstance(home, dict) and home.keys() == set(subjects) and all(home.values()))
            and all(isinstance(r, dict) and type(r.get('battle')) is int and r['battle'] == i and r.get('result_evidence')
                    and r.get('ready_evidence') and r.get('team_evidence') for i, r in enumerate(results, 1)))


class TeamBondDriver(BondRunner):
    """One bounded visual step per turn; never acquires a second runtime lease."""
    result_prefix = 'team_result'

    def __init__(self, owner, account, slot):
        from hyol_bond_goals import team_goal
        self.owner, self.scheduler, self._account, self.slot = owner, owner.scheduler, account, slot
        self.goal = team_goal(owner, slot.get('leader_slot', account.index))
        limit = battle_limit(self.goal)
        self.next_poll_seconds = .6
        run_id = owner.record['id'] + '_team_' + str(account.index)
        rec = self.request = slot.setdefault('tasks', {}).setdefault('bond', bond_request(run_id, slot, self.goal, status='new'))
        if (rec.get('owner') != slot.get('owner') or rec.get('members') != slot.get('members')
                or rec.get('requested') != limit
                or rec.get('goal', dict(mode='battles', target=owner.bond_count)) != self.goal
                or type(rec.get('completed')) is not int or not 0 <= rec['completed'] <= limit):
            raise hs.PendingError('羁绊原队伍、身份或场数改变，保留原轮次')
        self.watchdog = None
        rec.update(observation_scope='captain', claim_policy='after_kill_target')
        scopes=getattr(self.scheduler,'_bond_observation_requests',{})
        if not isinstance(scopes,dict):
            scopes={}
        scopes[account.name]=self.request
        self.scheduler._bond_observation_requests=scopes

    def member_accounts(self):
        members = self.slot['members']
        bound = bound_members(self.scheduler, members, '羁绊目标缺少队员标签，不能只读队长就结束')
        return [(name, bound[name]) for name in members]

    def settle_member_result(self, frame):
        """Acknowledge only this run's finished round on a known member tab."""
        from hyol_identity_overlays import inspect_bond_shell, dismiss_identity_overlays
        s, rec = self.scheduler, self.request
        for _ in range(3):
            shell = inspect_bond_shell(s, frame)
            points = shell and shell[0] == 'bond_points_result'
            if points:
                battle = rec['completed']
                hs.pending_if(battle < 1 and not self.result_was_observed(battle+1), '积分弹窗尚未关联本轮真实结算，不补记场次')
                key, label = 'member_points_results', 'bond_points_for_owned_round'
            else:
                result, asset = team_result(s, frame)
                if not asset:
                    return frame
                battle = rec['completed']
                hs.pending_if(battle < 1 or not any(r.get('battle') == battle for r in rec.get('verified_results', ())),
                              '队员结算没有本轮对应场次，不关闭未知结果或新开战斗')
                key, label = 'member_results', f'bond_member_{battle}_result'
            proof = captain_proof(self, frame, label)
            rec.setdefault(key, {}).setdefault(str(battle), {})[self.account.name] = proof
            self.save_request()
            if points:
                frame = dismiss_identity_overlays(s, self.account, frame, only_kind='bond_points_result')
            else:
                self._confirm_result(result, asset, battle, f'member_{self.account.index}_{asset}')
                frame = s.capture()
        raise hs.PendingError('羁绊队员结算尚未收起，原场次保留')

    def pending_kill_chest(self, name, frame):
        """A sent chest claim must change its tier before any further match."""
        from hyol_bond_goals import counters, pending_claims
        s, rec = self.scheduler, self.request
        for row in pending_claims(rec, name):
            header='bond_chest_reward_header_core_20261030.bmp'
            button='bond_chest_reward_confirm_core_20261030.bmp'
            if (hs.visible(s, header,(800,380,1120,500),frame,threshold=.98)
                    and hs.visible(s, button,(850,580,1050,700),frame,threshold=.98)):
                action=row['action']+'_reward_confirm'
                hs.pending_if(s.state.action_status(self.account.name,action)!='new', '原击杀宝箱奖励确认仍未决或重现，不重复确认')
                row.update(reward_action=action, reward_evidence=captain_proof(self, frame, 'bond_kill_chest_reward'))
                self.save_request()
                hs.require_click(s, self.account, button, (850,580,1050,700), 20, 9, action, [header,button],
                                 irreversible=True, threshold=.98, anchor_threshold=.98, missing='击杀宝箱奖励确认控件变化，原领取保留')
                hs.require_observation(s.wait_absent(header,(800,380,1120,500),8,threshold=.98), '击杀宝箱奖励确认已发送，窗口尚未消失')
                s.commit_action(self.account,action,'该次上方击杀宝箱奖励确认窗已消失；不计为战斗')
                self.next_poll_seconds=.6
                return True
            if self.ready_visible(frame):
                try:
                    after = counters(frame,s.templates)
                except hs.PendingError:
                    after = None
                if (after and after['kill_cap'] > row['before']['kill_cap']
                        and after['kills'] == row['before']['kills']-row['before']['kill_cap']):
                    samples=[captain_proof(self, frame, 'bond_kill_chest_next_tier_1')]
                    s.wait_interruptible(.2)
                    fresh=s.capture()
                    hs.pending_if(not self.ready_visible(fresh) or counters(fresh, s.templates) != after, '击杀宝箱新档位两帧不一致，原领取保留')
                    samples.append(captain_proof(self, fresh, 'bond_kill_chest_next_tier_2'))
                    proof=samples[-1]
                    row.update(status='done',owner=name,after=after,evidence=proof,samples=samples)
                    s.commit_action(self.account,row['action'],'新档位两帧一致，显示击杀数恰好扣除已领取档位需求')
                    if row.get('reward_action') and s.state.action_status(self.account.name,row['reward_action'])=='pending':
                        s.commit_action(self.account,row['reward_action'],'该次宝箱新档位已正向核实，原奖励确认已生效')
                    self.save_request()
                    self.event('bond_kill_chest_claimed',member=name,after=after,evidence=proof)
                    continue
            row['after_evidence']=captain_proof(self, frame, 'bond_kill_chest_transition', 'observed')
            self.save_request()
            hs.pending_if(time.time()-row['sent_at']>20, '击杀宝箱领取已发送，下一档奖励尚未核实；不重复领取或匹配')
            self.next_poll_seconds=.6
            return True
        return False

    def claim_kill_tier(self, name, frame, values):
        from hyol_bond_goals import KILLS_ROI, claimed_kills
        s, rec = self.scheduler, self.request
        cap=values['kill_cap']
        rows=rec.setdefault('kill_chest_claims',{}).setdefault(name,{})
        hs.pending_if(str(cap) in rows, '原击杀宝箱档位仍显示，不重复领取')
        anchor = s.template('bond_ready_anchor.bmp', BOND_READY_ROI, frame, threshold=.98)
        hs.pending_if(not anchor[0] or values['kills']<cap, '当前上方击杀宝箱尚未正向达标')
        dx,dy=anchor[2]-1111,anchor[3]-271
        roi=tuple(v+(dx if i%2==0 else dy) for i,v in enumerate(KILLS_ROI))
        signature=hs.image_hash(frame.crop(roi))
        action=f'bond_{rec["run_id"]}_kill_chest_{self.account.index}_{cap}'
        hs.pending_if(s.state.action_status(self.account.name,action)!='new', '原击杀宝箱领取动作仍需对账，不重复点击')
        row=rows[str(cap)]=dict(status='pending',before=values,action=action,sent_at=time.time(),
            cumulative_before=claimed_kills(rec,name)+values['kills'],
            before_evidence=captain_proof(self, frame, 'bond_kill_chest_before'))
        self.save_request()
        s.click_point(self.account,anchor[2]+157,anchor[3]+148,action,['bond_ready_anchor.bmp'],
            irreversible=True,anchor_threshold=.98,
            frame_predicate=lambda fresh:self.ready_visible(fresh) and hs.image_hash(fresh.crop(roi))==signature)
        self.next_poll_seconds=.6
        self.event('bond_kill_chest_claim_requested',member=name,before=values,
                   detail=f'累计击杀{row["cumulative_before"]}，领取{cap}人档奖励并核对下一档')

    def observe_members(self):
        """The captain alone decides when to stop; no member-tab visits."""
        from hyol_bond_goals import counters, claimed_tiers, lobby_identity
        s, rec = self.scheduler, self.request
        name=self.slot['owner']
        frame=s.capture()
        if self.pending_kill_chest(name,frame):return None
        frame=self.settle_member_result(frame)
        samples,values=[],[]
        for sample, frame in enumerate(observation_frames(s, 2, .25, first=frame)):
            if not self.ready_visible(frame) or s._team_result_template(frame) or s._team_reward_result_visible(frame):
                self.next_poll_seconds=.6
                return None
            samples.append(captain_proof(self, frame, f'bond_goal_{rec["completed"]}_sample_{sample+1}'))
            values.append(counters(frame,s.templates))
        hs.pending_if(values[0]!=values[1], '队长羁绊积分或击杀数两帧不一致')
        if not rec.get('captain_lobby_identity'):
            rec['captain_lobby_identity']=dict(owner=name,rows=lobby_identity(frame,s.templates),samples=samples,evidence=samples[-1])
        current=values[-1]
        tiers = claimed_tiers(rec, name)
        highest = max(tiers, default=0)
        if self.goal['mode'] == 'kills' and highest < (self.goal['target'] or 160):
            if current['kills']>=(self.goal['target'] or 160):rec['final_claim_phase']=True
            if rec.get('final_claim_phase') and current['kills']>=current['kill_cap']:
                self.claim_kill_tier(name,frame,current)
                return None
            if current['kills']<current['kill_cap']:rec['final_claim_phase']=False
        banked = sum(tiers)
        row=dict(owner=name,score=current['score'],kills=banked+current['kills'],tier_kills=current['kills'],
            banked_kills=banked,kill_cap=current['kill_cap'],claimed_tier=highest,
            samples=samples,evidence=samples[-1])
        observations={name:row}
        self.event('bond_goal_member_observed',member=name,**row,
            detail=f'仅队长：积分{current["score"]}，击杀{current["kills"]}/{current["kill_cap"]}；连续匹配，目标达成后集中领奖')
        rec['goal_observation']=dict(run_id=rec['run_id'],goal=self.goal,scope='captain',
            after_battle=rec['completed'],members=observations,at=hs.now_iso())
        self.save_request()
        return observations

    def goal_reached(self):
        from hyol_bond_goals import satisfied
        observations = self.observe_members()
        if observations is not None:
            return satisfied(self.goal, observations, (self.slot['owner'],))

    def finish_members(self):
        s=self.scheduler
        frame=self.settle_member_result(s.capture())
        if self.ready_visible(frame):self.close_ready()
        else:
            from hyol_navigation import return_to_leaf
            hs.pending_if(return_to_leaf(s,self.account,allow_pending_navigation=True) is not True, '队长羁绊目标完成后回村尚未确认')
        self.request['member_home_evidence']={self.slot['owner']:captain_proof(self, s.capture(), 'bond_goal_captain_home')}
        self.save_request()

    def record(self, task):
        return self.request

    def ready_visible(self, frame=None):
        frame = frame if frame is not None else self.scheduler.capture()
        return super().ready_visible(frame) and not points_overlay(self.scheduler, frame)

    def save_request(self):
        self.request['updated_at'] = hs.now_iso()
        self.owner.save()

    def ensure_predecessors(self):
        from hyol_team_pipeline import task_verified
        hs.require_observation(all(task_verified(self.slot, task) for task in self.owner.tasks if task != 'bond'),
                               '所选多人任务尚未完成，不能提前进入羁绊')

    def close_ready(self):
        s = self.scheduler
        hs.require_observation(self.ready_visible_stable(), '羁绊准备页未连续确认，不能退出或重复匹配')
        hs.require_click(s, self.account, CLOSE, CLOSE_ROI, 12, 12,
                         'pipeline_bond_close', ['bond_ready_anchor.bmp', CLOSE], threshold=.98, anchor_threshold=.98,
                         missing='羁绊退出按钮未确认')
        hs.require_observation(s.wait_absent('bond_ready_anchor.bmp', BOND_READY_ROI, 8, threshold=.92), '羁绊退出尚未确认')
        from hyol_identity_overlays import dismiss_identity_overlays
        dismiss_identity_overlays(s, self.account, s.capture(), only_kind='bond_points_result')
        from hyol_navigation import return_to_leaf
        hs.pending_if(return_to_leaf(s, self.account, allow_pending_navigation=True) is not True, '羁绊退出后尚未确认木叶村')

    def _send_entry(self, key, missing, *args, **checks):
        self.request[key] = True
        self.save_request()
        if not self.scheduler.click_template(self.account, *args, **checks):
            self.request[key] = False
            self.save_request()
            raise hs.PendingError(missing)

    def enter_ready(self, frame):
        """Use the named 羁绊对决 daily row, never a lookalike toolbar icon."""
        from hyol_team_pipeline import daily_page_present
        s,rec=self.scheduler,self.request
        rec.setdefault('navigation_started_at',time.time())
        body, enter = 'bond_npc_body_20261030.bmp', 'bond_npc_enter_20261030.bmp'
        option = (780,535,1170,630)
        if hs.visible(s, body, (780,400,1220,535), frame, .98) and hs.visible(s, enter, option, frame, .98):
            if rec.get('npc_entry_sent'):
                return
            rec['npc_entry_sent_at'] = time.time()
            return self._send_entry('npc_entry_sent', '伊鲁卡“参加羁绊对决”选项未确认', enter, option, 63, 11,
                                    'pipeline_bond_npc_enter', [body, enter], threshold=.98, anchor_threshold=.98)
        treasure, roi = 'treasure_page_anchor.bmp', (560,250,1380,810)
        if hs.visible(s, treasure, roi, frame, .96):
            hs.require_click(s, self.account, CLOSE, (1290,295,1370,375), 12, 12,
                             'pipeline_bond_correct_treasure_close', [treasure], threshold=.98,
                             anchor_threshold=.96, missing='原宝藏面板关闭未确认，未启动挖宝')
            hs.require_observation(s.wait_absent(treasure, roi, 8, threshold=.92), '宝藏面板尚未关闭，未点击任何挖宝按钮')
            rec['navigation_correction'] = 'closed_treasure_without_starting'
            return self.save_request()
        if rec.get('npc_entry_sent'):
            hs.pending_if(time.time()-rec['npc_entry_sent_at']>90, '伊鲁卡入场后90秒未确认羁绊准备页，保留原请求')
            return
        if rec.get('participate_sent'):
            return  # Original navigation awaits its named NPC dialogue.
        hs.pending_if(time.time()-rec['navigation_started_at']>90, '羁绊日常入口90秒未确认准备页，保留原导航')
        if not daily_page_present(s,frame):
            if s.main_ready(frame):
                hs.require_click(s, self.account, 'daily_practice_toolbar.bmp', (651,69,851,169), 20, 20,
                                 'pipeline_bond_open_daily', ['anchor_top_menu.bmp'], missing='羁绊的日常锻炼入口未确认')
            return
        tab = (510,250,800,310)
        if not hs.visible(s, 'daily_limited_tab_selected.bmp', tab, frame):
            return hs.require_click(s, self.account, 'daily_limited_tab_current.bmp', tab, 40, 15,
                                    'pipeline_bond_limited_tab', ['daily_limited_tab_current.bmp'], missing='羁绊限时活动标签未确认')
        participate = (1051,569,1351,819)
        if hs.visible(s, 'team_pvp_anchor.bmp', (1080,290,1370,380), frame, .90):
            hs.pending_if(hs.visible(s, 'daily_participate_disabled_current.bmp', participate, frame, .98), '羁绊当前不可参与，未发送匹配')
            return self._send_entry('participate_sent', '羁绊参与按钮未确认', 'daily_participate.bmp', participate,
                                    51, 18, 'pipeline_bond_participate', ['team_pvp_anchor.bmp'], anchor_threshold=.90)
        row, roi = 'team_pvp_entry.bmp', (490,300,1080,720)
        if hs.visible(s, row, roi, frame, .90):
            clicks = rec.get('row_clicks', 0)
            hs.pending_if(clicks >= 3, '羁绊对决已点选三次，详情尚未确认')
            hs.require_click(s, self.account, row, roi, 35, 20, 'pipeline_bond_select_named_row', [row], missing='羁绊对决活动行变化')
            rec['row_clicks'] = clicks+1
            return self.save_request()
        from hyol_team_pipeline import daily_list_signature
        signature = daily_list_signature(frame)
        for direction, limit, roi, dy in (('up', 16, (1060,310,1095,350), 10), ('down', 24, (1060,650,1095,725), 26)):
            if direction == 'up' and rec.get('scroll_direction', 'up') != 'up':
                continue
            if direction == 'down':
                rec['scroll_direction'] = direction
            key, asset = 'scroll_' + direction, f'daily_scroll_{direction}_current.bmp'
            if (rec.get(key, 0) >= limit or signature == rec.get(key+'_signature')
                    or not hs.visible(s, asset, roi, frame)):
                continue
            if s.click_template(self.account, asset, roi, 10, dy, 'pipeline_bond_'+key, [asset]):
                rec[key] = rec.get(key, 0) + 1
                rec[key+'_signature'] = signature
                self.save_request()
            return
        raise hs.PendingError('限时活动已到列表末端，羁绊对决活动行尚未确认，未发送匹配')

    def tick(self, task='bond'):
        s, rec = self.scheduler, self.request
        self.next_poll_seconds = .6
        self.ensure_predecessors()
        hs.pending_if(len(self.slot.get('members', ())) != 2, '羁绊只能二人开打；当前人数不是二人，不匹配、不踢人')
        phase = rec.get('phase', 'ready')
        frame = s.switch_account(self.account, verify=False)
        self._account = s.by_name[self.account.name]
        header, close = 'bond_rules_header_20261030.bmp', 'bond_rules_close_20261030.bmp'
        if hs.visible(s, header, (750,270,1150,370), frame, .98):
            return hs.require_click(s, self.account, close, (1240,300,1350,390), 16, 16, 'bond_rules_close',
                                    [header,close], threshold=.98, anchor_threshold=.98, missing='羁绊规则关闭按钮变化')
        from hyol_identity_overlays import inspect_bond_shell
        shell = inspect_bond_shell(s, frame)
        if shell and shell[0] == 'bond_points_result' and phase != 'ready':
            if phase in ACTIVE_PHASES:
                self.confirm_points(frame, rec['completed']+1, '积分弹窗没有本轮对应匹配凭据，原结果保留', resume=True)
            self.settle_member_result(frame)
            return
        if getattr(self.owner, 'verify_all_combatants', False):
            frame = self.owner.ensure_battle_controls(self, 'bond', rec, frame)
        if phase == 'finishing':
            if self.goal['mode'] != 'battles':
                self.finish_members()
            elif self.ready_visible(frame):
                self.close_ready()
            elif not s.main_ready(frame):
                raise hs.PendingError('羁绊最后一场结束后的页面未知，不重新开战')
            evidence = captain_proof(self, s.capture(), 'pipeline_bond_home')
            self.save_phase('done', status='done', task_completed=True, home_returned=True,
                            evidence=evidence, finished_at=hs.now_iso(), last_error='')
            self.event('pipeline_bond_complete', completed=rec['completed'], requested=rec['requested'], evidence=evidence)
            return
        if phase == 'ready':
            if self.ready_visible(frame):
                hs.require_observation(getattr(self.owner, 'preformed_duos', False), '羁绊准备页的原队伍未关联，不退出或重新开战')
                return self.save_phase('entering', status='running', entered_at=time.time(), team_evidence=self.slot.get('team_evidence'))
            hs.require_observation(s.main_ready(), '羁绊开场前尚未确认主界面')
            members = tuple(self.slot['members'])
            evidence = self.slot.get('team_evidence')
            if not getattr(self.owner, 'preformed_duos', False):
                members, evidence = self.owner.snapshot(self.account)
            hs.pending_if(len(members) != 2 or not same_named_members(members, self.slot['members']), '羁绊开战前队伍变更或不是二人，不发送匹配')
            self.save_phase('entering', status='running', team_evidence=evidence,
                            membership_source=self.slot.get('membership_source', 'verified_room'), entered_at=time.time())
            return self.enter_ready(frame)
        if phase == 'entering':
            if not self.ready_visible(frame):
                return self.enter_ready(frame)
            if not self.ready_visible_stable():
                return
            hs.require_observation(rec.get('team_evidence'), '羁绊缺少当前二人成员凭据，不匹配')
            if self.goal['mode'] != 'battles':
                reached = self.goal_reached()
                if reached is None:
                    return
                if reached:
                    self.save_phase('finishing')
                    self.event('bond_goal_reached', goal=self.goal, completed=rec['completed'])
                    return
                hs.pending_if(rec['completed'] >= rec['requested'], '羁绊已到99场观察上限但实际目标未达成，保留进度')
            # Bond hides the village role strip. The pipeline's bound tab
            # owns this page; do not reopen rooms or recheck party members.
            self.start_battle(rec['completed'] + 1)
            self.watchdog = hs.BattleWatchdog.from_config(s.config)
            return
        hs.pending_if(phase not in ACTIVE_PHASES, '羁绊阶段未知，保留原轮次')
        battle = rec['completed'] + 1
        self.watchdog = self.watchdog or hs.BattleWatchdog.from_config(s.config)
        result, asset = team_result(s, frame)
        if asset:
            self.confirm_round(frame, battle, result, asset)
            return
        delay = self.match_poll_delay(frame, battle, missing='等待战斗页没有本轮原匹配凭据，不重开',
                                      timeout='羁绊原匹配等待达到观察上限，原请求保留，未取消或重发')
        if delay is not None:
            self.watchdog = None  # Match wait and combat idle have separate deadlines.
            self.next_poll_seconds = delay
            self.event('bond_original_match_wait',battle=battle,detail='等待同一原匹配进入战斗，未取消或重发')
            return
        if self.ready_visible(frame):
            hs.require_observation(self.result_was_observed(battle), '羁绊返回准备页但没有该场真实结算，不计完成、不重开')
            if not self.ready_visible_stable():
                return
            self.reconcile_battle_actions(battle)
            ready = captain_proof(self, s.capture(), f'pipeline_bond_{battle}_ready')
            rec.setdefault('verified_results', []).append(dict(battle=battle,
                result_evidence=rec['result_observation']['evidence'], ready_evidence=ready,
                team_evidence=rec['team_evidence']))
            # Remain inside Bond between battles: exiting ends the party.
            finished = self.goal['mode'] == 'battles' and battle == rec['requested']
            self.save_phase('finishing' if finished else 'entering', completed=battle)
            self.event('bond_battle_completed', battle=battle, completed=battle, requested=rec['requested'])
            return
        label = self.battle_label(battle)
        hs.check_battle_watchdog(s, self.watchdog, self.account, frame, label, mode='bond')
        leader = hs.visible(s, hs.TEAM_BATTLE_START_TEMPLATE, hs.TEAM_BATTLE_START_ROI, frame, .90)
        if self.advance_start(frame, label, leader, final_timeout=12):
            return
        if hs.visible(s, 'battle_auto_off.bmp', hs.BATTLE_AUTO_ROI, frame):
            hs.require_observation(request_auto(s, self.account, label + '_auto'), '羁绊自动战斗按钮变化')
            hs.require_observation(s._wait_battle_auto_on(5), '羁绊自动战斗开启尚未确认')
        self.next_poll_seconds = 3
