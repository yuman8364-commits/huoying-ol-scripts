"""Visible Bond counters and per-team stopping goals."""
import re
import json
import math
from functools import lru_cache
import numpy as np
from PIL import Image, ImageOps

import hyol_scheduler as hs
from hyol_errors import invalid_if
from hyol_vision import channel_bounds

TARGET_RANGES = {'battles': range(1, 100), 'kills': range(1000), 'score': range(100000)}
MODES = tuple(TARGET_RANGES)
SCORE_ROI = (441, 356, 525, 373)
KILLS_ROI = (1138, 467, 1427, 510)
KILL_DIGITS_ROI = (1328, 478, 1405, 497)
LOBBY_NAME_ROI = (485, 394, 570, 418)


def mask_rows(mask):
    """Preserve the exact binary strings used by saved identities and glyphs."""
    if mask.dtype != bool:
        return [''.join(map(str,row.astype(int))) for row in mask]
    width=mask.shape[1]
    text=(mask+np.uint8(ord('0'))).tobytes().decode('ascii')
    return [text[i:i+width] for i in range(0,len(text),width)]


def lobby_identity(frame, store):
    anchor=store.match(frame,hs.ASSETS/'bond_ready_anchor.bmp',(1000,200,1500,450),threshold=.98)
    if not anchor[0]:return None
    dx,dy=anchor[2]-1111,anchor[3]-271
    x1,y1,x2,y2=LOBBY_NAME_ROI
    mask=np.asarray(frame.crop((x1+dx,y1+dy,x2+dx,y2+dy)).convert('L'))>200
    if np.count_nonzero(mask)<30:return None  # Matching/results dim the underlying lobby.
    return mask_rows(mask)


def lobby_identity_matches(rec, frame, store):
    proof=rec.get('captain_lobby_identity',{})
    return (proof.get('owner')==rec.get('owner') and proof.get('rows') is not None
            and lobby_identity(frame,store)==proof['rows'])


def digit_variants(path, *, required=False):
    """Preserve ambiguous digit variants for callers that need the raw set."""
    if not path.is_file():
        return {}
    data = json.loads(path.read_text('utf-8'))
    lookup = {}
    for row in (data['variants'] if required else data.get('variants', ())):
        lookup.setdefault(tuple(row['rows']), set()).add(row['digit'])
    return lookup


@lru_cache(maxsize=2)
def digit_materials(kind='score'):
    lookup = digit_variants(hs.ASSETS / f'bond_{kind}_digits_20261030.json')
    return {key: next(iter(values)) for key, values in lookup.items() if len(values) == 1}


def digit_columns(mask):
    return [range(*m.span()) for m in re.finditer(rb'[^\0]+', mask.any(axis=0).tobytes())]


@lru_cache(maxsize=256)
def _glyph_rows(width, pixels, dtype):
    # Only the conversion from exact pixels to trimmed rows is reusable.
    glyph = np.frombuffer(pixels, dtype=dtype).reshape(-1, width)
    rows = np.flatnonzero(glyph.any(axis=1))
    return tuple(mask_rows(glyph[rows[0]:rows[-1]+1])) if len(rows) else ()


def exact_digits(mask, groups, lookup):
    digits = []
    for columns in groups:
        glyph = mask[:, columns[0]:columns[-1]+1]
        key = _glyph_rows(glyph.shape[1], glyph.tobytes(), glyph.dtype)
        value = lookup.get(key)
        if not value or isinstance(value, set) and len(value) != 1:
            return None
        digits.append(value if isinstance(value, str) else next(iter(value)))
    return ''.join(digits)


def exact_score_digits(mask, groups, kind='score'):
    return exact_digits(mask, groups, digit_materials(kind))


def validate_options(mode, kills, score, teams):
    invalid_if(mode not in MODES, '羁绊目标须为场数、击杀数或掉分')
    invalid_if(type(kills) is not int or kills not in TARGET_RANGES['kills'], '羁绊击杀宝箱目标档位须为0～999；0表示160人档也领取完成')
    invalid_if(type(score) is not int or score not in TARGET_RANGES['score'], '羁绊掉分目标须为0～99999')
    invalid_if(not isinstance(teams, (tuple, list)) or len(teams) > 6, '每队羁绊目标格式无效')
    leaders = set()
    for row in teams:
        if (not isinstance(row, (tuple, list)) or len(row) != 3
                or type(row[0]) is not int or not 1 <= row[0] <= 6
                or row[0] in leaders or row[1] not in MODES or type(row[2]) is not int):
            raise ValueError('每队羁绊目标须为互不重复的队长标签、目标类型、整数目标')
        if row[2] not in TARGET_RANGES[row[1]]:
            raise ValueError('每队羁绊目标数值超出范围')
        leaders.add(row[0])


