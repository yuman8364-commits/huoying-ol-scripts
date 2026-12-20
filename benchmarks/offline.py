"""Compare two local source trees on synthetic data. Does not start a scheduler."""
from __future__ import annotations

import argparse
import ctypes
import importlib
import json
import os
from pathlib import Path
import platform
import statistics
import sys
from time import perf_counter_ns
from types import SimpleNamespace

for key in ('OMP_NUM_THREADS', 'VECLIB_MAXIMUM_THREADS', 'OPENBLAS_NUM_THREADS'):
    os.environ[key] = '1'
os.environ['OPENCV_OPENCL_RUNTIME'] = 'disabled'

import cv2
import numpy as np
import PIL
from PIL import Image, ImageGrab

CURRENT = Path(__file__).resolve().parents[1]


def offline():
    """Keep platform imports possible on macOS and forbid all desktop I/O."""
    def reject(*args, **kwargs):
        raise RuntimeError('desktop operation in offline benchmark')

    class Desktop:
        def __getattr__(self, key):
            return reject

    ctypes.windll = SimpleNamespace(user32=Desktop(), kernel32=Desktop())
    ImageGrab.grab = ImageGrab.grabclipboard = Image.Image.show = reject
    cv2.setNumThreads(0)
    cv2.ocl.setUseOpenCL(False)


class Source:
    """Only one registry is active during each comparison, including lazy imports."""
    active = None

    def __init__(self, path):
        self.root = Path(path).resolve()
        self.client = str(self.root / 'client')
        if not (self.root / 'client/hyol_scheduler.py').is_file():
            raise FileNotFoundError(f'Not a source directory: {self.root}')
        self.modules = {}
        self.activate()
        for name in ('scheduler', 'vision', 'training_record', 'survival_counts',
                     'daruma', 'team_six', 'checkpoints', 'accounts', 'opencv',
                     'combat_watchdog', 'geometry', 'progress_index', 'task_progress', 'history', 'desktop_bridge'):
            setattr(self, name, importlib.import_module('hyol_' + name))
        # Source imports set their own thread count. Pin both to serial
        # again here, including the GCD builds reporting all CPUs for 1.
        cv2.setNumThreads(0)

    def activate(self):
        # Keep lazy imports warm within each revision. Dropping them on every
        # switch measures Python startup instead of repeated recognition.
        previous = Source.active
        saved = {k: sys.modules.pop(k) for k in list(sys.modules)
                 if k.startswith(('hyol_', 'tools.')) or k == 'tools'}
        if previous is not None:
            assert all(Path(m.__file__).is_relative_to(previous.client)
                       for m in saved.values() if getattr(m, '__file__', None))
            previous.modules = saved
            if previous.client in sys.path:
                sys.path.remove(previous.client)
        Source.active = self
        sys.modules.update(self.modules)
        if self.client in sys.path:
            sys.path.remove(self.client)
        sys.path.insert(0, self.client)


