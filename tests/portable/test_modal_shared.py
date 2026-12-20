"""Offline checks for ownership, immutable observations and recovery receipts."""
import unittest
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

import hyol_arena_3v3 as arena
import hyol_checkpoints as cp
import hyol_escort as escort
import hyol_identity_overlays as overlays
import hyol_puzzle as puzzle
import hyol_ranking as ranking
import hyol_scheduler as hs


class ModalRecovery(unittest.TestCase):
    def test_concurrent_receipt_does_not_get_overwritten_or_retried(self):
        image = Image.new('RGB', (400, 40))
        account = hs.Account(1, 'role', 180)
        s = SimpleNamespace(active=None, no_content_clicks=False, capture=lambda:image,
                            shared_state_directory=Path('synthetic'), template=lambda *a,**kw:(False,),
                            ensure_window=Mock(), check_stop=Mock(), wait_interruptible=Mock(),
                            _generic_active_tab_x=lambda _:180, offline_dialog_visible=lambda _:False,
                            click_template=Mock(return_value=True), content_guard=Mock(), save_raw_evidence=Mock())
        expected = ('mail', 'mail_close.bmp', (10,20,30,40), 15, 15, 10, 20)
        with patch.object(overlays, 'inspect', side_effect=[expected]*5+[None]*3), \
             patch('hyol_accounts.game_session_token',return_value='session'), \
             patch.object(cp,'read_checkpoint',side_effect=[{},{}]), \
             patch.object(hs, 'atomic_json') as write:
            with self.assertRaisesRegex(hs.PendingError,'并发更新'):
                overlays.dismiss_identity_overlays(s,account,image)
        write.assert_called_once()
        s.click_template.assert_called_once()
        self.assertIsNone(s.active)
        self.assertFalse(hasattr(s, 'generic_current_tab_x'))

    def test_partial_points_and_update_notice_cannot_close_another_panel(self):
        frame = Image.new('RGB', (10,10))
        visible = {'mail_ready_anchor.bmp','mail_close.bmp','login_update_notice_title_current.bmp'}
        s = SimpleNamespace(template=lambda key,*a,**kw:(key in visible,1.,2,3))
        self.assertEqual(overlays.inspect(s,frame),('blocked_update_notice',))
        visible.add('bond_points_body_20261031.bmp')
        self.assertEqual(overlays.inspect(s,frame),('blocked_bond_points',))
        visible.update(('arena_season_notice_title_20261101.bmp','arena_season_notice_confirm_20261101.bmp'))
        self.assertEqual(overlays.inspect(s,frame),('blocked_arena_season_notice',))

    def test_identical_redraws_share_ref_decoding_and_ambiguous_owners_stay_pending(self):
        a,b = (np.random.default_rng(i).random((32,145))<.22 for i in (11,22))
        refs = {key:dict(shape=list(m.shape),mask=cp.encode_mask(m),has_unresolved_work=True)
                for key,m in (('a',a),('b',b))}
        with patch.object(cp,'decode_mask',wraps=cp.decode_mask) as decode:
            escort.distinguish_observed_owners({1:(a,)*3,2:(b,)*3,3:(a,)*3}, refs)
        self.assertTrue(refs['a']['has_unresolved_work'])
        self.assertFalse(refs['b']['has_unresolved_work'])
        self.assertEqual(decode.call_count,2)

    def test_three_independent_frames_per_member_and_one_layout_check_per_frame(self):
        frames = []
        for sample in range(9):
            y = arena.ROWS[sample//3]
            frame = Image.new('RGB', (600,620))
            frame._hyol_arena3v3_offset = (0,0)
            frame._hyol_observations = {}
            frame.paste((120,30,230), (390,y,490,y+12))
            for i, top in enumerate(arena.ROWS):
                frame.paste('white', (371,top,383+i,top+7))
            frames.append(frame)
        s = SimpleNamespace(accounts=[hs.Account(i, 'r'+str(i), 180*i) for i in (1,2,3)],
                            templates=hs.TemplateStore(.98), wait_interruptible=Mock(),
                            save_raw_evidence=Mock(return_value='proof'))
        with patch.object(arena,'observed_account',side_effect=frames) as observed, \
             patch.object(arena,'page_visible',return_value=True) as page, \
             patch.object(arena,'match',return_value=True):
            self.assertEqual(arena.verify_party(s,(1,2,3)),['proof']*3)
        self.assertEqual((observed.call_count,page.call_count,s.wait_interruptible.call_count),(9,9,6))
        self.assertEqual(set(s._arena3v3_masks),{1,2,3})

    def test_counter_decoder_uses_the_exact_bytes_validated_by_the_receipt(self):
        data = BytesIO()
        Image.new('RGB',(1,1),'red').save(data,format='PNG')
        raw = data.getvalue()
        day = hs.date.today().isoformat()
        action = dict(status='pending',updated_at=day+'T12:00:00',before_evidence=__file__)
        state = SimpleNamespace(day=day,action_record=lambda *_:action)
        runner = SimpleNamespace(scheduler=SimpleNamespace(state=state),account=hs.Account(1,'r',180))
        rec = dict(phase='result_sent',before=2,counter_before_evidence='replaced.png',
                   counter_before_sha256=sha256(raw).hexdigest())
        with patch.object(Path,'read_bytes',side_effect=[raw,b'replaced']), \
             patch.object(ranking,'remaining',return_value=2) as count:
            self.assertTrue(ranking.sent_result_can_reopen(runner,rec))
            self.assertFalse(ranking.original_start_witness_valid(runner,rec))
            count.assert_called_once()
            self.assertEqual(count.call_args.args[1].getpixel((0,0)),(255,0,0))

    def test_reference_samples_reused_but_each_new_board_is_checked(self):
        reference = Image.fromarray(np.random.default_rng(71).integers(0,256,(426,427,3),dtype=np.uint8))
        reference._hyol_observations = {}
        before = reference.copy()
        for grid in (4,5,6):
            self.assertEqual(puzzle.board_error(reference,before,grid),0)
            changed = before.copy()
            x,y = round(427/(2*grid)), round(426/(2*grid))
            changed.paste('black',(x-12,y-12,x+12,y+12))
            self.assertGreater(puzzle.board_error(reference,changed,grid),18)
        self.assertEqual(len(reference._hyol_observations),3)
        blank = Image.new('RGB',reference.size)
        self.assertEqual(puzzle.board_error(blank,blank,5),float('inf'))

    def test_board_start_overlay_and_invalid_grids(self):
        before = Image.fromarray(np.random.default_rng(91).integers(0,256,(426,427),dtype=np.uint8))
        after = before.copy()
        after.paste(0,(371,200,403,229))
        self.assertEqual(puzzle.board_error(before,after,5),0)
        self.assertEqual(puzzle.board_error(before,after,7),float('inf'))
        self.assertEqual(puzzle.board_error(before,after.crop((0,0,12,12)),5),float('inf'))
