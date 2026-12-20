"""Differential state-machine tests. Every device, action and balance is simulated."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import itertools
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from offline import Source, offline, CURRENT


class Day(date):
    @classmethod
    def today(cls):
        return cls(2026, 11, 1)


class Actor:
    def __init__(self, hs):
        self.s = s = object.__new__(hs.Scheduler)
        self.a = hs.Account(1, 'role1', 330)
        self.hs = hs
        self.events = []
        self.now = 0.
        self.timer = SimpleNamespace(monotonic=lambda: self.now, sleep=self.wait)
        s.wait_interruptible, s.check_stop = self.wait, lambda: None
        s.active = self.a
        s.accounts = [self.a]
        s.by_name = {self.a.name:self.a}
        s.event = self.emit('event')
        s.state = SimpleNamespace(global_state={}, accounts={'role1':{}},
            **{k:self.emit(k) for k in ('set_action','set_market_offer','save_global','add_pending',
                                        'save_account','resolve_pending','set_module')})

    def emit(self, tag, value=None):
        def record(*args, **kwargs):
            self.events.append((tag, args, kwargs))
            return value
        return record

    def wait(self, amount):
        self.now += amount
        self.events.append(('wait', amount))
        if self.now > 3600:
            raise AssertionError('unexpected wait')

    def run(self, fn, *args):
        with patch.multiple(self.hs, date=Day, time=self.timer, now_iso=lambda:'2026-11-01T08:45:00',
                            Win32=SimpleNamespace()):
            try:
                self.events.append(('returned', fn(*args)))
            except (self.hs.PendingError, self.hs.LeaseBlocked, self.hs.SafetyError) as exc:
                self.events.append((type(exc).__name__, str(exc)))
        return json.loads(json.dumps([self.events, self.s.state.global_state], default=str, sort_keys=True))


def market(hs):
    states = ('new','done','unknown','changed','no-money','quote','spent','bad-retry','once','twice')
    modes = ('success','no-dialog','slow-dialog','funds','price','wrong-item','non-coupon',
             'changed','ambiguous','bad-delta','ingot','slot-gone','lost-button','lost-confirm','sold')
    for state, mode in itertools.product(states, modes):
        r = Actor(hs)
        s = r.s
        pending = {'phase':'awaiting_confirm', 'price':20,'coupon_before':100,'ingot_before':200,
                   'dialog_retry_count':{'bad-retry':'x','once':1,'twice':2}.get(state, 0)}
        detail = {'unknown':'?', 'changed':'{', 'spent':'{"phase":"awaiting_settlement"}',
                  'no-money':'coupon insufficient for market_20261101_08_slot1: price=20 coupon=10'}.get(state, json.dumps(pending))
        s.state.action_status = lambda *args: state if state in ('done','new') else 'pending'
        s.state.action_record = lambda *args: {'detail':detail}
        s.market_purchase_prerequisites = r.emit('prerequisites')
        s.save_evidence = r.emit('save', 'evidence.png')
        s.market_price = lambda frame, slot: 25 if mode=='price' and frame!='first' else 20
        seen = iter((mode not in ('no-dialog','slow-dialog','changed','ambiguous','price'), mode!='no-dialog'))
        confirmed = False

        def balance(frame, coupon):
            if not coupon:
                return 190 if mode=='ingot' and confirmed else 200
            if mode=='funds':
                return 10
            if confirmed:
                return 85 if mode=='bad-delta' else 80
            return 60 if frame!='first' and mode=='changed' else 100

        def press(*args, **kwargs):
            nonlocal confirmed
            r.emit('action')(*args, **kwargs)
            confirm = args[1]=='market_purchase_confirm_coupon.bmp'
            if mode==('lost-confirm' if confirm else 'lost-button'):
                return False
            confirmed = confirm
            return True

        s.market_balance = balance
        s.capture = r.emit('capture', 'current')
        s.click_template = press
        s.wait_template = lambda *args, **kw: (r.emit('observe')(*args, **kw) or next(seen))
        flags = {'market_coupon_icon.bmp':mode!='non-coupon', 'market_stamina_potion.bmp':mode!='wrong-item',
                 'market_purchase_confirm_coupon.bmp':mode=='ambiguous'}
        def template(name, *args, **kw):
            r.emit('template')(name, *args, **kw)
            sold = mode=='sold' or (confirmed and mode!='slot-gone')
            return (sold if name=='market_sold_out.bmp' else flags.get(name,True), 1., 2, 2)
        s.template = template
        yield (state, mode), r.run(s.process_market_slot, r.a, '08', 1, s.market_slot_rois()[0], 'first')


def stages(hs):
    order = ('market','managed','mail','welfare','Team1','Team2','arena','survival')
    for stop, fail, completed in itertools.product(range(9), (*order, 'pre-open', 'full', 'none'), (True,False)):
        r = Actor(hs)
        s = r.s
        if completed:
            s.state.global_state['recognize_completed_at'] = 'earlier'
        s.recognize_two_passes = r.emit('recognize')
        bounds = iter(i==stop for i in range(len(order)))
        s.check_pause_boundary = lambda: next(bounds)
        s.current_market_cycle = r.emit('cycle', 'PRE08' if fail=='pre-open' else '08')
        s.run_market_all = r.emit('market')
        s.run_managed_then_main = r.emit('managed')
        s.run_accounts_module = lambda name, fn: r.emit(name)(fn.__name__)
        s.run_combat_interleaved = r.emit('combat')
        s.run_team_selection = r.emit('team')
        def gate(name):
            r.emit('gate')(name)
            return name != fail
        s._accounts_module_complete = gate
        s.command_is_complete = lambda cmd: gate(cmd.kind)
        s._team_complete = lambda i: gate(f'Team{i}')
        yield (stop,fail,completed), r.run(s.run_full)


def commands(hs):
    cases = [(k,{}) for k in hs.COMMAND_KINDS] + [
        ('arena', dict(arena_additional_victories=True)),
        ('arena', dict(generic_current_window=True)),
        ('arena', dict(current_account='role1', current_tab_x=330, arena_additional_victories=True)),
        ('team2', dict(group_instance_count=2, strong_approach_count=1))]
    cli = ('auto','recognize','independent','team','full','all_day')
    commands = [('panel', hs.SchedulerCommand(k,**opts)) for k,opts in cases]
    commands += [('cli', stage) for stage in cli]
    for (mode,cmd), fault in itertools.product(commands, ('ok','busy','error','stop','pending','unfinished')):
        r = Actor(hs)
        s = r.s
        s.stop = SimpleNamespace(set=r.emit('stop'))
        s.click_count = s.content_click_count = 0
        s.teams = [hs.Team(i, ('role1',)) for i in (1,2)]
        s.no_content_clicks = s.enroll = False
        s.config = {}
        s.current_account_only = 'role1'
        s.state.global_state['arena_requests'] = {'role1':{}}
        def acquire():
            r.emit('acquire')()
            if fault=='error':
                raise OSError('fixture')
            return fault!='busy'
        lease = SimpleNamespace(acquire=acquire,release=r.emit('release'))
        def bind(**fields):
            r.emit('bind')(**fields)
            if fault=='stop':
                raise KeyboardInterrupt()
            if fault=='pending':
                raise hs.PendingError('not ready')
        s.bind_window = bind
        for name in ('start_f12_monitor','bind_current_account_only','prepare_additional_arena_request',
                     'rebind_tabs_by_identity','recognize_two_passes','run_combat_interleaved','run_team_selection',
                     'run_market_all','run_managed_all','run_all_day','_run_full_order','run_team','run_full',
                     'run_independent','command_summary'):
            setattr(s, name, r.emit(name))
        s.bind_generic_current_window = r.emit('generic',r.a)
        s.bind_visible_account_only = r.emit('visible',r.a)
        s.run_accounts_module = lambda k,fn:r.emit('independent')(k,fn.__name__)
        s.command_is_complete = r.emit('check',fault!='unfinished')
        with patch.object(hs, 'ForegroundRuntimeLease', return_value=lease):
            if mode=='cli':
                s.stage = cmd
                row = r.run(s.run)
            else:
                row = r.run(s.execute_command, cmd)
        assert any(e[0]=='release' for e in row[0])
        yield (mode, str(cmd), fault), row


def welfare(hs):
    for values, required, problem in itertools.product(
            itertools.product(('done','pending','ready','claimed','late'), repeat=3),
            (None, 1, 2), ('ok','hidden','disappeared','repaired','close','legacy')):
        r = Actor(hs)
        s = r.s
        states = {f'welfare_claim_{i+1}':v for i,v in enumerate(values) if v in ('done','pending')}
        req = {'task':'welfare', 'required':required} if required else None
        s.training_request = req
        if required and problem=='repaired':
            req['base_claims'] = []
        def set_action(account, key, status, detail):
            states[key] = status
            r.emit('commit')(account,key,status,detail)
        def match(name, *args, **kw):
            r.emit('observe')(name,*args,**kw)
            if name=='welfare_online_anchor.bmp':
                return (problem!='legacy',)
            value = values[int(name.split('.')[0][-1])-1]
            return (value=='claimed' or (value in ('done','pending') and problem!='hidden'),)
        def press(*args, **kw):
            r.emit('action')(*args, **kw)
            if args[1]=='welfare_online_tab_inactive.bmp':
                return False
            return problem!='disappeared' or not args[1].startswith('welfare_claim_')
        s.state.set_action = set_action
        s.state.action_status = lambda account,key: states.get(key)
        s.prepare_main = r.emit('prepare')
        s.wait_until_main = r.emit('main', problem!='close')
        s.capture = r.emit('frame','frame')
        s.click_template = press
        s.wait_template = r.emit('wait_template', True)
        s.template = match
        s.navigator = SimpleNamespace(save=r.emit('flush'))
        s.welfare_claim_enabled = lambda index,frame=None: values[index-1]=='ready'
        row = r.run(s.module_welfare,r.a)
        row[1].update(states=states,request=req)
        yield (values,required,problem), row


def prepare(hs):
    import hyol_navigation
    shells = ('daruma_weekend_page','welfare_title_current','managed_settings_title_current',
              'market_dialog_close_current','friends_panel_close','team_room_close','limited_activity_close',
              'startup_popup_close','startup_weekly_ok','none','target','home','main')
    for shell, fault in itertools.product(shells, ('ok','no-button','miss','stuck','loop')):
        r = Actor(hs)
        s = r.s
        seen = False
        def press(*args, **kwargs):
            nonlocal seen
            seen = True
            r.emit('action')(*args, **kwargs)
            return fault!='miss'
        def sample(name,*args, **kwargs):
            r.emit('observe')(name,*args, **kwargs)
            if name in ('welfare_close_current.bmp','daruma_weekend_close.bmp'):
                return (fault!='no-button',)
            return (name == shell+'.bmp' and (not seen or fault=='loop'),)
        s.content_guard = r.emit('frame','frame')
        s.template = sample
        s._target_card_visible = lambda frame: shell=='target' and not seen
        s.main_ready = lambda *args: shell=='main' or (seen and fault!='loop')
        s.clear_transient_notifications = r.emit('clear','frame')
        s.click_template = press
        s.wait_absent = r.emit('absent',fault!='stuck')
        with patch.object(hs.Scheduler,'dismiss_unsolicited_team_invite',return_value=False), \
             patch.object(hyol_navigation,'leave_hot_spring',return_value=False), \
             patch.object(hyol_navigation,'home_visible',side_effect=lambda *args:shell=='home'):
            yield (shell,fault),r.run(s.prepare_main,r.a)


def bindings(hs):
    """Synthetic tab strips. Persist nothing outside an isolated scratch directory."""
    from tempfile import TemporaryDirectory
    modes = ('normal','moved','ambiguous','offline','dialog','team','battle','white','gap','unknown','missing')
    maps = ({}, {'a':180,'b':360,'c':540}, {'a':360,'b':180,'c':540},
            {'a':180,'b':180,'c':540}, {'a':180,'b':'bad','c':540})
    scopes = (None, ('a','b'), ('c',), ('z',))
    with TemporaryDirectory() as tmp:
        for mode, mapping, scope, skip in itertools.product(modes,maps,scopes,(True,False)):
            r = Actor(hs)
            s = r.s
            s.accounts = [hs.Account(i,n,i*180) for i,n in enumerate('abc',1)]
            s.by_name = {a.name:a for a in s.accounts}
            s.command_kind = 'team1'
            s.state.global_state['tab_map'] = mapping
            s.config = {'AutoRefreshWhiteTab':'1'}
            s.active, s.no_content_clicks = None, True
            s.identity_assignment_threshold, s.identity_assignment_margin = .92, .08
            selected = 0
            def change_slot(x,*args):
                nonlocal selected
                r.emit('tab')(x,*args)
                selected = x
            def frame():
                return SimpleNamespace(save=lambda path:r.emit('evidence')(path.name),slot=selected)
            def matches(name,roi,f,threshold=None):
                flag = {'offline_login_prompt.bmp':'offline','team_room_close.bmp':'team',
                        'survival_reset_confirm_yes.bmp':'dialog'}.get(name)
                return (f.slot==180 and flag==mode,1.,0,0)
            def scores(f):
                index = f.slot//180
                if mode=='moved' and index<3:
                    index = 3-index
                if mode=='ambiguous':
                    return dict.fromkeys('abc',1.)
                if f.slot==180 and mode in ('unknown','white','battle','dialog','team'):
                    return dict.fromkeys('abc',.1)
                return {a.name:(.99 if index==a.index else .98 if mode=='gap' else .2) for a in s.accounts}
            s.capture, s.template, s.chrome_click = frame, matches, change_slot
            s.identity_scores, s.tab_is_visually_active = scores, lambda *args:True
            s._combat_active_visible = lambda candidate,f:candidate=='arena' and mode=='battle'
            s._team_battle_start_visible = s._team_activity_visible = lambda *args:False
            s.healthy = lambda f: mode!='white' or f.slot!=180
            s.recover_white_tab = lambda expected:frame()
            absent = (180,) if mode=='missing' else ()
            with patch.multiple(hs, EVIDENCE_DIR=Path(tmp), atomic_json=r.emit('matrix'), run_id=lambda:'run'):
                row = r.run(s.rebind_tabs_by_identity, scope, skip, False, absent)
            row[1]['observed'] = [(a.index,a.name,a.tab_x) for a in s.accounts]
            row = json.loads(json.dumps(row).replace(tmp,'SCRATCH'))
            yield (mode,tuple(mapping.items()),scope,skip), row


def teams(hs):
    for status,selected,roster,enabled in itertools.product(
            ('open','done','obsolete','no-assets','unverified','partial','not-dissolved','blocked'),
            ('all','few','none'), ('room','enroll','rebuild','missing','fight','activity'), (True,False)):
        r = Actor(hs)
        s = r.s
        s.rescue_enabled = enabled
        s.team_battle_targets = {'all':None,'few':{'group_instance':1,'strong_approach':1},'none':{}}[selected]
        s.selected_team_commands_done = set()
        team = hs.Team(1, ('role1','role2','role3'))
        friends = [hs.Account(i,team.members[i-1],100*i) for i in (2,3)]
        template = 'mail_close.bmp' if roster=='room' else 'not-enrolled.bmp'
        s.verified_team_profile = lambda t:(r.a, friends, ('row2','row3'), 'invite', template)
        s._team_complete = lambda i:status=='done'
        if status=='obsolete':
            s.state.global_state['teams']={'1':{'status':'dissolved_after_wanted'}}
        def check(keys):
            r.emit('assets')(keys)
            if status=='no-assets' or (status=='blocked' and 'team_toolbar.bmp' not in keys):
                raise hs.PendingError('not available')
        s.ensure_assets = check
        s.capture = r.emit('frame','frame')
        s._team_battle_start_visible = lambda f:roster=='fight'
        s._team_activity_visible = lambda spec,f:roster=='activity'
        s.reconcile_three_member_team = r.emit('reconcile',roster=='room')
        s.capture_verified_three_member_template = r.emit('enroll',roster!='missing')
        s._team_activity_completion_verified = lambda t,a,spec:status!='partial'
        s._team_activity_status = lambda t,a,spec:'done'
        s._set_team_activity_status = r.emit('status')
        def action(account,key):
            if key=='dissolve_team_after_activities':
                return 'pending' if status=='not-dissolved' else 'done'
            return 'done' if roster=='rebuild' else 'new'
        s.state.action_status = action
        for name in ('create_verified_team','switch_account','_rebuild_team_after_membership_loss',
                     'invite_verified_member','verify_three_member_team','ensure_team_room_type',
                     'run_verified_group_instance','run_verified_wanted','run_verified_strong_approach',
                     'run_generic_team_activity','dissolve_team_after_activities'):
            setattr(s, name, r.emit(name))
        if status=='unverified':
            def changed(*args):
                raise hs.PendingError('membership changed')
            s.verify_three_member_team = changed
        row = r.run(s.run_verified_team_daily,team)
        row[1]['selected'] = sorted(s.selected_team_commands_done)
        yield (status,selected,roster,enabled), row


def rooms(hs):
    for name in ('select_team_create_type','ensure_team_room_type','verify_three_member_team'):
        for fault in range(-2,12):
            r = Actor(hs)
            s = r.s
            t = hs.Team(1, ('role1','role2','role3'))
            s.config = {'Team1Type':'bad'} if fault==-2 else {}
            for operation in ('switch_account','prepare_main','open_team_room','ensure_assets'):
                setattr(s, operation, r.emit(operation))
            steps = itertools.count()
            def test(tag, *args, **kwargs):
                r.emit(tag)(*args,**kwargs)
                return next(steps)!=fault
            s.template = lambda *a,**kw: (test('template', *a, **kw) and fault==-1,)
            s.wait_template = lambda *a,**kw: test('observe', *a, **kw)
            s.click_template = lambda *a,**kw: test('action', *a, **kw)
            s.wait_until_main = lambda *a,**kw: test('home', *a, **kw)
            args = (t,r.a,'party.bmp') if name=='verify_three_member_team' else (t,r.a)
            yield (name,fault), r.run(getattr(s,name),*args)


def binding_expectation(key, original):
    """Independently score the lone visible row, retaining the entire reference trace."""
    from copy import deepcopy
    events, state = deepcopy(original)
    if (len(events) < 4 or events[-4][0] != 'matrix' or events[-3][0] != 'save_global'
            or events[-2][:2] != ['event', ['identity_rebound']] or events[-1] != ['returned', None]):
        return original, None
    logged = events[-2][2]
    matrix = events[-4][1][1]
    visible = [row for name, row in matrix.items() if name.split('_')[-1] not in logged['occluded_positions']]
    if len(visible) != 1:
        return original, None
    best, second, *_ = sorted(visible[0].values(), reverse=True)
    gap = best - second
    if gap >= .08:
        logged['assignment_gap'] = gap
        return [events, state], 'measured_gap'
    # A tie must stop before save_global. The original map and account order survive.
    error = ['PendingError', f'identity rebind global assignment gap too small: gap={gap:.6f}']
    unchanged = dict(tab_map=dict(key[1]), observed=[[i,n,i*180] for i,n in enumerate('abc',1)])
    return [events[:-3] + [error], unchanged], 'ambiguity_blocked'


def compare(a, b, case):
    def observations(src):
        src.activate()
        return dict(case(src.scheduler))
    before, after = observations(a), observations(b)
    assert before.keys()==after.keys()
    corrections = {}
    for key, row in before.items():
        if case is bindings:
            expected, reason = binding_expectation(key, row)
            if row != expected:
                corrections[reason] = corrections.get(reason, 0) + 1
                row = expected
        if row != after[key]:
            for left,right in itertools.zip_longest(row[0], after[key][0]):
                if left!=right:
                    raise AssertionError((case.__name__, key, left, right))
            raise AssertionError((case.__name__, key, row[1:], after[key][1:]))
    raw = json.dumps(list(after.items()), sort_keys=True, ensure_ascii=False).encode()
    return dict(cases=len(before), trace_sha256=hashlib.sha256(raw).hexdigest(), **corrections)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    offline()
    a, b = Source(args.baseline), Source(CURRENT)
    result = {fn.__name__:compare(a,b,fn) for fn in (market, stages, commands, welfare, prepare, bindings, teams, rooms)}
    text = json.dumps(result, indent=2)
    print(text)
    if args.output:
        args.output.write_text(text+'\n', encoding='utf-8')


if __name__ == '__main__':
    main()
