"""Prefer free SS coupons; use coins when SS is unavailable. Never insure."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
import hashlib
import math
from pathlib import Path
import re
import time
import uuid
from functools import lru_cache
from io import BytesIO

import numpy as np
from PIL import Image, ImageOps
from hyol_vision import channel_bounds, neutral_mask
from hyol_checkpoints import complete, read_checkpoint
from hyol_team_controls import observation_frames, captain_proof
from hyol_daily_common import checkpoint, pending

import hyol_scheduler as hs
from hyol_ocr import recognize

DAILY_ROWS = (480,280,1080,700)
COMPLETION_DETAIL = '押镖完成提示及两帧完成次数已核实：'
TARGETS = ('coupon','coupon','coin')
TASK_LIMIT_SECONDS = 30 * 60
DEADLINE_WARNING_SECONDS = 5 * 60
DELIVERY_RESERVE_SECONDS = 2 * 60
TRAVEL_FIRST_CHECK_SECONDS = 30
TRAVEL_POLL_SECONDS = 20
REFRESH_DETAIL = '免费刷新次数已确认减少一次'


class EscortNotOpen(hs.PendingError):
    """No escort has started; other available tasks may continue."""


class EscortDeadlineExceeded(hs.PendingError):
    """The local delivery deadline passed; the original result stays pending."""


def _timestamp(value):
    return type(value) in (int, float) and 0 <= value < math.inf


def deadline_at(active):
    """Keep the acceptance deadline across departure, tab changes and restarts."""
    started = active.get('started_at')
    hs.require_observation(_timestamp(started), '原押镖接取时间缺失或无效，不能重新计时或发送押送操作')
    deadline = active.get('deadline_at', started + TASK_LIMIT_SECONDS)
    hs.require_observation(_timestamp(deadline) and deadline >= started, '原押镖截止时间无效，保留原任务')
    return min(deadline, started + TASK_LIMIT_SECONDS)


def seconds_remaining(active, now=None):
    now = time.time() if now is None else now
    deadline = deadline_at(active)
    checked = active.get('deadline_checked_at', active['started_at'])
    hs.pending_if(not _timestamp(checked) or not _timestamp(now) or now < max(active['started_at'], checked) - 2,
                  '系统时间回退，不能延长原押镖半小时期限')
    return deadline - now


def poll_seconds(record):
    active = record.get('active')
    if not active or not active.get('departure_sent') or active.get('delivery_sent'):
        return .5
    try:
        remaining=seconds_remaining(active)
        return .5 if remaining <= DELIVERY_RESERVE_SECONDS else 1 if remaining <= DEADLINE_WARNING_SECONDS else TRAVEL_POLL_SECONDS
    except hs.PendingError:
        return 1


def priority_key(driver):
    active = driver.rec.get('active')
    if not active:
        return (1, math.inf)
    try:
        return (0, deadline_at(active))
    except hs.PendingError:
        return (0, -math.inf)


def current_identity_frame(scheduler, account, frame, active):
    """Observe at most three redraw frames; every later input still rechecks identity."""
    samples=3 if active and isinstance(getattr(getattr(scheduler,'run_context',None),'binding',None),dict) else 1
    for index, frame in enumerate(observation_frames(scheduler, samples, first=frame)):
        selected=scheduler._generic_active_tab_x(frame)==account.tab_x
        valid,scores=scheduler.verify_identity(account,frame)
        if not selected or valid or index==samples-1:
            return frame,selected,valid,scores
        scheduler.event('escort_identity_resampling',account,sample=index+1,
                        content_authorized=False,detail='原押送切图或交付后身份重绘，先观察新帧，尚未授权输入')


def _count(value, expected):
    return type(value) is int and type(expected) is int and value == expected


def _samples(values, count):
    return isinstance(values, list) and len(values) == count and all(isinstance(path, str) and path.strip() for path in values)


def _completed_leg(leg, remaining, *, check_before=True):
    # Older fixed-scope receipts did not include a before counter.
    return (isinstance(leg, dict) and leg.get('status') == 'done' and leg.get('completion_observed') is True
            and _samples([leg.get('completion_evidence'), leg.get('before_evidence')], 2)
            and (not check_before and 'before_remaining' not in leg or _count(leg.get('before_remaining'), remaining + 1))
            and _count(leg.get('remaining'), remaining))


def leg_kind_verified(leg, requested):
    if not isinstance(leg, dict):
        return False
    if leg.get('kind') == requested:
        return True
    quota = leg.get('free_ss_before')
    return (requested == 'coupon' and leg.get('kind') == 'coin' and leg.get('requested_kind') == 'coupon'
            and (leg.get('fallback_reason') == 'ss_free_quota_exhausted' and _count(quota, 0)
                 or leg.get('fallback_reason') == 'ss_free_refresh_exhausted' and type(quota) is int and 0 < quota <= 2
                 and _count(leg.get('free_refresh_before'), 0) and _count(leg.get('coupon_offers_before'), 0)
                 and leg.get('rows_complete_before') is True))


def priority_leg_verified(leg):
    # Older "absent" decisions do not prove that free SS offers or refreshes ran out.
    return leg_kind_verified(leg, 'coupon') and leg.get('fallback_reason') != 'ss_offer_absent'


def _legs_match(legs, targets, *, fixed=False, priority=False):
    return (isinstance(legs, list) and len(legs) == len(targets)
            and all(_completed_leg(leg, len(legs) - i - 1, check_before=not fixed)
                    and (priority_leg_verified(leg) if priority else leg_kind_verified(leg, targets[i]))
                    for i, leg in enumerate(legs)))


def legs_verified(record):
    return isinstance(record, dict) and _legs_match(record.get('legs'), TARGETS, fixed=True)


def _settled(record):
    if not complete(record) or record.get('active') is not None or record.get('refresh_pending') is not None:
        return False
    legs = record.get('legs')
    return (isinstance(legs, list) and all(isinstance(leg, dict) for leg in legs)
            and ('completed' not in record or _count(record['completed'], len(legs)))
            and all(key not in record or type(record[key]) is int
                    for key in ('coupon_completed', 'coin_completed', 'remaining_after', 'daily_remaining_after')))


def _counts_match(record):
    return all(_count(record.get(kind + '_completed'), sum(leg['kind'] == kind for leg in record['legs']))
               for kind in ('coupon', 'coin'))


def verified(record):
    if isinstance(record, dict) and record.get('completion_policy') == 'coupon_priority_remaining':
        return priority_remaining_verified(record)
    return _settled(record) and legs_verified(record) and _counts_match(record)


def priority_remaining_verified(record):
    if not _settled(record):
        return False
    start, baseline, legs = record.get('policy_leg_start'), record.get('policy_baseline_remaining'), record['legs']
    daily = record.get('daily_counter_required', False)
    return (type(start) is int and 0 <= start <= len(legs) and type(baseline) is int and 0 <= baseline <= 3
            and _count(record.get('remaining_after'), 0) and _samples(record.get('remaining_zero_samples'), 2)
            and (daily is False or daily is True and _count(record.get('daily_remaining_after'), 0)
                 and _samples(record.get('daily_remaining_zero_samples'), 3))
            and _legs_match(legs[start:], ('coupon',) * baseline, priority=True))


def remaining_legs_verified(record, count):
    """An earlier consumed leg stays unverified."""
    return (type(count) is int and count in (1, 2) and isinstance(record, dict)
            and record.get('scope') == 'remaining_only' and record.get('prior_settled_confirmed') is True
            and _count(record.get('baseline_remaining'), count) and _samples(record.get('baseline_evidence'), 2)
            and _legs_match(record.get('legs'), ('coupon',) * count))


def remaining_verified(record, count):
    return (_settled(record) and remaining_legs_verified(record, count)
            and _count(record.get('prior_consumed_unverified'), 3 - count)
            and _count(record.get('remaining_after'), 0) and _count(record.get('completed'), count)
            and _counts_match(record))


def pixel_proof(frame, box):
    return dict(box=box, sha256=hashlib.sha256(frame.crop(box).convert('RGB').tobytes()).hexdigest())


def dispatch_text_proof(frame, box):
    """Keep opaque white/yellow glyphs; the translucent panel background moves."""
    image=frame.crop(box).convert('RGB')
    red,green,blue=np.asarray(image).transpose(2,0,1)
    masks=[neutral_mask(image,170)]
    masks.extend((red>=floor)&(green>=floor-60)&(blue<120) for floor in (180,210))
    return dict(kind='dispatch_text_mask',box=box,
                sha256=hashlib.sha256(b''.join(mask.tobytes() for mask in masks)).hexdigest())


def fresh_proof(frame, proof, scheduler=None):
    if proof and proof.get('kind')=='dispatch_text_mask':
        return dispatch_text_proof(frame,tuple(proof['box']))['sha256']==proof['sha256']
    if proof and proof.get('kind')=='dispatch_currency_template':
        if scheduler is None:return False
        box=tuple(proof['box'])
        found,_,x,y=scheduler.templates.match(frame,hs.ASSETS/proof['asset'],box,threshold=.97)
        return found and (x,y)==box[:2]
    if proof and proof.get('kind')=='delivery_amount_mask':
        return delivery_amount_proof(frame,tuple(proof['box']))['sha256']==proof['sha256']
    return bool(proof) and pixel_proof(frame,proof['box'])['sha256']==proof['sha256']


@lru_cache(maxsize=64)
def _template_size(raw):
    # Key by file contents so replacing a same-sized template invalidates it.
    with Image.open(BytesIO(raw)) as reference:
        return reference.size


def _amount_image(ink,trim=True):
    if trim:
        ys,xs=np.nonzero(ink)
        ink=ink[ys[0]:ys[-1]+1,xs.min():xs.max()+1]
    return Image.fromarray((~ink).astype(np.uint8)*255).convert('RGB')


@lru_cache(maxsize=8)
def _amount_templates(folder, delivery, revision):
    # Cache names only. Read the actual template bytes at both brightness thresholds.
    paths = folder.glob('escort_*_amount_*_white*.bmp' if delivery else 'escort_offer_amount_*_white_*.bmp')
    if delivery:
        paths = sorted(paths, key=lambda p: p.name.startswith('escort_offer_'))
    name = re.compile(r'escort_(offer|delivery)_amount_(\d{1,8})_white(?:_(170|180))?\.bmp')
    return tuple((p, int(m[2])) for p in paths if (m := name.fullmatch(p.name)) and (m[1] != 'offer' or m[3]))


def _amount(s,image,floor,delivery=False):
    """Both reads try all matching sizes, including the other brightness variant."""
    ink=neutral_mask(image,floor)
    if np.count_nonzero(ink)<10:return None
    pattern=_amount_image(ink)
    try:
        stat = hs.ASSETS.stat()
        templates = _amount_templates(hs.ASSETS, delivery, (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns))
    except FileNotFoundError:
        templates = ()
    matches = {value for path, value in templates if _template_size(path.read_bytes()) == pattern.size
               and s.templates.match(pattern, path, (0, 0, *pattern.size), threshold=.995)[0]}
    if matches:return matches.pop() if len(matches)==1 else None
    image=_amount_image(ink,trim=False) if delivery else pattern
    first=None
    for scale in ((3,4,5) if delivery else (4,)):
        enlarged=image.resize((image.width*scale,image.height*scale),Image.Resampling.NEAREST)
        value=compact(recognize(ImageOps.expand(enlarged,border=12,fill='white')).get('text',''))
        if not re.fullmatch(r'\d{1,8}',value):
            if first is not None:return None
            continue
        if not delivery:return int(value)
        if first is not None:return first if int(value)==first else None
        first=int(value)
    return None


def offer_reward_amount(s, frame, box, ocr_base=None):
    """Read the complete base digits and any green multiplier twice."""
    image=frame.crop(box).convert('RGB')
    red,green,blue=np.asarray(image,dtype=np.int16).transpose(2,0,1)
    green_tone=(green-red>=70)&(green-blue>=70)
    readings=[]
    for floor in (170,180):
        base=_amount(s,image,floor)
        if base is None:return None
        marks=(green>=floor)&green_tone
        multiplier=1
        if marks.any():
            marker=_amount_image(marks)
            path=hs.ASSETS/'escort_offer_multiplier_2_green.bmp'
            if _template_size(path.read_bytes())!=marker.size:return None
            if not s.templates.match(marker,path,(0,0,*marker.size),threshold=.995)[0]:return None
            multiplier=2
        readings.append((base,multiplier))
    if readings[0]!=readings[1] or readings[0][0]<=0:return None
    base,multiplier=readings[0]
    return dict(amount=base*multiplier,base_amount=base,reward_multiplier=multiplier,
                amount_readings=[list(value) for value in readings],proof=pixel_proof(frame,box))


def delivery_amount_proof(frame, box):
    low, high = channel_bounds(frame.crop(box))
    neutral = high - low <= 35
    masks = [((low >= floor) & neutral).tobytes() for floor in (170, 180)]
    return dict(kind='delivery_amount_mask',box=box,
                sha256=hashlib.sha256(b''.join(masks)).hexdigest())


def distinguish_observed_owners(observations,refs):
    """A uniquely observed original owner cannot also be a new sibling role."""
    unresolved = {key for key, row in refs.items() if row.get('has_unresolved_work')}
    if not unresolved:
        return
    from hyol_checkpoints import identity_scorer
    from collections import Counter
    # A positive margin permits at most one owner on every redraw.
    score = identity_scorer()
    counts = Counter()
    for masks in observations.values():
        possible = unresolved
        # A saved tab mask is expanded to three references to the same
        # object. A real redraw is a separate object and is still scored.
        for mask in {id(m):m for m in masks}.values():
            row = score(mask, refs)
            best = max(row, key=row.get, default=None)
            if best not in possible or row[best] < .92 or row[best]-max(
                    (v for k, v in row.items() if k != best), default=0) < .03:
                possible = ()
                break
            possible = (best,)
        counts.update(possible)
    for key, count in counts.items():
        if count == 1:
            refs[key]['has_unresolved_work'] = False


def _active_receipts(folder, key, *, include_refresh=False):
    # Visit every sibling even when the first one has work. Any corrupt file blocks input.
    hs.require_observation(key and Path(key).name == key and key != 'identities', '押镖当日身份标识异常')
    receipts = []
    for suffix in ('', '_remaining_once', '_remaining'):
        path = folder / (key + suffix + '.json')
        record = hs.read_record(path)
        if record.get('active') is not None or include_refresh and record.get('refresh_pending') is not None:
            receipts.append(dict(path=path, record=record))
    return receipts


def _activity_owner(s, account, *, readonly):
    from hyol_accounts import resolve_observations
    directory = getattr(s, 'identity_directory', None)
    day = getattr(getattr(s, 'state', None), 'day', None)
    masks = getattr(s, '_dynamic_identity_masks', None)
    if not isinstance(directory, Path) or not isinstance(day, str) or (readonly and not isinstance(masks, dict)):
        return None, None
    folder = directory / 'escort' / day
    hs.require_observation(folder.resolve().is_relative_to(directory.resolve()), '押镖凭据目录超出本机身份目录')
    path = folder / 'identities.json'
    original = read_checkpoint(path)
    observations = {slot: (mask,) * 3 for slot, mask in (masks or {}).items() if mask is not None}
    if readonly:
        if not original:
            return None, None
        mask = masks.get(account.index)
        hs.require_observation(mask is not None, '检查缺少押镖当日身份核对资料，保留原路线')
        hs.require_observation(int(mask.sum()) >= 50, '押镖当前身份资料不足，保留原路线')
    else:
        binding = getattr(getattr(s, 'run_context', None), 'binding', None)
        if isinstance(binding, dict):
            slot = account.index
            if centers := binding.get('centers'):
                hs.require_observation(account.tab_x in centers, '押镖账号不在本次已核实标签布局中')
                slot = centers.index(account.tab_x) + 1
                owner = getattr(s.state, 'aliases', {}).get(account.name, account.name)
                hs.require_observation(binding.get('mapping', {}).get(slot) == owner, '押镖标签与账号实名映射不一致，未关联次数凭据')
            if observed := binding.get('observations', {}).get(slot):
                observations[account.index] = observed
        hs.require_observation(account.index in observations, '押镖缺少本轮已核实身份，不能关联当日押送凭据')
    active = {key for key in original if _active_receipts(folder, key, include_refresh=not readonly)}
    if readonly and not active:
        return None, None
    refs = {key: dict(row, has_unresolved_work=key in active) for key, row in original.items()}
    if active:
        distinguish_observed_owners(observations, refs)
    prefix = 'readonly_probe_' if readonly else 'escort_'
    try:
        mapping, updated = resolve_observations(observations, refs, id_factory=lambda: prefix + uuid.uuid4().hex)
    except hs.PendingError as exc:
        if not readonly:
            raise
        raise hs.PendingError('当前身份与原押镖存在歧义，保留原路线') from exc
    key = mapping[account.index]
    if readonly:
        return (key if key in active else None), folder
    for row in updated.values():
        row.pop('has_unresolved_work', None)
    hs.pending_if(original != read_checkpoint(path), '押镖身份凭据被更新，保留原押送')
    if original != updated:
        hs.atomic_json(path, updated)
    return key, folder


def activity_identity(s, account):
    """Escort receipts survive portable run IDs without importing role libraries."""
    key, folder = _activity_owner(s, account, readonly=False)
    return key, folder / (key + '.json') if key is not None else None


def pending_activity(s, account):
    return bool(pending_activity_records(s, account))


def pending_activity_records(s, account):
    """Only the observed role's original active escorts can block navigation."""
    owner, folder = _activity_owner(s, account, readonly=True)
    return _active_receipts(folder, owner) if owner is not None else []