def make_cases(src, root, resources, stress):
    from datetime import date, timedelta

    src.activate()
    hs, vision, train = src.scheduler, src.vision, src.training_record
    s = object.__new__(hs.Scheduler)
    s.templates = vision.TemplateStore(.98)
    assets = hs.ASSETS
    rng = np.random.default_rng(20261219)
    # A textured scene with broad light and dark areas. No captured pixels.
    pixels = rng.integers(0, 180, (1032, 1920, 3), 'uint8')
    pixels[:, :870] += 65
    raw = Image.fromarray(pixels)
    # A second independently generated background changes the whole scene.
    moving = Image.fromarray(np.random.default_rng(4371).integers(0, 255, pixels.shape, 'uint8'))
    icons = ('escort_dispatch', 'escort_insured_dispatch', 'escort_coupon_currency', 'escort_coin_currency')
    for name, pos in [('managed_active', (895, 145)), ('anchor_top_menu', (1410, 100)),
                      ('training_record_sidebar_title', (1710, 351)), ('training_record_entry_textmask', (1753, 408)),
                      *[(n, (620 + i * 146, 380 + 54 * i)) for i, n in enumerate(icons)]]:
        with Image.open(assets / (name + '.bmp')) as label:
            raw.paste(label, pos)
            moving.paste(label, pos)
    # Change every matching region between samples, leaving enrolled UI pixels intact.
    alternate = raw.copy()
    for pos in ((700, 325), (1340, 99), (1728, 353)):
        alternate.putpixel(pos, (255, 255, 255))
    geometry = src.geometry.GameGeometry((0, 0, 1920, 1032), (1, 69, 1919, 1031))
    frame = geometry.normalize(raw)
    other = geometry.normalize(alternate)
    assert all(frame.getpixel(pos) != other.getpixel(pos) for pos in ((700, 325), (1340, 99), (1728, 353)))
    frame._hyol_observations = {}
    frame2 = frame.copy()
    for box in src.daruma.OBTAINED_SLOTS[:3]:
        frame2.paste('white', box)
    target = assets / 'anchor_top_menu.bmp'
    target_roi = (1100, 72, 1880, 254)
    with Image.open(target) as image:
        pattern = np.asarray(image.convert('L'))
    gray = np.asarray(frame.crop(hs.VIEW).convert('L'))
    flat = np.full_like(gray, 127)
    frozen = vision.TemplateStore(.98)
    frozen.begin_frame(frame)

    def icons_on(store, page):
        return [store.find_all(page, assets / (name + '.bmp'), (550, 315, 1235, 660), .97) for name in icons]

    from itertools import cycle
    fresh_icons, fresh_raw = cycle((frame, other)), cycle((raw, alternate))

    def initial_icons():
        image = next(fresh_icons)
        s.templates.begin_frame(image)
        return icons_on(s.templates, image)

    scenes = cycle((raw, moving))

    def mixed(stationary=False, dynamic=False, identity=False):
        # A new normalized RGB snapshot on every run, starting from raw data.
        page = geometry.normalize(raw if stationary else next(scenes if dynamic else fresh_raw))
        page._hyol_observations = {}
        s.templates.begin_frame(page)
        result = (s.healthy(page), s.templates.match(page, target, target_roi),
                icons_on(s.templates, page), train.entry_text_match(s, page),
                src.team_six.yellow_friend_rows(page), s.managed_active_score(page),
                vision.wanted_task_list_is_empty(page), s._arena_waiting_battle_visible(page),
                src.combat_watchdog.BattleWatchdog.sample(page), vision.image_hash(page))
        return (*result, src.checkpoints.current_identity_mask(page, s.templates)) if identity else result

    # Four matches and four genuinely new glyph rows. Include index construction.
    masks = np.zeros((104, 23, 315), bool)
    masks[:, 4:19, 4:180] = rng.random((104, 15, 176)) < .2
    prior = [dict(row=dict(key=str(i), task='quiz', description='prior'), mask=m)
             for i, m in enumerate(masks[:100])]

    prepared = train._RowIndex(prior) if hasattr(train, '_RowIndex') else prior

    def recover(records=prior, queries=masks[96:]):
        rows = [{} for _ in range(8)]
        train.recover_visual_rows(rows, queries, records, 'now')
        return rows

    shifted = np.roll(masks[96:], (2, -1), axis=(1, 2))
    # Shared label and midline, with differences in trailing counter strokes.
    common = np.repeat(masks[:1], len(masks), axis=0)
    common[:, 5:11, 250:275] = masks[:, 5:11, 45:70]
    similar = [dict(entry, mask=m) for entry, m in zip(prior, common)]

    balance = Image.new('RGB', (80, 30))
    for i, digit in enumerate('110'):
        with Image.open(assets/f'market_balance_digit_{digit}.bmp') as label:
            balance.paste(label, (2+10*i, 6))

    def read_balance():
        s.templates.begin_frame(balance)
        return vision.read_template_digits(balance, s.templates, assets, 'market_balance_digit_',
                                           (0, 0, 80, 30), .65)

    counters = Image.new('RGB', (400, 90))
    glyphs = json.loads((assets / 'survival_counter_glyphs.json').read_text('utf8'))
    for i, glyph in enumerate(glyphs.values()):
        counters.paste(Image.fromarray(np.uint8(glyph)*255), (10 + i * 35, 40))

    grades = raw.copy()
    for i, (_, badge, dx, dy) in enumerate(src.survival_counts.GRADES):
        x, y = 730 + i * 105, 270 + i * 55
        with Image.open(assets / badge) as label:
            grades.paste(label, (x, y))
        grades.paste(Image.fromarray(np.uint8(glyphs[str(i)])*255), (x+dx, y+dy))
    variant = grades.copy()
    variant.putpixel((811, 208), (235, 235, 235))
    grade_frames = cycle((grades, variant))
    grade_store = vision.TemplateStore(.98)

    def find_grades(stationary=False):
        page = (grades if stationary else next(grade_frames)).copy()
        grade_store.begin_frame(page)
        return src.survival_counts.grade_candidates(page, grade_store, assets)

    # Unregistered images always search from scratch. Neither tree may reuse a
    # previous crop, and the modal title and its own close control both matter.
    role_store = vision.TemplateStore(.98)
    panel = raw.copy()
    panel.paste((20, 20, 20), (100, 70, 280, 106))
    panel.paste((77, 77, 77), (122, 89, 151, 101))
    for title, pos in [('welfare_title_current.bmp', (1140, 245)), ('welfare_close_current.bmp', (1332, 252))]:
        with Image.open(assets / title) as label:
            panel.paste(label, pos)

    def role(seed):
        mask = (np.random.default_rng(seed).random((32, 145)) < .28).astype('uint8')
        mask[:8] = 0
        return mask

    def reference(mask):
        return {'mask': src.checkpoints.encode_mask(mask), 'shape': list(mask.shape)}

    roles = [role(i) for i in range(6)]
    refs = {f'role{i}': reference(m) for i, m in enumerate(roles)}
    observations = {i+1: [m ^ (rng.random(m.shape) < .005) for _ in range(3)] for i, m in enumerate(roles)}
    # Legacy fixed-account mode with synthetic local role strips. Keep
    # per-frame badge probes hot to measure the cost of actual bitmap reads.
    fixed = object.__new__(hs.Scheduler)
    fixed.templates = vision.TemplateStore(.98)
    fixed.accounts = []
    for name, mask in zip(refs, roles):
        path = root / f'{name}.bmp'
        Image.fromarray(mask * 255).save(path)
        fixed.accounts.append(SimpleNamespace(name=name, identity_path=path))
    bound = Image.new('RGB', raw.size)
    bound.paste(Image.fromarray(roles[0]*255), hs.IDENTITY_ROI[:2])
    fixed.templates.begin_frame(bound)

    dimmed = raw.copy()
    dimmed.paste(Image.fromarray(roles[0]*77), hs.IDENTITY_ROI[:2])
    bright = moving.copy()
    bright.paste(Image.fromarray(roles[0]*255), hs.IDENTITY_ROI[:2])

    base = role(54)
    ys, xs = np.nonzero(base[:, 18:])

    def glyph(i):
        mask = base.copy()
        mask[ys[i], xs[i]+18] = 0
        return mask

    dense = {i: glyph(i) for i in range(1, 7)}
    candidates = {f'alias{i}': reference(glyph(i+7)) for i in range(24)}
    days = [(date(2026, 12, 1)-timedelta(days=i)).isoformat() for i in range(365)]
    history = [dict(status='pending', origin={'path':str(Path('ledger')/day/'x.json')}) for day in days]
    history += [dict(status='done', continuation_context=day) for day in days]
    journal = root/'carry'
    old_day = journal/'2026-11-01'
    old_day.mkdir(parents=True, exist_ok=True)
    actions = {f'task_{j}_network_1': {'status':'pending', 'updated_at':str(j)} for j in range(400)}
    actions.update({f'task_{j}_start': {'status':'done'} for j in range(400)})
    (old_day/'one.json').write_text(json.dumps(dict(account='one', actions=actions)), 'utf8')

    def restore():
        state = SimpleNamespace(day='2026-11-02', directory=journal, global_state={}, accounts={'one':{}},
                                account_paths={'one':journal/'2026-11-02/one.json'})
        src.checkpoints.restore_actions(state)
        return state.accounts, state.global_state

    reader = src.task_progress.ProgressReader(root, log_roots=[root/'logs'])
    resources.callback(reader.close)

    def progress(run=None):
        return reader.load('2026-11-01', run)

    def first_progress():
        fresh = src.task_progress.ProgressReader(root, log_roots=[root/'logs'])
        try:
            return fresh.load('2026-11-01')
        finally:
            fresh.close()

    bridge, full = state_reader(src), state_reader(src)
    # Include publication and serialization in a single synchronous pass,
    # skipping the real background thread and the two-second polling delay.
    del bridge._queue_refresh
    bridge._root, bridge._reader, bridge._rows = root, reader, []
    bridge._closed, bridge._reader_thread, bridge._generation = False, None, 1
    src.desktop_bridge.threading = SimpleNamespace(Thread=lambda **kw: SimpleNamespace(start=kw['target']))
    full._rows = [dict(index=i, account=str(i), tasks={
        code: dict(status='pending', events=[dict(event=code, ts=str(j), tab_index=i,
                                                 target='entry', detail='test') for j in range(100)])
        for code in src.task_progress.TASK_LABELS}) for i in range(1, 7)]

    def refresh():
        bridge._next_read = 0
        state = bridge.get_state()
        assert state['snapshot']['accounts'][0]['account'] == 'a' and not bridge._warnings
        return state

    if stress:
        heavy = src.task_progress.ProgressReader(root/'heavy', log_roots=[root/'heavy/logs'])
        resources.callback(heavy.close)

    from tempfile import TemporaryDirectory
    folder = Path(resources.enter_context(TemporaryDirectory(dir=root)))
    path, _ = progress_fixture(folder)
    growing = src.task_progress.ProgressReader(folder, log_roots=[folder/'logs'])
    resources.callback(growing.close)
    sequence = 6000

    def append_progress():
        nonlocal sequence
        sequence += 1
        with path.open('a') as stream:
            print(json.dumps(dict(event='mail_collected', account='a', run_id='20261101_fixture',
                                  ts=f'{sequence:07d}')), file=stream)
        return growing.load('2026-11-01')

    def verify_bytes(panel):
        # Simulate the portable fallback when ctime means creation. This
        # measures local file reads on this host, not a Windows desktop.
        if not hasattr(src.task_progress, 'change_time'):
            return panel.load('2026-11-01')
        original = src.task_progress.change_time
        src.task_progress.change_time = src.progress_index.change_time = lambda _: None
        try:
            return panel.load('2026-11-01')
        finally:
            src.task_progress.change_time = src.progress_index.change_time = original

    # Each number is the cost per call, even for very short operations.
    # Registered same-frame tests are distinct from fresh snapshot tests.
    cases = {
        'mixed_changed': (1, mixed),
        'mixed_stationary': (1, lambda: mixed(True)),
        'mixed_dynamic': (1, lambda: mixed(dynamic=True)),
        'mixed_dynamic_mask': (1, lambda: mixed(dynamic=True, identity=True)),
        'normalize_rgb': (2, lambda: geometry.normalize(raw)),
        'ncc_view': (1, lambda: vision.ncc(gray, pattern, backend='opencv', cutoff=.98)),
        'ncc_flat': (1, lambda: vision.ncc(flat, pattern, backend='opencv', cutoff=.98)),
        'escort_first': (1, initial_icons),
        'escort_same_frame': (2, lambda: icons_on(frozen, frame)),
        'training_entry': (3, lambda: train.entry_text_match(s, frame)),
        'training_8x100': (1, recover),
        'training_next_page': (1, lambda: recover(prepared)),
        'training_shifted': (1, lambda: recover(prepared, shifted)),
        'training_common': (1, lambda: recover(similar, common[96:])),
        'market_balance': (1, read_balance),
        'survival_six_digits': (8, lambda: [src.survival_counts.read_counter(
            counters, 10+i*35, 40, assets) for i in range(6)]),
        'grades_changed': (1, find_grades),
        'grades_stationary': (1, lambda: find_grades(True)),
        'managed_badge': (5, lambda: s.managed_active_score(frame)),
        'wanted_list': (3, lambda: vision.wanted_task_list_is_empty(frame)),
        'yellow_friend_rows': (3, lambda: src.team_six.yellow_friend_rows(frame)),
        'daruma_count': (3, lambda: src.daruma.obtained_count(frame, frame2)),
        'health_same_frame': (3, lambda: s.healthy(frame)),
        'hash_same_frame': (3, lambda: vision.image_hash(frame)),
        'identity_crop': (1, lambda: src.checkpoints.current_identity_crop(raw, role_store)),
        'identity_bright_mask': (1, lambda: src.checkpoints.current_identity_mask(bright, role_store)),
        'identity_uncertain_mask': (1, lambda: src.checkpoints.current_identity_mask(dimmed, role_store)),
        'identity_welfare_mask': (1, lambda: src.checkpoints.current_identity_mask(panel, role_store)),
        'identity_bitmaps': (3, lambda: fixed.identity_scores(bound)),
        'identity_six': (6, lambda: src.accounts.resolve_observations(observations, refs)),
        'identity_duplicate': (2, lambda: src.accounts.resolve_available_observations(
            {**observations, 6: observations[1]}, refs)),
        'identity_6x24_tied': (1, lambda: src.checkpoints.joint_identity_assignment(dense, candidates)),
        'ledger_365': (1, lambda: src.checkpoints.dedupe_action_context(history)),
        'restore_400': (1, restore),
        'progress_first': (1, first_progress),
        'progress_to_state': (1, refresh),
        'state_history_full': (1, full.get_state),
        'progress_append': (1, append_progress),
        'progress_day_warm': (1, progress),
        'progress_content_warm': (1, lambda: verify_bytes(reader)),
        'progress_run_warm': (1, lambda: progress('20261101_fixture')),
    }
    if stress:
        cases['progress_day_60k'] = 1, lambda: heavy.load('2026-11-01')
        cases['progress_run_60k'] = 1, lambda: heavy.load('2026-11-01', '20261101_fixture')
        cases['progress_content_60k'] = 1, lambda: verify_bytes(heavy)
    return cases


