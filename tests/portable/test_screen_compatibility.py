"""Exercise the installed glyphs and coordinate transforms without desktop I/O."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

import hyol_daruma as daruma
import hyol_multi_solo as multi
import hyol_opencv as backend
import hyol_scheduler as hs
from hyol_geometry import GameGeometry


def game_frame(width, height, zoom, *, left=0, top=0, count=6, pitch=135):
    bar = round(69 * zoom)
    geometry = GameGeometry((left, top, left+width, top+height),
                            (left+1, top+bar, left+width-1, top+height-1))
    raw = Image.new('RGB', (width, height), '#355471')
    with Image.open(hs.ASSETS / multi.TAB_MARKER_CORE) as source:
        marker = source.convert('RGB').resize(tuple(round(n*zoom) for n in source.size),
                                              Image.Resampling.BILINEAR)
    for index in range(count):
        x = 180 + index*pitch
        if index == 1:
            raw.paste('white', (round((x-15)*zoom), 1, round((x+15)*zoom), round(34*zoom)))
        raw.paste(marker, (round((x+38)*zoom), round(15*zoom)))
    return geometry, raw


class ScreenCompatibility(unittest.TestCase):
    def test_tab_titles_survive_independent_window_width_and_dpi(self):
        for width, height, zoom in (
                (1280, 680, 1), (1366, 720, 1), (1536, 816, 1.25),
                (1920, 1032, 1), (1920, 1032, 1.5), (2560, 1392, 1.25),
                (3440, 1392, 1), (3840, 2112, 1.5), (3840, 2112, 2)):
            with self.subTest(width=width, zoom=zoom):
                geometry, raw = game_frame(width, height, zoom, left=-width, top=-47)
                frame = geometry.normalize(raw)
                markers = multi.tab_close_positions(frame)
                self.assertEqual(len(markers), 6)
                centers = multi.active_tab_centers(markers)
                for index, x in enumerate(centers):
                    px, py = geometry.point(x, 10)
                    self.assertAlmostEqual(px, -width + (180+index*135)*zoom, delta=2)
                    self.assertAlmostEqual(py, -47 + 10*zoom, delta=1)
                scheduler = object.__new__(hs.Scheduler)
                scheduler.automatic_accounts = True
                scheduler.config = {'TabXs': ','.join(map(str, centers))}
                self.assertEqual(scheduler._generic_active_tab_x(frame), centers[1])

    def test_custom_dpi_between_quarter_steps_keeps_the_title_away_from_the_x(self):
        for zoom in (1.05, 1.10, 1.15, 1.20, 1.33, 133/96, 1.60, 1.90, 2.15, 2.26, 2.5, 2.62, 3.):
            with self.subTest(zoom=zoom):
                geometry, raw = game_frame(3020, 1320, zoom, left=-3020, top=15)
                frame = geometry.normalize(raw)
                markers = multi.tab_close_positions(frame)
                self.assertEqual(len(markers), 6)
                for i,x in enumerate(multi.active_tab_centers(markers)):
                    px, _ = geometry.point(x,10)
                    self.assertAlmostEqual(px, -3020+round((180+i*135)*zoom), delta=2)

    def test_two_different_chrome_layouts_are_ambiguous(self):
        geometry, raw = game_frame(2560, 1392, 1.5, count=2)
        with Image.open(hs.ASSETS/multi.TAB_MARKER_CORE) as marker:
            raw.paste(marker, (820, 15))
        with self.assertRaises(hs.PendingError):
            multi.tab_close_positions(geometry.normalize(raw))

    def test_unsafe_pitch_on_scaled_chrome_still_rejected(self):
        for pitch in (69, 221):
            geometry, raw = game_frame(2560, 1392, 1.5, count=3, pitch=pitch)
            markers = multi.tab_close_positions(geometry.normalize(raw))
            self.assertEqual(len(markers), 3)
            with self.assertRaises(hs.PendingError):
                multi.active_tab_centers(markers)

    def test_offline_chrome_and_template_match_without_opencv(self):
        geometry, raw = game_frame(1366, 720, 1)
        with patch.object(backend, 'cv2', None):
            self.assertEqual(backend.backend_info()['backend'], 'numpy')
            self.assertEqual(len(multi.tab_close_positions(geometry.normalize(raw))), 6)
            store = hs.TemplateStore(.98)
            self.assertEqual(store.backend, 'numpy')
            self.assertEqual(store.match(raw, hs.ASSETS / multi.TAB_MARKER_CORE,
                                         (180, 0, 270, 35))[2:], (218, 15))

    def test_missing_content_reports_actual_cause_for_non_reference_window(self):
        scheduler = object.__new__(hs.Scheduler)
        scheduler.config = {}
        win = Mock()
        win.user32.IsIconic.return_value = 0
        win.rect.return_value = (-1366, 0, 0, 720)
        win.foreground.return_value = 19
        win.game_content_rect.side_effect = hs.SafetyError('ambiguous')
        with patch.object(hs, 'Win32', win):
            self.assertEqual(scheduler._window_binding_failure([19])[1]['reason'], 'game_geometry_unavailable')
            scheduler.config['AdaptiveGeometry'] = '0'
            self.assertEqual(scheduler._window_binding_failure([19])[1]['reason'], 'window_geometry_mismatch')

    def test_daruma_samples_the_mapped_monitor_and_rejects_movement(self):
        geometry = GameGeometry((-1920, 60, 0, 1092), (-1919, 129, -1, 1091))
        scheduler = SimpleNamespace(hwnd=23, _capture_geometry=geometry)
        win = Mock()
        win.foreground.return_value = 23
        win.rect.return_value = geometry.window
        win.game_content_rect.return_value = geometry.content
        l,t,r,b = daruma.BOTTOM_TRACK_ROI
        area = Image.new('RGB', (r-l,b-t))
        area.paste('white', (960-l, 1, 1061-l, 4))
        with patch.object(hs, 'Win32', win), patch.object(daruma.ImageGrab, 'grab', return_value=area) as grab:
            self.assertEqual(daruma._bottom_bounds(scheduler), (960, 1060))
            self.assertEqual(grab.call_args.kwargs['bbox'], (l-1920,t+60,r-1920,b+60))
            win.rect.side_effect = (geometry.window, hs.EXPECTED_WINDOW)
            with self.assertRaises(hs.SafetyError):
                daruma._bottom_bounds(scheduler)


class NavigationResampling(unittest.TestCase):
    @staticmethod
    def scene(width, height, asset, *, duplicate=False):
        surface = Image.new('RGB', (1918,962), '#30384A')
        with Image.open(hs.ASSETS / asset) as image:
            surface.paste(image, (280,180))
            if duplicate:
                surface.paste(image, (380,180))
        geometry = GameGeometry((0,0,width,height),(1,69,width-1,height-1))
        raw = Image.new('RGB', (width,height))
        raw.paste(surface.resize((width-2,height-70),Image.Resampling.BILINEAR), (1,69))
        frame = geometry.normalize(raw)
        store = hs.TemplateStore(.98)
        store.resize_scale = 1918/(width-2), 962/(height-70)
        store.begin_frame(frame)
        return frame, store

    def test_blurred_map_name_must_reach_the_full_threshold_in_the_original_region(self):
        for w,h in ((1280,672),(1366,720),(1536,822),(2560,1392),(3840,2112)):
            with self.subTest(width=w):
                asset = 'leaf_village_name_current.bmp'
                frame, store = self.scene(w, h, asset)
                roi = (240,200,350,310)
                ok, score, x, y = store.match(frame, hs.ASSETS/asset, roi)
                self.assertTrue(ok)
                self.assertGreaterEqual(score, .98)
                self.assertEqual((x,y), (281,249))
                self.assertFalse(store.match(frame, hs.ASSETS/asset, roi, threshold=1.0)[0])
                self.assertFalse(store.match(frame, hs.ASSETS/asset, (240,200,270,240))[0])

    def test_duplicate_or_wrong_landmarks_do_not_authorize_resampled_match(self):
        asset = 'leaf_village_name_current.bmp'
        frame, store = self.scene(1366,720,asset,duplicate=True)
        roi = (240,200,480,310)
        for name in (asset, 'anchor_top_menu.bmp', 'mail_close.bmp', 'welfare_toolbar.bmp'):
            self.assertFalse(store.match(frame, hs.ASSETS/name, roi)[0])

class ScaledActions(unittest.TestCase):
    def test_scaled_click_offsets_and_size_are_rechecked_at_dispatch(self):
        scheduler = object.__new__(hs.Scheduler)
        scheduler.config = {}
        scheduler.last_detection = None
        scheduler.templates = SimpleNamespace(last_match_size=(60, 90), last_match_source='template_scaled',
                                              load=Mock(return_value=SimpleNamespace(shape=(40,60))))
        scheduler.active_template = Mock(return_value=(True, .999, 240, 325))
        scheduler.content_guard = Mock(return_value=object())
        scheduler.event = Mock()
        scheduler.click_point = Mock()
        self.assertTrue(scheduler.click_template(None, 'mail_close.bmp', (30,40,460,555), 30,20,'close',()))
        self.assertEqual(scheduler.click_point.call_args.args[1:3], (285,355))
        validate = scheduler.click_point.call_args.kwargs['frame_predicate']
        self.assertTrue(validate(object()))
        scheduler.templates.last_match_size = (40,60)
        self.assertFalse(validate(object()))

    def test_title_observation_during_a_blank_tab_is_never_a_game_frame(self):
        geometry, raw = game_frame(1536,816,1.25,left=-1536,top=81)
        scheduler = object.__new__(hs.Scheduler)
        scheduler.hwnd = 42
        scheduler.config = {}
        scheduler.check_stop = Mock()
        scheduler.check_input_pause = Mock()
        scheduler.event = Mock()
        scheduler.click_count = 0
        scheduler._last_frame = old = object()
        win = Mock()
        win.game_windows.return_value = [42]
        win.foreground.return_value = 42
        win.rect.return_value = geometry.window
        win.chrome_height.return_value = 86
        win.user32.IsIconic.return_value = False
        win.game_content_rect.side_effect = hs.SafetyError('game content surface is ambiguous: 0 visible regions')
        win.hit_test.return_value = 1
        with patch.object(hs,'Win32',win), patch.object(hs.ImageGrab,'grab',return_value=raw) as grab:
            frame = scheduler._blank_browser_chrome_frame()
            self.assertIs(scheduler._last_frame, old)
            self.assertTrue(frame._hyol_chrome_only)
            self.assertFalse(scheduler.healthy(frame))
            with self.assertRaises(hs.SafetyError):
                scheduler.template('mail_close.bmp', (30,40,450,650), frame)
            self.assertEqual(grab.call_args.kwargs['bbox'], geometry.window)
            centers = multi.active_tab_centers(multi.tab_close_positions(frame))
            self.assertEqual(len(centers),6)
            scheduler.chrome_click(centers[1], 10, 'rebind_probe:2')
            self.assertEqual(win.click.call_args.args, geometry.point(centers[1],10))
            win.rect.return_value = (0,0,1536,816)
            with self.assertRaises(hs.SafetyError):
                win.click.call_args.kwargs['before_down']()
            win.click.assert_called_once()

    def test_daruma_uses_the_same_scaled_tab_as_the_scheduler(self):
        from daruma_standalone.runtime import selected_tab
        geometry, raw = game_frame(1366,720,1.25)
        frame = geometry.normalize(raw)
        expected = multi.active_tab_centers(multi.tab_close_positions(frame))[1]
        self.assertEqual(selected_tab(frame, SimpleNamespace(templates=hs.TemplateStore(.98))), expected)


class NavigationBackgrounds(unittest.TestCase):
    def test_constant_surroundings_use_full_template_at_the_original_threshold(self):
        for background in ('#30384a', '#eadacd', '#000000'):
            for asset in ('team_toolbar_core_current.bmp', 'toolbar_expand_current.bmp', 'home_map_name_current.bmp'):
                with self.subTest(asset=asset, background=background):
                    surface = Image.new('RGB', (1918,962), background)
                    with Image.open(hs.ASSETS/asset) as image:
                        surface.paste(image,(600,120))
                    raw = Image.new('RGB', (1366,720))
                    raw.paste(surface.resize((1364,650),Image.Resampling.BILINEAR), (1,69))
                    frame = GameGeometry((0,0,1366,720),(1,69,1365,719)).normalize(raw)
                    store = hs.TemplateStore(.98)
                    ok,score,x,y = store.match(frame, hs.ASSETS/asset, (555,145,690,270))
                    self.assertTrue(ok, score)
                    self.assertGreaterEqual(score, .98)
                    self.assertEqual((x,y), (601,189))
                    # The match must still include the full perimeter of the template.
                    frame.paste('white', (601,189,603,203))
                    self.assertFalse(store.match(frame, hs.ASSETS/asset, (555,145,690,270))[0])

    def test_white_recovery_uses_measured_browser_coordinates_and_rejects_wrong_links(self):
        import hyol_browser_recovery as recovery
        for zoom in (1., 1.25, 1.5, 2.):
            geometry, raw = game_frame(2560,1392,zoom,left=-2560,top=41)
            for kind, left in (('blue',142), ('game',11)):
                asset = hs.ASSETS/recovery.LINKS[kind][0]
                with Image.open(asset) as source:
                    label = source.convert('RGB').resize(tuple(round(n*zoom) for n in source.size),
                                                         Image.Resampling.BILINEAR)
                x, y = round(left*zoom),round(44*zoom)
                raw.paste(label,(x,y))
                expected = (x-2560+round((12 if kind=='blue' else 25)*zoom), y+41+round(7*zoom))
                self.assertEqual(recovery.toolbar_target(raw, geometry.window, kind, zoom), expected)
                with self.assertRaises(hs.PendingError):
                    recovery.toolbar_target(raw, geometry.window, 'game' if kind=='blue' else 'blue', zoom)
                raw.paste('white',(x,y,x+label.width,y+label.height))


class LastMomentChecks(unittest.TestCase):
    def test_toolbar_rounds_like_normal_geometry_on_a_negative_origin(self):
        from hyol_geometry import BrowserChrome
        game = GameGeometry((-1279, 3, 1, 720), (-1278, 89, 0, 719))
        chrome = BrowserChrome(game.window, 86)
        for x in (0, 100.5, 303.75, 1919):
            for y in (0, 16.75, 42, 68):
                self.assertEqual(chrome.point(x,y), game.point(x,y))

    def test_daruma_cancels_before_button_down_if_mouse_moved(self):
        account = hs.Account(1, 'synthetic', 100)
        s = Mock(active=account, no_content_clicks=False, hwnd=451)
        s.state.action_status.return_value = 'new'
        with (patch.object(daruma, '_trusted_geometry'), patch.object(daruma.time, 'perf_counter', return_value=10),
              patch.object(hs.Win32, 'verify_pointer', side_effect=hs.SafetyError('pointer moved')) as verify,
              patch.object(hs.Win32, 'press_left') as press, self.assertRaisesRegex(hs.SafetyError, 'pointer moved')):
            runner = SimpleNamespace(scheduler=s, account=account)
            daruma._fast_strike(runner, daruma.Motion(900, 160., 1, 10., .02), 0., 'attempt',
                                expected_point=(-111, 511))
        verify.assert_called_once_with(451, -111, 511)
        press.assert_not_called()


class RenderingFilters(unittest.TestCase):
    def check_mark(self, method, *, duplicate=False):
        path = hs.ASSETS/'anchor_right_panel.bmp'
        with Image.open(path) as tile:
            sprite = tile.convert('RGB')
        surface = Image.linear_gradient('L').resize((1918,962)).convert('RGB')
        x,y = 339,88
        surface.paste(sprite, (x,y))
        if duplicate:
            surface.paste(sprite, (x+113,y))
        raw = Image.new('RGB', (1280,672))
        size = (1278,602)
        if method == 'gpu':
            surface = surface.transform(size, Image.Transform.AFFINE, (1918/1278,0,0,0,962/602,0),
                                        Image.Resampling.BILINEAR)
        else:
            surface = surface.resize(size, method)
        raw.paste(surface,(1,69))
        frame = GameGeometry((0,0,1280,672), (1,69,1279,671)).normalize(raw)
        store = hs.TemplateStore(.98)
        store.resize_scale = 1918/1278,962/602
        store.begin_frame(frame)
        roi = (x-24, y+44, x+sprite.width+139, y+sprite.height+94)
        ok,score,px,py = store.match(frame,path,roi)
        if duplicate:
            self.assertFalse(ok)
        else:
            self.assertTrue(ok,score)
            self.assertGreaterEqual(score,.98)
            self.assertEqual((px,py),(x+1,y+69))

    def test_nonuniform_background_and_multiple_renderers(self):
        for method in (Image.Resampling.NEAREST, Image.Resampling.BICUBIC, 'gpu'):
            with self.subTest(method=method):
                self.check_mark(method)

    def test_different_sampling_phases_must_not_hide_another_button(self):
        for method in (Image.Resampling.NEAREST, Image.Resampling.BICUBIC, 'gpu'):
            with self.subTest(method=method):
                self.check_mark(method, duplicate=True)