def opened(now=None):
    now = now or datetime.now(timezone(timedelta(hours=8)))
    return 11 <= now.hour < 14 or 18 <= now.hour < 21


def compact(text):
    return re.sub(r'\s+','',text or '')


def remaining_count(text):
    match = re.search(r'([0-3])[/|I1]3', compact(text))
    return int(match[1]) if match else None


def free_refresh_count(text):
    match = re.search(r'刷新[（(](\d{1,2})',compact(text))
    return int(match[1]) if match and 0 <= int(match[1]) <= 12 else None


def free_ss_count(text):
    match=re.search(r'([0-3])[/|I1]([23])',compact(text))
    return int(match[1]) if match and int(match[1])<=int(match[2]) else None


def ss_fraction_mask(image):
    """Normalize the small gold quota glyphs, including anchored dimmed pages."""
    red,green,blue=np.asarray(image.convert('RGB'),dtype=np.int16).transpose(2,0,1)
    mask=(red>=8)&(red*100>green*108)&(green*100>blue*125)
    if np.count_nonzero(mask)<10:return None
    patch=_amount_image(mask)
    if not (10<=patch.width<=30 and 6<=patch.height<=18):return None
    return patch.resize((36,24),Image.Resampling.NEAREST)


def read_ss_fraction(s, image):
    pattern=ss_fraction_mask(image)
    if pattern is None:return None
    scores=[]
    for count in range(3):
        base = f'escort_free_ss_{count}of2'
        path, current = hs.ASSETS/(base+'.bmp'), hs.ASSETS/(base+'_current.bmp')
        if not path.is_file():return None
        variants = (path,current) if current.is_file() else (path,)
        scores.append((max(s.templates.match(pattern,p,(0,0,36,24),threshold=.98)[1] for p in variants), count))
    scores.sort(reverse=True)
    return scores[0][1] if scores[0][0]>=.98 and scores[0][0]-scores[1][0]>=.03 else None


def reward_kind(snapshot, requested):
    if requested!='coupon':return requested,''
    quota=snapshot.get('free_ss')
    hs.require_observation(type(quota) is int and 0<=quota<=2, 'SS免费接取次数未核实，未接取或降级任务')
    if quota==0:return 'coin','ss_free_quota_exhausted'
    if any(offer['kind']=='coupon' for offer in snapshot['offers']):
        return 'coupon',''
    hs.require_observation(snapshot.get('rows_complete') is True, '押镖任务行未全部读清，不能判定没有SS任务')
    free = snapshot.get('free_refresh')
    hs.require_observation(type(free) is int and free>=0, '当前没有可接SS，但免费刷新次数未知，禁止降级铜币')
    return ('coupon','') if free else ('coin','ss_free_refresh_exhausted')


def _unique_offers(offers):
    return len({(offer['x'], offer['y']) for offer in offers}) == len(offers)


def choose_offer(offers, kind, free_refresh, *, prefer_existing=False):
    candidates = (o for o in offers if o['kind'] == kind and o['amount'] > 0)
    best = max(candidates, key=lambda o: o['amount'], default=None)
    # Coupon and remaining-priority accept today's best positive offer.
    if best and (kind == 'coupon' or prefer_existing or best['amount'] >= 170000 or not free_refresh):
        return 'dispatch', best
    return ('refresh' if free_refresh else 'pending'), None


def completion_text(data):
    return any(re.fullmatch(r'(?:本次)?(?:押镖|押送|护送)(?:任务)?(?:已)?(?:成功|完成)[!！。]?',compact(line['text']))
               for line in data.get('lines',()))


def delivery_layout(s, frame):
    """The user's terminal escort dialog requires three independent labels."""
    ok,_,tx,ty=hs.locate_template(s, 'escort_delivery_title.bmp', hs.VIEW, frame, .97)
    if not ok:return None
    body=(max(1,tx-155),max(69,ty+42),min(1919,tx+220),min(1031,ty+270))
    if not (hs.visible(s, 'escort_delivery_task.bmp',body,frame,.98)
            and hs.visible(s, 'escort_delivery_reward.bmp',body,frame,.98)):
        return None
    ok,_,x,y=hs.locate_template(s, 'escort_complete_task.bmp',body,frame,.97)
    if not ok:return None
    proof=pixel_proof(frame,(body[0],body[1],min(1919,tx+170),max(body[1]+1,y-8)))
    return dict(x=x,y=y,body=body,proof=proof)