def validate_pairs(pairs, leaders=()):
    if type(pairs) is tuple and not pairs:
        return
    invalid_if(not isinstance(pairs, (tuple, list)) or len(pairs) > 3, '二人队配对格式无效')
    used = set()
    for row in pairs:
        invalid_if(not isinstance(row, (tuple, list)) or len(row) != 2
                   or type(row[0]) is not int or not 1 <= row[0] <= 6
                   or type(row[1]) is not int or not 1 <= row[1] <= 6
                   or row[0] == row[1] or not used.isdisjoint(row), '二人队标签不能重复或跨队重叠')
        used.update(row)
    invalid_if(pairs and leaders and {row[0] for row in pairs} != set(leaders), '二人队配对须覆盖本轮所选队长')


def team_goal(owner, index):
    mode = getattr(owner, 'bond_target_mode', 'battles')
    target = {'battles': owner.bond_count, 'kills': getattr(owner, 'bond_kill_target', 0),
              'score': getattr(owner, 'bond_score_target', 100)}[mode]
    for leader, selected, value in getattr(owner, 'bond_team_goals', ()):
        if leader == index:
            mode, target = selected, value
    return dict(mode=mode, target=target)


def parse_kills(text):
    compact = re.sub(r'\s+', '', text).replace('／', '/')
    match = re.search(r'(\d{1,3})/(\d{1,3})', compact)
    hs.pending_if(not match or '击杀' not in compact or '忍者' not in compact, '羁绊右侧击杀数文字和分母尚未确认，不继续匹配')
    value, cap = map(int, match.groups())
    hs.pending_if(not 1 <= cap <= 999 or not 0 <= value <= 999, '羁绊击杀数范围无法核验')
    return value, cap


def parse_score(text):
    compact = re.sub(r'\s+', '', text)
    hs.require_observation(re.fullmatch(r'\d{1,5}', compact), '羁绊段位积分数字尚未确认，不继续匹配')
    return int(compact)


def _counter(mask, kind, cached=None):
    groups = digit_columns(mask)
    count = len(groups)
    hs.pending_if(kind == 'score' and not 1 <= count <= 5, '羁绊积分字形数量无法核验')
    hs.pending_if(kind == 'kill' and not 3 <= count <= 7, '羁绊击杀计数字形数量无法核验')
    if cached is not None:return cached
    text = exact_score_digits(mask, groups, kind)
    if text is None:
        from hyol_ocr import recognize
        patch = mask[:,groups[0].start:groups[-1].stop]
        digits = Image.fromarray((~patch).astype(np.uint8)*255)
        digits = ImageOps.expand(digits.resize((digits.width*12,digits.height*12)),border=24,fill=255)
        text = re.sub(r'\s+','',recognize(digits)['text'])
        if kind == 'kill':text = text.replace('／','/')
    if kind == 'score':
        score = parse_score(text)
        hs.pending_if(len(text) != count, '羁绊积分数字与实际字形数量不一致，不采用截断读数')
        return score
    hs.pending_if(not re.fullmatch(r'\d{1,3}/\d{1,3}',text) or len(text)!=count, '羁绊击杀数字与实际字形数量不一致，不采用截断或猜测读数')
    return parse_kills('击杀敌方忍者：'+text)


def counters(frame, store=None):
    store = store or hs.TemplateStore(.98)
    anchor = store.match(frame, hs.ASSETS/'bond_ready_anchor.bmp', (1000,200,1500,450), threshold=.98)
    hs.require_observation(anchor[0], '羁绊积分和击杀数缺少当前面板定位')
    dx, dy = anchor[2]-1111, anchor[3]-271
    def crop(roi):
        x1,y1,x2,y2 = roi
        return frame.crop((x1+dx,y1+dy,x2+dx,y2+dy))
    # This small white font is unreadable to Windows OCR at its native size.
    mask = np.asarray(crop(SCORE_ROI).convert('L')) > 200
    cache = getattr(store,'_bond_counter_cache',None)
    if not isinstance(cache,dict):
        cache = store._bond_counter_cache = {}
    score_key = ('score',mask.tobytes())
    score = cache[score_key] = _counter(mask, 'score', cache.get(score_key))
    kill_image = crop(KILLS_ROI)
    kill_key = ('kills',kill_image.tobytes())
    if kill_key not in cache:
        label_roi=(1160+dx,470+dy,1340+dx,512+dy)
        if not store.match(frame,hs.ASSETS/'bond_kill_counter_label_core_20261030.bmp',label_roi,threshold=.98)[0]:
            raise hs.PendingError('羁绊击杀计数标签未确认，不采用附近其他数字')
        low, high = channel_bounds(crop(KILL_DIGITS_ROI))
        cache[kill_key] = _counter((high>150)&(high-low>70), 'kill')
    kills, cap = cache[kill_key]
    while len(cache)>64:
        cache.pop(next(iter(cache)))
    return dict(score=score, kills=kills, kill_cap=cap)


