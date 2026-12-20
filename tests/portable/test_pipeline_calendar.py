"""Exercise the calendar boundary without launching a runner or publishing state."""
from copy import deepcopy
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch, Mock

import hyol_daily_tasks as daily
import hyol_team_pipeline as team
from test_pipeline_receipts import pipeline, DONE

MONDAY = '2026-10-12'
SATURDAY = '2026-10-10'


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.at


class CalendarAudit(TestCase):
    def setUp(self):
        self.enterContext(patch.object(daily, 'datetime', Clock))
        self.enterContext(patch.object(team.hs, 'atomic_json'))
        Clock.at = datetime.fromisoformat(MONDAY + 'T04:59:59')

    def test_monday_cutoff_cannot_erase_original_unresolved_request(self):
        for task in ('puzzle','daruma','weekend'):
            with self.subTest(task=task):
                Clock.at = datetime.fromisoformat(MONDAY + 'T04:59:59')
                owner = pipeline(task, {'status':'pending'}, MONDAY)
                owner.path = 'fake'
                self.assertFalse(owner.completed())
                self.assertEqual(owner._selected_solo_tasks(()), (task,))
                original = deepcopy(owner.record)
                Clock.at = datetime.fromisoformat(MONDAY + 'T05:00:00')
                owner.save()
                self.assertFalse(owner.completed())
                self.assertEqual(owner.summary()['batch_status'], 'pending')
                with self.assertRaises(team.hs.PendingError):
                    owner._selected_solo_tasks(())
                for key, val in original.items():
                    self.assertEqual(owner.record[key], val)

    def test_saturday_cutoff_cannot_silently_add_new_solo_work(self):
        Clock.at = datetime.fromisoformat(SATURDAY + 'T04:59:59')
        owner = pipeline('puzzle', {}, SATURDAY)
        owner.path = 'fake'
        self.assertEqual(owner._selected_solo_tasks(()), ())
        Clock.at = datetime.fromisoformat(SATURDAY + 'T05:00:00')
        owner.save()
        with self.assertRaises(team.hs.PendingError):
            owner._selected_solo_tasks(())
        self.assertEqual(owner.record['effective_solo_tasks'], [])

    def test_bad_weekday_type_does_not_count_as_calendar_skip(self):
        Clock.at = datetime.fromisoformat(MONDAY+'T05:01:00')
        owner = pipeline('puzzle', {}, MONDAY)
        self.assertTrue(owner.completed())
        for bad in (False,0.0):
            owner.record['calendar_skipped_tasks']['puzzle']['weekday']=bad
            with self.subTest(bad=bad):
                self.assertFalse(owner.completed())

    def test_new_run_still_saves_original_calendar(self):
        for at, expected in (('04:59:59', ['puzzle']), ('05:00:00', [])):
            with self.subTest(at=at):
                Clock.at = datetime.fromisoformat(MONDAY+'T'+at)
                owner = pipeline('puzzle', {}, MONDAY)
                owner.path = 'fake'
                owner.scheduler=NS(state=NS(day=MONDAY),session_token='session',_bound_identity_names={1:'A',2:'B'})
                owner.request_key=Mock(return_value={'solo_tasks':['puzzle']})
                owner.run_context=NS(identifier='test',pipeline_resume=False)
                with patch('hyol_team_resume.checkpoint_started'):
                    owner.initialize_run()
                self.assertEqual(owner.record['effective_solo_tasks'], expected)
                self.assertEqual(owner._selected_solo_tasks(()), tuple(expected))

    def test_no_calendar_change_keeps_requests_and_skip_exact(self):
        for task, at, selected in (('puzzle','05:00:00',()),('puzzle','04:59:00',('puzzle',)),
                                   ('mail','04:59:00',('mail',))):
            Clock.at = datetime.fromisoformat(MONDAY+'T'+at)
            owner = pipeline(task, DONE, MONDAY)
            owner.path = 'fake'
            owner.save()
            self.assertEqual(owner._selected_solo_tasks(()), selected)
            self.assertEqual(owner.completed(), task=='mail' or not selected)


    def test_resume_refuses_calendar_change_before_any_event_or_save(self):
        owner = pipeline('puzzle', {'status':'pending'}, MONDAY)
        owner.path = 'fake'
        owner.scheduler = NS(state=NS(day=MONDAY),session_token='session',event=Mock())
        owner.request_key = Mock(return_value=owner.record['request'])
        owner.run_context = NS(identifier='id',pipeline_resume=True)
        original = dict(deepcopy(owner.record), id='id', session_token='session')
        Clock.at = datetime.fromisoformat(MONDAY+'T05:00:00')
        with patch.object(team,'read_checkpoint',return_value=deepcopy(original)), self.assertRaises(team.hs.PendingError):
            owner.initialize_run()
        owner.scheduler.event.assert_not_called()
        team.hs.atomic_json.assert_not_called()