def state_reader(src):
    # Build the plain-data portion without an app, worker, timer or journal.
    from threading import RLock
    ui = src.desktop_bridge
    bridge = object.__new__(ui.DesktopBridge)
    bridge._lock = RLock()
    bridge._controller = SimpleNamespace(busy=True)
    bridge._timer = SimpleNamespace(snapshot=lambda: {})
    bridge._journal = SimpleNamespace(base='', warning='')
    bridge._queue_refresh = lambda: None
    bridge._request = ui.RunRequest(mode='multi', tasks=('mail', 'survival'), final_managed=False)
    bridge._day, bridge._run_id, bridge._status = '2026-11-01', '20261101_fixture', 'running'
    bridge._started = bridge._updated = bridge._detail = bridge._operation = bridge._close_notice = ''
    bridge._last_check = bridge._leaders = None
    bridge._bindings, bridge._slot_health, bridge._extras = {}, {}, {}
    bridge._warnings, bridge._debug_logs = [], []
    bridge._logs = [dict(id=i, event='activity_opened', level='info', message='test') for i in range(100)]
    return bridge


def progress_fixture(root, actions_per_account=250, event_count=6000):
    import hashlib
    logs = root/'logs'
    logs.mkdir(parents=True)
    run, day = '20261101_fixture', '2026-11-01'
    names = ['a', 'b', 'c', 'd', 'e', 'account_' + 'b'*32]
    keys = ('mail_claim_', 'daily_welfare_reward_', 'arena_attempt_victory_', 'survival_battle_step_',
            'survival_result_confirm_', 'daily_training_record_claim_', 'puzzle_claim_', 'weekend_defeat_',
            'unrelated_', 'start_managed_')
    actions = {keys[j%10]+str(j): {'status':'pending' if j%13 == 0 else 'done'} for j in range(actions_per_account)}
    for name in names:
        stem = name if name.startswith('account_') else 'account_'+hashlib.sha256(name.encode()).hexdigest()[:10]
        for sub in ('', 'runs/'+run):
            state = root/'state'/sub/day
            state.mkdir(parents=True, exist_ok=True)
            (state/(stem+'.json')).write_text(json.dumps(dict(account=name, actions=actions)))
            (state/(stem+'_tasks.json')).write_text('{"mail":{"status":"done","home_returned":true,"task_completed":true}}')
            (state.parent/(day+'.json')).write_text('{"updated_at":"z"}')
    events = ('account_bound', 'mail_collected', 'arena_victory_confirmed', 'daily_task_started',
              'navigation_pending', 'return_leaf_verified', 'unknown', 'welfare_claimed', 'account_verified',
              'activity_opened') + ('irreversible_committed',)*7
    path = logs/('HYOL_Scheduler_'+run+'.jsonl')
    with path.open('w') as log:
        for i, name in enumerate(names, 1):
            print(json.dumps(dict(run_id=run, event='account_bound', account=name, ts='0000000', tab_index=i)), file=log)
        for j in range(event_count):
            target = ('survival_battle_step_' if j%17 == 16 else 'welfare_claim_') + str(j)
            print(json.dumps(dict(run_id=run, event=events[j%17], account=names[j%6], ts=f'{j+1:07d}',
                                  target=target, index=j//4+1, evidence='path.png')), file=log)
    return path, names


def equal(a, b):
    if isinstance(a, np.ndarray):
        return a.dtype == b.dtype and np.array_equal(a, b)
    if isinstance(a, Image.Image):
        return a.mode == b.mode and a.size == b.size and a.tobytes() == b.tobytes()
    if isinstance(a, (tuple, list)):
        return type(a) is type(b) and len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    return a == b


def compare(trees, root, resources, rounds, selected=None, stress=False):
    progress_fixture(root)
    if stress:
        progress_fixture(root/'heavy', 10000)
    cases = [make_cases(m, root, resources, stress) for m in trees]
    results = {}
    if selected and set(selected) - cases[0].keys():
        raise ValueError(f'Unknown case, choose from {list(cases[0])}')
    for key in selected or cases[0]:
        values, samples = [None, None], [[], []]
        for rep in range(rounds + 1):
            for i in (rep % 2, 1-rep % 2):
                trees[i].activate()
                count, run = cases[i][key]
                start = perf_counter_ns()
                for _ in range(count):
                    values[i] = run()
                elapsed = (perf_counter_ns() - start) / (count * 1e6)
                if rep:
                    samples[i].append(elapsed)
            if not equal(*values):
                raise AssertionError((key, rep, [str(v)[:250] for v in values]))
        old, new = map(statistics.median, samples)
        results[key] = dict(before_ms=old, after_ms=new, speedup=old/new,
                            calls_per_sample=count, samples_ms=samples, equal=True)
        print(f'{key:23} {old:11.6f} {new:11.6f} {old/new:10.2f}x', flush=True)
    return results


def main():
    from contextlib import ExitStack
    from tempfile import TemporaryDirectory
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path, help='Pristine checkout or extracted git archive')
    parser.add_argument('--after', type=Path, default=CURRENT)
    parser.add_argument('--case', action='append')
    parser.add_argument('--stress', action='store_true', help='Include warm reads of 60,000 synthetic actions')
    parser.add_argument('--rounds', type=int, default=7)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.rounds < 1 or args.before.resolve() == args.after.resolve():
        parser.error('Use two distinct source directories and at least one timed round.')
    offline()
    sources = Source(args.before), Source(args.after)
    with TemporaryDirectory() as folder, ExitStack() as stack:
        results = compare(sources, Path(folder), stack, args.rounds, args.case, args.stress)
    if args.output:
        output = dict(python=platform.python_version(), platform=platform.system(), machine=platform.machine(),
                      numpy=np.__version__, pillow=PIL.__version__, opencv=cv2.__version__,
                      threads=cv2.getNumThreads(), opencl=cv2.ocl.useOpenCL(),
                      rounds=args.rounds, seed=20261219, cases=results)
        args.output.write_text(json.dumps(output, indent=2)+'\n', 'utf8')


if __name__ == '__main__':
    main()
