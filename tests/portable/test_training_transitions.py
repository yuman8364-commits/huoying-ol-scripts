"""Offline training checks. All frames, waits, receipts and task inputs are simulated."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_checkpoints as cp
import hyol_scheduler as hs
import hyol_training_coordinator as coordinator
import hyol_training_record as training
import hyol_training_resume as resume


class TrainingTransitions(unittest.TestCase):
    def test_index_checks_all_translations_and_the_actual_overlap_edges(self):
        mask = np.zeros((23, 315), bool)
        mask[5:13, 11:18] = mask[2, -3] = True
        decoy = mask.copy()
        decoy[16, 200] = True  # Same line, different interior.
        index = training._RowIndex([dict(mask=mask), dict(mask=decoy)])
        for dy in range(-2, 3):
            for dx in range(-2, 3):
                query = np.roll(mask, (dy, dx), (0, 1))
                self.assertEqual(index.matches(query), [0], (dy, dx))
                query[2+dy, 312+dx] = False
                self.assertEqual(index.matches(query), [], (dy, dx))
        edge = mask.copy()
        edge[0, 0] = True  # Same interior key, different actual overlap.
        self.assertEqual(index.matches(edge), [])

    def test_two_attempts_require_close_reentry_and_remaining_cooldown(self):
        frame = Image.new('RGB', (800,400), 'black')
        rec, trace = {}, []
        scheduler = Mock(capture=lambda:frame, wait_until_main=lambda _:True, verify_identity=lambda *_:(True,),
                         content_guard=lambda *a,**kw:frame, save_raw_evidence=lambda *a:'proof',
                         template=lambda name,*a,**kw:(name != 'training_record_claimed.bmp',))
        scheduler.wait_interruptible.side_effect = lambda t: trace.append(t)
        def click(name,*args,**kw):
            if 'frame_predicate' in kw:
                self.assertTrue(kw['frame_predicate'](frame))
            trace.append(name)
        runner = Mock(scheduler=scheduler, account=hs.Account(1,'fake',180), record=lambda task:rec, click=click)
        row = dict(text='完成4次忍者测验4/4领取',description='完成4次忍者测验',key='goal',y=50,
                   current=4,target=4,claimable=True,progress_known=True,claim_roi=(550,25,680,70),proof_box=(5,5,320,40))
        with patch.object(training,'time',SimpleNamespace(time=lambda:100)), \
             patch.object(training,'open_record',return_value=((0,0,730,360),(100,100,155,155))) as opened, \
             patch.object(training,'layout',return_value=True), patch.object(training,'scroll'), \
             patch.object(training,'observe_page',side_effect=lambda *_:({},[dict(row)])):
            result = training.scan(runner,'attempt',collect_rewards=True,keep_open_after_claims=True)
            self.assertFalse(training.claim_visible(runner,row,frame,'third'))
        self.assertEqual(opened.call_count,2)
        self.assertEqual(result['claims_sent'],2)
        self.assertFalse(result['panel_open'])
        self.assertEqual(trace,[.2,.2,'training_record_claim.bmp','training_record_close.bmp',10,
                                .2,.2,'training_record_claim.bmp','training_record_close.bmp'])
        self.assertEqual(rec['claims']['goal']['status'],'pending')
        self.assertEqual([a['closed_verified'] for a in rec['claims']['goal']['attempts']],[True,True])

    def test_history_is_reused_only_while_the_actual_file_bytes_match(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)/'prior.bmp'
            image = Image.new('RGB',(400,100))
            image.paste('white',(38,24,48,29))
            image.save(path)
            record = dict(latest=dict(scan_complete=True,rows=[dict(evidence=str(path),proof_box=[25,20,390,45])]))
            runner = SimpleNamespace(record=lambda _:record)
            stamp = path.stat().st_mtime_ns
            with patch.object(Image,'open',wraps=Image.open) as opened:
                proof = training.prior_goal_proofs(runner)[0]
                proof['mask'].fill(False)
                self.assertEqual(training.prior_goal_proofs(runner)[0]['mask'].sum(),50)
                self.assertEqual(opened.call_count,1)
                Image.new('RGB',image.size).save(path)
                os.utime(path,ns=(stamp,stamp))
                self.assertEqual(training.prior_goal_proofs(runner),[])
                self.assertEqual(opened.call_count,2)

    def test_prior_run_identity_never_caches_the_action_or_a_changed_owner(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            path = root/'runs'/'prior'
            day = '2026-12-19'
            (path/day).mkdir(parents=True)
            mask = np.random.default_rng(611).integers(0,2,(32,145),dtype=np.uint8)
            ref = dict(mask=cp.encode_mask(mask),shape=list(mask.shape))
            registry = path/'account_identities.json'
            registry.write_text(json.dumps({'role':ref}))
            ledger = path/day/(hs.slug('role')+'.json')
            ledger.write_text(json.dumps(dict(actions={'daily_ranking_1_end':dict(status='pending')})))
            context = SimpleNamespace(identity_directory=root,directory=root/'runs'/'live',binding={'masks':{1:mask}})
            scheduler = SimpleNamespace(run_context=context,state=SimpleNamespace(day=day),
                                        _dynamic_identity_materials={'now':ref})
            r = SimpleNamespace(account=hs.Account(1,'now',180),scheduler=scheduler)
            with patch.object(cp,'joint_identity_assignment',wraps=cp.joint_identity_assignment) as assign:
                self.assertEqual(resume.pending_prior_sources(r)[0]['task'],'ranking')
                ledger.write_text('{}')
                self.assertEqual(resume.pending_prior_sources(r),[])
                self.assertEqual(assign.call_count,1)
                ledger.write_text(json.dumps(dict(actions={'quiz_start':dict(status='pending')})))
                self.assertEqual(resume.pending_prior_sources(r)[0]['task'],'quiz')
                registry.write_text(json.dumps({'other':ref}))
                self.assertEqual(resume.pending_prior_sources(r),[])
                scheduler.state.day='2026-12-20'
                self.assertEqual(resume.pending_prior_sources(r),[])

    def test_task_context_restores_budget_and_runner_even_on_interrupt(self):
        scheduler = SimpleNamespace(navigator='outer',training_request={'id':'old'})
        runner = SimpleNamespace(scheduler=scheduler,current='training',selected_tasks=('training',),save=Mock())
        req = dict(task='arena',started=1)
        with self.assertRaises(hs.SafetyError), coordinator.task_context(runner,req):
            self.assertIs(scheduler.training_request,req)
            self.assertIs(runner.training_request,req)
            raise hs.SafetyError('synthetic stop')
        self.assertEqual((scheduler.navigator,scheduler.training_request),('outer',{'id':'old'}))
        self.assertEqual((runner.current,runner.selected_tasks),('training',('training',)))
        self.assertFalse(hasattr(runner,'training_request'))
        runner.save.assert_called_once()
