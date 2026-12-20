"""Timing instrumentation must preserve guarded decisions and release every hook."""
from functools import wraps
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from PIL import Image

import hyol_scheduler as hs
from hyol_performance import PerformanceMeter
from hyol_daily_tasks import DailyScheduler
from hyol_team_pipeline import PipelineScheduler, SixTabScheduler


class MeterTests(TestCase):
    def scheduler(self, kind=hs.Scheduler):
        scheduler = object.__new__(kind)
        scheduler.templates = hs.TemplateStore(.98)
        scheduler.active = hs.Account(1,'A',100)
        scheduler._performance_task = 'mail'
        return scheduler

    def test_native_boolean_and_score_paths_stay_measured(self):
        name, roi = 'puzzle_select_title.bmp', (0,0,460,160)
        frame = Image.new('RGB',roi[2:])
        for kind in (hs.Scheduler, DailyScheduler, SixTabScheduler, PipelineScheduler):
            s = self.scheduler(kind)
            s.templates.begin_frame(frame)
            with self.subTest(kind=kind), patch.object(hs,'ncc', wraps=hs.ncc) as full:
                meter = PerformanceMeter(s)
                try:
                    self.assertTrue(hs.plain_templates(s,frame))
                    self.assertFalse(hs.visible(s,name,roi,frame))
                    full.assert_not_called()
                    self.assertFalse(s.template(name,roi,frame)[0])
                    self.assertEqual(full.call_count,1)
                    rows = meter.snapshot()
                    self.assertEqual(rows['template']['calls'],2)
                    self.assertEqual(rows['recognition']['calls'],2)
                    self.assertEqual(meter.scope_snapshot(),[dict(account='A',task='mail',operations=rows)])
                finally:
                    meter.close()
                self.assertTrue(hs.plain_templates(s,frame))
                self.assertNotIn('template',vars(s))
                self.assertNotIn('match',vars(s.templates))

    def test_coordinate_lookup_stays_measured_without_a_second_search(self):
        s = self.scheduler()
        frame = Image.new('RGB', (460,160))
        frame._hyol_observations = {}
        s.templates.begin_frame(frame)
        meter = PerformanceMeter(s)
        try:
            self.assertFalse(hs.locate_template(s, 'puzzle_select_title.bmp', (0,0,460,160), frame, .97)[0])
            self.assertEqual(meter.snapshot()['template']['calls'], 1)
            self.assertEqual(meter.snapshot()['recognition']['calls'], 1)
        finally:
            meter.close()
        self.assertNotIn('_coordinate_template', vars(s))

    def test_partial_setup_failure_restores_bound_and_global_methods(self):
        s = self.scheduler()
        s.state = SimpleNamespace()
        before = (dict(vars(s)),dict(vars(s.templates)),hs.atomic_json)
        try:
            with self.assertRaises(AttributeError):
                PerformanceMeter(s)
            self.assertIs(hs.atomic_json,before[2])
            self.assertEqual(vars(s),before[0])
            self.assertEqual(vars(s.templates),before[1])
        finally:
            hs.atomic_json=before[2]

    def test_a_wrapped_custom_matcher_never_becomes_a_native_probe(self):
        for target in ('template','match'):
            s = self.scheduler()
            obj = s if target=='template' else s.templates
            @wraps(getattr(obj,target))
            def custom(*args,**kwargs):
                return True,.99,3,4
            setattr(obj,target,custom)
            meter = PerformanceMeter(s)
            try:
                frame = Image.new('L',(100,100))
                self.assertFalse(hs.plain_templates(s,frame))
                self.assertTrue(hs.visible(s,'puzzle_select_title.bmp',(0,0,100,100),frame))
            finally:
                meter.close()
            self.assertIs(getattr(obj,target),custom)

    def test_out_of_order_close_keeps_one_dispatcher_and_restores_globals(self):
        s, other = self.scheduler(), self.scheduler()
        s.capture = other.capture = lambda: hs.atomic_json('fake', {})
        with patch.object(hs, 'atomic_json', lambda *_:None):
            original = hs.atomic_json
            first = PerformanceMeter(s)
            wrapper = hs.atomic_json
            second = PerformanceMeter(other)
            try:
                self.assertIs(hs.atomic_json, wrapper)
                first.close()
                other.capture()
                self.assertEqual(second.snapshot()['atomic_json']['calls'], 1)
                self.assertFalse(first.snapshot())
            finally:
                first.close()
                second.close()
            self.assertIs(hs.atomic_json, original)

    def test_overlapping_use_of_same_worker_releases_instance_only_once(self):
        s = self.scheduler()
        probe = (Image.new('L',(5,5)), hs.ASSETS/'puzzle_select_title.bmp', (0,0,5,5))
        # Compare with normal cache state after the same unmetered read.
        expected = s.templates.match(*probe)
        self.assertEqual(s.templates._asset_bytes, probe[1].stat().st_size)
        before = (dict(vars(s)), dict(vars(s.templates)), hs.atomic_json)
        outer = PerformanceMeter(s)
        inner = PerformanceMeter(s)
        outer.close()
        try:
            self.assertTrue(hs.plain_templates(s, Image.new('L',(11,11))))
            self.assertEqual(s.templates.match(*probe), expected)
            self.assertEqual(inner.snapshot()['recognition']['calls'],1)
        finally:
            inner.close()
        self.assertEqual(vars(s),before[0])
        self.assertEqual(vars(s.templates),before[1])
        self.assertIs(hs.atomic_json,before[2])

    def test_shared_worker_can_start_its_own_meter_after_a_borrowed_call(self):
        from concurrent.futures import ThreadPoolExecutor
        s, other = self.scheduler(), self.scheduler()
        s.capture = lambda: 'camera stub'
        other.capture = lambda: 'other'
        def worker():
            self.assertEqual(s.capture(), 'camera stub')
            nested = PerformanceMeter(other)
            try:
                self.assertEqual(other.capture(), 'other')
                return nested.snapshot()['capture']['calls']
            finally:
                nested.close()
        first = PerformanceMeter(s)
        try:
            with ThreadPoolExecutor(1) as pool:
                self.assertEqual(pool.submit(worker).result(timeout=3), 1)
            self.assertEqual(first.snapshot()['capture']['calls'], 1)
        finally:
            first.close()

    def test_custom_replacement_survives_teardown(self):
        s = self.scheduler()
        meter = PerformanceMeter(s)
        custom = s.capture = lambda: 'new'
        meter.close()
        self.assertIs(s.capture, custom)

    def test_nested_same_scheduler_attributes_calls_only_to_latest_worker(self):
        s = self.scheduler(DailyScheduler)
        frame = Image.new('RGB',(460,160))
        probe = lambda: hs.visible(s,'puzzle_select_title.bmp',(0,0,460,160),frame)
        original = hs.atomic_json
        outer = PerformanceMeter(s)
        try:
            inner = PerformanceMeter(s)
            try:
                self.assertTrue(hs.plain_templates(s,frame))
                self.assertFalse(probe())
                self.assertEqual(inner.snapshot()['recognition']['calls'],1)
                self.assertEqual(outer.snapshot(),{})
            finally:
                inner.close()
            self.assertFalse(probe())
            self.assertEqual(outer.snapshot()['recognition']['calls'],1)
        finally:
            outer.close()
        self.assertIs(hs.atomic_json,original)
