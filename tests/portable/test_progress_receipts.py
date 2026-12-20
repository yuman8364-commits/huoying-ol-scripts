"""Compare the badge and the detached task_completed detail from the same evidence."""
import json
from unittest import TestCase
from unittest.mock import patch
import test_progress_fast as fixture
import hyol_puzzle as puzzle
import hyol_task_progress as reader
from test_pipeline_receipts import DONE


class ProgressAudit(TestCase):
    def setUp(self):
        self.enterContext(patch.object(fixture,'DAY','2026-10-11'))
        self.enterContext(patch.object(fixture,'RUN','20261011_local'))
        self.fx = fixture.ProgressRefreshTests()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.fx.log.write_bytes(fixture.lines(self.fx.event))

    def project(self, scope, tasks):
        self.fx.ledger('a',{},scope)
        folder = self.fx.root/'state'
        if scope:
            folder = folder/'runs'/scope
        path=next((folder/fixture.DAY).glob('*_tasks.json'))
        path.write_text(json.dumps(tasks))
        before=path.read_bytes()
        rows=self.fx.reader.load(fixture.DAY, scope)['rows']
        self.assertEqual(path.read_bytes(),before)
        return rows[0]['tasks']

    def test_incomplete_special_receipts_never_show_detail_as_done(self):
        tasks = {key:dict(DONE) for key in ('ranking','puzzle','weekend','daruma','anniversary',
                                           'training_record','escort','managed')}
        for scope in (None,fixture.RUN):
            projected = self.project(scope,tasks)
            for key in tasks:
                with self.subTest(scope=scope,key=key):
                    self.assertEqual((projected[key]['status'], projected[key].get('task_completed')),
                                    ('pending', False))

    def test_return_still_pending_must_preserve_earned_result(self):
        tasks = {'mail':dict(DONE,home_returned=False),
                 'ranking':dict(DONE,remaining=0,zero_verified=True,home_returned=False)}
        for scope in (None,fixture.RUN):
            projected = self.project(scope,tasks)
            for key in tasks:
                self.assertEqual((projected[key]['status'],projected[key]['task_completed']), ('pending',True))

    def test_historical_puzzle_view_respects_its_own_activity_day(self):
        claims={d.key:dict(claimed=True, solved=True, claim_evidence=d.key) for d in puzzle.DIFFICULTIES}
        with patch.object(reader,'local_day',return_value='2026-12-19'):
            for scope in (None,fixture.RUN):
                for stamp, day, valid in (('04:59:59','2026-10-10',True),('05:00:00',fixture.DAY,True),
                                          ('05:01:00','2026-10-10',False)):
                    with self.subTest(scope=scope,stamp=stamp):
                        row=dict(DONE, finished_at=fixture.DAY+'T'+stamp+'+08:00', puzzle=dict(
                            game_day=day, status='done', difficulties=claims))
                        rec=self.project(scope,{'puzzle':row})['puzzle']
                        self.assertEqual((rec['status'],rec['task_completed']),
                                         ('done',True) if valid else ('pending',False))

    def test_generic_log_does_not_certify_special_action_receipts(self):
        special=('ranking','escort','daruma','anniversary','training_record','puzzle','weekend')
        events=[dict(self.fx.event,event='multi_solo_task_complete',ts='02',task=task) for task in special]
        self.fx.log.write_bytes(fixture.lines(self.fx.event,*events))
        projected=self.project(fixture.RUN,{})
        for task in special:
            with self.subTest(task=task):
                self.assertEqual((projected[task]['status'],projected[task]['task_completed']), ('pending',False))

    def test_valid_generic_log_only_mail_stays_confirmed(self):
        self.fx.log.write_bytes(fixture.lines(self.fx.event,
             dict(self.fx.event,event='multi_solo_task_complete',ts='02',task='mail')))
        rec = self.project(fixture.RUN,{})['mail']
        self.assertEqual((rec['status'],rec['task_completed']),('done',True))

    def test_current_day_rollover_and_pending_record_never_reuse_old_stamp(self):
        claims={d.key:dict(claimed=True, solved=True, claim_evidence=d.key) for d in puzzle.DIFFICULTIES}
        with patch.object(reader,'local_day',return_value=fixture.DAY), patch.object(puzzle,'activity_day',return_value=fixture.DAY):
            for scope in (None, fixture.RUN):
                for game, status, valid in (('2026-10-10','done',False), (fixture.DAY,'done',True),
                                             (fixture.DAY,'pending',False)):
                    with self.subTest(scope=scope,game=game,status=status):
                        row=dict(DONE, status=status, finished_at=fixture.DAY+'T04:59:59+08:00',
                                 puzzle=dict(game_day=game, status='done', difficulties=claims))
                        rec=self.project(scope,{'puzzle':row})['puzzle']
                        self.assertEqual(rec['status'],'done' if valid else 'pending')
                        if status=='done':
                            self.assertIs(rec['task_completed'], valid)

    def test_noncanonical_evidence_day_does_not_reopen_or_promote_old_work(self):
        with patch.object(reader,'local_day',return_value='2026-12-19'):
            claims={d.key:dict(claimed=True, solved=True, claim_evidence=d.key) for d in puzzle.DIFFICULTIES}
            for stamp in ('malformed','2026-10-12T04:00:00+08:00'):
                row=dict(DONE, finished_at=stamp, puzzle=dict(game_day=fixture.DAY, status='done', difficulties=claims))
                rec=self.project(fixture.RUN,{'puzzle':row})['puzzle']
                self.assertEqual((rec['status'],rec['task_completed']), ('pending',False))

    def test_pending_history_requires_new_confirmation_even_when_older_logs_are_done(self):
        done = dict(self.fx.event,event='multi_solo_task_complete',task='ranking',ts='02')
        self.fx.log.write_bytes(fixture.lines(self.fx.event,done))
        row = dict(status='pending',task_completed=False,home_returned=True,last_error='needs a second observation')
        rec = self.project(fixture.RUN,{'ranking':row})['ranking']
        self.assertEqual((rec['status'],rec['task_completed'],rec['last_error']), ('pending',False,row['last_error']))
        self.assertEqual(rec['events'][-1],done)

    def test_current_pending_ledger_suppresses_only_the_old_completion_flag(self):
        done = dict(self.fx.event,event='multi_solo_task_complete',task='ranking',ts='02',
                    evidence='round.png',completed=2,remaining=0)
        self.fx.log.write_bytes(fixture.lines(self.fx.event,done))
        row = dict(status='pending',last_error='observed',home_returned=False)
        rec = self.project(fixture.RUN,{'ranking':row})['ranking']
        self.assertEqual((rec['status'],rec['task_completed'],rec['completed'],rec['remaining']),
                         ('pending',False,2,0))
        self.assertEqual(rec['evidence_paths'],['round.png'])
        self.assertEqual(rec['events'][-1],done)
        row.update(task_completed=True,remaining=0,zero_verified=True)
        confirmed = self.project(fixture.RUN,{'ranking':row})['ranking']
        self.assertEqual((confirmed['status'],confirmed['task_completed'],confirmed['home_returned']),
                         ('pending',True,False))

    def test_complete_history_and_current_request_share_no_authority(self):
        claims={d.key:dict(claimed=True, solved=True, claim_evidence=d.key) for d in puzzle.DIFFICULTIES}
        row=dict(DONE, finished_at=fixture.DAY+'T05:00:00+08:00', puzzle=dict(
                 game_day=fixture.DAY,status='done',difficulties=claims),daruma_game_day=fixture.DAY,
                 zero_verified=True,zero_evidence='zero.png',remaining=0)
        with patch.object(reader,'local_day',return_value='2026-12-19'), patch.object(
                  puzzle,'activity_day', wraps=puzzle.activity_day) as gate:
            for scope in (None,fixture.RUN):
                ledger = self.project(scope,{'weekend':row})['weekend']
                self.assertEqual((ledger['status'],ledger['task_completed']),('done', True))
                gate.assert_called()
                with patch.object(puzzle,'activity_day',return_value='2026-12-19'):
                    self.assertFalse(reader.complete('weekend',row))
            row.update(daruma_game_day='2026-10-10')
            rec = self.project(None,{'weekend':row})['weekend']
            self.assertEqual((rec['status'],rec['task_completed']),('pending',False))

    def test_generic_skip_without_a_receipt_cannot_confirm_the_claim_detail(self):
        skipped = dict(self.fx.event,event='multi_solo_task_skip_done',task='ranking',ts='02')
        self.fx.log.write_bytes(fixture.lines(self.fx.event,skipped))
        rec = self.project(fixture.RUN,{})['ranking']
        self.assertEqual((rec['status'],rec['task_completed']),('pending',False))
        self.assertEqual(rec['events'][-1], skipped)