def delivery_reward_amount(s, frame, delivery, currency=None):
    """Recover small delivery digits only when two thresholded reads agree."""
    ok,_,x,y=s.template('escort_delivery_reward.bmp',delivery['body'],frame,threshold=.98)
    if not ok:
        return None
    box=(max(delivery['body'][0],x-5),max(delivery['body'][1],y+20),
         min(delivery['body'][2],x+100),min(delivery['body'][3],y+60))
    currency=currency or delivery_reward_currency(s,frame,delivery)
    if currency:
        # The gold coin highlight can be OCR'd as a leading zero. Read only
        # the digits to the right of the positively identified money icon.
        box=(max(box[0],currency['proof']['box'][2]+1),box[1],box[2],box[3])
    if box[0]>=box[2] or box[1]>=box[3]:
        return None
    image=frame.crop(box)
    amount = _amount(s, image, 170, delivery=True)
    if amount is None or (second := _amount(s, image, 180, delivery=True)) != amount:
        return None
    number_box=box if currency else (max(delivery['body'][0],x+16),box[1],box[2],box[3])
    return dict(amount=amount,readings=[amount,second],
                proof=delivery_amount_proof(frame,number_box),box=box)


def delivery_reward_currency(s,frame,delivery):
    found,_,x,y=s.template('escort_delivery_reward.bmp',delivery['body'],frame,threshold=.98)
    if not found:return None
    roi=(max(delivery['body'][0],x-25),y+15,min(delivery['body'][2],x+45),y+65)
    matches=[]
    for kind in ('coupon','coin'):
        name='escort_delivery_'+kind+'_currency_20261028.bmp'
        found,score,ix,iy=s.template(name,roi,frame,threshold=.98)
        if found:
            width,height=_template_size((hs.ASSETS/name).read_bytes())
            matches.append(dict(kind=kind,score=score,
                proof=pixel_proof(frame,(ix,iy,ix+width,iy+height))))
    return matches[0] if len(matches)==1 else None


def delivery_button_roi(delivery):
    width,height=_template_size((hs.ASSETS/'escort_complete_task.bmp').read_bytes())
    x,y=delivery['x'],delivery['y']
    return (max(1,x-2),max(69,y-2),min(1919,x+width+2),min(1031,y+height+2))


