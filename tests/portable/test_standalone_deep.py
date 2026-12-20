"""Synthetic Daruma observations, fake time and disposable checkpoints only."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from daruma_standalone import engine, journal, vision as v
from daruma_standalone.runtime import Desktop, content_loaded
from daruma_standalone.trace import REWARDS, crop_roi


def reward_strip(count):
    strip = np.zeros((REWARDS[3]-REWARDS[1], REWARDS[2]-REWARDS[0], 3), np.uint8)
    for i, (_, y, _, end) in enumerate(v.SLOTS):
        rows = strip[y-REWARDS[1]:end-REWARDS[1]]
        if i < count:
            rows[:8] = (180, 100, 15)
        else:
            rows[:] = (160, 21, 22)
    return strip


class StandaloneTests(unittest.TestCase):
    def test_loaded_requires_the_original_global_contrast(self):
        frame = Image.new('RGB', (1920, 1032), 'black')
        frame.paste('white', (0, 0, 1920, 69))
        self.assertFalse(content_loaded(frame))
        for contrast in (12, 16, 17, 36, 58):
            for region in ((960, 69, 1919, 1031), (1, 69, 480, 550)):
                sample = frame.copy()
                sample.paste((contrast,)*3, region)
                pixels = sample.crop((1, 69, 1919, 1031)).resize((96, 48)).convert('L')
                self.assertEqual(content_loaded(sample), np.asarray(pixels).std() >= 8)

    def test_center_contrast_can_confirm_loading_without_full_resample(self):
        frame = Image.new('RGB', (1920, 1032), 'black')
        frame.paste('white', (1000, 450, 1460, 650))
        view = (1, 69, 1919, 1031)
        expected = frame.crop(view).resize((96, 48)).convert('L')
        self.assertGreater(np.asarray(expected).std(), 8)
        with patch.object(frame, 'crop', wraps=frame.crop) as cuts:
            self.assertTrue(content_loaded(frame))
            self.assertNotIn(view, [item.args[0] for item in cuts.call_args_list])
        for delta in (0, 15, 16, 17, 24, 36, 64, 65):
            frame.paste((delta,) * 3, (1000, 450, 1460, 650))
            thumb = frame.crop(view).resize((96, 48)).convert('L')
            self.assertEqual(content_loaded(frame), np.asarray(thumb).std() >= 8)

    def test_all_six_rewards_must_be_clear_and_contiguous(self):
        for count in range(7):
            strip = reward_strip(count)
            self.assertEqual(v.layer_count(Image.fromarray(strip), REWARDS[:2]), count)
            self.assertEqual(v.layer_count(strip, REWARDS[:2]), count)
        strip[:42] = (160, 21, 22)
        with self.assertRaisesRegex(v.Pending, '不连续'):
            v.layer_count(strip, REWARDS[:2])
        strip[:42] = 255
        with self.assertRaisesRegex(v.Pending, '遮挡'):
            v.layer_count(strip, REWARDS[:2])

    def test_custom_matcher_keeps_its_threshold_and_full_menu_region(self):
        vision = v.Vision.__new__(v.Vision)
        frame = object()
        vision.match = Mock(side_effect=lambda _, name, *args: (name == 'daruma_weekend_menu.bmp',))
        self.assertEqual(vision.page(frame), 'menu')
        vision.match.assert_called_with(frame, 'daruma_weekend_menu.bmp', (475, 240, 705, 755), .93)
        vision.match.assert_any_call(frame, 'offline_login_prompt.bmp', (650, 350, 1300, 780), .98)

    def test_role_reuse_detects_both_input_changes(self):
        frame = Image.new('RGB', (160, 20))
        frame.paste('white', (0, 0, 72, 2))
        role = v.identity_mask(frame)
        binding = dict(identity=role.astype(int).tolist())
        desktop = SimpleNamespace(binding=binding, _enrolled_role=(role.astype(int).tolist(), role))
        self.assertTrue(Desktop._role_matches(desktop, frame))
        self.assertFalse(Desktop._role_matches(desktop, Image.new('RGB', frame.size)))
        binding['identity'][0][:] = [0]*160
        self.assertFalse(Desktop._role_matches(desktop, frame))

    def test_completed_history_never_hides_replacement_or_corruption(self):
        with TemporaryDirectory() as root, patch.object(journal, '_finished', {}):
            binding = dict(key='owner', session='same', identity=[[1]*16])
            path = Path(root)/'runs'/'z'/'checkpoint.json'
            journal.atomic_json(path, dict(binding=binding, status='done', intent={'sent': True}))
            raw = path.read_bytes()
            stamp = path.stat().st_mtime_ns
            with patch.object(journal.json, 'loads', wraps=json.loads) as loads:
                journal.Journal(root, binding)
                journal.Journal(root, binding)
                self.assertEqual(loads.call_count, 2)  # one closed, one newly created
            path.write_bytes(raw.replace(b'"done"', b'"live"'))
            os.utime(path, ns=(stamp, stamp))
            resumed = journal.Journal(root, binding)
            self.assertEqual(resumed.path, path)
            self.assertTrue(resumed.data['intent']['sent'])
            with self.assertRaises(v.Pending):
                resumed.begin('strike')
            path.write_bytes(b'!'+raw[1:])
            os.utime(path, ns=(stamp, stamp))
            with self.assertRaisesRegex(v.Pending, '无法读取'):
                journal.Journal(root, binding)

    def test_trace_observes_each_bar_once_and_keeps_evidence_pending(self):
        with TemporaryDirectory() as root:
            runner = engine.DarumaRunner(0, root=root, desktop_factory=Mock())
            runner.journal = journal.Journal(root, {'key': 'offline'})
            before = runner.journal.evidence(Image.new('RGB', (1240, 700)), 'before')
            intent = runner.journal.begin('strike', before_layers=1, zone=[1035, 1053], before_evidence=before)
            runner.journal.sent()
            frame = np.zeros((v.TRACE[3]-v.TRACE[1], v.TRACE[2]-v.TRACE[0], 3), np.uint8)
            x, y = v.TRACE[:2]
            frame[REWARDS[1]-y:REWARDS[3]-y, REWARDS[0]-x:REWARDS[2]-x] = reward_strip(2)
            frame[610-y:625-y, 960-x:1079-x] = 255
            for column in (1044, 1208):
                frame[717-y:728-y, column-x-3:column-x+4] = (255, 185, 18)
            runner.desktop = Mock()
            runner.desktop.roi.side_effect = [(frame, i*.015, .003) for i in range(4)]
            with patch.object(engine, 'time', SimpleNamespace(perf_counter=lambda: 0)), \
                 patch.object(engine, 'flame_columns', wraps=v.flame_columns) as observe, \
                 patch.object(v, 'flame_columns', side_effect=AssertionError('repeated scan')):
                runner.record_trace(intent)
            self.assertEqual(observe.call_count, 3)
            self.assertEqual([c.args for c in runner.desktop.wait.call_args_list], [(.012,), (.012,)])
            runner.desktop.pulse.assert_not_called()
            self.assertTrue(runner.journal.data['intent']['sent'])
            with np.load(intent['trace'], allow_pickle=False) as trace:
                np.testing.assert_array_equal(trace['timestamps'], [0, .015, .030])
                for name, roi in [('frames', v.BAR), ('bottom_frames', v.BOTTOM), ('reward_frames', REWARDS)]:
                    np.testing.assert_array_equal(trace[name], [crop_roi(frame, roi)]*3)
                self.assertEqual(v.judgment_from_frames(trace['frames'], intent['zone'], v.BAR), 1044)
