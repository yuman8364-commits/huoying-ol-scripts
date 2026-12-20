"""Controller receipts and preference isolation. No real application or device."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import hyol_desktop_settings as settings
import hyol_runtime as runtime
from hyol_task_order import defaults


class Preferences(TestCase):
    def test_nested_edits_do_not_change_inputs_or_reuse_authorizations(self):
        data = dict(tasks=['mail'], currentTeamTasks=['bond'], pipelineTasks=['wanted'],
                    teamTasks=['wanted'], currentTaskOrder=['arena_3v3', 'mail'], members=[2],
                    preformedPairs=[[1,2]], bondTeamGoals=[[1,'score',2]], newBondRound=True,
                    escortPriorSettled=True, taskOrder=defaults(), pipelineLeaders=[1,'',None],
                    preformedTrio=[1,2,3], groceryItems=['secret_pages'])
        before = deepcopy(data)
        saved = settings.validate(data)
        self.assertFalse(saved['newBondRound'] or saved['escortPriorSettled'])
        self.assertEqual(saved['currentTaskOrder'], ['mail','arena_3v3'])
        self.assertEqual(saved['pipelineLeaders'], [1,None,None])
        for key in ('preformedPairs', 'bondTeamGoals'):
            saved[key][0].clear()
        saved['taskOrder']['solo'].clear()
        for item in saved.values():
            if isinstance(item, list):
                item.clear()
        self.assertEqual(data, before)


class BondHandoff(TestCase):
    def test_previously_finished_round_cannot_redirect_new_ready_result_to_managed(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        state = home/'state'
        state.mkdir()
        previous = dict(owner='old', run_id='old-run', requested=1, completed=1, status='done', phase='ready')
        proof = home/'ready.png'
        proof.write_bytes(b'fixture')
        for status, code, owner in (('pending', 0, 'new'), ('done', 0, 'new'),
                                    ('done', False, 'new'), ('done', 0, '')):
            ticket = dict(status=status, owner='old', request=previous, evidence='old.png')
            path = state/'unified_bond_finish.json'
            path.write_text(json.dumps(ticket), encoding='utf-8')
            events = []
            control = runtime.RuntimeController(events.append, home)
            runner = SimpleNamespace(keep_ready=True, scheduler=SimpleNamespace(), run=Mock(return_value=code),
                                     _unified_owner=owner, request=dict(previous, owner=owner, run_id='new-run',
                                                                       ready_evidence=str(proof)))
            with self.subTest(status=status, code=code, owner=owner), patch.object(runtime.hs,'ForegroundRuntimeLease'), \
                    patch.object(runtime,'preflight_live',return_value=dict(status='ready',healthy=True,content_clicks=0)), \
                    patch.object(runtime,'manual_pause_status',return_value={'paused':False}), \
                    patch.object(runtime,'make_runner',return_value=runner), \
                    patch.object(control,'_finish_bond',return_value='home.png') as finish:
                control._run(runtime.RunRequest(mode='bond',new_bond_round=True,bond_count=1))
                receipt = next(e for e in events if e['event']=='unified_finished')
                verified = type(code) is int and owner
                self.assertEqual(receipt['status'], 'complete' if verified else 'pending')
                if status == 'pending':
                    runner.run.assert_not_called()
                    finish.assert_called_once_with(runner,managed_enabled=True)
                    self.assertEqual(runner.request,previous)
                else:
                    runner.run.assert_called_once()
                    finish.assert_not_called()
                    self.assertEqual(json.loads(path.read_text()),ticket)
                    if verified:
                        self.assertEqual(receipt['bond_ready_evidence'], str(proof))
                    self.assertEqual(receipt['final_managed_evidence'],'')
