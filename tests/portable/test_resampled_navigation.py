"""Small navigation sprites on downsampled displays, without game input."""
from pathlib import Path
import unittest

import numpy as np
from PIL import Image

import hyol_opencv as ops
from hyol_geometry import GameGeometry
from hyol_vision import TemplateStore

ASSETS = Path(__file__).resolve().parents[2] / 'client' / 'assets'


class DownsampledNavigation(unittest.TestCase):
    def setUp(self):
        self.path = ASSETS/'home_map_name_current.bmp'
        with Image.open(self.path) as tile:
            self.tile = tile.convert('RGB')
        rng = np.random.default_rng(911)
        rng.integers(0, 150, (48, 96, 3), np.uint8)
        self.background = Image.fromarray(rng.integers(0, 150, (962, 1918, 3), np.uint8))
        self.roi = (1089, 332, 1163, 398)

    def scene(self, method, *, duplicate=False, damaged=False):
        source = self.background.copy()
        source.paste(self.tile, (1113, 288))
        if damaged:
            source.paste('black', (1113, 288, 1117, 304))
        if duplicate:
            source.paste(self.tile, (1226, 288))
        raw = Image.new('RGB', (1366, 720))
        if isinstance(method, Image.Resampling):
            native = source.resize((1364, 650), method)
        else:
            native = Image.fromarray(ops.cv2.resize(np.asarray(source), (1364, 650), interpolation=method))
        raw.paste(native, (1, 69))
        frame = GameGeometry((0, 0, 1366, 720), (1, 69, 1365, 719)).normalize(raw)
        return frame, ((1089, 332, 1276, 398) if duplicate else self.roi)

    def test_true_sampling_grid_is_required_for_small_noisy_marks(self):
        for method in (Image.Resampling.NEAREST, Image.Resampling.LANCZOS,
                       ops.cv2.INTER_AREA, ops.cv2.INTER_CUBIC):
            with self.subTest(method=method):
                frame, roi = self.scene(method)
                store = TemplateStore(.98)
                store.resize_scale = (1918/1364, 962/650)
                store.begin_frame(frame)
                ok, score, x, y = store.match(frame, self.path, roi)
                self.assertTrue(ok, score)
                self.assertGreaterEqual(score, .98)
                self.assertEqual((x,y), (1114,357))
                self.assertFalse(store.match(frame, self.path, roi, threshold=1.)[0])
                self.assertFalse(store.match(frame, ASSETS/'mail_close.bmp', roi)[0])
                self.assertFalse(store.match(frame, self.path, (1089,332,1126,364))[0])

    def test_prior_native_pixels_cannot_authorize_changed_normalized_frame(self):
        frame, roi = self.scene(Image.Resampling.NEAREST)
        store = TemplateStore(.98)
        self.assertTrue(store.match(frame, self.path, roi)[0])
        frame.paste('white', (1114,357,1118,373))
        self.assertFalse(store.match(frame, self.path, roi)[0])

    def test_changed_edge_and_different_phase_duplicates_are_never_accepted(self):
        for method in (Image.Resampling.NEAREST, Image.Resampling.LANCZOS,
                       ops.cv2.INTER_AREA, ops.cv2.INTER_CUBIC):
            for duplicate in (False, True):
                with self.subTest(method=method, duplicate=duplicate):
                    frame, roi = self.scene(method, duplicate=duplicate, damaged=not duplicate)
                    store = TemplateStore(.98)
                    store.resize_scale = (1918/1364, 962/650)
                    self.assertFalse(store.match(frame, self.path, roi)[0])

    def test_large_desktop_and_unscaled_snapshot_keep_no_second_game_surface(self):
        for width, height in ((1920, 1032), (3840, 2112)):
            frame = GameGeometry((0, 0, width, height), (1, 69, width-1, height-1)).normalize(
                Image.new('RGB', (width, height)))
            self.assertFalse(hasattr(frame, '_hyol_native_luma'))

    def test_other_small_display_regressions_keep_the_original_coordinates_and_threshold(self):
        rng = np.random.default_rng(911)
        gradient = Image.fromarray(rng.integers(0, 150, (48, 96, 3), np.uint8)).resize(
            (1918, 962), Image.Resampling.BICUBIC)
        cases = [
            (gradient, 1280, 672, Image.Resampling.NEAREST, self.path, 1113, 288),
            (gradient, 1366, 720, Image.Resampling.NEAREST, self.path, 1113, 288),
            (gradient, 1280, 672, Image.Resampling.NEAREST, ASSETS/'toolbar_expand_current.bmp', 597, 688),
            (self.background, 1280, 672, Image.Resampling.NEAREST, self.path, 1113, 288),
            (self.background, 1280, 672, ops.cv2.INTER_AREA, self.path, 1113, 288),
            (self.background, 1280, 672, ops.cv2.INTER_CUBIC, self.path, 1113, 288),
        ]
        for background, width, height, method, path, x, y in cases:
            with self.subTest(width=width, method=method, asset=path.stem):
                source = background.copy()
                with Image.open(path) as tile:
                    source.paste(tile.convert('RGB'), (x, y))
                    w, h = tile.size
                size = width-2, height-70
                if isinstance(method, Image.Resampling):
                    native = source.resize(size, method)
                else:
                    native = Image.fromarray(ops.cv2.resize(np.asarray(source), size, interpolation=method))
                raw = Image.new('RGB', (width, height))
                raw.paste(native, (1, 69))
                frame = GameGeometry((-width, -50, 0, height-50),
                                     (1-width, 19, -1, height-51)).normalize(raw)
                store = TemplateStore(.98)
                store.resize_scale = (1918/size[0], 962/size[1])
                store.begin_frame(frame)
                roi = x+1-25, y+69-25, x+1+w+25, y+69+h+25
                ok, score, px, py = store.match(frame, path, roi)
                self.assertTrue(ok, score)
                self.assertGreaterEqual(score, .98)
                self.assertEqual((px,py), (x+1,y+69))

    def test_one_mismatched_physical_sample_invalidates_the_weak_nearest_peak_even_on_a_cached_roi(self):
        frame, roi = self.scene(Image.Resampling.NEAREST)
        store = TemplateStore(.98)
        store.begin_frame(frame)
        self.assertTrue(store.match(frame, self.path, roi)[0])
        later, _ = self.scene(Image.Resampling.NEAREST)
        native = later._hyol_native_luma
        point = round(1125*native.width/1918), round(296*native.height/962)
        native.putpixel(point, native.getpixel(point)^1)
        self.assertFalse(TemplateStore(.98).match(later, self.path, roi)[0])
        store.begin_frame(later)
        self.assertFalse(store.match(later, self.path, roi)[0])

    def test_an_unrelated_asset_with_identical_file_bytes_gets_no_navigation_exception(self):
        from tempfile import TemporaryDirectory
        frame, roi = self.scene(Image.Resampling.NEAREST)
        with TemporaryDirectory() as folder:
            other = Path(folder)/'account_label.bmp'
            other.write_bytes(self.path.read_bytes())
            store = TemplateStore(.98)
            store.begin_frame(frame)
            self.assertTrue(store.match(frame, self.path, roi)[0])
            self.assertFalse(store.match(frame, other, roi)[0])


