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
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--client', type=Path, default=Path(__file__).resolve().parent / 'client')
    parser.add_argument('--repeat', type=int, default=5)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error('--repeat must be positive')
    print(json.dumps(run(args.client.resolve(), args.repeat), indent=2))
