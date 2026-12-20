"""Read-only synthetic pipeline ledger projections. No controller, reader thread or real UI."""
import unittest
from types import SimpleNamespace as NS
import test_clock_updates as clock
from test_pipeline_receipts import pipeline, DONE
import hyol_arena_3v3 as arena
import hyol_team_pipeline as team
import hyol_desktop_bridge as bridge


class ReceiptAudit(unittest.TestCase):
    def setUp(self):
        self.case = clock.ClockUpdates()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.ui = self.case.ui
        self.ui._rows = [dict(index=1, account='A')]

    def compare(self, code, task, expected, names=('A', 'B')):
        self.ui._request = req = bridge.RunRequest(mode='team_then_multi', team_tasks=(code,),
                                                    bond_count=1, tasks=(), final_managed=False,
                                                    preformed_trio=(1,2,3) if len(names)==3 else ())
        slot = dict(owner='A', leader_slot=1, members=list(names),
                    tasks={team.TASK_KEYS[code]: task})
        runner = pipeline('mail', DONE)
        runner.bond_count = req.bond_count
        checked = team.task_verified(slot, code, runner)
        self.assertIs(checked, expected)
        self.ui._read_pipeline(dict(id='run', teams={'1': slot}))
        rec = self.ui._snapshot()['accounts'][0]['tasks'][code]
        self.assertEqual((rec['status'], rec['task_completed']),
                         ('done', True) if expected else ('pending', False), code)

    def test_done_needs_full_receipt(self):
        for code in team.TASK_KEYS:
            with self.subTest(code=code):
                self.compare(code, dict(DONE, evidence='result.png'), False,
                             ('A','B','C') if code == 'arena_3v3' else ('A','B'))

    def test_valid_receipts_remain_done(self):
        template = dict(DONE, evidence='result.png')
        self.compare('wanted', dict(template, empty_evidence='empty.png'), True)
        self.compare('group_instance', dict(template, daily_remaining=0, friendship_remaining=0,
                                            reward_exhausted=True, zero_evidence='z.png'), True)
        self.compare('strong_approach', dict(template, captain='A', captain_remaining=0,
                                             captain_observations=3, reward_exhausted=True,
                                             zero_evidence='z.png'), True)
        result = dict(battle=1, result_evidence='result', ready_evidence='ready', team_evidence='room')
        self.compare('bond', dict(template, phase='done', requested=1, completed=1, owner='A',
                                  members=['B','A'], verified_results=[result]), True)
        names = ('A', 'B', 'C')
        row = dict(exited=True, unteamed_evidence='left', home_evidence='home',
                   rewards={k:dict(state='claimed') for k,_,_ in arena.REWARDS},
                   chests={str(k):dict(state='claimed') for k in arena.MILESTONES})
        self.compare('arena_3v3', dict(template, members={name:row for name in names}), True, names)
