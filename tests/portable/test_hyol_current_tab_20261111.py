"""Nickname-free current-tab execution still preserves window/page/ledger gates."""
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_current_tab as tab
import hyol_scheduler as hs
from hyol_run_context import RunContext


class CurrentTabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ctx = RunContext(self.root, self.root / 'state', identifier='original-run',
                              hwnd=42, pid=7, current_tab_only=True)
        pixels = np.tile(np.arange(1920, dtype=np.uint8), (1032, 1))
        self.frame = Image.fromarray(pixels).convert('RGB')
        s = self.s = object.__new__(hs.Scheduler)
        s.hwnd, s.run_context, s.config = 42, self.ctx, {'HideOtherPlayers': '0'}
        s.state = hs.StateStore([], directory=self.ctx.directory, restore_history=False)
        s.stop, s.no_content_clicks, s.content_click_count = threading.Event(), False, 0
        s.command_kind = None
        s.capture, s.wait_interruptible, s.event = Mock(return_value=self.frame), Mock(), Mock()
        s._generic_active_tab_x = Mock(return_value=180)
        s.offline_dialog_visible, s.main_ready = Mock(return_value=False), Mock(return_value=True)
        s.save_raw_evidence = Mock(return_value=self.root / 'frame.png')
        s.template = Mock(return_value=(True, 1., 0, 0))
        s.templates = hs.TemplateStore(.90)
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(hs, 'LOGS', self.root / 'logs'))
        self.stack.enter_context(patch.object(hs.Win32, 'pid', return_value=7))
        self.foreground = self.stack.enter_context(patch.object(hs.Win32, 'foreground', return_value=42))
        self.stack.enter_context(patch.object(hs.Win32, 'game_windows', return_value=[42]))
        self.stack.enter_context(patch('hyol_multi_solo.tab_close_positions', return_value=(214,)))
        self.stack.enter_context(patch('hyol_accounts.game_session_token', return_value='session-42'))
        self.stack.enter_context(patch('hyol_preparation.prepare_home_startup', side_effect=lambda s,a,f,r:f))
        self.stack.enter_context(patch('hyol_preparation.hide_first_world'))
        self.stack.enter_context(patch('hyol_navigation.preparation_blocked', return_value=False))
        self.return_leaf = self.stack.enter_context(patch('hyol_navigation.return_to_leaf', side_effect=self.leaf))
        self.ocr = self.stack.enter_context(patch('hyol_checkpoints.current_identity_mask',
                                                side_effect=AssertionError('Nickname OCR forbidden')))
        self.identity = self.stack.enter_context(patch('hyol_accounts.collect_current_identity',
                                                     side_effect=AssertionError('Identity collection forbidden')))

    def leaf(self, scheduler, account, **kwargs):
        scheduler.state.accounts[account.name]['navigation'] = {'return_leaf': {
            'status': 'done', 'evidence': 'leaf.png', 'samples': ['one.png', 'two.png', 'three.png']}}
        scheduler.state.save_account(account.name)
        return True

    def prepare(self):
        return tab.prepare(self.s, {'scope': 'current', 'slots': []})

    def test_preparation_does_not_collect_or_compare_nickname(self):
        rows = self.prepare()
        self.assertTrue(rows[0]['leaf_verified'])
        self.assertEqual('current_tab', self.ctx.binding['selection_mode'])
        self.ocr.assert_not_called()
        self.identity.assert_not_called()

    def test_changing_or_missing_nickname_pixels_do_not_block_selected_tab(self):
        self.prepare()
        account = self.s.accounts[0]
        for value in (0, 90, 255):
            frame = self.frame.copy()
            frame.paste((value,) * 3, (105, 72, 250, 104))
            self.assertTrue(self.s.verify_identity(account, frame)[0])
        self.ocr.assert_not_called()

    def test_changed_selected_tab_is_rejected(self):
        self.prepare()
        self.s._generic_active_tab_x.return_value = 315
        self.assertFalse(self.s.verify_identity(self.s.accounts[0], self.frame)[0])

    def test_foreign_foreground_is_rejected(self):
        self.prepare()
        self.foreground.return_value = 99
        self.assertFalse(self.s.verify_identity(self.s.accounts[0], self.frame)[0])

    def test_replaced_window_process_is_rejected(self):
        self.prepare()
        with patch.object(hs.Win32, 'pid', return_value=8):
            with self.assertRaises(hs.PendingError):
                self.s.verify_identity(self.s.accounts[0], self.frame)

    def test_previous_run_owner_and_pending_mail_are_preserved(self):
        prior = hs.StateStore(['old-owner'], directory=self.ctx.directory, restore_history=False)
        prior.accounts['old-owner']['actions'] = {'mail_claim_all': {'status': 'pending', 'proof': 'original'}}
        prior.save_account('old-owner')
        (self.ctx.directory / 'account_identities.json').write_text(json.dumps({'old-owner': {'mask': 'not-read'}}))
        self.prepare()
        self.assertEqual('old-owner', self.s.accounts[0].name)
        self.assertEqual({'status': 'pending', 'proof': 'original'},
                         self.s.state.accounts['old-owner']['actions']['mail_claim_all'])

    def test_same_run_cannot_be_attached_to_another_window_session(self):
        self.prepare()
        with patch('hyol_accounts.game_session_token', return_value='another-session'):
            with self.assertRaisesRegex(hs.PendingError, '原轮'):
                self.prepare()

    def test_reused_preparation_never_reads_nickname(self):
        self.prepare()
        account = self.ctx.adopt_prepared_current(self.s, self.frame)
        self.assertEqual(self.ctx.binding['mapping'][1], account.name)
        self.assertIsNone(self.s._verified_current_mask)
        self.ocr.assert_not_called()

    def test_missing_page_anchor_still_blocks_input(self):
        self.prepare()
        self.s.ensure_window = Mock()
        self.s.template.return_value = (False, 0., 0, 0)
        with self.assertRaisesRegex(hs.SafetyError, 'page anchor guard failed'):
            self.s._content_guard_once(self.s.accounts[0], ('mail_page_title.bmp',))
        self.ocr.assert_not_called()

    def test_nickname_free_preparation_is_limited_to_current_scope(self):
        with self.assertRaises(hs.SafetyError):
            tab.prepare(self.s, {'scope': 'tabs', 'slots': [1, 2]})
        self.return_leaf.assert_not_called()


if __name__ == '__main__':
    unittest.main()