class NearestUniqueness(unittest.TestCase):
    def test_different_sampling_phases_keep_single_origins_and_block_hidden_duplicates(self):
        for width, height, x, y, asset in (
                (1292, 692, 74, 116, 'home_map_name_current.bmp'),
                (1360, 738, 720, 223, 'toolbar_expand_current.bmp'),
                (1280, 672, 738, 99, 'toolbar_expand_current.bmp')):
            path = ASSETS/asset
            with Image.open(path) as mark:
                tile = mark.convert('RGB')
            for pair in (False, True):
                with self.subTest(width=width, duplicate=pair):
                    rng = np.random.default_rng(271953)
                    texture = rng.integers(5, 188, (119, 196, 3), np.uint8)
                    image = Image.fromarray(texture).resize((1918,962), Image.Resampling.BICUBIC)
                    image.paste(tile, (x,y))
                    if pair:
                        image.paste(tile, (x+135,y))
                    raw = Image.new('RGB', (width,height))
                    size = width-2, height-70
                    raw.paste(image.resize(size, Image.Resampling.NEAREST), (1,69))
                    frame = GameGeometry((0,0,width,height), (1,69,width-1,height-1)).normalize(raw)
                    store = TemplateStore(.98)
                    store.resize_scale = 1918/size[0], 962/size[1]
                    roi = x-24, y+44, x+tile.width+26+(135 if pair else 0), y+94+tile.height
                    hit, score, px, py = store.match(frame, path, roi)
                    self.assertEqual(hit, not pair)
                    if hit:
                        self.assertEqual((px,py), (x+1,y+69))
                        self.assertGreaterEqual(score, .98)