def _journal(directory, day, owner):
    """Only an existing same-account, same-day journal can prove an input was never sent."""
    if not isinstance(owner, str) or not owner or not isinstance(day, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
        return None, None
    path = directory / day / (hs.slug(owner) + '.json')
    if not path.resolve().is_relative_to(directory.resolve()) or not path.is_file():
        return None, None
    record = hs.read_record(path)
    actions = record.get('actions', {})
    if record.get('date') != day or record.get('account') != owner or not isinstance(actions, dict):
        return None, None
    return path, actions


def _original_journal(s, intent, day):
    root = getattr(s, 'identity_directory', None)
    source = intent.get('state_directory')
    owner = intent.get('source_alias', intent.get('source_account'))
    if (not isinstance(root, Path) or not isinstance(source, str) or not isinstance(owner, str)
            or not source or not owner or day != s.state.day):
        return None, None
    directory = Path(source).resolve()
    hs.require_observation(directory.is_relative_to(root.resolve()), '押镖原凭据目录不属于本机身份目录')
    path, actions = _journal(directory, day, owner)
    action = intent.get('action')
    if actions is not None and isinstance(action, str) and action not in actions:
        # A missing start is not evidence of an unsent cart if a later step survived.
        later = ('departure_action', 'departure_sent', 'delivery_action', 'delivery_sent',
                 'bonus_confirm_action', 'running_observed', 'completion_observed')
        hs.pending_if(any(intent.get(k) for k in later)
                      or intent.get('phase') in ('depart_pending', 'departed', 'delivery_pending', 'delivery_sent')
                      or any(action + suffix in actions for suffix in ('_depart', '_delivery', '_delivery_bonus_confirm')),
                      '押镖开始凭据缺失但存在后续动作，保留原任务，不撤销或重新接取')
    return path, actions


def _unsent_step(s, account, active, label, step, phase, evidence):
    directory, root = getattr(s.state, 'directory', None), getattr(s, 'identity_directory', None)
    if (not isinstance(directory, Path) or not isinstance(root, Path)
            or not directory.resolve().is_relative_to(root.resolve())
            or active.get(step + '_action') != label or active.get('phase') != phase
            or active.get(step + '_sent') or active.get(step + '_account') != account.name
            or active.get(step + '_state_directory') != str(directory)
            or not isinstance(evidence, str) or not Path(evidence).is_file()):
        return False
    owner = getattr(s.state, 'aliases', {}).get(account.name, account.name)
    if active.get(step + '_alias', owner) != owner:
        return False
    _, actions = _journal(directory, getattr(s.state, 'day', None), owner)
    if actions is None or label in actions:
        return False
    if step == 'departure':
        receipt = actions.get(active.get('action'))
        if (active.get('source_account') != account.name or active.get('state_directory') != str(directory)
                or not isinstance(receipt, dict) or receipt.get('status') != 'pending'):
            return False
    return s.state.action_status(account.name, label) == 'new'


def unsent_delivery(s, account, active, label):
    return active.get('departure_sent') is True and _unsent_step(
        s, account, active, label, 'delivery', 'delivery_pending', active.get('delivery_before_evidence'))


def unsent_departure(s, account, active, label):
    return _unsent_step(s, account, active, label, 'departure', 'depart_pending', active.get('before_evidence'))


def layout(s,frame):
    ok, _, x, y = hs.locate_template(s, 'escort_page_title.bmp', hs.VIEW, frame, .97)
    if not ok:
        return None
    ox,oy = x-423,y-29
    close_roi=(max(1,ox+827),max(69,oy+52),min(1919,ox+884),min(1031,oy+108))
    if not hs.visible(s, 'escort_close.bmp',close_roi,frame,.97):
        return None
    return ox,oy


def panel(s,frame, *, counters_only=False):
    origin=layout(s,frame)
    hs.require_observation(origin is not None, '押镖标题和关闭按钮未同时确认')
    ox,oy=origin
    box=(max(1,ox+60),max(69,oy+75),min(1919,ox+831),min(1031,oy+548))
    data=recognize(frame.crop(box))
    def words_in(x1, y1, x2, y2):
        return ''.join(w['text'] for line in data.get('lines', ()) for w in line.get('words', ())
                       if x1 <= box[0] + w['x'] <= x2 and y1 <= box[1] + w['y'] <= y2)
    remaining = remaining_count(words_in(ox+765, oy+77, ox+820, oy+108))
    if remaining is None:
        remaining=remaining_count(recognize(frame.crop((ox+770,oy+79,ox+813,oy+105)).resize((129,78))).get('text',''))
    refresh_ok=hs.visible(s, 'escort_free_refresh.bmp',(ox+650,oy+488,ox+800,oy+545),frame,.97)
    free=free_refresh_count(data.get('text','')) if refresh_ok else None
    if not refresh_ok or free is None:
        refresh_box=(ox+670,oy+490,ox+790,oy+531)
        label=compact(recognize(frame.crop(refresh_box).resize((360,123))).get('text',''))
        if '免费刷新' in label:
            bounded = compact(words_in(ox+650, oy+480, ox+850, oy+548))
            count=re.search(r'[（(](\d{1,2})[)）]',bounded)
            if count and 0<=int(count[1])<=12:free=int(count[1])
    ss_roi=(ox+803,oy+107,ox+837,oy+134)
    ss_label=hs.visible(s, 'escort_free_ss_label.bmp',(ox+650,oy+100,ox+837,oy+137),frame,.97)
    free_ss=read_ss_fraction(s,frame.crop((ox+810,oy+113,ox+833,oy+129))) if ss_label else None
    results = dict(remaining=remaining,free_refresh=free,free_ss=free_ss,origin=origin,text=data.get('text',''))
    if counters_only or remaining==0:
        return dict(results, offers=[], rows_complete=remaining==0)
    roi=(ox+125,oy+135,ox+810,oy+480)
    def scan(asset):
        return s.templates.find_all(frame, hs.ASSETS/asset, roi, .97)
    buttons, insured = scan('escort_dispatch.bmp'), scan('escort_insured_dispatch.bmp')
    currencies = (('coupon', 'escort_coupon_currency.bmp'), ('coin', 'escort_coin_currency.bmp'))
    icons = [(kind, asset, x, y) for kind, asset in currencies for _, x, y in scan(asset)]
    offers = []
    normal_buttons = dict.fromkeys((x, y) for _, x, y in buttons
                                   if not any(ix-2 <= x <= ix+88 and iy-2 <= y <= iy+30 for _, ix, iy in insured))
    for x, y in normal_buttons:
        for kind, asset, ix, iy in icons:
            if not 60 <= x-ix <= 180 or abs(iy-y) > 28:
                continue
            number = offer_reward_amount(s, frame, (ix+27, iy-5, x-8, iy+22))
            if number:
                width, height = _template_size((hs.ASSETS/asset).read_bytes())
                proof = pixel_proof(frame, (ix, iy, ix+width, iy+height))
                offer = dict(kind=kind, **number, x=x, y=y,
                             currency_proof=dict(**proof, kind='dispatch_currency_template', asset=asset))
                offer['proof'] = delivery_amount_proof(frame, tuple(offer['proof']['box']))
                if offer not in offers:
                    offers.append(offer)
    signature=hashlib.sha256(repr([(o['kind'],o['amount'],o['y']) for o in offers]).encode()).hexdigest()
    return dict(results, offers=offers, signature=signature,
                rows_complete=len({(o['x'],o['y']) for o in offers})==len(normal_buttons),
                counter_proof=dispatch_text_proof(frame,(ox+770,oy+79,ox+813,oy+105)),
                ss_proof=dispatch_text_proof(frame,ss_roi),
                refresh_proof=dispatch_text_proof(frame,(ox+670,oy+497,ox+790,oy+529)))


def daily_visible(s,frame):
    return (hs.visible(s, 'daily_practice_anchor.bmp',(951,119,1501,369),frame,.98)
        or hs.visible(s, 'daily_practice_title_core_20261029.bmp',(1100,150,1260,260),frame,.98)
        and (hs.visible(s, 'daily_practice_close.bmp',(1370,200,1460,280),frame,.98)
             or hs.visible(s, 'login_update_notice_close_core_current.bmp',(1370,200,1460,280),frame,.98)))


def _daily_rows(s, frame, roi):
    for name in ('escort_daily_label.bmp', 'escort_activity_label.bmp'):
        found, _, x, y = hs.locate_template(s, name, roi, frame, .95)
        if found:
            yield name, x, y


def daily_row_snapshot(s,frame):
    if not daily_visible(s,frame):return None
    matches = {(x,y) for _, x, y in _daily_rows(s, frame, DAILY_ROWS)}
    if len(matches) != 1:
        return None
    x, y = matches.pop()
    roi = x+300, y+8, min(1080, x+355), min(710, y+40)
    readings=[]
    for count in range(4):
        for stamp in ('20261029','20261109'):
            name=f'escort_daily_remaining_{count}of3_{stamp}.bmp'
            if not (hs.ASSETS/name).is_file():continue
            ok,_,nx,ny=hs.locate_template(s, name,roi,frame,.995)
            if ok:
                width,height=_template_size((hs.ASSETS/name).read_bytes())
                readings.append((count, pixel_proof(frame, (nx, ny, nx+width, ny+height))))
                break
    if len(readings)>1:raise hs.PendingError('押镖日常剩余次数模板冲突，未按零放行')
    if not readings:
        data=recognize(frame.crop(roi))
        value=compact(data.get('text') or ''.join(line.get('text','') for line in data.get('lines',[])))
        match=re.fullmatch(r'([0-3])/3',value)
        if match:
            readings.append((int(match[1]), pixel_proof(frame, roi)))
    remaining, proof = readings[0] if readings else (None, None)
    return dict(origin=(x, y), remaining=remaining, counter_proof=proof)


def _select_daily_row(r, *, count=False, reuse=False):
    s=r.scheduler
    tab='daily_limited_tab_current.bmp'
    anchor=['daily_practice_anchor.bmp']
    if not reuse and s.template(tab,(510,250,800,310))[0]:
        r.click(tab,(510,250,800,310),40,15,'escort_count_limited' if count else 'escort_limited_tab',anchor)
    prefix='escort_count_' if count else 'escort_'
    roi=DAILY_ROWS if count else (480,280,1500,850)
    for _ in range(15):
        frame=s.capture()
        for name, x, y in _daily_rows(s, frame, roi):
            if not reuse:
                r.click(name,(x-2,y-2,x+100,y+35),20,10,prefix+'select_row',anchor,threshold=.95)
            return True
        from hyol_daily_observation import scroll_once
        if not scroll_once(r,'down',frame,prefix+'scroll'):
            hs.require_observation(not count,'日常活动押镖行未确认，未读取其他活动次数')
            return False
    hs.require_observation(not count,'日常活动押镖行未确认')
    return False


def _close_daily(r, label='escort_count_close_daily'):
    r.click('daily_practice_close.bmp',(1370,200,1460,280),17,17,label,['daily_practice_anchor.bmp'])


def inspect_daily_remaining(r, *, leave_open=False):
    """Read this role's escort row three times; no Go or acceptance input."""
    s=r.scheduler;frame=s.capture()
    if not daily_visible(s,frame):
        if not s.main_ready(frame):raise hs.PendingError('日常次数读取前主界面未确认')
        r.click('daily_practice_toolbar.bmp',(651,69,851,169),20,20,'escort_count_open_daily',['anchor_top_menu.bmp'])
        r.wait('daily_practice_anchor.bmp',(951,119,1501,369))
    _select_daily_row(r,count=True)
    samples, remaining = [], None
    deadline = time.monotonic() + 12
    while len(samples) < 3:
        frame = s.capture()
        hs.require_observation(s.verify_identity(r.account, frame)[0] and s._generic_active_tab_x(frame) == r.account.tab_x,
                               '日常押镖次数复核时账号或标签变化')
        snapshot = daily_row_snapshot(s, frame)
        if snapshot is None or snapshot['remaining'] != remaining:
            samples.clear()
        if snapshot is None:
            if time.monotonic() >= deadline:
                proof = captain_proof(r, frame, 'escort_daily_row_pending', 'pending')
                raise hs.PendingError('日常押镖行或独立次数未确认；证据=' + proof)
        else:
            remaining = snapshot['remaining']
            samples.append(captain_proof(r, frame, f'escort_daily_remaining_{len(samples)+1}', 'observed'))
        if len(samples) < 3:
            s.wait_interruptible(.3)
            hs.pending_if(samples and time.monotonic() >= deadline, '日常押镖次数在12秒内未稳定三帧')
    if not leave_open:
        _close_daily(r)
    result=dict(remaining=remaining,samples=samples,source='daily_escort_row',observed_at=hs.now_iso(),
                selected_row=list(snapshot['origin']),counter_proof=snapshot.get('counter_proof'))
    s.event('escort_daily_remaining_observed',r.account,**result)
    return result


def _wait_layout(s, attempts, delay, missing):
    for _ in range(attempts):
        frame=s.capture()
        if layout(s,frame):return frame
        s.wait_interruptible(delay)
    raise hs.PendingError(missing)


def open_page(r, *, selected_daily=None):
    s=r.scheduler;frame=s.capture()
    hs.pending_if(hs.visible(s, 'escort_bonus_title_20261028.bmp',(800,460,1130,540),frame,.98), '原押镖额外奖励弹窗尚未处理，未打开其他入口')
    if layout(s,frame):return frame
    from hyol_navigation import organization_world_visible
    organization = organization_world_visible(s, frame)
    toolbar = 'daily_practice_toolbar.bmp', (651,69,851,169)
    if organization and not hs.visible(s, *toolbar, frame):
        name='escort_dispatcher_label_20261029.bmp'
        found,_,x,y=hs.locate_template(s, name,(400,220,1500,700),frame,.98)
        if not found:raise hs.PendingError('组织地图押镖委托人尚未核实，未点击其他NPC')
        r.click(name,(x-2,y-2,x+76,y+23),34,60,'escort_open_current_dispatcher',
            [name],threshold=.98,anchor_threshold=.98,
            frame_predicate=lambda fresh:organization_world_visible(s,fresh))
        return _wait_layout(s,30,.3,'原组织押镖NPC已点击，任务页尚未确认，未重复点击或接取')
    daily = hs.visible(s, 'daily_practice_anchor.bmp', (951,119,1501,369), frame)
    hs.require_observation(daily or organization or s.main_ready(frame), '押镖入口前页面未确认；原战斗和结算保留')
    if not daily:
        if not organization and not hs.visible(s, *toolbar, frame):
            return open_organization(r)
        r.click(*toolbar, 20, 20, 'escort_open_daily', ['anchor_top_menu.bmp'])
        r.wait('daily_practice_anchor.bmp', (951,119,1501,369))
    reuse_daily=False
    if selected_daily is not None:
        current=daily_row_snapshot(s,s.capture())
        reuse_daily=(current is not None and list(current['origin'])==selected_daily.get('selected_row')
                     and current['remaining']==selected_daily.get('remaining')
                     and (not selected_daily.get('counter_proof')
                          or fresh_proof(s.capture(),selected_daily['counter_proof'])))
        hs.require_observation(reuse_daily, '已核实的押镖日常行发生变化，未重复导航或前往')
    if _select_daily_row(r,reuse=reuse_daily):
        # Go or Participate must be observed again on the selected row's detail.
        fresh=s.capture()
        for button in ('escort_go_button.bmp','daily_participate.bmp'):
            ok,_,bx,by=hs.locate_template(s, button,(600,300,1500,900),fresh,.95)
            if ok:
                r.click(button,(bx-2,by-2,bx+150,by+55),20,12,'escort_go',['daily_practice_anchor.bmp'],threshold=.95)
                return _wait_layout(s,40,.5,'押镖前往已发送，等待任务页；不重复前往')
        raise hs.PendingError('押镖入口已选中，前往按钮未核实')
    _close_daily(r, 'escort_daily_close')
    if not s.wait_until_main(8):raise hs.PendingError('日常窗口关闭后尚未核实主界面，未尝试另一入口')
    return open_organization(r)


def open_organization(r):
    s=r.scheduler;frame=s.capture()
    if not s.main_ready(frame):raise hs.PendingError('组织押镖入口前未确认主界面')
    found,_,x,y=hs.locate_template(s, 'escort_org_entry.bmp', hs.VIEW, frame, .95)
    if not found:raise hs.PendingError('组织入口未确认；未点击其他功能')
    r.click('escort_org_entry.bmp',(x-2,y-2,x+73,y+74),35,35,'escort_open_organization',
            ['escort_org_entry.bmp'],threshold=.95,anchor_threshold=.95)
    for _ in range(30):
        frame=s.capture()
        found,_,x,y=hs.locate_template(s, 'escort_activity_label.bmp', hs.VIEW, frame, .95)
        if found:
            roi=(x+240,y-8,min(1919,x+330),min(1031,y+45))
            if hs.visible(s, 'escort_go_button.bmp',roi,frame,.95):
                r.click('escort_go_button.bmp',roi,22,13,'escort_organization_go',
                        ['escort_activity_label.bmp','escort_go_button.bmp'],threshold=.95,anchor_threshold=.95)
                return _wait_layout(s,40,.5,'组织押镖前往已发送，任务页尚未确认，不重复发送')
        s.wait_interruptible(.25)
    raise hs.PendingError('组织窗口押镖劫掠及前往按钮未同时确认')


class Driver:
    def __init__(self,r,*,single_kind=None,remaining_only=None,prior_settled=False):
        if single_kind not in (None,'coupon','coin'):
            raise ValueError('单次验收须指定点券或铜币')
        if remaining_only is not None and (single_kind is not None or type(remaining_only) is not int
                                           or remaining_only not in (1,2)):
            raise ValueError('续做剩余次数必须为1或2，且不能混用单次验收')
        hs.pending_if(remaining_only is not None and prior_settled is not True, '此前押送是否已经交付未确认，不能开始剩余次数')
        self.single_kind, self.remaining_only = single_kind, remaining_only
        self.targets=(single_kind,) if single_kind else ('coupon',)*remaining_only if remaining_only else TARGETS
        self.prefix='escort_remaining_once' if single_kind else 'escort_remaining' if remaining_only else 'escort'
        self.r=r;self.s=r.scheduler;self.rec=r.record(self.prefix)
        self.identity_key,self.activity_path = activity_identity(self.s,r.account)
        if self.activity_path is not None:
            self._load_receipt()
        legs = self.rec.setdefault('legs', [])
        refreshes = self.rec.setdefault('refreshes', 0)
        intents = [self.rec[k] for k in ('active', 'refresh_pending') if self.rec.get(k) is not None]
        hs.require_observation(isinstance(legs, list) and all(isinstance(leg, dict) for leg in legs)
                               and type(refreshes) is int and 0 <= refreshes <= 12 and len(intents) <= 1
                               and all(isinstance(row, dict) and isinstance(row.get('action'), str) and row['action'] for row in intents),
                               '押镖次数或待决记录异常，保留原凭据')

    def _load_receipt(self):
        main = self.activity_path
        sample, partial = (main.with_name(main.stem + suffix + '.json') for suffix in ('_remaining_once', '_remaining'))
        day = self.s.state.day

        def active(row):
            return row.get('active') is not None or row.get('refresh_pending') is not None

        if self.single_kind:
            hs.pending_if(active(hs.read_record(main)) or active(hs.read_record(partial)), '原押镖仍有未决动作，不能另开单次验收')
            self.activity_path = sample
        elif self.remaining_only:
            hs.pending_if(any(active(row) or row.get('legs') for row in (hs.read_record(main), hs.read_record(sample))),
                          '原押镖已有活动或次数凭据，不能另建剩余次数续做')
            self.activity_path = partial
        else:
            hs.pending_if(active(hs.read_record(sample)), '单次验收仍有未决押送，不能另开三次押镖')
            previous = hs.read_record(partial)
            hs.pending_if(active(previous) or previous.get('legs') or previous.get('baseline_remaining') is not None,
                          '本日已有剩余次数续做凭据，不能另开三次押镖')
        if self.activity_path.is_file():
            saved = hs.read_record(self.activity_path)
            hs.pending_if(saved.get('identity_key') != self.identity_key or saved.get('execution_day') != day
                          or saved.get('targets') != list(self.targets), '押镖当日凭据身份或目标冲突，禁止重开')
            baseline = saved.get('baseline_remaining')
            hs.pending_if(self.remaining_only and baseline is not None and not _count(baseline, self.remaining_only),
                          '剩余押镖原始次数不一致，不能重新设定')
            if active(saved) or saved.get('legs') or baseline is not None or saved.get('refreshes'):
                hs.pending_if(self.rec.get('active') and self.rec.get('refresh_pending'), '押镖本轮待决动作冲突')
                for key in ('active', 'refresh_pending'):
                    old = self.rec.get(key)
                    if old and old != saved.get(key):
                        hs.require_observation(self._finished_before_interruption(key, old, saved), '押镖本轮与当日凭据冲突，禁止覆盖')
                        self.rec.pop(key)
                self.rec.update(saved)
                if not (self.remaining_only and remaining_verified(saved, self.remaining_only)):
                    self.rec.update(status='pending', home_returned=False, task_completed=False)
        self.rec.update(account=self.r.account.name, identity_key=self.identity_key, execution_day=day, targets=list(self.targets))

    def _finished_before_interruption(self, key, old, saved):
        """Activity was saved first. Never clear stale task intent without the original commit."""
        if (not isinstance(old, dict) or saved.get(key) or not isinstance(old.get('action'), str)
                or any(self.rec.get(k) != saved.get(k) for k in ('identity_key', 'execution_day', 'targets'))):
            return False
        _, actions = _original_journal(self.s, old, saved['execution_day'])
        receipt = actions and actions.get(old['action'])
        if not isinstance(receipt, dict) or receipt.get('status') != 'done':
            return False
        if key == 'refresh_pending':
            panel = saved.get('last_panel')
            return (receipt.get('detail') == REFRESH_DETAIL and type(old.get('before')) is int and 1 <= old['before'] <= 12
                    and _count(saved.get('refreshes'), self.rec.get('refreshes')) and saved.get('last_panel_evidence')
                    and isinstance(panel, dict) and _count(panel.get('free_refresh'), old['before'] - 1))
        legs = saved.get('legs')
        if not isinstance(legs, list) or not legs or legs[:-1] != self.rec.get('legs'):
            return False
        leg = legs[-1]
        return (type(old.get('before_remaining')) is int and 1 <= old['before_remaining'] <= 3
                and _completed_leg(leg, old['before_remaining'] - 1)
                and all(old.get(k) == leg.get(k) for k in ('action', 'kind', 'leg', 'before_evidence',
                                                        'source_account', 'source_alias', 'state_directory'))
                and receipt.get('detail') == COMPLETION_DETAIL + leg['completion_evidence'])

    def complete(self):
        if self.single_kind:
            return _settled(self.rec) and self.valid_legs()
        return remaining_verified(self.rec, self.remaining_only) if self.remaining_only else verified(self.rec)

    def valid_legs(self):
        if self.remaining_only:
            return remaining_legs_verified(self.rec, self.remaining_only)
        return _legs_match(self.rec.get('legs'), self.targets, fixed=not self.single_kind)

    def save(self):
        if self.activity_path is not None:hs.atomic_json(self.activity_path,self.rec)
        self.r.save()

    def read_panel(self, frame):
        self.s.check_stop()
        self.s.event('escort_progress', self.r.account, task='escort', phase='panel_read',
                     detail='正在核对剩余次数、免费SS次数和押镖奖励')
        started = time.monotonic()
        snapshot = panel(self.s, frame)
        self.s.check_stop()
        missing=[label for key,label in (('remaining','剩余次数'),('free_ss','免费SS次数'),('free_refresh','免费刷新次数'))
                 if snapshot.get(key) is None]
        self.s.event('escort_progress', self.r.account, task='escort', phase='panel_ready',
                     seconds=round(time.monotonic()-started, 3),
                     detail=('押镖面板已读取，'+ '、'.join(missing)+'尚未核实，未接取'
                             if missing else '押镖面板已读清，准备按当前奖励核验下一步'))
        return snapshot

    def require_live_deadline(self, active):
        remaining = seconds_remaining(active)
        active.update(deadline_at=deadline_at(active), deadline_checked_at=time.time(),
                      seconds_remaining=max(0, round(remaining, 1)))
        if remaining <= 0:
            checkpoint(self, active, deadline_status='exceeded_pending')
            raise EscortDeadlineExceeded('原押镖已到30分钟本地截止时间；不再发送出发或交付，不重接，实际结果保留待核实')
        if remaining <= DEADLINE_WARNING_SECONDS and not active.get('deadline_warning_sent'):
            active['deadline_warning_sent'] = True
            self.s.event('escort_deadline_warning', self.r.account, task='escort',
                         seconds_remaining=round(remaining), deadline_at=active['deadline_at'],
                         detail='原镖不足5分钟，优先检查终点交付，暂停接取新镖')
        self.save()
        return remaining

    def _origin(self, step=None):
        state, name = self.s.state, self.r.account.name
        prefix = (step or 'source') + '_'
        fields = {prefix + 'account': name}
        alias = getattr(state, 'aliases', {}).get(name)
        if alias and alias != name:
            fields[prefix + 'alias'] = alias
        if isinstance(getattr(state, 'directory', None), Path):
            fields[(prefix if step else '') + 'state_directory'] = str(state.directory)
        return fields

    def commit_original(self, active, *, step=None, detail=None):
        s=self.s;original=s.state
        key = step + '_' if step else ''
        prefix = key or 'source_'
        action = active['bonus_confirm_action' if step == 'bonus' else key+'action']
        source_account = active[prefix+'account'] if step else active.get('source_account', self.r.account.name)
        source = active.get(key+'state_directory')
        alias = active.get(prefix + 'alias')
        day = active.get('execution_day', self.rec.get('execution_day', original.day))
        hs.require_observation(day == original.day, '押镖原凭据与本轮执行日不一致')
        if source and Path(source) != original.directory:
            directory = Path(source).resolve()
            hs.require_observation(directory.is_relative_to(s.identity_directory.resolve()), '押镖原凭据目录不属于本机身份目录')
            owner = alias or source_account
            _, actions = _journal(directory, day, owner)
            hs.require_observation(actions is not None, '押镖原动作账本的账号或日期未确认，未补记完成')
            s.state = hs.StateStore([source_account], directory=directory, aliases={source_account: owner},
                                    execution_day=day, restore_history=False)
        elif alias is not None:
            owner = getattr(original, 'aliases', {}).get(source_account, source_account)
            hs.require_observation(owner == alias, '押镖原动作账号映射已变化，未补记完成')
        try:
            if detail is None:
                detail = COMPLETION_DETAIL + active['completion_evidence']
            status=s.state.action_status(source_account,action)
            if status=='done' and s.state.action_record(source_account,action).get('detail')==detail:
                return
            hs.require_observation(status=='pending', '押镖原开始凭据未确认，不能补记完成')
            source=hs.Account(self.r.account.index,source_account,self.r.account.tab_x)
            s.commit_action(source,action,detail)
        finally:s.state=original

    def _send_step(self, active, step, label, asset, roi, offset, anchors, guard):
        departing = step == 'departure'
        phase, result = ('depart_pending','departed') if departing else ('delivery_pending','delivery_sent')
        checkpoint(self, active, phase=phase, **{step+'_action':label}, **self._origin(step))
        self.r.click(asset,roi(),*offset,label,anchors,irreversible=True,threshold=.97,anchor_threshold=.97,
                     frame_predicate=guard)
        checkpoint(self, active, phase=result, **{step+'_sent':True, step+'_sent_at':time.time()})
        self.s.event('escort_'+result, self.r.account, kind=active['kind'], leg=active['leg'],
                     **({'operation':label} if departing else {}))
        return False

    def reconcile_unsent(self, active, frame):
        """A prepared intent can be cancelled before the write-ahead click.

        Require the actual original ledger plus two unchanged task counters;
        a pending/done/missing original ledger never authorizes another click.
        """
        _, actions = _original_journal(self.s, active, self.rec.get('execution_day'))
        if actions is None or active['action'] in actions:
            return False
        if type(active.get('before_remaining')) is not int or layout(self.s, frame) is None:
            return False
        for frame in observation_frames(self.s, 2, .3, first=frame):
            if not _count(panel(self.s, frame, counters_only=True)['remaining'], active['before_remaining']):
                return False
        # click_point persists the action BEFORE any mouse-down. Its absence
        # in an existing original ledger proves this prepared intent was unsent.
        proof = captain_proof(self.r, frame, 'escort_cancelled_before_input')
        self.rec.setdefault('unsent_attempts', []).append(
            {**self.rec.pop('active'), 'status': 'not_sent', 'evidence': proof})
        self.save()
        self.s.event('escort_unsent_intent_verified', self.r.account,
                     evidence=proof, detail='原动作账本无发送凭据且两帧次数未变；保留取消记录，未计押镖完成')
        return True

    def tick(self):
        s,r,rec=self.s,self.r,self.rec
        s.check_stop()
        if self.complete():return True
        active=rec.get('active')
        if getattr(s, 'current_account_only', None) == r.account.name:
            frame = s.capture()
            frame,selected,identity_ok,scores=current_identity_frame(s,r.account,frame,active)
            if not selected or not identity_ok:
                context = getattr(s, 'run_context', None)
                if (selected and active and active.get('departure_sent')
                        and isinstance(getattr(context, 'binding', None), dict)
                        and context.hidden_identity_observation(s, r.account, frame)
                        and context.loading_scene_visible(s, frame)):
                    evidence = captain_proof(r, frame, 'escort_map_loading', 'observed')
                    s.event('escort_transition_wait', r.account, evidence=evidence,
                            content_authorized=False, detail='原押送切图加载中，仅观察；身份恢复后再核验交付')
                    return False
                evidence = captain_proof(r, frame, 'escort_identity_changed', 'pending')
                s.event('escort_identity_pending', r.account, evidence=evidence, scores=scores,
                        selected_tab=selected, content_authorized=False)
                raise hs.PendingError('当前押镖账号身份或标签变化，保留原押送')
        else:
            context=getattr(s,'run_context',None)
            if active and isinstance(getattr(context,'binding',None),dict):
                # An owned running escort changes maps and temporarily hides
                # the role strip. Observe its bound tab without authorizing
                # content; every click still uses the fresh identity guard.
                frame=context.select(s,r.account,allow_hidden=True,allow_transition=True)
            else:
                frame=s.switch_account(r.account)
        if active:
            if self.reconcile_unsent(active, frame):
                return False  # Re-enter the remaining-count policy before any new dispatch.
            bonus=hs.visible(s, 'escort_bonus_title_20261028.bmp',(800,460,1130,540),frame,.98)
            if bonus:
                hs.require_observation(active.get('delivery_sent') is True and active.get('delivery_action')
                    and Path(active.get('delivery_before_evidence','')).is_file(), '额外奖励弹窗缺少原交付凭据，未确认或推断完成')
                hs.require_observation(not active.get('bonus_confirm_action'), '原额外奖励确认已请求，不重复确认')
                label=active['delivery_action']+'_bonus_confirm'
                checkpoint(self, active, bonus_confirm_action=label, **self._origin('bonus'))
                r.click('escort_bonus_confirm_20261028.bmp',(880,565,1040,650),50,16,label,
                    ['escort_bonus_title_20261028.bmp','escort_bonus_confirm_20261028.bmp'],
                    irreversible=True,threshold=.98,anchor_threshold=.98)
                return False
            if active.get('bonus_confirm_action') and not active.get('bonus_confirmed'):
                for current in observation_frames(s, 3, .2):
                    if (not s.verify_identity(r.account,current)[0]
                            or s._generic_active_tab_x(current)!=r.account.tab_x
                            or hs.visible(s, 'escort_bonus_title_20261028.bmp',(800,460,1130,540),current,.98)):
                        raise hs.PendingError('原额外奖励确认后未连续核实账号和弹窗消失')
                proof=captain_proof(r, current, 'escort_bonus_closed')
                self.commit_original(active, step='bonus',
                    detail='原交付后的额外奖励弹窗已连续三帧关闭；未据此核实押镖次数或记任务完成：'+proof)
                checkpoint(self, active, bonus_confirmed=True, bonus_evidence=proof)
            if hs.visible(s, 'daily_practice_anchor.bmp',(951,119,1501,369),frame):
                from hyol_navigation import preparation_blocked
                if preparation_blocked(s,frame) or active.get('daily_panel_close_requested'):
                    raise hs.PendingError('原押镖被日常面板遮挡，关闭状态待确认，不重复关闭或接取')
                checkpoint(self, active, daily_panel_close_requested=True)
                r.click('daily_practice_close.bmp',(1370,200,1460,280),17,17,
                    active['action']+'_close_obstructing_daily',['daily_practice_anchor.bmp','daily_practice_close.bmp'],
                    frame_predicate=lambda fresh:not preparation_blocked(s,fresh))
                return False
            if hs.visible(s, 'escort_support_title.bmp',hs.VIEW,frame,.97):
                label=active['action']+'_depart'
                prior_intent = active.get('departure_action') or active.get('phase') == 'depart_pending'
                if (active.get('departure_sent') or active.get('delivery_action') or active.get('delivery_sent')
                        or active.get('phase') in ('departed','delivery_pending','delivery_sent')
                        or prior_intent and not unsent_departure(s,r.account,active,label)):
                    raise hs.PendingError('原出发已发送但申请支援页仍在，保留原押送，不重复出发')
                found,_,x,y=hs.locate_template(s, 'escort_depart.bmp', hs.VIEW, frame, .97)
                hs.require_observation(found, '押镖申请支援页已确认，出发按钮未核实')
                self.require_live_deadline(active)
                if prior_intent:
                    proof=captain_proof(r, frame, 'escort_departure_not_sent')
                    active.update(departure_unsent_verified=True,departure_unsent_evidence=proof)
                    s.event('escort_departure_unsent_verified',r.account,evidence=proof,
                        detail='原接镖凭据存在、原出发动作账本无发送记录；仅首次发送原出发，不重新接镖')
                return self._send_step(active, 'departure', label, 'escort_depart.bmp',
                    lambda: (x-2,y-2,x+95,y+35), (45,15), ['escort_support_title.bmp','escort_depart.bmp'],
                    lambda fresh: seconds_remaining(active)>0)
            delivery=delivery_layout(s,frame)
            if delivery:
                hs.require_observation(active.get('departure_sent') is True, '押镖交付页缺少原出发凭据，保留原任务')
                label=active['action']+'_delivery'
                hs.pending_if(active.get('delivery_sent') or active.get('phase') == 'delivery_sent'
                              or (active.get('delivery_action') or active.get('phase') == 'delivery_pending')
                              and not unsent_delivery(s, r.account, active, label),
                              '原交付已发送且任务页仍在，不重复领取')
                currency=delivery_reward_currency(s,frame,delivery)
                hs.require_observation(currency and currency['kind'] == active.get('kind'),
                                       '终点奖励实际币种未确认或与原选定币种不一致，未点击交付')
                active['delivery_currency_proof']=currency
                number=delivery_reward_amount(s,frame,delivery,currency=currency)
                if number is None or number['amount']<=0:
                    unreadable = captain_proof(r, frame, 'escort_delivery_amount_unreadable', 'pending')
                    checkpoint(self, active, delivery_unreadable_evidence=unreadable)
                    raise hs.PendingError('终点押镖奖励数字未确认，未点击完成任务')
                if number['amount']!=active['amount']:
                    # Robbery can reduce the delivered reward, and the offer
                    # OCR can be wrong. Keep both reads; the original role,
                    # departure and actual currency authorize this settlement.
                    active['reward_difference']=dict(selected=active['amount'],
                        delivered=number['amount'],reason='actual_terminal_reward_differs')
                active['delivery_amount_proof']=number
                click_proof=number['proof']
                remaining=seconds_remaining(active)
                active.update(deadline_at=deadline_at(active),
                    delivery_seconds_remaining=remaining,
                    delivery_deadline_status='within_deadline' if remaining>0 else 'late_server_completion_visible')
                before=captain_proof(r, frame, 'escort_delivery_before', 'before')
                active.setdefault('delivery_before_evidence',before)
                active['delivery_latest_before_evidence']=before
                def same_delivery(fresh):
                    current = delivery_layout(s,fresh)
                    return (current is not None and (current['x'],current['y'])==(delivery['x'],delivery['y'])
                            and fresh_proof(fresh,click_proof) and fresh_proof(fresh,currency['proof']))
                return self._send_step(active, 'delivery', label, 'escort_complete_task.bmp',
                    lambda: delivery_button_roi(delivery), (35,8),
                    ['escort_delivery_title.bmp','escort_delivery_task.bmp','escort_delivery_reward.bmp'], same_delivery)
            # Every committed step refers to the original image. Replacing
            # it after a restart would orphan the first commit's receipt.
            observed = active.get('completion_observed') is True
            if observed:
                hs.require_observation(_samples([active.get('completion_evidence')], 1), '押镖完成凭据缺失，保留原场')
            else:
                data=recognize(frame)
                if active.get('running_observed') is not True and re.search(
                        r'(?:押镖|押送|护送)(?:任务)?(?:进行)?中', compact(data.get('text'))):
                    checkpoint(self, active, running_observed=True)
                if observed := completion_text(data):
                    checkpoint(self, active, completion_observed=True, completion_evidence=captain_proof(r, frame, 'escort_completed'))
            if not observed and active.get('delivery_sent') is not True:
                remaining=self.require_live_deadline(active)
                s.event('escort_waiting',r.account,kind=active['kind'],leg=active['leg'],
                        seconds_remaining=round(remaining),deadline_at=active['deadline_at'],
                        detail='等待原押镖完成；接取后30分钟内须交付，经过时间不作为完成证据')
                return False
            expected = active['before_remaining'] - 1
            first = panel(s, open_page(r), counters_only=True)
            hs.require_observation(_count(first['remaining'], expected), '押镖完成提示与剩余次数未同时核实，保留原场')
            second = panel(s, s.capture(), counters_only=True)
            hs.require_observation(_count(second['remaining'], expected), '押镖完成次数复查变化，保留原场')
            if not observed:
                checkpoint(self, active, completion_observed=True,
                           completion_evidence=captain_proof(r, s.capture(), 'escort_delivered_counter'))
            active.update(free_ss_after=second.get('free_ss'),free_refresh_after=second.get('free_refresh'))
            self.commit_original(active)
            for step in ('departure','delivery'):
                if active.get(step+'_action'):
                    self.commit_original(active, step=step)
            active.update(status='done',finished_at=hs.now_iso(),remaining=expected)
            rec['legs'].append(rec.pop('active'));self.save()
            s.event('escort_leg_complete',r.account,kind=active['kind'],leg=active['leg'],evidence=active['completion_evidence'])
            return False
        if len(rec['legs'])==len(self.targets):
            hs.require_observation(self.valid_legs(), '三次押镖及SS改铜币的凭据不完整')
            if origin := layout(s, s.capture()):
                ox,oy=origin
                r.click('escort_close.bmp',(ox+827,oy+52,ox+884,oy+108),17,17,'escort_close',['escort_page_title.bmp'],threshold=.97)
            self._return_home()
            rec.update(status='done',task_completed=True,home_returned=True,completed=len(self.targets),
                       coupon_completed=sum(leg['kind']=='coupon' for leg in rec['legs']),
                       coin_completed=sum(leg['kind']=='coin' for leg in rec['legs']),
                       last_error='',finished_at=hs.now_iso())
            if self.remaining_only:
                rec.update(scope='remaining_only',prior_consumed_unverified=3-self.remaining_only,
                           remaining_after=0)
            self.save();return True
        if not opened():
            raise EscortNotOpen('押镖未开放（11:00–14:00、18:00–21:00），本轮保留待处理')
        frame=open_page(r);snapshot=self.read_panel(frame)
        return self.tick_panel(frame,snapshot)

    def _return_home(self):
        from hyol_navigation import return_to_leaf
        result = return_to_leaf(self.s, self.r.account, allow_pending_navigation=True)
        hs.require_observation(result is True, '押镖结束后回村仍待确认，未记任务完成')

    def _recheck_remaining(self, frame, expected):
        """Keep both frames and the original receipt labels for both policies."""
        s,account=self.s,self.r.account
        prefix='escort_remaining_baseline_' if expected else 'escort_remaining_zero_'
        first = captain_proof(self.r, frame, prefix+'1')
        s.wait_interruptible(.3)
        fresh=s.capture()
        hs.require_observation(s._generic_active_tab_x(fresh)==account.tab_x and s.verify_identity(account,fresh)[0],
                               '复核剩余押镖次数时账号或标签变化' if expected else '剩余次数复核时账号或标签变化')
        second=panel(s, fresh, counters_only=not expected)
        hs.require_observation(_count(second.get('remaining'), expected),
                               '剩余押镖次数两帧不一致，未开始押送' if expected else '剩余次数两帧不一致，未记完成')
        return fresh, second, [first, captain_proof(self.r, fresh, prefix+'2')]

    def tick_panel(self, frame, snapshot):
        """Use only this tick's panel; the input guard rechecks fresh pixels."""
        s,r,rec=self.s,self.r,self.rec
        if self.remaining_only and rec.get('baseline_remaining') is None:
            hs.require_observation(_count(snapshot.get('remaining'), self.remaining_only), '本轮剩余押镖次数与指定范围不一致')
            frame,snapshot,samples=self._recheck_remaining(frame,self.remaining_only)
            checkpoint(self, rec, baseline_remaining=self.remaining_only, baseline_evidence=samples,
                       prior_consumed_unverified=3-self.remaining_only, prior_settled_confirmed=True, scope='remaining_only')
        checkpoint(self, rec, last_panel=snapshot, last_panel_evidence=captain_proof(r, frame, 'escort_panel', 'observed'))
        remaining = len(self.targets) - len(rec['legs'])
        actual = snapshot['remaining']
        hs.require_observation(type(actual) is int and 1 <= remaining <= actual <= 3
            and (not (self.remaining_only or self.single_kind) or actual == remaining),
            '押镖剩余次数不足或无法确认，保留已完成次数，不补发')
        pending=rec.get('refresh_pending')
        if pending:
            hs.require_observation(type(pending.get('before')) is int and 1 <= pending['before'] <= 12
                                   and _count(snapshot.get('free_refresh'), pending['before'] - 1),
                                   '免费刷新已发送，剩余免费次数未确认变化，不重复刷新')
            self.commit_original(pending, detail=REFRESH_DETAIL)
            rec.pop('refresh_pending');self.save()
        hs.require_observation(_unique_offers(snapshot['offers']), '同一押镖按钮对应多个奖励，未刷新或派发')
        requested=self.targets[len(rec['legs'])]
        kind,fallback=reward_kind(snapshot,requested)
        hs.pending_if(kind == 'coin' and snapshot.get('rows_complete') is not True, '铜币任务金额未全部读清，不能确定当前最高奖励')
        choice, offer = choose_offer(snapshot['offers'], kind, snapshot['free_refresh'],
                                     prefer_existing=getattr(self, 'prefer_existing_offers', False))
        hs.require_observation(choice!='pending', '当前押镖奖励或免费刷新未核实')
        if choice=='refresh':
            if (type(rec['refreshes']) is not int or not 0 <= rec['refreshes'] < 12
                    or type(snapshot['free_refresh']) is not int or not 1 <= snapshot['free_refresh'] <= 12):
                raise hs.PendingError('免费刷新上限或次数未核实，不点击付费刷新')
            action=f'{self.prefix}_free_refresh_{rec["refreshes"]+1}'
            hs.require_observation(s.state.action_status(r.account.name, action) == 'new', '原免费刷新动作尚未核实，不重复刷新')
            intent = dict(before=snapshot['free_refresh'], action=action, execution_day=s.state.day, **self._origin())
            checkpoint(self, rec, refresh_pending=intent, refreshes=rec['refreshes']+1)
            ox,oy=snapshot['origin']
            r.click('escort_free_refresh.bmp',(ox+650,oy+488,ox+800,oy+545),35,12,action,
                    ['escort_page_title.bmp','escort_free_refresh.bmp'],irreversible=True,threshold=.97,anchor_threshold=.97,
                    frame_predicate=lambda fresh: opened() and fresh_proof(fresh,snapshot.get('refresh_proof')))
            return False
        index=len(rec['legs'])+1;action=f'{self.prefix}_{kind}_{index}_start'
        hs.require_observation(s.state.action_status(r.account.name,action)=='new', '原押镖开始凭据未决，禁止重新押送')
        rec['active']=dict(kind=kind,leg=index,amount=offer['amount'],action=action,
                           base_amount=offer.get('base_amount',offer['amount']),
                           reward_multiplier=offer.get('reward_multiplier',1),
                           amount_readings=offer.get('amount_readings'),
                           requested_kind=requested,fallback_reason=fallback,
                           free_ss_before=snapshot.get('free_ss'),
                           free_refresh_before=snapshot.get('free_refresh'),
                           currency_proof=offer.get('currency_proof'),
                           coupon_offers_before=sum(o['kind']=='coupon' for o in snapshot['offers']),
                           rows_complete_before=snapshot.get('rows_complete'),
                           **self._origin(),
                           before_remaining=snapshot['remaining'],started_at=time.time(),status='pending',
                           before_evidence=captain_proof(r, frame, 'escort_before_dispatch', 'before'))
        checkpoint(self, rec['active'], deadline_at=deadline_at(rec['active']), deadline_policy='acceptance_30_minutes')
        def same_offer(fresh):
            return (opened() and layout(s,fresh)==snapshot['origin']
                    and seconds_remaining(rec['active'])>0
                    and fresh_proof(fresh,snapshot.get('counter_proof'))
                    and (requested!='coupon' or fresh_proof(fresh,snapshot.get('ss_proof')))
                    and (fallback != 'ss_free_refresh_exhausted' or fresh_proof(fresh, snapshot.get('refresh_proof')))
                    and fresh_proof(fresh,offer.get('currency_proof'),s)
                    and fresh_proof(fresh,offer.get('proof')))
        x,y=offer['x'],offer['y']
        s.event('escort_progress',r.account,task='escort',phase='dispatch',
                detail=f'奖励及免费次数已核实，接取第{index}趟'+('点券' if kind=='coupon' else '铜币'))
        r.click('escort_dispatch.bmp',(x-2,y-2,x+40,y+25),14,8,action,
                ['escort_page_title.bmp','escort_dispatch.bmp'],irreversible=True,threshold=.97,anchor_threshold=.97,
                frame_predicate=same_offer)
        s.event('escort_started',r.account,kind=kind,leg=index,reward=offer['amount'],operation=action)
        return False


class RemainingPriorityDriver(Driver):
    """Read actual remaining attempts; prefer SS coupons, then complete coins."""
    def __init__(self,r):
        super().__init__(r)
        self.prefer_existing_offers=True
        self.rec.setdefault('policy_leg_start',len(self.rec.get('legs',())))
        self.rec.setdefault('original_targets',list(self.rec.get('targets',TARGETS)))
        self.rec['completion_policy']='coupon_priority_remaining'
        self.rec['daily_counter_required']=True
        if self.rec.get('policy_baseline_remaining') is None and self.rec.get('active'):
            self.rec['policy_baseline_remaining']=self.rec['active'].get('before_remaining')
        self.save()

    def finish_zero(self,samples,free_ss=None):
        outcome = dict(status='done', task_completed=True, home_returned=True, actual_remaining_complete=True,
                       free_ss_remaining_after=free_ss, remaining_after=0, remaining_zero_samples=samples,
                       completed=len(self.rec['legs']), last_error='', finished_at=hs.now_iso())
        if not priority_remaining_verified(dict(self.rec, **outcome)):
            outcome.update(status='pending', task_completed=False, policy_status='failed',
                           last_error='实际次数为0，但原优先级、交付或日常零次数凭据不足；保留原结果')
        checkpoint(self, self.rec, **outcome)
        hs.pending_if(outcome['status'] != 'done', outcome['last_error'])
        self.s.event('escort_remaining_priority_complete',self.r.account,free_ss=free_ss,daily_remaining=0,
            detail='按真实次数归零；日常押镖行及原交付凭据已核对')
        return True

    def tick(self):
        if self.complete():return True
        if self.rec.get('active'):
            return super().tick()
        r,s=self.r,self.s
        if getattr(s,'current_account_only',None)==r.account.name:
            frame=s.capture()
            hs.require_observation(s._generic_active_tab_x(frame)==r.account.tab_x and s.verify_identity(r.account,frame)[0],
                                   '读取剩余押镖次数前账号或标签未确认')
        else:
            s.switch_account(r.account)
        daily=None
        if self.rec.get('daily_counter_required') and layout(s,s.capture()) is None:
            daily=inspect_daily_remaining(r,leave_open=True)
            checkpoint(self, self.rec, last_daily_remaining=daily)
            if _count(daily['remaining'], 0):
                if self.rec.get('refresh_pending'):raise hs.PendingError('日常为0但原免费刷新未决，保留原凭据')
                if self.rec.get('policy_baseline_remaining') is None:self.rec['policy_baseline_remaining']=0
                start=self.rec.get('policy_leg_start');baseline=self.rec.get('policy_baseline_remaining')
                done=len(self.rec.get('legs',()))-start if type(start) is int else -1
                if type(baseline) is int and 0<=done<baseline:
                    # The user/server consumed attempts between runs. This
                    # finishes only the current empty scope, never old legs.
                    self.rec.setdefault('previous_unverified_scopes',[]).append(dict(
                        policy_leg_start=start,policy_baseline_remaining=baseline,
                        scripted_legs=done,externally_consumed_unverified=baseline-done,
                        counted_as_script_completion=False,samples=daily['samples'],observed_at=hs.now_iso()))
                    self.rec.update(policy_leg_start=len(self.rec.get('legs',())),policy_baseline_remaining=0,
                        previous_outcome_pending=True,observed_remaining_scope_only=True)
                self.rec.update(daily_remaining_after=0, daily_remaining_zero_samples=daily['samples'])
                _close_daily(r)
                self._return_home()
                return self.finish_zero([daily['samples'][0],daily['samples'][-1]])
        if not opened() and layout(s,s.capture()) is None:
            raise EscortNotOpen('押镖未开放，剩余任务保留待处理')
        frame=open_page(r,selected_daily=daily) if daily is not None else open_page(r)
        snapshot=self.read_panel(frame)
        if not opened() and snapshot.get('remaining')!=0:
            raise EscortNotOpen('押镖未开放，未接新任务；原次数保留')
        hs.require_observation(type(snapshot.get('remaining')) is int and 0 <= snapshot['remaining'] <= 3,
                               '当前真实剩余次数未确认，未派发任务')
        if self.rec.get('policy_baseline_remaining') is None:
            checkpoint(self, self.rec, policy_baseline_remaining=snapshot['remaining'])
        if snapshot['remaining']==0:
            hs.require_observation(not self.rec.get('refresh_pending'), '次数已用尽，但原免费刷新结果仍未核实；保留原凭据')
            _,second,samples=self._recheck_remaining(frame,0)
            ox,oy=second['origin']
            r.click('escort_close.bmp',(ox+827,oy+52,ox+884,oy+108),17,17,'escort_remaining_close',
                    ['escort_page_title.bmp','escort_close.bmp'],threshold=.97,anchor_threshold=.97)
            self._return_home()
            if self.rec.get('daily_counter_required'):
                daily=inspect_daily_remaining(r);self.rec['last_daily_remaining']=daily
                if not _count(daily['remaining'], 0):
                    checkpoint(self, self.rec, daily_zero_pending=True)
                    raise hs.PendingError('押镖面板为0，但日常活动押镖行0/3尚未核实')
                self.rec.update(daily_remaining_after=0, daily_remaining_zero_samples=daily['samples'])
            return self.finish_zero(samples,second.get('free_ss'))
        self.targets=('coupon',)*(len(self.rec['legs'])+1)
        return self.tick_panel(frame,snapshot)


def reconcile_previous_for_navigation(s,account):
    """Release a stale daily guard only from original receipts and fresh offers.

    A previous result is archived as unknown, never as a successful leg. An
    unexpired accepted cart, a support/delivery dialog or an unknown original
    ledger must still block preparation.
    """
    from hyol_daily_tasks import DailyRunner
    from hyol_navigation import preparation_blocked,organization_world_visible
    key,path=activity_identity(s,account)
    if path is None:return False
    saved = hs.read_record(path)
    active = saved.get('active')
    if not isinstance(active,dict):return False
    if not active.get('action') or active.get('delivery_sent') or active.get('completion_observed'):
        return False  # An owned settlement must be reconciled by its own driver.
    ledger_path, actions = _original_journal(s, active, saved.get('execution_day'))
    if actions is None:
        return False
    unsent = active['action'] not in actions
    if not unsent:
        try:
            if seconds_remaining(active)>0:return False
        except hs.PendingError:return False
    frame=s.capture()
    # Closing a known friends shell does not abandon a route or a result.
    # It is needed before the same role's idle-world/daily evidence can be read.
    friends='friends_panel_close.bmp';friends_roi=(1870,260,1920,350)
    if (not unsent and not opened() and not preparation_blocked(s,frame)
            and s.verify_identity(account,frame)[0]
            and hs.visible(s, friends,friends_roi,frame,.98)):
        if not s.click_template(account,friends,friends_roi,15,15,
                'escort_previous_close_friends',[friends],threshold=.98,anchor_threshold=.98):return False
        s.wait_interruptible(.3);frame=s.capture()
    def same_owner(image):
        return (not preparation_blocked(s,image) and s.verify_identity(account,image)[0]
                and s._generic_active_tab_x(image)==account.tab_x)

    if not same_owner(frame) or not (s.main_ready(frame) or organization_world_visible(s,frame) or layout(s,frame)):
        return False
    r=DailyRunner.for_bound_account(s,account,('escort',),managed_enabled=False)
    r.current='escort'
    driver=Driver(r)
    def archive(remaining, samples, status, reason, detail, **fields):
        # Only release navigation. The original action ledger and delivery
        # result stay untouched, including when a receipt cannot be read.
        rec=driver.rec
        archived={**rec['active'],'status':status,'original_outcome':'unknown',
                  'counted_as_completed':False,'observed_at':hs.now_iso(),'current_remaining':remaining,
                  'availability_samples':samples,'original_ledger':str(ledger_path),
                  'original_ledger_sha256':hashlib.sha256(ledger_path.read_bytes()).hexdigest()}
        rec.setdefault('previous_unverified_attempts',[]).append(archived)
        rec.pop('active')
        rec.update(status='pending',task_completed=False,home_returned=False,policy_leg_start=len(rec.get('legs',())),
                   policy_baseline_remaining=remaining,previous_outcome_pending=True,last_error=reason,**fields)
        driver.save()
        s.event('escort_previous_deadline_reconciled',account,task='escort',
                current_remaining=remaining,evidence=samples,detail=detail)
        return True

    previous=getattr(s,'navigator',None);s.navigator=r
    try:
        if not unsent and not opened() and s.main_ready(frame) and layout(s,frame) is None:
            # The activity is closed now. A fresh idle village and its own
            # zero counter release navigation, but prove no script delivery.
            from hyol_navigation import LEAF_NAME_ROI
            for frame in observation_frames(s, 3, .2, first=frame):
                if (not s.main_ready(frame) or not same_owner(frame)
                        or not hs.visible(s, 'leaf_village_name_current.bmp',LEAF_NAME_ROI,frame,.92)):return False
            daily=inspect_daily_remaining(r)
            if not _count(daily.get('remaining'), 0):return False
            return archive(0,daily['samples'],'deadline_passed_idle_daily_zero_verified',
                           '原押镖超过半小时；空闲木叶及日常0/3已核实，原交付结果未知且未计脚本完成',
                           '空闲木叶和日常0/3释放导航；原交付仍未知，原账本未修改',last_daily_remaining=daily)
        frame=open_page(r)
        if unsent:
            return driver.reconcile_unsent(driver.rec['active'],frame)
        samples=[];baseline=None;deadline=time.monotonic()+12
        while len(samples)<3:
            if samples:s.wait_interruptible(.3)
            frame=s.capture()
            if not same_owner(frame) or layout(s,frame) is None:
                return False
            current=panel(s,frame)
            count=current.get('remaining')
            signature=None
            if (type(count) is int and 0<=count<=3 and (not count or current.get('offers') and _unique_offers(current['offers'])
                    and current.get('rows_complete') is True and type(current.get('free_ss')) is int)):
                signature=(count,current.get('free_ss'),current.get('free_refresh'),
                           tuple((o['kind'],o['amount'],o['x'],o['y']) for o in current.get('offers',())))
            if signature is None or baseline is not None and signature!=baseline:
                samples.clear();baseline=None
                if time.monotonic()>=deadline:return False
                s.wait_interruptible(.3);continue
            baseline=signature
            samples.append(captain_proof(r, frame, f'escort_previous_available_{len(samples)+1}'))
        return archive(current['remaining'],samples,'deadline_passed_current_offers_verified',
                       '原接取已超过半小时；当前可接页面三帧核实，原结果未知且未计完成',
                       '仅释放已过期原场的导航守卫；原账本未改、原结果未知，后续按当前实际剩余次数执行')
    finally:s.navigator=previous


def driver_for(r):
    config=getattr(r.scheduler,'config',{})
    return RemainingPriorityDriver(r) if config.get('EscortCompletionPolicy')=='coupon_priority_remaining' else Driver(r)


def run(r):
    count=getattr(r,'escort_remaining_only',None)
    driver=(Driver(r,remaining_only=count,prior_settled=getattr(r,'escort_prior_settled',False))
            if count else driver_for(r))
    while not driver.tick():r.scheduler.wait_interruptible(poll_seconds(driver.rec))


def tick_through_departure(driver, scheduler):
    """Settle this cart and send the next departure before releasing its tab."""
    rec = driver.rec
    active = rec.get('active')
    limit = time.monotonic()+45 if active and not active.get('departure_sent') else None
    last_pending = None
    for _ in range(90):
        scheduler.check_stop()
        legs, refreshes = len(rec.get('legs', ())), rec.get('refreshes', 0)
        delivered = bool(active and active.get('delivery_sent'))
        try:
            if driver.tick():
                return True
            last_pending = None
        except hs.AccountOffline:
            raise
        except hs.PendingError as exc:
            if not rec.get('active') or rec['active'].get('departure_sent'):
                raise
            last_pending = exc
        active = rec.get('active')
        if not active:
            # Keep the same tab only when a leg or free refresh just advanced.
            if len(rec.get('legs', ())) <= legs and rec.get('refreshes', 0) <= refreshes:
                return False
            scheduler.wait_interruptible(.3)
            continue
        if active.get('departure_sent'):
            if delivered or not active.get('delivery_sent'):
                return False
        else:
            limit = limit or time.monotonic()+45
            if time.monotonic() >= limit:
                break
        scheduler.wait_interruptible(.5)
    detail='接镖后出发尚未核实，保持当前账号并停止轮转；原接取与截止凭据保留'
    if last_pending is not None:detail+='：'+str(last_pending)
    pending(driver, driver.rec, detail, task_completed=False, home_returned=False)
    raise hs.SafetyError(detail)


def run_multi(coordinator):
    s=coordinator.scheduler
    drivers=[]
    for account in tuple(s.accounts):
        if account.name not in coordinator.startup_returned or account.name in coordinator.excluded:
            coordinator.note_skipped(account,'escort');continue
        r=coordinator.runner_for(account);r.current='escort'
        rec = r.record('escort')
        if verified(rec):continue
        checkpoint(r, rec, status='running', last_error='')
        try:
            driver = driver_for(r)
            driver.restored = bool(driver.rec.get('active'))
            driver.pending_checks = driver.next_check = 0
            drivers.append(driver)
        except hs.PendingError as exc:
            pending(r, rec, str(exc), task_completed=False, home_returned=False)
            coordinator.event('multi_solo_task_pending',account,task='escort',detail=str(exc))
    def time_left(active):
        try:
            return seconds_remaining(active)
        except hs.PendingError:
            return 0

    def visit_order(driver):
        active, index = driver.rec.get('active'), driver.r.account.index
        if active and (driver.restored or driver.pending_checks or not active.get('departure_sent')
                       or time_left(active) <= DEADLINE_WARNING_SECONDS):
            return (*priority_key(driver), index)
        return (1, index, index)

    while drivers:
        for driver in sorted(drivers, key=visit_order):
            s.check_stop()
            active = driver.rec.get('active')
            if active and active.get('departure_sent') and not active.get('delivery_sent'):
                departure = active.get('departure_sent_at')
                if _timestamp(departure) and time_left(active) > DEADLINE_WARNING_SECONDS:
                    initial = max(0, departure+TRAVEL_FIRST_CHECK_SECONDS-time.time())
                    due = max(driver.next_check, time.monotonic()+initial)
                    if due > time.monotonic():
                        driver.next_check = due
                        continue
            if not active and any(d.pending_checks or time_left(d.rec['active']) <= DEADLINE_WARNING_SECONDS
                                  for d in drivers if d.rec.get('active')):
                continue
            s.navigator=driver.r
            try:
                if tick_through_departure(driver, s):
                    drivers.remove(driver)
                driver.pending_checks = 0
                driver.restored = False
            except hs.AccountOffline as exc:
                coordinator.skip_disconnected(exc.account,'escort');drivers.remove(driver)
            except hs.PendingError as exc:
                account, rec, reason = driver.r.account, driver.rec, str(exc)
                pending(driver, rec, reason, task_completed=False, home_returned=False)
                driver.pending_checks += 1
                if (driver.pending_checks<=3 or reason!=getattr(driver,'last_pending_reason',None)
                        or time.monotonic()-getattr(driver,'last_pending_event',0)>=60):
                    coordinator.event('multi_solo_task_pending',account,task='escort',detail=reason)
                    driver.last_pending_event=time.monotonic()
                driver.last_pending_reason=reason
                active=rec.get('active')
                if isinstance(exc,EscortNotOpen) and not active:
                    checkpoint(driver, rec, availability=dict(status='not_open', reason=reason))
                    # Release the daily panel left open during the count check.
                    if driver.r.return_to_main() is not True:
                        raise hs.LeaseBlocked('押镖未开放，活动面板关闭及回村仍待核实') from exc
                    checkpoint(driver, rec, home_returned=True)
                    coordinator.event('multi_solo_task_unavailable',account,task='escort',
                        detail=reason,task_completed=False,home_returned=True)
                    drivers.remove(driver)
                    continue
                unreadable = (active and active.get('departure_sent') and not active.get('delivery_sent')
                              and reason.startswith('终点押镖奖励数字未确认') and driver.pending_checks >= 3)
                if unreadable:
                    blocked = dict(reason=reason, checks=driver.pending_checks, original_outcome='unknown',
                                   evidence=active.get('delivery_unreadable_evidence'))
                    checkpoint(driver, rec, observation_blocked=blocked)
                elif active and not isinstance(exc, EscortDeadlineExceeded):
                    # A live cart stays monitored beyond the initial three retries.
                    if time_left(active) > 0 or driver.pending_checks < 3:
                        continue
                elif driver.pending_checks < 3 and (not active or rec.get('daily_zero_pending')):
                    continue
                drivers.remove(driver)
                if active:
                    coordinator._defer(account, 'escort')
                if unreadable:
                    coordinator.event('multi_solo_task_pending', account, task='escort',
                        detail='终点金额连续三次未核实，本号保留原交付待处理；继续其他账号，不长时间反复检查')
            finally:s.navigator=None
            if driver in drivers:
                active = driver.rec.get('active')
                if active and _timestamp(active.get('departure_sent_at')):
                    driver.next_check = time.monotonic() + poll_seconds(driver.rec)
        coordinator.save_progress('escort')
        if drivers:
            now=time.monotonic()
            s.wait_interruptible(max(.5, min(d.next_check for d in drivers) - now))
