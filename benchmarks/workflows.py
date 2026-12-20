"""Replay the independent stage or resume a full command with synthetic devices and receipts."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

from offline import CURRENT, Image, Source, np, offline

PAGES = {
    'main': {'anchor_top_menu': (920, 75), 'anchor_right_panel': (1780, 430),
             'mail_toolbar_icon': (1770, 110), 'welfare_toolbar': (1590, 91)},
    'mail': {'mail_ready_anchor': (895, 264), 'mail_warehouse_empty_disabled': (1070, 800),
             'mail_close': (1340, 282)},
    'welfare': {'welfare_close': (1366, 265), 'welfare_online_anchor': (531, 353),
                 **{f'welfare_claimed_{i+1}': (751 + 199*i, 698) for i in range(3)}},
}
TRANSITIONS = {('main', 'mail'): 'mail', ('mail', 'mail_close_empty'): 'main',
               ('main', 'welfare_toolbar'): 'welfare', ('welfare', 'welfare_close'): 'main'}


def scenes(assets, moving):
    pages = {}
    rng = np.random.default_rng(3917)
    for i in range(2 if moving else 1):
        raw = Image.fromarray(rng.integers(0, 255, (1032, 1920, 3), 'uint8'))
        if i:
            raw.paste(pages['main',0].crop((0,0,1920,39)), (0,0))
        for name, assets_for_page in PAGES.items():
            image = raw.copy()
            for icon, pos in assets_for_page.items():
                with Image.open(assets / (icon + '.bmp')) as template:
                    image.paste(template, pos)
            pages[name, i] = image
    return pages


def scrolling_frames(assets, pages):
    """Scroll the entire textured scene on every capture, leaving only controls fixed."""
    width, height = pages['main', 0].size
    rng = np.random.default_rng(21403)
    background = Image.fromarray(rng.integers(0, 255, (height + 256, width + 256, 3), 'uint8'))
    overlay = {}
    for name, controls in PAGES.items():
        overlay[name] = [(pages['main', 0].crop((0, 0, width, 39)), (0, 0))]
        for icon, position in controls.items():
            with Image.open(assets / (icon + '.bmp')) as template:
                overlay[name].append((template.copy(), position))

    def capture(name, index):
        x, y = index * 53 % 257, index * 19 % 257
        page = background.crop((x, y, x + width, y + height))
        for image, pos in overlay[name]:
            page.paste(image, pos)
        return page

    return capture


class Replay:
    """Drive real modules, content guards, identity checks and temporary JSON journals."""
    def __init__(self, source, root, pages, count, engine='base', scroll=None):
        from hyol_daily_tasks import DailyScheduler
        from hyol_team_pipeline import SixTabScheduler, PipelineScheduler
        hs = source.scheduler
        engines = dict(base=hs.Scheduler, daily=DailyScheduler, team=SixTabScheduler, pipeline=PipelineScheduler)
        self.pages, self.scroll = pages, scroll
        self.page, self.captures, self.seconds = 'main', Counter(), 0.
        self.trace, self.frames, self.wait_count = [], [], 0
        self.mail_times = {}
        self.s = s = object.__new__(engines[engine])
        s.templates = hs.TemplateStore(.98)
        s.config = {'RecognitionRetrySeconds': '0'}
        s.active = s.hwnd = s.generic_current_tab_x = None
        s.content_click_count = 0
        s.no_content_clicks = False
        s.command_kind = 'independent'
        s.accounts = [hs.Account(i, f'role{i}', 100 + i * 160) for i in range(1, count+1)]
        s.state = hs.StateStore([a.name for a in s.accounts], root, restore_history=False, execution_day='2026-11-01')
        s._dynamic_identity_names = {a.index:a.name for a in s.accounts}
        s._dynamic_identity_materials, s._dynamic_identity_masks = {}, {}
        self.names = {}
        x, y, r, b = hs.IDENTITY_ROI
        rng = np.random.default_rng(20261101)
        for a in s.accounts:
            mask = rng.random((b-y, r-x)) < .23
            mask[:12] = False
            s._dynamic_identity_masks[a.index] = mask
            s._dynamic_identity_materials[a.name] = dict(shape=mask.shape, mask=source.checkpoints.encode_mask(mask))
            self.names[a.index] = Image.fromarray(mask.astype('uint8')*255).convert('RGB')
        if isinstance(s, SixTabScheduler):
            s._tab_title_masks = {a.index:s._title_mask(pages['main',0],a.tab_x) for a in s.accounts}
            s._bound_identity_masks = s._dynamic_identity_masks.copy()
            s._bound_identity_names = s._dynamic_identity_names.copy()
            s._known_identity_materials = s._dynamic_identity_materials.copy()
            s.expected_invitation_members = set()
        hs.Win32 = SimpleNamespace(move=lambda *args: None)
        hs.time = SimpleNamespace(monotonic=lambda: self.seconds, sleep=self.wait)
        s.screen_point = lambda x,y: (x,y)
        s._generic_active_tab_x = lambda frame: s.active.tab_x
        s.ensure_window = s.check_stop = lambda: None
        s.check_pause_boundary = lambda: False
        s.save_raw_evidence = lambda frame, account, label, phase: Path(label)
        s.event = lambda event, account=None, **fields: self.trace.append((event, account and account.name, fields))
        s.switch_account, s.capture, s.click_point = self.switch, self.capture, self.click
        s.wait_interruptible = self.wait

    def wait(self, seconds):
        self.seconds += seconds
        self.wait_count += 1
        self.trace.append(('wait', seconds))
        if self.seconds > 120:
            raise RuntimeError('replay timed out')

    def capture(self):
        s = self.s
        self.frames.append((len(self.trace)-self.wait_count, s.active.name, self.page))
        if self.page == 'mail':
            self.mail_times.setdefault(s.active.name, []).append(self.seconds)
        n = self.captures[self.page]
        self.captures[self.page] += 1
        page = (self.scroll(self.page, self.captures.total()) if self.scroll else
                self.pages[self.page, n % (len(self.pages)//len(PAGES))].copy())
        page.paste(self.names[s.active.index], (105, 72))
        page._hyol_observations = {}
        s.templates.begin_frame(page)
        s.check_offline_frame(page)
        return page

    def switch(self, account):
        assert self.page == 'main'
        self.s.active = account
        self.trace.append(('switch', account.name))

    def click(self, account, x, y, label, anchors, irreversible, anchor_threshold=None, frame_predicate=None):
        frame = self.s.content_guard(account, anchors, anchor_threshold)
        assert not irreversible and frame_predicate(frame)
        self.trace.append(('action', account.name, self.page, x, y, label))
        self.page = TRANSITIONS[self.page, label]
        self.s.content_click_count += 1

    def execute(self):
        self.s.run_independent()

    def verify(self, actions):
        s = self.s
        expected = {f'welfare_claim_{i}':'done' for i in (1,2,3)}
        assert s.state.global_state['stage'] == 'team'
        assert all(row == expected for row in actions.values())
        assert s.content_click_count == 4*len(actions)

    def play(self, metered=False):
        from hyol_performance import PerformanceMeter
        s = self.s
        meter = PerformanceMeter(s) if metered else None
        start = perf_counter()
        try:
            self.execute()
        except Exception:
            print(self.trace[-10:])
            raise
        finally:
            if meter:
                meter.close()
                self.timings = meter.snapshot()
        duration = perf_counter()-start
        actions = {a.name: {k:v['status'] for k,v in s.state.accounts[a.name]['actions'].items()} for a in s.accounts}
        self.verify(actions)
        assert self.page == 'main'
        assert all(s.state.module_status(a, m) == 'done' for a in actions for m in ('mail', 'welfare'))
        # Compare every non-wait event, action, capture position and receipt.
        # The sole timing delta permitted is the old sleep after the third
        # empty-mail sample. Check its exact position before comparing traces.
        decisions = [row for row in self.trace if row[0] != 'wait']
        assert set(self.mail_times) == set(actions)
        first = self.mail_times[s.accounts[0].name]
        last = round(first[-1]-first[0], 6)
        assert last in (.9, 1.2)
        for times in self.mail_times.values():
            assert [round(t-times[0],6) for t in times] == [0.,.3,.6,.9,last,last]
        normalized = []
        for row in self.trace:
            if row[0] == 'mail_empty_attachments':
                count = round(last/.3)
                assert normalized[-count:] == [('wait',.3)]*count
                if count == 4:
                    normalized.pop()
            normalized.append(row)
        assert self.wait_count == len(self.trace)-len(decisions)
        assert len(self.trace)-len(normalized) == (last == 1.2)*len(actions)
        if isinstance(self, FullResume):
            assert round(self.seconds, 6) == (48.2 if last == .9 else 50.)
            assert sum(row == ('wait',20) for row in self.trace) == 1
        else:
            assert self.wait_count == (round(last/.3)+1)*len(actions)
            for i, row in enumerate(self.trace):
                if row[0] == 'panel_closed_main_verified':
                    assert self.trace[i-1] == ('wait',.3)
        def digest(value):
            raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
            return hashlib.sha256(raw.encode()).hexdigest()
        self.timing = dict(events_with_waits=len(self.trace), virtual_wait_s=round(self.seconds,6),
                           mail_sample_offsets_s=[.3,.6,.9], mail_close_checks_s=last,
                           raw_trace_sha256=digest([self.trace, actions]))
        result = dict(frames=dict(self.captures), actions=s.content_click_count, events_without_waits=len(decisions),
                      trace_sha256=digest([decisions, self.frames, actions]))
        self.normalized_signature = digest(normalized)
        return duration, result


class FullResume(Replay):
    """Run the actual full-stage scheduler on a resumed six-account day.

    Market, teams and battles must be verified from earlier receipts. The
    active managed panel must be checked and stopped on each tab, followed
    by live module code for mailbox and welfare using synthetic images.
    """
    def __init__(self, source, root, pages, count, engine, scroll):
        super().__init__(source, root, pages, count, 'base', scroll)
        s, hs = self.s, source.scheduler
        self.engaged = set(a.name for a in s.accounts)
        badges = []
        for key, pos in (('active',(895,145)), ('status_title_current',(50,615)), ('status_exit_current',(117,687))):
            with Image.open(hs.ASSETS/f'managed_{key}.bmp') as tile:
                badges.append((tile.convert('RGB'), pos))

        def background(name, index):
            page = scroll(name, index) if scroll else pages[name, index % (len(pages)//len(PAGES))].copy()
            if s.active.name in self.engaged:
                for badge, pos in badges:
                    page.paste(badge, pos)
            return page

        self.scroll = background
        s.current_market_cycle = lambda: '0800'
        s.allow_purchase = s.market_direct_buy_verified = s.rescue_enabled = True
        s.by_name = {a.name:a for a in s.accounts}
        s.team_battle_targets = s.arena_eligible_accounts = None
        s.arena_victory_target = 1
        s.teams = [hs.Team(index, tuple(a.name for a in members))
                   for index, members in enumerate((s.accounts[:3], s.accounts[3:]), 1)]
        s.state.global_state['recognize_completed_at'] = '2026-11-01T08:00:00'
        for team in s.teams:
            leader = s.by_name[team.members[0]]
            for key, value in [('VerifiedLeader',leader.name), ('FriendRowTemplates','left,right'),
                               ('InviteLeaderTemplate','invite'), ('MemberTemplate','team')]:
                s.config[f'Team{team.index}'+key] = value
            for spec in hs.TEAM_ACTIVITY_SPECS:
                s.state.set_module(leader.name, s._team_activity_module(team,spec), 'done')
                if spec.reward_counter_prefix:
                    s.state.set_action(leader.name, s._team_reward_zero_action(team,spec), 'done')
            s.state.set_action(leader.name, 'dissolve_team_after_activities', 'done')
            assert s._team_complete(team.index)
        for a in s.accounts:
            s.state.set_module(a.name, 'market_0800', 'done', 'coupon-only offers settled')
            for task in ('arena','survival'):
                s.state.set_module(a.name, task, 'done')
            for action in ('arena_casual_battle_1', 'arena_attempt_victory_1', 'arena_daily_reward_claim_1',
                           'arena_daily_reward_claim_2', 'survival_claim_rewards_1'):
                s.state.set_action(a.name, action, 'done')
            assert s.market_cycle_settled(a, '0800')
            assert all(s._account_module_complete(a, task) for task in ('arena','survival'))
        self.previous = {a.name: set(s.state.accounts[a.name]['actions']) for a in s.accounts}

        def forbidden(*args, **kwargs):
            raise AssertionError('attempted to repeat an already settled action')

        s.process_market_slot = s.create_verified_team = s._prepare_arena_slot = s._prepare_survival_slot = forbidden

    def click(self, account, x, y, label, anchors, irreversible, anchor_threshold=None, frame_predicate=None):
        if label != 'managed_status_exit':
            return super().click(account, x, y, label, anchors, irreversible, anchor_threshold, frame_predicate)
        s = self.s
        assert account.name in self.engaged and irreversible
        assert frame_predicate(s.content_guard(account, anchors, anchor_threshold))
        assert s.state.action_status(account.name, label) == 'new'
        self.engaged.remove(account.name)
        self.trace.append(('action', account.name, self.page, x, y, label))
        s.state.set_action(account.name, label, 'pending')
        s.content_click_count += 1

    def execute(self):
        self.s.run_full()

    def verify(self, actions):
        s = self.s
        assert not self.engaged and s.state.global_state['stage'] == 'all_day'
        assert s.content_click_count == 30 and sum(self.captures.values()) == 282
        added = {'start_managed', 'managed_status_exit', *(f'welfare_claim_{i}' for i in (1,2,3))}
        for name, row in actions.items():
            assert row == dict.fromkeys(self.previous[name] | added, 'done')
            assert s.state.accounts[name]['managed_status_exit']['phase'] == 'stopped_verified'
        counts = Counter(row[0] for row in self.trace)
        assert counts['managed_status_stopped'] == 6
        assert counts['combat_interleaved_complete'] == counts['team_verified_daily_skip_done'] == 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('baseline', type=Path)
    parser.add_argument('--prior', type=Path)
    parser.add_argument('--engine', choices=('base','daily','team','pipeline','resume'), default='base')
    parser.add_argument('--accounts', type=int, choices=range(1, 7), default=6)
    parser.add_argument('--rounds', type=int, default=3)
    parser.add_argument('--meter', action='store_true', help='Use the same performance hooks as the multi-account runners')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    replay_type = FullResume if args.engine == 'resume' else Replay
    if replay_type is FullResume and args.accounts != 6:
        parser.error("The full-stage fixture needs two teams of three")
    offline()
    sources = {'baseline': Source(args.baseline)}
    if args.prior:
        sources['prior'] = Source(args.prior)
    sources['current'] = Source(CURRENT)
    report = dict(engine=args.engine, metered=args.meter, accounts=args.accounts, rounds=args.rounds, scenarios={})
    assets = sources['baseline'].scheduler.ASSETS
    for name in ('stationary', 'changing', 'scrolling'):
        pages = scenes(assets, name == 'changing')
        scroll = scrolling_frames(assets, pages) if name == 'scrolling' else None
        expected = normalized = None
        samples = {k:[] for k in sources}
        observed, schedules = {}, {}
        for i in range(args.rounds):
            for k in (reversed(sources) if i%2 else sources):
                source = sources[k]
                source.activate()
                with TemporaryDirectory() as temp:
                    replay = replay_type(source, Path(temp), pages, args.accounts, args.engine, scroll)
                    duration, outcome = replay.play(args.meter)
                    normalized = normalized or replay.normalized_signature
                    assert replay.normalized_signature == normalized, (k, name, 'unexpected timing or event change')
                    assert schedules.setdefault(k, replay.timing) == replay.timing
                    if args.meter:
                        observed[k] = {name:r["calls"] for name,r in replay.timings.items()}
                        assert observed[k]['capture']==sum(outcome['frames'].values())
                        assert observed[k]['template'] and observed[k]['recognition']
                expected = expected or outcome
                assert outcome == expected, (k, outcome, expected)
                samples[k].append(round(duration, 6))
                print(name, k, i+1, round(duration, 3), flush=True)
        typical = {k:median(values) for k,values in samples.items()}
        elapsed = {k:round(v+schedules[k]['virtual_wait_s'],6) for k,v in typical.items()}
        report['scenarios'][name] = dict(**expected, work_samples_s=samples, median_work_s=typical,
            schedules=schedules, median_with_virtual_wait_s=elapsed, meter_counts=observed,
            work_speedup=typical['baseline']/typical['current'],
            with_virtual_wait_speedup=elapsed['baseline']/elapsed['current'])
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text+'\n', encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
