"""Offline, reproducible screen scaling measurements with repository bitmaps only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'client'))
from hyol_app_paths import activate_portable, application_root
from hyol_environment import configure_numeric_runtime
configure_numeric_runtime()
if __name__ == '__main__' and (ROOT/'hyol_bundle/manifest.json').is_file():
    activate_portable(ROOT/'hyol_bundle')
    ASSETS = ROOT/'hyol_bundle/assets'
else:
    ASSETS = application_root()/'assets'

import numpy as np
from PIL import Image
from hyol_geometry import GameGeometry
from hyol_opencv import cv2
from hyol_multi_solo import TAB_MARKER_CORE, active_tab_centers, tab_close_positions
from hyol_vision import TemplateStore

DISPLAYS = ((1280,672,1.), (1366,720,1.), (1536,816,1.25), (1920,1032,1.),
            (1920,1032,1.5), (2560,1392,1.25), (3440,1392,1.), (3840,2112,1.5), (3840,2112,2.))
CUTOFF = .98


def bitmaps():
    for path in sorted(ASSETS.glob('*.bmp')):
        if ('toolbar' in path.name or path.stem in ('anchor_bottom_menu', 'anchor_right_panel',
                'anchor_top_menu', 'leaf_village_name_current', 'home_map_name_current', 'mail_close')):
            with Image.open(path) as source:
                yield path, source.convert('RGB')


def profiles(stress):
    """Use external image resizers independently of the matching code."""
    if not stress:
        yield 'plain', None, 'bilinear', Image.Resampling.BILINEAR
        return
    filters = [(name.lower(), Image.Resampling[name]) for name in ('BILINEAR','BICUBIC','LANCZOS','NEAREST')]
    if cv2 is not None:
        filters += [('cv-linear', cv2.INTER_LINEAR), ('cv-area',cv2.INTER_AREA), ('cv-cubic',cv2.INTER_CUBIC)]
    rng = np.random.default_rng(911)
    for label, shape in (('plain',None), ('gradient',(48,96,3)), ('noise',(962,1918,3))):
        background = None
        if shape:
            pixels = rng.integers(0,150,shape,np.uint8)
            background = Image.fromarray(pixels).resize((1918,962),Image.Resampling.BICUBIC)
        for name, resampler in filters:
            yield label, background, name, resampler


def scene(images, width, height, zoom, *, background=None, resampler=Image.Resampling.BILINEAR, duplicate=False):
    """Place unmodified templates, then scale the whole simulated game surface."""
    bar = round(69*zoom)
    geometry = GameGeometry((-width,-50,0,height-50), (1-width,bar-50,-1,height-51))
    surface = background.copy() if background else Image.new('RGB', (1918,962), '#30384a')
    raw = Image.new('RGB',(width,height),'#355471')
    regions = []
    for index, (path, template) in enumerate(images):
        x, y = 81 + index%7*258, 88 + index//7*200
        surface.paste(template,(x,y))
        if duplicate:
            if template.width > 110:
                raise ValueError('模板太宽，重复图标会重叠')
            surface.paste(template,(x+113,y))
        x, y = x+1, y+69
        right = x+template.width+25+(113 if duplicate else 0)
        regions.append((path,(x-25,y-25,right,y+template.height+25),(x,y)))
    size = (width-2,height-bar-1)
    if isinstance(resampler, Image.Resampling):
        scaled = surface.resize(size,resampler)
    else:
        scaled = Image.fromarray(cv2.resize(np.asarray(surface),size,interpolation=resampler))
    raw.paste(scaled,(1,bar))
    with Image.open(ASSETS/TAB_MARKER_CORE) as core:
        marker = core.convert('RGB').resize(tuple(round(n*zoom) for n in core.size),Image.Resampling.BILINEAR)
    for i in range(6):
        raw.paste(marker,(round((218+i*135)*zoom), round(15*zoom)))
    return geometry, geometry.normalize(raw), regions, (1918/size[0],962/size[1])


def measure(images, display, *, stress=False, **options):
    width,height,zoom = display
    geometry, frame, regions, scale = scene(images, *display, **options)
    row = dict(window=[width,height], zoom=zoom, total=len(regions))
    # Copying the normalized pixels drops the original sampling grid. Leave
    # the pre-existing expanded scaled-template search active in both runs.
    runs = [('adaptive',frame)]
    if not stress:
        runs.insert(0, ('baseline', frame.copy()))
    for title, image in runs:
        store = TemplateStore(CUTOFF)
        store.resize_scale = scale
        store.begin_frame(image)
        matches, wrong, missed = 0, [], []
        for path,roi,expected in regions:
            ok,score,x,y = store.match(image,path,roi)
            if not ok:
                missed.append(path.stem)
            elif (x,y) != expected:
                wrong.append(path.stem)
            else:
                matches += 1
        row[title] = dict(correct=matches, wrong=wrong, missed=missed)
    # The same assets, with a large missing center. Preserve the rest of each
    # scene and apply the same interpolation and search tolerances.
    negatives = []
    for path, original in images:
        image = original.copy()
        w,h = image.size
        image.paste('#30384a', (w//5,h//5,w-w//5,h-h//5))
        negatives.append((path, image))
    _, damaged, _, _ = scene(negatives, *display, **options)
    store.begin_frame(damaged)
    row['false_positives'] = [path.stem for path,roi,_ in regions if store.match(damaged,path,roi)[0]]
    if stress and scale != (1.,1.):
        # A repeated button may fall at a different fractional sampling phase.
        _, pair, pair_regions, _ = scene(images, *display, duplicate=True, **options)
        store.begin_frame(pair)
        row['duplicate_cases'] = len(pair_regions)
        row['duplicates_accepted'] = [path.stem for path,roi,_ in pair_regions if store.match(pair,path,roi)[0]]
    centers = active_tab_centers(tab_close_positions(frame))
    if len(centers) != 6:
        raise ValueError('无法确认六个合成标签')
    row['tab_max_error_px'] = max(abs(geometry.point(x,10)[0] + width - round((180+i*135)*zoom))
                                 for i,x in enumerate(centers))
    return row


def check_toolbar_dpi():
    """Measure title positions at each integer percentage and Windows DPI."""
    with Image.open(ASSETS/TAB_MARKER_CORE) as source:
        marker = source.convert('RGB')
    errors, worst, trials = [], 0, 0
    for unit in (100, 96):
        for n in range(unit,4*unit+1):
            zoom = n/unit
            width = max(1280,round(1024*zoom)+7)
            strip = Image.new('RGB',(width,round(69*zoom)),'#394152')
            glyph = marker.resize(tuple(round(side*zoom) for side in marker.size),Image.Resampling.BILINEAR)
            for i in range(6):
                strip.paste(glyph,(round((218+135*i)*zoom),round(15*zoom)))
            trials += 1
            frame = SimpleNamespace(_hyol_native_chrome=strip)
            try:
                centers = active_tab_centers(tab_close_positions(frame))
            except RuntimeError:
                centers = ()
            offset = max((abs(round(x*width/1920)-round((180+135*i)*zoom))
                          for i,x in enumerate(centers)),default=0)
            worst = max(worst, offset)
            if len(centers) != 6 or offset > 2:
                errors.append(dict(unit=unit, value=n, count=len(centers), max_error=offset))
    return dict(trials=trials, worst_px=worst, errors=errors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', type=Path)
    parser.add_argument('--stress', action='store_true', help='覆盖多种缩放算法、背景及重复图标')
    args = parser.parse_args()
    images = list(bitmaps())
    if not images:
        raise FileNotFoundError('未找到测试模板，请完整解压客户端')
    print('正在用合成画面检查缩放识别，不会截图或操作游戏。', flush=True)
    rows = []
    for label, background, name, resampler in profiles(args.stress):
        for display in DISPLAYS:
            result = measure(images, display, stress=args.stress, background=background, resampler=resampler)
            result.update(background=label, filter=name)
            w,h,zoom = display
            print(f"{w}×{h}  {zoom:.0%}  {label} / {name}   "
                  f"正确定位 {result['adaptive']['correct']}/{result['total']}   "
                  f"标签最大偏差 {result['tab_max_error_px']} 像素", flush=True)
            rows.append(result)
    summary = dict(backend=TemplateStore(CUTOFF).backend, cutoff=CUTOFF,
                   cases=sum(row['total'] for row in rows),
                   adaptive=sum(row['adaptive']['correct'] for row in rows),
                   wrong=sum(len(row['adaptive']['wrong']) for row in rows),
                   damaged_matches=sum(len(row['false_positives']) for row in rows),
                   duplicate_cases=sum(row.get('duplicate_cases',0) for row in rows),
                   duplicates_accepted=sum(len(row.get('duplicates_accepted',())) for row in rows),
                   tab_max_error_px=max(row['tab_max_error_px'] for row in rows))
    if not args.stress:
        summary['fixed'] = sum(row['baseline']['correct'] for row in rows)
    print(f"识别方式 {summary['backend']}，正确定位 {summary['adaptive']}/{summary['cases']}，"
          f"错位 {summary['wrong']}，遮挡后误认 {summary['damaged_matches']}。")
    if args.stress:
        print(f"重复图标误认 {summary['duplicates_accepted']}/{summary['duplicate_cases']}。", flush=True)
        sweep = summary['custom_dpi'] = check_toolbar_dpi()
        print(f"自定义缩放 {sweep['trials']} 组，异常 {len(sweep['errors'])} 组，最大偏差 {sweep['worst_px']} 像素。")
    print('合成样本只验证识别和坐标换算，实际游戏需要另行核对。')
    if args.json:
        args.json.write_text(json.dumps(dict(summary=summary, rows=rows), indent=2)+'\n', encoding='utf-8')
    required_misses = any(row['adaptive']['missed'] for row in rows
                          if row['background'] == 'plain' and row['filter'] == 'bilinear')
    failed = (summary['wrong'] or summary['damaged_matches'] or summary['duplicates_accepted']
              or summary['tab_max_error_px']>2 or required_misses
              or summary.get('custom_dpi',{}).get('errors'))
    return int(bool(failed))


if __name__ == '__main__':
    raise SystemExit(main())