def _counters_valid(row):
    return (isinstance(row, dict) and type(row.get('kills')) is int and row['kills'] >= 0
            and type(row.get('kill_cap')) is int and row['kill_cap'] > 0)


def _has_samples(row):
    samples = row.get('samples')
    return (isinstance(samples, list) and len(samples) >= 2
            and all(isinstance(path, str) and path.strip() for path in samples))


def satisfied(goal, observations, members):
    if (not isinstance(goal, dict) or goal.get('mode') not in ('kills', 'score')
            or type(goal.get('target')) is not int or goal['target'] not in TARGET_RANGES[goal['mode']]
            or not isinstance(observations, dict) or set(observations) != set(members) or len(observations) not in (1, 2)):
        return False
    for name, row in observations.items():
        if (not _counters_valid(row) or row.get('owner') != name or not _has_samples(row)
                or not isinstance(row.get('evidence'), str) or not row['evidence'].strip()
                or type(row.get('score')) is not int or row['score'] < 0):
            return False
        if goal['mode'] == 'score':
            if row['score'] > goal['target']:
                return False
        elif type(row.get('claimed_tier')) is not int or row['claimed_tier'] < (goal['target'] or 160):
            return False
    return True


def _claims(rec, name):
    """Reject a broken journal before another reward or match can be requested."""
    claims = rec.get('kill_chest_claims', {})
    rows = claims.get(name, {}) if isinstance(claims, dict) else None
    invalid = '击杀宝箱原领取凭据异常，保留原记录，不重复领取或匹配'
    hs.require_observation(isinstance(rows, dict), invalid)
    tiers, pending = [], []
    for key, row in rows.items():
        before = row.get('before') if isinstance(row, dict) else None
        hs.require_observation(_counters_valid(before) and before['kills'] >= before['kill_cap']
                               and key == str(before['kill_cap']), invalid)
        cap = before['kill_cap']
        if row.get('status') == 'pending':
            sent, action = row.get('sent_at'), row.get('action')
            prefix = re.escape(f"bond_{rec.get('run_id')}_kill_chest_")
            hs.require_observation(not pending and row.get('owner', name) == name and rec.get('run_id')
                                   and (type(sent) is int or type(sent) is float and math.isfinite(sent)) and sent >= 0
                                   and isinstance(action, str) and re.fullmatch(prefix + r'[0-9]+_' + key, action)
                                   and isinstance(row.get('before_evidence'), str) and row['before_evidence'].strip()
                                   and row.get('reward_action', action+'_reward_confirm') == action+'_reward_confirm', invalid)
            pending.append(row)
        else:
            after = row.get('after')
            hs.require_observation(row.get('status') == 'done' and row.get('owner') == name and _has_samples(row)
                                   and _counters_valid(after) and after['kill_cap'] > cap
                                   and after['kills'] == before['kills'] - cap, invalid)
            tiers.append(cap)
    return tiers, pending


def pending_claims(rec, name):
    return _claims(rec, name)[1]


def claimed_tiers(rec, name):
    tiers, pending = _claims(rec, name)
    hs.pending_if(pending, '击杀宝箱原领取仍在核实，未记入已领取档位')
    return sorted(tiers)


def claimed_kills(rec, name):
    return sum(claimed_tiers(rec,name))


def observation_verified(rec, members, goal):
    proof = rec.get('goal_observation') if isinstance(rec, dict) else None
    if (not isinstance(proof, dict) or proof.get('run_id') != rec.get('run_id') or proof.get('goal') != goal
            or type(proof.get('after_battle')) is not int or type(rec.get('completed')) is not int
            or proof['after_battle'] != rec['completed']
            or not satisfied(goal, proof.get('members'), members)):
        return False
    try:
        for name, row in proof['members'].items():
            tiers = claimed_tiers(rec, name)
            if goal['mode'] == 'kills' and (type(row.get('banked_kills')) is not int or row['banked_kills'] != sum(tiers)
                    or row['claimed_tier'] != max(tiers, default=0) or type(row.get('tier_kills')) is not int
                    or row['tier_kills'] < 0 or row['kills'] != row['tier_kills'] + row['banked_kills']):
                return False
    except hs.PendingError:
        return False
    return True
