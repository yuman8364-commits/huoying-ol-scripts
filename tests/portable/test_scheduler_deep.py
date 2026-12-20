"""Behavioral checks for scheduler guards, using memory-only frames and actors."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_navigation as nav
import hyol_scheduler as hs


class MailObservations(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(nav, 'move_cursor_clear'))
        with Image.open(hs.ASSETS/'mail_warehouse_empty_disabled.bmp') as tile:
            self.sample = tile.convert('RGB')
        self.trace = []
        self.s = SimpleNamespace(template=Mock(return_value=(True,1.,0,0)),
            wait_interruptible=lambda dt:self.trace.append(('wait',dt)),
            capture=lambda:self.trace.append('read') or self.sample,
            check_stop=lambda:self.trace.append('stop'),
            save_raw_evidence=Mock(return_value='mail.png'),event=Mock())

    def test_same_three_sampling_times_then_immediate_receipt(self):
        self.assertTrue(hs.Scheduler._mail_empty_verified(self.s,None))
        self.assertEqual(self.trace,[('wait',.3),'read']*3+['stop'])
        self.assertEqual(self.s.event.call_args.args[0],'mail_empty_attachments')
        self.assertEqual(len(self.s.event.call_args.kwargs['observations']),3)

    def test_empty_mailbox_does_not_settle_a_previous_transfer(self):
        account = hs.Account(1, 'one', 170)
        s = object.__new__(hs.Scheduler)
        s.state = SimpleNamespace(accounts={'one':{}}, module_status=lambda *_:'done')
        for attr in ('ensure_assets','prepare_main','click_template','wait_template',
                     '_mail_empty_verified','_close_empty_mail','commit_action'):
            setattr(s, attr, Mock(return_value=True))
        for key in ('mail_claim_all', 'mail_claim_all_network_2', 'mail_capacity_claim_ticket'):
            with self.subTest(key=key):
                intent = {'status':'pending', 'before_evidence':'original'}
                s.state.accounts['one'] = {'actions':{key:intent}}
                with self.assertRaises(hs.PendingError):
                    s.module_mail(account)
                self.assertFalse(s._account_module_complete(account, 'mail'))
                self.assertEqual(intent, {'status':'pending', 'before_evidence':'original'})
                s._close_empty_mail.assert_called_with(account)
                s.commit_action.assert_not_called()
        for ledger in ({'inventory_recovery':{'status':'pending'}}, {'inventory_recovery':None},
                       {'actions':{'mail_claim_all':{'status':'done','checkpoint_conflict':True}}},
                       {'actions':{'mail_claim_all_network_01':{'status':'done'}}},
                       {'actions':{'mail_capacity_claim_t':{}}}, {'inventory_recovery':{'phase':'requested'}},
                       {'actions':{'mail_claim_all':None}}, {'actions':None}, None):
            s.state.accounts['one'] = ledger
            self.assertFalse(s._account_module_complete(account, 'mail'))
        for key in ('mail_claim_all_network_1', 'arena_battle'):
            status = 'pending' if key.startswith('arena') else 'done'
            s.state.accounts['one'] = {'actions':{key:{'status':status}}}
            s.module_mail(account)
            self.assertTrue(s._account_module_complete(account, 'mail'))

    def test_old_completed_mail_task_cannot_hide_unsolved_intent(self):
        from hyol_daily_tasks import DailyRunner
        from hyol_checkpoints import complete
        a = hs.Account(1, 'one', 170)
        for status, selected in (('pending',True), ('pending',False), ('done',True)):
            ledger = {'actions':{'mail_claim_all_network_1':{'status':status}}}
            rec = {'status':'done','task_completed':True,'home_returned':True}
            s = SimpleNamespace(state=SimpleNamespace(accounts={a.name:ledger}))
            runner = object.__new__(DailyRunner)
            runner.scheduler = s
            runner.selected_tasks = ('mail',) if selected else ('welfare',)
            with patch('hyol_checkpoints.load_tasks', return_value=(None, {'mail':rec})):
                runner._use_account(a)
            self.assertEqual(complete(runner.records['mail']), status == 'done' or not selected)
            self.assertEqual(ledger['actions']['mail_claim_all_network_1']['status'], status)

    def test_no_proof_after_stop_or_color_change(self):
        self.s.check_stop = Mock(side_effect=KeyboardInterrupt)
        with self.assertRaises(KeyboardInterrupt):
            hs.Scheduler._mail_empty_verified(self.s,None)
        self.s.save_raw_evidence.assert_not_called()
        self.trace.clear()
        self.sample.paste('red',(0,0,*self.sample.size))
        self.assertFalse(hs.Scheduler._mail_empty_verified(self.s,None))
        self.assertEqual(self.trace,[('wait',.3),'read'])
        self.assertEqual(self.s.save_raw_evidence.call_args.args[3],'pending')


class ManagedBadge(unittest.TestCase):
    def test_repeat_needs_same_reference_and_same_current_region(self):
        import os
        from pathlib import Path
        from tempfile import TemporaryDirectory

        root = Path(self.enterContext(TemporaryDirectory()))
        path = root / 'managed_active.bmp'
        self.enterContext(patch.object(hs, 'ASSETS', root))
        scheduler = object.__new__(hs.Scheduler)
        frame = Image.new('RGB', (1000, 300))
        ref = Image.new('L', (24, 14))
        ref.paste(255, (6, 2, 13, 10))
        ref.save(path)
        stamp = path.stat().st_mtime_ns
        frame.paste(ref, (895, 145))
        with patch.object(hs, 'best_edge_f1', wraps=hs.best_edge_f1) as match:
            score = scheduler.managed_active_score(frame)
            self.assertEqual(scheduler.managed_active_score(frame.copy()), score)
            self.assertEqual(match.call_count, 1)
            frame.paste('black', (895, 145, 919, 159))
            self.assertEqual(scheduler.managed_active_score(frame), 0)
            ref.paste(0, (0, 0, 24, 14))
            ref.save(path)
            os.utime(path, ns=(stamp, stamp))
            self.assertEqual(scheduler.managed_active_score(frame), 0)
            self.assertEqual(match.call_count, 3)
            path.unlink()
            self.assertEqual(scheduler.managed_active_score(frame), 0)


class RebindTests(unittest.TestCase):
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(hs,'EVIDENCE_DIR',root))
        self.enterContext(patch.object(hs,'time',SimpleNamespace(sleep=Mock())))
        s = self.s = object.__new__(hs.Scheduler)
        s.accounts = [hs.Account(1, 'A', 180), hs.Account(2, 'B', 330)]
        s.by_name = {a.name:a for a in s.accounts}
        s.identity_assignment_threshold, s.identity_assignment_margin = .90, .04
        s.state = SimpleNamespace(global_state={'tab_map':{'A':180,'B':330}},save_global=Mock())
        s.active, s.command_kind, s.no_content_clicks = None, 'multi_solo', True
        s.config = {}
        s.capture = Mock(return_value=Image.new('L',(1,1)))
        s.healthy = s.tab_is_visually_active = Mock(return_value=True)
        s.chrome_click, s.event, s.wait_interruptible = Mock(), Mock(), Mock()
        s.template = Mock(return_value=(False,0.,0,0))
        s.identity_scores = Mock(return_value={'A':.96,'B':.1})

    def test_one_remaining_tab_cannot_resolve_a_tie(self):
        for other in (.96, .95):
            self.s.identity_scores.return_value['B'] = other
            with self.subTest(other=other), self.assertRaisesRegex(hs.PendingError,'gap'):
                self.s.rebind_tabs_by_identity(verified_only=True, absent_positions=[330])
            self.s.state.save_global.assert_not_called()
            self.assertEqual(len(self.s.accounts),2)

    def test_scoped_rebind_rejects_truncated_coordinates_before_any_probe(self):
        self.s.command_kind = 'team1'
        self.s.state.global_state['tab_map']['A'] = 180.2
        with self.assertRaisesRegex(hs.PendingError,'complete'):
            self.s.rebind_tabs_by_identity(['A'])
        self.s.chrome_click.assert_not_called()

    def test_failed_map_save_cannot_replace_the_original_binding(self):
        s = self.s
        before = s.accounts, s.by_name
        s.state.save_global.side_effect = OSError('disk full')
        with self.assertRaises(OSError):
            s.rebind_tabs_by_identity(verified_only=True, absent_positions=[330])
        self.assertEqual(before, (s.accounts,s.by_name))
        self.assertNotIn('verified_solo_tab_map',s.state.global_state)
        self.assertFalse(getattr(s,'joint_identity_bound',None))

    def test_each_visible_frame_is_scored_once_on_arrival_and_once_at_assignment(self):
        s = self.s
        s.command_kind, s.no_content_clicks = 'team1', False
        s.state.global_state['tab_map'] = {'A':'180','B':'330'}
        s.rebind_tabs_by_identity(['A'])
        self.assertEqual(s.identity_scores.call_count, 2)
        self.assertEqual(s.state.global_state['tab_map'], {'A':180,'B':330})

    def test_unambiguous_medium_candidate_keeps_its_actual_position(self):
        s = self.s
        s.identity_scores.return_value = {'A':.50,'B':.62}
        s.rebind_tabs_by_identity(verified_only=True, absent_positions=[330])
        self.assertEqual(s.accounts,[hs.Account(2,'B',180)])
        self.assertEqual(s.state.global_state['verified_solo_tab_map'],{'B':180})
        s.state.save_global.assert_called_once()


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.s = object.__new__(hs.Scheduler)
        self.s.templates = hs.TemplateStore(.98)
        pixels = np.random.default_rng(42).integers(0, 255, (1032,1920,3), 'uint8')
        self.page = Image.fromarray(pixels)

    def paint(self, name, x, y):
        with Image.open(hs.ASSETS / (name + '.bmp')) as icon:
            self.page.paste(icon, (x, y))
        self.s.templates.begin_frame(self.page)

    def test_main_checks_large_vetoes_without_requesting_negative_scores(self):
        self.paint('anchor_top_menu', 775, 125)
        self.paint('anchor_right_panel', 1690, 345)
        store = self.s.templates
        with patch.object(store, 'presence', wraps=store.presence) as screen:
            self.assertTrue(self.s.main_ready(self.page))
            self.assertTrue(any(c.args[1] == (250,80,1720,950) for c in screen.call_args_list))
        self.paint('team_return_anchor', 295, 113)
        self.assertFalse(self.s.main_ready(self.page))
        # The smaller ordinary anchor is still needed even if no vetoes fire.
        self.page.paste(0, (500,69,1500,189))
        store.begin_frame(self.page)
        self.assertFalse(self.s.main_ready(self.page))

    def test_every_offline_skin_and_quick_login_conjunction(self):
        self.assertFalse(self.s.offline_dialog_visible(self.page))
        for name in ('offline_login_prompt','offline_login_prompt_current',
                     'offline_login_text_current','offline_health_login_prompt_current'):
            self.paint(name, 744, 423)
            self.assertTrue(self.s.offline_dialog_visible(self.page), name)
            self.page.paste(0, (650,350,1300,780))
        self.paint('qq_quick_login_title', 610, 320)
        self.assertFalse(self.s.offline_dialog_visible(self.page))
        self.paint('qq_quick_login_scope', 625, 705)
        self.assertTrue(self.s.offline_dialog_visible(self.page))

    def test_no_fast_rejection_with_adapter_model_or_browser_only_capture(self):
        roi = (250,80,1720,950)
        probes = [('team_return_anchor.bmp', roi)]
        self.s.template = Mock(return_value=(True, .99, 578, 340))
        self.assertTrue(hs.any_visible(self.s, self.page, probes, .985))
        self.s.template.assert_called_once_with('team_return_anchor.bmp', roi, self.page, threshold=.985)
        del self.s.template
        self.page._hyol_chrome_only = True
        with self.assertRaises(hs.SafetyError):
            hs.any_visible(self.s, self.page, probes)
        self.page._hyol_chrome_only = False
        self.s.detector = SimpleNamespace(session=object())
        with patch.object(self.s.templates, 'presence', side_effect=AssertionError), \
             patch.object(hs.Scheduler, 'template', return_value=(True, .99, 1, 2)):
            self.assertTrue(hs.any_visible(self.s, self.page, probes))

    def test_fresh_boolean_probe_observes_the_alternate_on_its_own_frame(self):
        from hyol_team_six import SixTabScheduler
        s = object.__new__(SixTabScheduler)
        s.templates = self.s.templates
        before = self.page.copy()
        self.paint('friends_panel_close_core_20261030', 1860, 280)
        name = 'friends_panel_close.bmp'
        s.capture = Mock(side_effect=[before, self.page])
        self.assertTrue(hs.visible(s, name, hs.VIEW, threshold=.98))
        self.assertEqual(s.capture.call_count, 2)
        s.template = Mock(return_value=(False, .12, 0, 0))
        self.assertFalse(hs.visible(s, name, hs.VIEW))
        s.template.assert_called_once_with(name, hs.VIEW)

    def test_panel_still_requires_title_and_close(self):
        self.paint('mail_ready_anchor', 895, 264)
        self.assertIsNone(nav.preparation_panel(self.s, self.page))
        self.paint('mail_close', 1340, 282)
        self.assertEqual(nav.preparation_panel(self.s, self.page),
                         ('mail_ready_anchor.bmp',hs.VIEW,'mail_close.bmp',(1301,249,1401,349)))
        self.page.paste(0, (801,199,1101,369))
        self.s.templates.begin_frame(self.page)
        self.assertIsNone(nav.preparation_panel(self.s, self.page))

    def test_every_built_in_scheduler_keeps_its_own_skin_rules(self):
        from hyol_daily_tasks import DailyScheduler
        from hyol_team_pipeline import PipelineScheduler, SixTabScheduler

        self.paint('strong_mirror_anchor', 655, 160)
        self.paint('strong_mirror_start', 860, 637)
        self.paint('friends_panel_close_core_20261030', 1860, 280)
        self.paint('daily_group_detail_core_20261030', 1111, 317)
        for kind in (hs.Scheduler, DailyScheduler, SixTabScheduler, PipelineScheduler):
            s = object.__new__(kind)
            s.templates = hs.TemplateStore(.98)
            s.templates.begin_frame(self.page)
            with self.subTest(kind=kind), patch.object(s.templates, 'presence', wraps=s.templates.presence) as calls:
                for name, expected in (
                    ('friends_panel_close.bmp', issubclass(kind, SixTabScheduler)),
                    ('daily_group_detail_current.bmp', kind is PipelineScheduler),
                    ('strong_approach_anchor.bmp', kind in (DailyScheduler,PipelineScheduler)),
                    ('team_activity_start.bmp', kind is PipelineScheduler),
                ):
                    self.assertEqual(hs.any_visible(s, self.page, [(name,hs.VIEW)], .98), expected, name)
                    self.assertEqual(s.template(name, hs.VIEW, self.page, threshold=.98)[0], expected, name)
                self.assertTrue(calls.called)

    def test_pipeline_footer_alone_cannot_prove_the_page(self):
        from hyol_team_pipeline import PipelineScheduler
        s = object.__new__(PipelineScheduler)
        s.templates = self.s.templates
        self.paint('strong_reward_label_core_current', 747, 811)
        probes = [('strong_approach_anchor.bmp', hs.VIEW)]
        self.assertFalse(hs.any_visible(s, self.page, probes))
        self.paint('team_activity_close', 1330, 301)
        self.assertTrue(hs.any_visible(s, self.page, probes))
        self.assertEqual(s.template(probes[0][0],frame=self.page)[2:],(747,811))