class SmallMapLabel(unittest.TestCase):
    def test_full_template_and_physical_frame_agree_at_other_positions(self):
        rng = np.random.default_rng(271953)
        gradient = Image.fromarray(rng.integers(5,188,(119,196,3),np.uint8)).resize(
            (1918,962), Image.Resampling.BICUBIC)
        # Random offsets are independent of the foreground pixels.
        for _ in range(18):
            rng.integers(0, 139)
            rng.integers(0, 264)
        noise = Image.fromarray(rng.integers(0,155,(962,1918,3),np.uint8))
        path = ASSETS/'home_map_name_current.bmp'
        with Image.open(path) as image:
            tile = image.convert('RGB')
        for bg, x, y, method in (
                (gradient,99,252,Image.Resampling.BILINEAR), (gradient,99,252,ops.cv2.INTER_CUBIC),
                (noise,208,128,Image.Resampling.LANCZOS), (noise,209,263,Image.Resampling.LANCZOS),
                (noise,209,263,ops.cv2.INTER_AREA)):
            with self.subTest(method=method, x=x):
                source = bg.copy()
                source.paste(tile,(x,y))
                if isinstance(method, Image.Resampling):
                    raw_view = source.resize((1278,602), method)
                else:
                    raw_view = Image.fromarray(ops.cv2.resize(np.asarray(source), (1278,602), interpolation=method))
                raw = Image.new('RGB',(1280,672))
                raw.paste(raw_view,(1,69))
                frame = GameGeometry((0,0,1280,672),(1,69,1279,671)).normalize(raw)
                roi = x-24, y+44, x+50, y+110
                store = TemplateStore(.98)
                store.resize_scale = 1918/1278,962/602
                ok, score, px, py = store.match(frame,path,roi)
                self.assertTrue(ok)
                self.assertEqual((px,py), (x+1,y+69))
                self.assertGreaterEqual(score,.98)
                frame.paste('black', (x+1,y+69,x+6,y+85))
                self.assertFalse(store.match(frame,path,roi)[0])


class HalfPixelRounding(unittest.TestCase):
    def test_integer_midline_handled_for_both_real_resizer_and_integer_grid(self):
        # On a 745-pixel target the center sample maps exactly to 481.
        # Accumulating floating point increments can select 480 instead.
        path = ASSETS/'leaf_village_name_current.bmp'
        source = Image.new('RGB', (1918,962), '#434340')
        with Image.open(path) as tile:
            source.paste(tile, (207,479))
        xs = (2*np.arange(1534)+1)*1918//(2*1534)
        ys = (2*np.arange(745)+1)*962//(2*745)
        for native in (source.resize((1534,745), Image.Resampling.NEAREST),
                       Image.fromarray(np.asarray(source)[np.ix_(ys,xs)])):
            raw = Image.new('RGB', (1536,815))
            raw.paste(native, (1,69))
            frame = GameGeometry((0,0,1536,815), (1,69,1535,814)).normalize(raw)
            hit, score, x, y = TemplateStore(.98).match(frame, path, (183,523,270,589))
            self.assertTrue(hit)
            self.assertGreaterEqual(score, .98)
            self.assertEqual((x,y), (208,548))
