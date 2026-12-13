"""Disk-only microbenchmarks. No HWND, account, desktop input or gameplay."""
import argparse
import hashlib
import inspect
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns


def run(client, repeats):
    sys.path.insert(0, str(client))
    import hyol_scheduler as hs
    import hyol_accounts as accounts
    from hyol_errors import PendingError
    from hyol_geometry import GameGeometry
    from hyol_navigation import preparation_panel
    import numpy as np
    from PIL import Image

    if Path(hs.__file__).resolve().parent != client:
        raise RuntimeError("Unexpected client directory")
    hs.ASSETS = client / 'assets'
    engine = object.__new__(hs.Scheduler)
    engine.templates = hs.TemplateStore(.90)
    engine.detector = None

    def forbidden(*args, **kwargs):
        raise AssertionError('No desktop access in benchmark mode')

    engine.click_point = engine.click_template = engine.capture = forbidden
    geometry = GameGeometry(hs.EXPECTED_WINDOW, hs.VIEW)
    owned = 'owned' in inspect.signature(geometry.normalize).parameters

    def normalize(frame):
        if owned:
            return geometry.normalize(frame, owned=True)
        return geometry.normalize(frame.convert('RGB'))

    def observe(frame, probe):
        frame._hyol_observations = {}
        engine.templates.begin_frame(frame)
        return probe(frame)

    rng = np.random.default_rng(20261213)
    images = [Image.fromarray(rng.integers(0, 256, (1032, 1920, 3), dtype=np.uint8)) for _ in range(4)]
    for number, name, xy in (
            (1, 'offline_login_prompt_current.bmp', (780, 450)),
            (2, 'managed_active.bmp', (897, 144)),
            (3, 'daily_practice_anchor.bmp', (1081, 162)),
            (3, 'daily_practice_close.bmp', (1397, 221))):
        with Image.open(hs.ASSETS / name) as tile:
            images[number].paste(tile.convert('RGB'), xy)

    def digest(image):
        return hashlib.sha256(image.tobytes()).hexdigest()

    report = {'inputs': list(map(digest, images)), 'median_ms': {}, 'results': {}}
    for label, work in (
            ('normalize', normalize),
            ('normalize_and_offline', lambda frame: observe(normalize(frame), engine.offline_dialog_visible)),
            ('managed_score', engine.managed_active_score),
            ('panel', lambda frame: observe(frame, lambda im: preparation_panel(engine, im)))):
        samples = []
        for iteration in range(repeats + 1):
            frames = [image.copy() for image in images]
            start = perf_counter_ns()
            output = [work(frame) for frame in frames]
            elapsed = (perf_counter_ns() - start) / 1e6
            values = [digest(item) if isinstance(item, Image.Image) else item for item in output]
            del output, frames
            if not iteration:
                report['results'][label] = values
            elif values != report['results'][label]:
                raise AssertionError('Unstable output for ' + label)
            else:
                samples.append(elapsed)
        report['median_ms'][label] = round(median(samples), 4)
    # No cached frame is carried between cold rounds. The existing four
    # timings measure repeated images as in the earlier public benchmark.
    def cold_checks():
        engine.templates = hs.TemplateStore(.9)
        return [(observe(frame, engine.offline_dialog_visible), engine.main_ready(frame)) for frame in images]

    masks = {slot: rng.integers(0, 2, (32, 145), dtype=np.uint8) for slot in range(1, 7)}
    observed = {slot: [mask.copy() for _ in range(3)] for slot, mask in masks.items()}
    ids = iter(['role' + str(i) for i in range(1, 7)])
    expected, refs = accounts.resolve_observations(observed, {}, id_factory=lambda: next(ids))

    def bind():
        mapping, _ = accounts.resolve_observations(observed, refs)
        if mapping != expected:
            raise AssertionError('Identity changed')
        return mapping

    def duplicate():
        mapping, _, rejected = accounts.resolve_available_observations({**observed, 4: observed[1]}, refs)
        if set(rejected) != {1, 4} or set(mapping) != {2, 3, 5, 6}:
            raise AssertionError('Ambiguous identity was accepted')
        return mapping

    def identical():
        try:
            accounts.resolve_available_observations(dict.fromkeys(observed, observed[1]), refs)
        except PendingError as exc:
            return str(exc)
        raise AssertionError('Duplicate accounts were accepted')

    for label, run_case in (('cold_screen_checks', cold_checks), ('resolve_six', bind),
                            ('one_duplicate', duplicate), ('all_identical', identical)):
        reference = run_case()
        samples = []
        for _ in range(repeats):
            start = perf_counter_ns()
            result = run_case()
            samples.append((perf_counter_ns() - start) / 1e6)
            if result != reference:
                raise AssertionError('Unstable output for ' + label)
        report['results'][label] = reference
        report['median_ms'][label] = round(median(samples), 4)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client', type=Path, default=Path(__file__).resolve().parent / 'client')
    parser.add_argument('--repeat', type=int, default=5)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('--repeat must be positive')
    print(json.dumps(run(args.client.resolve(), args.repeat), indent=2))
