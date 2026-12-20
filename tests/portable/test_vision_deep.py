"""Exercise image-only shortcuts. No platform, game or capture is needed."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image

import hyol_opencv as cv
import hyol_scheduler as hs


class PresenceTests(TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(3072)
        self.roi = (0, 0, 664, 460)
        self.store = hs.TemplateStore(.98)

    def frame(self):
        image = Image.fromarray(self.rng.integers(0, 256, (460, 664), dtype='uint8'))
        self.store.begin_frame(image)
        return image

    def test_six_account_template_plans_survive_the_next_pass(self):
        import hyol_vision as vision

        spectra = self.store._template_spectra
        image = self.rng.integers(0, 256, (45, 65), dtype='uint8')
        templates = [self.rng.integers(0, 256, (20, 32), dtype='uint8') for _ in range(94)]
        for template in templates:
            template.setflags(write=False)
        with patch.object(vision, 'projection', wraps=vision.projection) as build:
            for _ in range(2):
                for template in templates:
                    spectra.positions(image, template, .98, {})
            self.assertEqual(build.call_count, len(templates))
        self.assertLessEqual(spectra.bytes, 64 * 1024 * 1024)
        self.store.clear()
        self.assertFalse(spectra.entries)
        self.assertEqual(spectra.bytes, 0)

    def test_class_or_instance_match_override_keeps_control_of_the_decision(self):
        from hyol_daily_tasks import DailyScheduler
        scheduler = object.__new__(DailyScheduler)
        scheduler.templates = self.store
        frame = self.frame()
        def yes(*args, **kwargs):
            return True, 1., 1, 2
        for owner, attr in [(hs.TemplateStore,'match'), (self.store,'match'), (scheduler,'template'),
                            (hs.Scheduler,'template'), (hs.AlternateScheduler,'template'),
                            (DailyScheduler,'template')]:
            with self.subTest(owner=owner), patch.object(owner, attr, yes):
                self.assertFalse(hs.plain_templates(scheduler, frame))
                self.assertTrue(hs.visible(scheduler, 'qq_quick_login_scope.bmp', self.roi, frame, .98))

    def test_wait_uses_each_fresh_frame_and_honors_alternate_capture_order(self):
        s = object.__new__(hs.AlternateScheduler)
        s.templates = self.store
        name, alt = 'qq_quick_login_scope.bmp', 'qq_quick_login_title.bmp'
        s.alternate_templates = {name:(alt,self.roi,.98)}
        blank = self.frame()
        full = blank.copy()
        with Image.open(hs.ASSETS / alt) as icon:
            full.paste(icon.convert('L'), (10,16))
        seen = []
        def capture():
            frame = [blank,full,blank,blank][len(seen)]
            seen.append(frame)
            self.store.begin_frame(frame)
            return frame
        s.capture = capture
        s.check_stop = lambda:None
        with patch.object(self.store, 'presence', wraps=self.store.presence) as probe:
            self.assertTrue(s.wait_template(name,self.roi,1,.98))
            self.assertTrue(s.wait_absent(name,self.roi,1,.98))
            self.assertEqual(len(seen), 4)
            self.assertEqual(probe.call_count, 4)
        with patch.object(s, 'template', return_value=(True,.99,0,0)) as legacy:
            self.assertTrue(s.wait_template(name,self.roi,1))
            legacy.assert_called_once_with(name, self.roi, threshold=None)

    def test_large_prompt_and_fine_title_reject_background_but_retain_all_offsets(self):
        for name in ('offline_login_prompt.bmp', 'qq_quick_login_title.bmp'):
            path = hs.ASSETS / name
            with patch.object(hs, 'ncc', wraps=hs.ncc) as full:
                self.assertFalse(self.store.presence(self.frame(), self.roi)(path, .98))
                full.assert_not_called()
            with Image.open(path) as image:
                sample = np.asarray(image.convert('L'))
            stride = cv.projection(sample, .98)[0]
            for phase in range(stride*stride):
                raw = sample + self.rng.integers(-5, 6, sample.shape)
                noisy = Image.fromarray(np.clip(raw,0,255).astype('uint8'))
                x, y = 12 + phase % stride, 12 + phase // stride
                page = Image.new('L', (x + noisy.width, y + noisy.height))
                page.paste(noisy, (x,y))
                roi = (0,0,page.width,page.height)
                self.store.begin_frame(page)
                cutoff = cv.exact_patch_score(np.asarray(page), sample, x, y)
                self.assertGreater(cutoff, .98)
                self.assertTrue(self.store.presence(page, roi)(path, .98))

    def test_wide_tiles_keep_every_permitted_origin_including_touching_edges(self):
        for name in ('qq_quick_login_scope.bmp','strong_mirror_anchor.bmp','offline_health_login_prompt_current.bmp'):
            target = self.store.load(hs.ASSETS / name)
            plan = cv.projection(target, .98, cv.WIDE_STEPS)
            self.assertTrue(plan)
            h,w = target.shape
            dy,dx = plan[0]
            for y in range(dy):
                for x in range(dx):
                    image = self.rng.integers(0,256,(h+y,w+x),dtype='uint8')
                    image[y:,x:] = target
                    points = cv.projected_positions(cv.block_grid(image,plan[0]),plan)
                    if points is None:
                        # Many survivors must request a full search, never a rejection.
                        self.assertTrue(self.store.presence(Image.fromarray(image),(0,0,w+x,h+y))(
                                        hs.ASSETS/name,.98))
                    else:
                        self.assertIn((x,y),points)
            self.assertFalse(cv.projection(target,.98,((h+1,10),)))

    def test_wide_banner_rejection_on_a_smooth_background(self):
        rng = np.random.default_rng(3917)
        frame = Image.fromarray(rng.integers(0,255,(1032,1920,3),'uint8')).resize((64,34)).resize((1920,1032))
        roi = (250,80,1720,950)
        path = hs.ASSETS / 'rescue_jinchuriki_anchor.bmp'
        self.store.begin_frame(frame)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as full:
            self.assertFalse(self.store.presence(frame, roi)(path, .98))
            full.assert_not_called()
        with Image.open(path) as tile:
            frame.paste(tile, (roi[2]-tile.width, roi[3]-tile.height))
        self.store.begin_frame(frame)
        self.assertTrue(self.store.presence(frame, roi)(path, .98))

    def test_only_prior_full_rejection_can_restrict_the_next_boolean_search(self):
        path = hs.ASSETS / 'qq_quick_login_scope.bmp'
        frame = self.frame()
        self.assertFalse(self.store.presence(frame, self.roi)(path, .98))
        different = frame.copy()
        different._hyol_observations = {}
        different.putpixel((335,213), 255-frame.getpixel((335,213)))
        self.store.begin_frame(different)
        spectra = self.store._template_spectra
        with patch.object(spectra, 'positions', wraps=spectra.positions) as scans:
            self.assertFalse(self.store.presence(different, self.roi)(path, .98))
            region = scans.call_args.args[0]
            h,w = self.store.load(path).shape
            self.assertEqual(region.shape, (2*h-1, 2*w-1))
            # A caller asking for scores must still see the true maximum across all origins.
            self.assertEqual(self.store.match(different, path, self.roi),
                             hs.TemplateStore(.98).match(different, path, self.roi))
            for x,y in ((0,0), (664-w,0), (0,460-h), (664-w,460-h), (112,78)):
                candidate = different.copy()
                candidate._hyol_observations = {}
                with Image.open(path) as tile:
                    candidate.paste(tile,(x,y))
                self.store.begin_frame(candidate)
                self.assertTrue(self.store.presence(candidate, self.roi)(path, .98))
                self.store.begin_frame(different)
                self.assertFalse(self.store.presence(different, self.roi)(path, .98))

    def test_only_reject_shortlists_after_ruling_out_all_viable_peaks(self):
        asset = hs.ASSETS / 'qq_quick_login_scope.bmp'
        frame = self.frame()
        # Coarse tiles can round a candidate just outside any edge.
        points = ((-1,30), (655,70), (5,-1), (20,450), (120,80))
        with patch.object(self.store._template_spectra,'positions',return_value=points), \
             patch.object(hs,'ncc', wraps=hs.ncc) as score:
            self.assertFalse(self.store.presence(frame,self.roi)(asset,.98))
            score.assert_not_called()
            with Image.open(asset) as tile:
                frame.paste(tile,(120,80))
            self.store.begin_frame(frame)
            self.assertTrue(self.store.presence(frame,self.roi)(asset,.98))
            score.assert_called_once()

    def test_reused_projection_buffers_never_hide_changed_pixels(self):
        target = self.store.load(hs.ASSETS / 'offline_login_prompt.bmp')
        image = np.zeros_like(target)
        prepared = {}
        positions = self.store._template_spectra.positions
        self.assertEqual(positions(image, target, .98, prepared), ())
        image[:] = target
        self.assertIn((0,0), positions(image, target, .98, prepared))
        image.setflags(write=False)
        self.assertIn((0,0), positions(image, target, .98, prepared))
        image.setflags(write=True)
        image.fill(0)
        self.assertEqual(positions(image, target, .98, prepared), ())
        image.setflags(write=False)
        self.assertEqual(positions(image, target, .98, prepared), ())
        self.assertIn((0,0), positions(target, target, .98, prepared))
        other = np.zeros_like(target)
        other.setflags(write=False)
        self.assertEqual(positions(other, target, .98, prepared), ())
        self.assertIsNone(positions(other.astype(float), target, .98, prepared))

    def test_share_real_scores_across_decisions_but_never_invent_a_peak(self):
        path = hs.ASSETS / 'anchor_top_menu.bmp'
        with Image.open(path) as asset:
            icon = asset.convert('L')
        for first, hit in (('score',False), ('screen',True), ('score',True), ('screen',False)):
            page = self.frame()
            if hit:
                page.paste(icon,(518,310))
            self.store.clear()
            self.store.begin_frame(page)
            expected = hs.TemplateStore(.98).match(page,path,self.roi)
            with self.subTest(first=first,hit=hit), patch.object(hs,'ncc',wraps=hs.ncc) as full,                  patch.object(self.store,'_possible',wraps=self.store._possible) as reject:
                if first=='score':
                    self.assertEqual(self.store.match(page,path,self.roi), expected)
                self.assertEqual(self.store.presence(page,self.roi)(path,.98), hit)
                self.assertEqual(self.store.match(page,path,self.roi), expected)
                self.assertEqual(full.call_count,1)
                self.assertEqual(reject.call_count,int(first=='screen'))

    def test_coordinate_search_keeps_order_for_duplicates_and_never_invents_a_score(self):
        s = object.__new__(hs.Scheduler)
        s.templates = self.store
        name = 'escort_page_title.bmp'
        page = self.frame()
        page._hyol_observations = {}
        self.store.begin_frame(page)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as full:
            self.assertFalse(hs.locate_template(s, name, self.roi, page, .97)[0])
            full.assert_not_called()
            self.assertGreater(s.template(name, self.roi, page, .97)[1], -1.)
            full.assert_called_once()
        icon = Image.fromarray(self.store.load(hs.ASSETS/name))
        for origin in ((320,300), (12,10)):
            page.paste(icon, origin)
            self.store.begin_frame(page)
            expected = hs.TemplateStore(.98).match(page,hs.ASSETS/name,self.roi,.97)
            self.assertEqual(hs.locate_template(s, name, self.roi, page, .97), expected)
        page._hyol_chrome_only = True
        with self.assertRaises(hs.SafetyError):
            hs.locate_template(s, name, self.roi, page, .97)

    def test_last_hit_only_saves_work_on_exact_current_pixels_and_inside_roi(self):
        path = hs.ASSETS / 'anchor_top_menu.bmp'
        with Image.open(path) as original:
            icon = original.convert('L')
        page = self.frame()
        page.paste(icon, (620,410))
        self.assertTrue(self.store.match(page, path, (610,400,664,460))[0])
        page = self.frame()
        page.paste(icon, (620,410))
        with patch.object(hs, 'ncc', wraps=hs.ncc) as full:
            self.assertTrue(self.store.presence(page, self.roi)(path, .98))
            self.assertTrue(self.store.presence(page, self.roi)(path, .92))
            full.assert_not_called()
            self.assertEqual(self.store.match(page, path, self.roi)[2:], (620,410))
            self.assertEqual(full.call_count, 1)
        self.assertFalse(self.store.presence(page,(0,0,640,460))(path, .98))
        self.assertFalse(self.store.presence(self.frame(), self.roi)(path, .98))
        page = self.frame()
        page.paste(icon, (40,39))
        self.assertTrue(self.store.presence(page, self.roi)(path, .98))
        self.assertEqual(self.store.match(page, path, self.roi)[2:], (40,39))
        page = self.frame()
        page.paste(icon, (40,39))
        page.putpixel((40,39), page.getpixel((40,39)) ^ 1)
        with patch.object(hs, 'ncc', wraps=hs.ncc) as full:
            self.assertTrue(self.store.presence(page, self.roi)(path,.98))
            self.assertEqual(full.call_count, 1)

    def test_exact_location_does_not_override_near_one_or_low_contrast_peaks(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        for scale, cutoff in ((225,1.), (225,.99999), (2,.98)):
            path = root / 'icon.bmp'
            icon = self.rng.integers(0,scale,(23,54),'uint8') + 10
            Image.fromarray(icon).save(path)
            page = self.frame()
            page.paste(Image.fromarray(icon), (31,42))
            self.assertTrue(self.store.match(page,path,(31,42,85,65))[0])
            page = self.frame()
            page.paste(Image.fromarray(icon), (31,42))
            page.paste(Image.fromarray(icon), (187,103))
            expected = hs.TemplateStore(.98).match(page,path,self.roi,cutoff)[0]
            with patch.object(hs,'ncc',wraps=hs.ncc) as full:
                self.assertEqual(self.store.presence(page,self.roi)(path,cutoff),expected)
                self.assertGreaterEqual(full.call_count,1)

    def test_in_frame_negative_certificate_requires_containment_and_sufficient_threshold(self):
        path = hs.ASSETS / 'offline_login_prompt.bmp'
        page = self.frame()
        inner = (13,13,555,330)
        self.assertFalse(self.store.presence(page,self.roi)(path,.98))
        with patch.object(self.store,'_possible',wraps=self.store._possible) as proof:
            self.assertFalse(self.store.presence(page,inner)(path,.99))
            self.assertFalse(self.store.presence(page,inner)(path,.98))
            proof.assert_not_called()
            self.assertFalse(self.store.presence(page,inner)(path,.97))
            self.assertFalse(self.store.presence(page,(0,3,684,460))(path,.98))
            self.assertEqual(proof.call_count,2)
            self.assertGreater(self.store.match(page,path,inner)[1],-1.)
        with Image.open(path) as icon:
            page.paste(icon,(32,43))
        self.store.begin_frame(page)
        self.assertTrue(self.store.presence(page,inner)(path,.98))

    def test_identical_files_share_work_only_until_one_is_replaced(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        a, b = root/'a.bmp', root/'b.bmp'
        page = self.frame()
        page.crop((31,52,69,80)).save(a)
        b.write_bytes(a.read_bytes())
        mtime = b.stat().st_mtime_ns
        with patch.object(hs, 'ncc', wraps=hs.ncc) as full:
            first = self.store.match(page, a, self.roi)
            self.assertEqual(self.store.match(page, b, self.roi), first)
            self.assertEqual(full.call_count,1)
        page.crop((331,52,369,80)).save(b)
        os.utime(b, ns=(mtime,mtime))
        self.assertEqual(self.store.match(page,b,self.roi)[2:], (331,52))
        b.unlink()
        self.assertFalse(self.store.presence(page,self.roi)(b,.98))
        self.assertEqual(self.store.match(page,a,self.roi),first)


class SparsePeaks(TestCase):
    def setUp(self):
        self.path = hs.ASSETS/'escort_dispatch.bmp'
        self.store = hs.TemplateStore(.98)
        self.tile = self.store.load(self.path)
        self.page = Image.fromarray(np.random.default_rng(332).integers(0,255,(320,680),dtype='uint8'))
        self.roi = (0,0,*self.page.size)

    def scan(self):
        self.store.begin_frame(self.page)
        return self.store.find_all(self.page, self.path, self.roi, .97)

    def test_single_exact_icon_empty_roi_and_full_score_use_projected_positions(self):
        with patch.object(cv.cv2, 'matchTemplate', side_effect=AssertionError('unnecessary dense map')):
            self.assertEqual(self.scan(), [])
            self.page.paste(Image.fromarray(self.tile), (612, 290))
            self.assertEqual(self.scan(), [(1.,612,290)])
            self.assertEqual(self.store.match(self.page,self.path,self.roi,.97), (True,1.,612,290))
        # A rejected search still owes a full negative score and location.
        self.page.paste(32, (612, 290, 680, 320))
        self.assertFalse(self.scan())
        ok, score, x, y = self.store.match(self.page,self.path,self.roi,.97)
        self.assertFalse(ok)
        self.assertGreater(score,-1.)
        self.assertGreaterEqual(min(x,y),0)

    def test_redraw_only_projects_overlapping_origins_and_rechecks_removed_or_second_icons(self):
        self.roi = (23, 15, 658, 318)
        self.page.paste(Image.fromarray(self.tile), (110, 80))
        self.assertEqual(self.scan(), [(1.,110,80)])
        spectra = self.store._template_spectra
        with patch.object(spectra, 'positions', wraps=spectra.positions) as locate:
            self.page.putpixel((28,19), 255)
            self.assertEqual(self.scan(), [(1.,110,80)])
            self.assertLess(locate.call_args.args[0].size, 4*self.tile.size)
        self.page.paste(Image.fromarray(self.tile), (320,200))
        # Equal peaks must retain the dense order and cannot seed a shortcut.
        with patch.object(hs, 'ncc_map', wraps=hs.ncc_map) as full:
            self.assertEqual(sorted(self.scan()), [(1.,110,80),(1.,320,200)])
            full.assert_called_once()
        self.page.paste(100, (110,80,180,115))
        self.assertEqual(self.scan(), [(1.,320,200)])
        self.page.paste(102, (320,200,390,235))
        self.assertEqual(self.scan(), [])
        self.page.paste(Image.fromarray(self.tile), (23,15))
        self.assertEqual(self.scan(), [(1.,23,15)])

    def test_solid_rejection_precedes_position_search(self):
        import hyol_vision as vision
        with patch.object(vision.TemplateSpectra,'positions',side_effect=AssertionError('redundant projection')):
            flat = np.full((320,680), 82, dtype=np.uint8)
            self.assertEqual(vision.ncc(flat,self.tile,backend='opencv',cutoff=.98), (-1.,0,0))

    def test_duplicates_or_low_contrast_cannot_shortcut_the_reference_map(self):
        import hyol_vision as vision
        for repeats in (1,2,3):
            tile = self.tile//31 + 190 if repeats == 1 else self.tile
            for i in range(repeats):
                self.page.paste(Image.fromarray(tile), (182*i, i*91))
            image = np.asarray(self.page)
            scores = vision.ncc_map(image, self.tile, backend='opencv', cutoff=.97)
            expected = vision.separated_peaks(scores,.97,(4,4),16,exact=(image,self.tile))
            with patch.object(hs,'ncc_map',wraps=hs.ncc_map) as full:
                self.assertEqual(self.scan(),expected)
                full.assert_called_once()


class SnapshotReuseTests(TestCase):
    def test_large_asset_bytes_are_bounded_and_same_timestamp_rewrites_are_seen(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = hs.TemplateStore(.98)
        path = root / 'login.bmp'
        Image.new('L', (140, 85), 17).save(path)
        mtime = path.stat().st_mtime_ns
        store.load(path)
        first = store._recent_assets[path]
        store.load(path)
        self.assertIs(store._recent_assets[path], first)
        Image.new('L', (140, 85), 21).save(path)
        os.utime(path, ns=(mtime, mtime))
        self.assertEqual(store.load(path)[0, 0], 21)
        self.assertNotEqual(store._recent_assets[path], first)
        self.assertEqual(store._recent_assets[path], hs.TemplateStore._snapshot(path))
        Image.new('L', (600, 520), 42).save(path)
        store.load(path)
        self.assertNotIn(path, store._recent_assets)
        self.assertFalse(hs.TemplateStore(.98)._recent_assets)
        store.clear()
        self.assertFalse(store._recent_assets)

    def test_snapshot_working_set_obeys_both_byte_and_count_limits(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = hs.TemplateStore(.98)
        paths = [root / f'copy{i}.bmp' for i in range(129)]
        for size, limit in (((140, 85), 128), ((512, 500), 16)):
            store.clear()
            Image.new('L', size, 17).save(paths[0])
            raw = paths[0].read_bytes()
            for index, path in enumerate(paths[:limit+1]):
                path.write_bytes(raw)
                store.load(path)
                if index == limit-1:
                    self.assertIn(paths[0], store._recent_assets)
                    first = store._recent_assets[paths[0]]
                    store.load(paths[0])
                    self.assertIs(store._recent_assets[paths[0]], first)
            self.assertEqual(len(store._recent_assets), limit)
            self.assertIn(paths[0], store._recent_assets)
            self.assertNotIn(paths[1], store._recent_assets)
            self.assertLessEqual(sum(len(b) for _,b in store._recent_assets.values()), 4*1024*1024)

    def test_cache_changes_during_read_do_not_double_charge_or_revive_missing_keys(self):
        path = Path(self.enterContext(TemporaryDirectory()))/'tile.bmp'
        Image.new('L', (180, 160), 91).save(path)
        store = hs.TemplateStore(.98)
        read = Path.read_bytes
        for update in (lambda: store.load(path), store.clear):
            def nested(p):
                with patch.object(Path, 'read_bytes', read):
                    update()
                return read(p)
            with patch.object(Path, 'read_bytes', nested):
                self.assertEqual(store.load(path)[0,0], 91)
            self.assertEqual(store._asset_bytes, path.stat().st_size)

    def test_plain_digit_geometry_and_matches_use_one_file_version(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        store = hs.TemplateStore(.98)
        paths = [root / f'plain_{i}.bmp' for i in range(10)]
        rng = np.random.default_rng(30)
        frame = Image.new('L', (68, 28))
        for index, path in enumerate(paths):
            tile = Image.fromarray(rng.integers(0, 256, (9,11), np.uint8))
            tile.save(path)
            if index in (1, 2):
                frame.paste(tile, (index*16, 5))
        read = Path.read_bytes
        seen = []
        def replace(path):
            data = read(path)
            if path == paths[1]:
                path.write_bytes(read(paths[4]))
            seen.append(path)
            return data
        def current():
            return hs.read_template_digits(frame, store, root, 'plain_', (0,0,*frame.size))
        with patch.object(Path, 'read_bytes', replace):
            self.assertEqual(current(), 12)
        self.assertEqual(seen, paths)
        self.assertEqual(current(), 2)

    def test_variant_selection_uses_each_current_file_at_the_original_threshold(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        paths = [root / f'v{i}.bmp' for i in range(3)]
        rng = np.random.default_rng(42)
        tiles = [Image.fromarray(rng.integers(0,256,(9,11),np.uint8)) for _ in paths]
        for tile,path in zip(tiles,paths):
            tile.save(path)
        stamp = paths[1].stat().st_mtime_ns
        store = hs.TemplateStore(.98)
        store.variants[paths[0].name] = tuple(path.name for path in paths[1:])
        frame = Image.new('L',(100,50))
        frame.paste(tiles[1],(20,10))
        frame.paste(tiles[2],(4,2))
        store.begin_frame(frame)
        def lookup():
            return store.match(frame,paths[0],(0,0,*frame.size))
        self.assertEqual(lookup()[2:],(20,10))  # Equal score, first variant wins.
        tiles[0].save(paths[1])
        os.utime(paths[1],ns=(stamp,stamp))
        self.assertEqual(lookup()[2:],(4,2))
        paths[2].unlink()
        self.assertFalse(lookup()[0])
        tiles[2].save(paths[0])
        self.assertEqual(lookup()[2:],(4,2))
        self.assertIsNone(store.last_match_size)
        paths[0].unlink()
        self.assertEqual(lookup(),(False,-1.,-1,-1))

    def test_offline_checks_share_one_gray_crop_only_on_registered_snapshots(self):
        s = object.__new__(hs.Scheduler)
        s.templates = hs.TemplateStore(.98)
        frame = Image.new('RGB', (1370,780), '#373737')
        frame._hyol_observations = {}
        s.templates.begin_frame(frame)
        with patch.object(frame, 'crop', wraps=frame.crop) as crop:
            self.assertFalse(s.offline_dialog_visible(frame))
            crop.assert_called_once_with((550,300,1370,780))
        first, second = s.templates._frame_crops.values()
        self.assertFalse(np.shares_memory(first, second))
        with Image.open(hs.ASSETS / 'offline_login_text_current.bmp') as icon:
            frame.paste(icon, (670,365))
        s.templates.begin_frame(frame)
        self.assertTrue(s.offline_dialog_visible(frame))

    def test_repeated_subregions_keep_one_recent_parent_without_sharing_writable_memory(self):
        rng = np.random.default_rng(704)
        frame = Image.fromarray(rng.integers(0, 256, (130, 300, 3), np.uint8))
        frame._hyol_observations = {}
        store = hs.TemplateStore(.98)
        store.begin_frame(frame)
        box = (6, 12, 283, 121)
        parent = store._crop(frame, box)
        with patch.object(frame, 'crop', wraps=frame.crop) as crop:
            for x in range(7, 260, 14):
                pixels = store._crop(frame, (x, 25, x+10, 60))
                np.testing.assert_array_equal(pixels, parent[13:48, x-6:x+4])
                self.assertFalse(pixels.flags.writeable or np.shares_memory(pixels, parent))
            crop.assert_not_called()
        self.assertEqual(store._frame_bytes, sum(a.nbytes for a in store._frame_crops.values()))

    def test_plain_replays_edges_and_tiny_budgets_skip_shared_gray_crops(self):
        frame = Image.new('RGB', (140, 84))
        outer, inner = (0,0,125,80), (5,4,81,53)
        s = hs.TemplateStore(.98)
        s.begin_frame(frame)
        s._crop(frame, outer)
        frame.paste('white', inner)
        self.assertTrue((s._crop(frame, inner) == 255).all())
        frame._hyol_observations = {}
        s.begin_frame(frame)
        s.prepare_region(frame, outer)
        self.assertFalse(s._crop(frame, inner, 20).any())
        s = hs.TemplateStore(.98, max_frame_bytes=0)
        s.begin_frame(frame)
        s.prepare_region(frame, outer)
        self.assertEqual(s._frame_bytes, 0)


class GradeSearchTests(TestCase):
    def test_grade_changes_scan_only_the_affected_windows_and_keep_distant_badges(self):
        from hyol_survival_counts import GRADES, grade_candidates
        store = hs.TemplateStore(.98)
        page = Image.fromarray(np.random.default_rng(23).integers(0,256,(780,1360),'uint8'))
        with Image.open(hs.ASSETS / GRADES[0][1]) as badge:
            page.paste(badge,(655,190))
            page.paste(badge,(1289,693))
        store.begin_frame(page)
        self.assertEqual(len(grade_candidates(page,store,hs.ASSETS)), 2)
        spectra = store._template_spectra
        for box in ((900,350,903,357),(1292,695,1350,760),(650,180,720,268)):
            page.paste(0,box)
            store.begin_frame(page)
            with patch.object(spectra, 'positions', wraps=spectra.positions) as scans:
                rows = grade_candidates(page,store,hs.ASSETS)
            self.assertTrue(scans.called)
            self.assertLess(max(call.args[0].size for call in scans.call_args_list), 60000)
            self.assertEqual(rows,grade_candidates(page,hs.TemplateStore(.98, backend='numpy'),hs.ASSETS))

    def test_nonoverlapping_badges_keep_all_positions_without_full_fft(self):
        from hyol_survival_counts import GRADES, grade_candidates
        s = hs.TemplateStore(.98)
        page = Image.fromarray(np.random.default_rng(45).integers(0,256,(780,1360),'uint8'))
        with Image.open(hs.ASSETS / GRADES[0][1]) as image:
            page.paste(image, (733,271))
        s.begin_frame(page)
        with patch.object(hs, 'ncc_map', wraps=hs.ncc_map) as full:
            rows = grade_candidates(page,s,hs.ASSETS)
            self.assertEqual([(r['grade'],r['x'],r['y'],r['match_score']) for r in rows],
                             [('SS',733,271,1.)])
            full.assert_not_called()
        with Image.open(hs.ASSETS / GRADES[0][1]) as image:
            page.paste(image, (1099,560))
        s.begin_frame(page)
        slow = hs.TemplateStore(.98,backend='numpy')
        slow.begin_frame(page)
        with patch.object(hs,'ncc_map',wraps=hs.ncc_map) as full:
            actual = grade_candidates(page,s,hs.ASSETS)
            full.assert_not_called()
        self.assertEqual(actual,grade_candidates(page,slow,hs.ASSETS))
        self.assertEqual(len(actual),2)

    def test_overlapping_peaks_keep_original_fft_tie_order(self):
        from hyol_survival_counts import GRADES, grade_candidates
        root = Path(self.enterContext(TemporaryDirectory()))
        for name in ('survival_counter_glyphs.json', *(g[1] for g in GRADES)):
            (root/name).write_bytes((hs.ASSETS/name).read_bytes())
        tile = np.random.default_rng(33).integers(0,256,(16,4),'uint8').repeat(4,0).repeat(4,1)
        Image.fromarray(np.tile(tile, (1,4))).save(root / GRADES[0][1])
        page = Image.new('L', (1360,780))
        page.paste(Image.fromarray(np.tile(tile,(1,5))), (813,301))
        with patch.object(hs,'ncc_map',wraps=hs.ncc_map) as full:
            actual = grade_candidates(page,hs.TemplateStore(.98),root)
            self.assertGreaterEqual(full.call_count,1)
        self.assertEqual(actual,grade_candidates(page,hs.TemplateStore(.98,backend='numpy'),root))
        self.assertEqual(len(actual),1)
