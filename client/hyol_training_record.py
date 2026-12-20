"""Claim rewards first, then tailor and refresh each account's daily work."""
from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache
import hashlib
from io import BytesIO
from pathlib import Path
import math
import re
import time
import uuid
from copy import deepcopy

import hyol_scheduler as hs
import numpy as np
from PIL import Image, ImageOps
from hyol_vision import neutral_mask
from hyol_checkpoints import complete
from hyol_daily_common import checkpoint, pending_action_tasks
from hyol_ocr import recognize


class TrainingPending(hs.WelfareNotReady):
    @classmethod
    def require(cls, confirmed, missing):
        if not confirmed:
            raise cls(missing)


TASK_ORDER=('mail','escort','ranking','survival','quiz','arena','puzzle','daruma','treasure','welfare')
ACTION_ROUTES = tuple((task, (task + '_', 'daily_' + task + '_')) for task in TASK_ORDER)
MAX_REWARD_SWEEPS=8
CLAIM_PROOFS = ('claimed_stamp', 'immediate_week_xp_delta', 'recorded_immediate_week_xp_delta')
MAPPINGS=((r'忍者测验','quiz'),(r'生存演习|生存试炼','survival'),(r'排位赛|排位战','ranking'),
          (r'竞技场','arena'),(r'忍者拼图','puzzle'),(r'达摩','daruma'),
          (r'挖宝|藏宝图','treasure'),(r'领取.*邮件|邮件.*附件','mail'),(r'在线福利','welfare'),(r'押镖|押送','escort'))


@lru_cache(maxsize=1024)
def normalized(text):
    return (re.sub(r'\s+','',text).replace('／','/').replace('冫欠','次')
            .replace('强者降临副不','强者降临副本').replace('强者降临副朩','强者降临副本').replace('忍界大覘','忍界大战'))


def counter_hint(words):
    """Locate a damaged counter only when OCR separately located its slash."""
    words=[word for word in words if word['x']<350]
    parts = [normalized(word['text']) for word in words]
    if parts.count('/') != 1:return None
    slash = parts.index('/')
    left, right = slash, slash+1
    while left and re.fullmatch(r'[0-9佣巧]+', parts[left-1]):left-=1
    while right<len(parts) and re.fullmatch(r'[0-9佣巧]+', parts[right]):right+=1
    if left==slash or right==slash+1:return None
    left_text, right_text = ''.join(parts[left:slash]), ''.join(parts[slash+1:right])
    if left_text.isdigit() and right_text.isdigit() and int(left_text)<=int(right_text):return None
    description=normalized(''.join(word['text'] for word in words[:left]))
    if not description:return None
    def word_box(part):
        return (math.floor(min(word['x'] for word in part))-2,
                math.floor(min(word['y'] for word in part))-2,
                math.ceil(max(word['x']+word['width'] for word in part))+1,
                math.ceil(max(word['y']+word['height'] for word in part))+1)
    left_box=list(word_box(words[left:slash]));right_box=list(word_box(words[slash+1:right]))
    left_box[2]=min(left_box[2],math.floor(words[slash]['x']))
    right_box[0]=max(right_box[0],math.ceil(words[slash]['x']+words[slash]['width']))
    return dict(description=description,left=left_text,right=right_text,
                side_boxes=(tuple(left_box),tuple(right_box)),box=word_box(words[left:right]))


def counter_candidate(frame,body,hint):
    """Return a candidate only if two differently thresholded OCR readings agree.

    This is still only a candidate: another matching page observation is
    required before it may authorize a task or reward click.
    """
    x1,y1,x2,y2=hint['box']
    if not (0<=x1<x2<=350 and 0<=y1<y2<=body[3]-body[1]):return None
    readings=[]
    if '巧' in hint['left']+hint['right']:
        # The live font joins the digits "15" into a Chinese-looking glyph.
        # Separate the actual glyph columns on both sides of the OCR-located
        # slash; no character-to-number substitution authorizes a task.
        boxes=hint.get('side_boxes',())
        if len(boxes)!=2:return None
        # At 200 the live font loses the thin lower strokes of "5". Both
        # lower thresholds retain separate glyphs; agreement and the later
        # independent frame are still required before authorizing work.
        for floor in (160,180):
            values=spaced_counter_values(frame,body,boxes,floor)
            if values is None:return None
            readings.append(values)
    else:
        crop=frame.crop((body[0]+x1,body[1]+y1,body[0]+x2,body[1]+y2))
        for floor in (180,200):
            ink=neutral_mask(crop, floor, 25)
            mask=Image.fromarray(np.where(ink,0,255).astype('uint8')).convert('RGB')
            mask=mask.resize((mask.width*2,mask.height*2),Image.Resampling.NEAREST)
            try:text=recognize(ImageOps.expand(mask,border=12,fill='white')).get('text','').replace('／','/').strip()
            except hs.PendingError:return None
            # The original OCR already located the slash; thresholding can drop it.
            if not re.fullmatch(r"[0-9/'‘’\"\s]+",text):return None
            numbers=re.findall(r'\d+',text)
            if len(numbers)!=2 or any(len(number)>6 for number in numbers):return None
            readings.append((int(numbers[0]),int(numbers[1])))
    if readings[0]!=readings[1]:return None
    current,target=readings[0]
    if not 0<=current<=target or not target:return None
    # Preserve the order of every digit fragment from the original OCR.
    for observed,value in ((hint['left'],str(current)),(hint['right'],str(target))):
        position=0
        for fragment in re.findall(r'\d+',observed):
            position=value.find(fragment,position)
            if position<0:return None
            position+=len(fragment)
    return current,target


def spaced_counter_values(frame,body,boxes,floor):
    """Read both sides as separated glyphs, retaining the observed slash split."""
    glyphs=[];counts=[]
    for x1,y1,x2,y2 in boxes:
        if not (0<=x1<x2<=350 and 0<=y1<y2<=body[3]-body[1]):return None
        ink=neutral_mask(frame.crop((body[0]+x1,body[1]+y1,body[0]+x2,body[1]+y2)), floor, 25)
        # Changes at the padded edges pair each ink run with its exclusive end.
        groups = np.flatnonzero(np.diff(ink.any(axis=0), prepend=False, append=False)).reshape(-1, 2)
        if not 1<=len(groups)<=6:return None
        counts.append(len(groups))
        for start, stop in groups:
            glyph=ink[:,start:stop];ys=np.flatnonzero(glyph.any(axis=1))
            if not len(ys):return None
            glyph=glyph[ys[0]:ys[-1]+1]
            if not 6<=glyph.shape[0]<=24 or not 2<=glyph.shape[1]<=14:return None
            glyphs.append(Image.fromarray(np.where(glyph,0,255).astype('uint8')).resize(
                (glyph.shape[1]*6,glyph.shape[0]*6),Image.Resampling.NEAREST))
    canvas=Image.new('L',(sum(g.width for g in glyphs)+30*(len(glyphs)+1),max(g.height for g in glyphs)+40),255)
    x=30
    for glyph in glyphs:canvas.paste(glyph,(x,20));x+=glyph.width+30
    try:text=normalized(recognize(canvas).get('text',''))
    except hs.PendingError:return None
    if not re.fullmatch(r'\d{2,12}',text) or len(text)!=len(glyphs):return None
    return int(text[:counts[0]]),int(text[counts[0]:])


def row_visual_mask(frame,body,row):
    """Capture only the fixed white goal glyphs, excluding reward/status art."""
    if row.get('y') is None:return None
    y=body[1]+int(row['y'])
    box=(body[0]+35,y-3,body[0]+350,y+20)
    if box[1]<body[1] or box[3]>body[3]:return None
    mask=neutral_mask(frame.crop(box), 180, 25)
    return mask if np.count_nonzero(mask)>=20 else None


# Boolean views of byte masks may store true as 255 instead of 1.
_INK = bytes([0] + [1]*255)


def same_row_mask(first,second):
    """Only merge one-to-one overlaps whose actual goal glyphs are identical."""
    if first is None or second is None or first.shape!=second.shape:return False
    h, w = first.shape
    # Unshifted captures are common. Only count ink after exact equality.
    band = None
    if first.dtype == second.dtype == bool and min(h,w) >= 5:
        if np.array_equal(first, second):
            return np.count_nonzero(first) >= 20
        line = second[h//2, 2:-2].tobytes().translate(_INK)
        band = first[h//2-2:h//2+3].tobytes().translate(_INK)
        if line not in band:
            return False
    for dy in (0, -1, 1, -2, 2):
        for dx in (0, -1, 1, -2, 2):
            if band is not None and not band.startswith(line, (dy+2)*w + dx+2):
                continue
            a = first[max(0,dy):min(h,h+dy), max(0,dx):min(w,w+dx)]
            b = second[max(0,-dy):min(h,h-dy), max(0,-dx):min(w,w-dx)]
            if np.array_equal(a,b) and int(a.sum()) >= 20:
                return True
    return False


@lru_cache(maxsize=64)
def _interior(height, width):
    # Exclude a two-pixel border, preserving the row stride for shifted reads.
    line = (1 << (width-4)) - 1
    return sum(line << (y*width) for y in range(height-4))


def _row_bits(mask):
    return int.from_bytes(np.packbits(np.asarray(mask, bool), bitorder='little'), 'little')


class _RowIndex:
    """Sample across the row first. Only shared signatures need a second index."""
    def __init__(self, rows):
        self.rows, self.lines, self.indexed = rows, defaultdict(list), 0
        self.interiors = {}

    def _narrow(self, mask, matches):
        # Every legal shift preserves the old row's entire two-pixel interior.
        bits, width, interior = _row_bits(mask), mask.shape[1], _interior(*mask.shape)
        keys = {(bits >> (y*width+x)) & interior for y in range(5) for x in range(5)}
        for i in matches:
            old = self.rows[i]['mask']
            if old.shape != mask.shape:
                continue
            if i not in self.interiors:
                self.interiors[i] = (_row_bits(old) >> (2*width+2)) & interior
            if self.interiors[i] in keys:
                yield i

    def matches(self, mask):
        # The proof list grows during deduplication. Index each new row once.
        for i in range(self.indexed, len(self.rows)):
            old = self.rows[i]['mask']
            if old is None:
                self.lines[None].append(i)
            elif min(old.shape) >= 5:
                strip = np.asarray(old[max(2, len(old)//2-2)], bool).tobytes()
                self.lines[strip[2:-2:4].translate(_INK)].append(i)
        self.indexed = len(self.rows)
        if mask is None:
            return self.lines.get(None, ())
        candidates = range(self.indexed)
        if self.indexed and min(mask.shape) >= 5:
            y, width = max(2, len(mask)//2-2), mask.shape[1]
            band = np.asarray(mask[y-2:y+3], bool).tobytes().translate(_INK)
            matches = set()
            for start in range(0, len(band), width):
                for x in range(start, start+5):
                    if group := self.lines.get(band[x:x+width-4:4]):
                        matches.update(group)
            candidates = sorted(self._narrow(mask, matches) if len(matches)>1 else matches)
        # Edge pixels and minimum ink still require the complete overlap.
        return [i for i in candidates if same_row_mask(mask, self.rows[i]['mask'])]


def prior_goal_proofs(r):
    """Load only this account's last complete scan, including its actual glyphs."""
    rec=r.record('training_record')
    snapshots=[rec.get(key,{}) for key in ('latest','before')]
    proofs=[]
    index=_RowIndex(proofs)
    # Re-read each source, including replacements with unchanged timestamps.
    # Only small masks from the last scan survive. Keep the page cache local.
    state = getattr(r, '__dict__', {})
    previous = state.get('_training_proof_masks', {})
    saved = {}
    @lru_cache(maxsize=2)
    def page(path):
        raw = Path(path).read_bytes()
        return hashlib.sha256(raw).digest(), raw

    @lru_cache(maxsize=2)
    def decode(raw):
        with Image.open(BytesIO(raw)) as image:
            return image.convert('RGB')

    @lru_cache(maxsize=1024)
    def load_mask(path, left, top, right):
        digest, raw = page(path)
        key = (digest, left, top, right)
        if key in previous:
            mask = previous[key]
        else:
            frame = decode(raw)
            mask = row_visual_mask(frame, (left-25, 0, right, frame.height), dict(y=top+5))
        if len(saved) < 128:  # 128 × 315 × 23 booleans, under one MiB per runner.
            saved[key] = mask
        return mask.copy() if mask is not None else None

    rows=[row for snapshot in snapshots if snapshot.get('scan_complete') is True for row in snapshot.get('rows',[])]
    rows.sort(key=lambda row:(bool(row.get('progress_known')),bool(row.get('task'))),reverse=True)
    for row in rows:
        if row.get('identity_ambiguous'):continue
        box=row.get('proof_box');path=row.get('evidence')
        if not path or not isinstance(box,(list,tuple)) or len(box)!=4:continue
        try:
            mask = load_mask(path, *box[:3])
        except (OSError,ValueError,TypeError):continue
        if mask is not None:
            duplicates=[proofs[i] for i in index.matches(mask)]
            if duplicates and not any(old['row'].get('progress_known') and row.get('progress_known')
                    and (old['row'].get('current'),old['row'].get('target'))!=(row.get('current'),row.get('target'))
                    for old in duplicates):continue
            proofs.append(dict(row=row,mask=mask))
    state['_training_proof_masks'] = saved
    return proofs


def recover_visual_rows(current,masks,prior,evidence):
    """Recover OCR metadata only when the complete goal and counter glyphs match.

    Claim status is always read from the current page. A changed counter or
    tier cannot borrow an older target, task mapping or remaining budget.
    """
    index = prior if isinstance(prior, _RowIndex) else _RowIndex(prior)
    prior = index.rows
    candidates = [[prior[i] for i in index.matches(mask)] if mask is not None else [] for mask in masks]
    uses = Counter(id(item['row']) for group in candidates for item in group)
    for row,matches in zip(current,candidates):
        if row.get('identity_ambiguous') or len(matches)!=1:continue
        old=matches[0]['row']
        if uses[id(old)] != 1:continue
        if not old.get('task') and not old.get('progress_known'):continue
        row.update(key=old['key'],description=old['description'])
        if old.get('task'):row['task']=old['task']
        if old.get('task_label'):row['task_label']=old['task_label']
        # Earlier OCR may be damaged too. Fill missing metadata, but never
        # overwrite a fresh numeric read or bypass a candidate's second frame.
        if old.get('progress_known') and not row.get('progress_known') and not row.get('counter_candidate'):
            row.update(current=old['current'],target=old['target'],progress_known=True)
        row['visual_verified_evidence']=[old.get('evidence',''),evidence]
        if not row.get('completed'):
            row['reason']='目标已达成，奖励待领取' if row.get('claimable') else '同号前后实图字形已核实'
    # A new Arena tier changes its digits, so it must not borrow the old row's
    # budget. Its fixed three-character label can still prove the task type
    # when Chinese OCR splits 场/技 into radicals. Only the type is recovered.
    for row,mask in zip(current,masks):
        if (row.get('task') or row.get('identity_ambiguous') or not row.get('progress_known')
                or '获胜' not in row.get('description','') or mask is None):continue
        match = next((old['row'] for old in prior if old['row'].get('task') == 'arena'
                      and (old['row'].get('description','').startswith('竞技场')
                           or old['row'].get('task_label') == '竞技场')
                      and old['mask'] is not None and same_row_mask(mask[:,:55],old['mask'][:,:55])), None)
        if match is None:continue
        row.update(task='arena',task_label='竞技场',
                   task_visual_verified_evidence=[match.get('evidence',''),evidence])
        if not row.get('completed') and not row.get('claimable'):
            row['reason']='竞技场标签实图已核实，缺口按本页新计数计算'


def merge_scan_page(rows,previous,current,masks,evidence):
    """Join uniquely matching adjacent-page observations without guessing tiers."""
    lookup = _RowIndex(previous)
    candidates=[]
    for row, mask in zip(current, masks):
        matches=[]
        for i in lookup.matches(mask):
            old = previous[i]['row']
            if mask is None:
                if old['key']!=row['key'] or old['text']!=row['text'] or old.get('y')!=row.get('y'):
                    continue
            elif row.get('y',0)>old.get('y',0)+2:
                continue
            if (old.get('counter_candidate') and row.get('counter_candidate')
                    and old['counter_candidate']!=row['counter_candidate']):
                continue
            matches.append(i)
        candidates.append(matches)
    uses = Counter(i for group in candidates for i in group)
    following=[]
    for row,mask,matches in zip(current,masks,candidates):
        old=previous[matches[0]] if len(matches)==1 and uses[matches[0]]==1 else None
        if old:
            oldrow=old['row'];bucket=old['bucket']
            row['key']=oldrow['key']
            observations=list(oldrow.get('observations',[]))
            if (oldrow.get('counter_candidate') and row.get('counter_candidate')==oldrow['counter_candidate']
                    and oldrow.get('evidence')!=evidence):
                row['progress_known']=True
                row['counter_verified_evidence']=[oldrow.get('evidence'),evidence]
                row['reason']='已有自动化任务' if row.get('task') else '当前版本尚未自动化此任务'
            if oldrow.get('identity_ambiguous'):
                row.update(identity_ambiguous=True,completed=False,claimable=False,task=None,
                           reason='相同文字对应不同目标画面，等待人工核实')
        else:
            bucket=row['key'];observations=[]
            if bucket in rows:
                # Identical OCR descriptions do not prove that two different
                # visual rows are the same reward or tier.
                prior=rows[bucket]
                for item in (prior,row):
                    item.update(identity_ambiguous=True,completed=False,claimable=False,task=None,
                                reason='相同文字对应不同目标画面，等待人工核实')
                bucket=hashlib.sha256((bucket+'|'+evidence+'|'+str(row.get('y'))).encode()).hexdigest()[:16]
                row['key']=bucket
        observations.append(dict(evidence=evidence,raw_text=row.get('raw_text',row.get('text',''))))
        row['observations']=observations
        row['evidence']=evidence
        rows[bucket]=row
        following.append(dict(bucket=bucket,row=row,mask=mask))
    return following


@lru_cache(maxsize=256)
def _task_for_description(description):
    if any(word in description for word in ('喵问答', '斗祭', '忍界大战')):
        return None
    return next((task for pattern, task in MAPPINGS if re.search(pattern, description)), None)


def parse_rows(data):
    groups=[]
    for line in data.get('lines',[]):
        words=line.get('words',[])
        if not words:
            continue
        y=min(word['y'] for word in words)
        target=next((group for group in groups if abs(group['y']-y)<14),None)
        if target is None:
            target={'y':y,'words':[]};groups.append(target)
        target['words'].extend(words)
    rows=[]
    for group in sorted(groups,key=lambda row:row['y']):
        words=sorted(group['words'],key=lambda word:word['x'])
        description_text=normalized(''.join(word['text'] for word in words if word['x']<350))
        status_text=normalized(''.join(word['text'] for word in words if word['x']>=350))
        statuses=re.findall('已完成|已领取|可领取|领取奖励|领取|进行中',status_text)
        text=description_text+''.join(statuses)
        if len(text)<5 or (len(text)<7 and not re.search(r'\d+/\d+',text) and not text.startswith('挖')) or '活动剩余' in text:
            continue
        progress=re.search(r'(\d+)\s*/\s*(\d+)',text)
        if not progress and not re.search('完成|参与|获胜|累计|消耗|达到|获得|登录|通过|挑战|领取|使用|问答|进行中|挖',text):
            continue
        current,total=(int(progress[1]),int(progress[2])) if progress else (None,None)
        hint=counter_hint(words)
        known=bool(not hint and progress and total and 0<=current<=total)
        done=bool(known and current==total) or '已完成' in text or '已领取' in text
        claimable=('领取' in status_text and '已领取' not in status_text) or '可领取' in description_text
        description=re.sub(r'\d+/\d+.*$','',text)
        for suffix in ('进行中','已完成','可领取','领取奖励'):
            description=description.replace(suffix,'')
        task = _task_for_description(description)
        rows.append(dict(key=hashlib.sha256(description.encode()).hexdigest()[:16],
                         description=description,text=text,raw_text=text,counter_hint=hint,current=current,target=total,
                         progress_known=known,completed=done and not claimable,
                         claimable=claimable,task=task,y=group['y'],
                         reason='目标已达成，修行录奖励待领取' if claimable else '' if done else '目标计数未可靠识别' if not known
                         else '已有自动化任务' if task else '当前版本尚未自动化此任务'))
    return rows


def _goals_by_task(rows):
    goals = defaultdict(list)
    for row in rows:
        if (row.get('task') and not row.get('completed') and not row.get('claimable')
                and row.get('progress_known') and row['current'] < row['target']):
            goals[row['task']].append(row)
    return goals


def _ordered_tasks(goals, order):
    sequence = dict.fromkeys((*(order or ()), *TASK_ORDER))
    return tuple(task for task in sequence if task in goals and task in TASK_ORDER)


def planned_tasks(rows, order=None):
    return _ordered_tasks(_goals_by_task(rows), order)


def goal_summary(rows):
    completed = sum(goal_complete(row) for row in rows)
    return dict(total=len(rows), completed=completed, remaining=len(rows)-completed,
                claimable=sum(row.get('claimable') is True for row in rows),
                unreadable=sum(not row.get('progress_known') and not row.get('completed') for row in rows),
                unsupported=sum(not row.get('task') and not row.get('completed') for row in rows))


def terminal_gray(frame, roi):
    """The completed task's grey paper, independently of its claimed stamp."""
    if not roi or roi[2]-roi[0] < 20 or roi[3]-roi[1] < 6:
        return False
    return float(neutral_mask(frame.crop(roi), 85, 12).mean()) >= .95


def row_terminal(row):
    # Legacy snapshots may be read for planning, but never supply new terminal
    # proof. Actual observations always carry a series_state.
    return (row.get('series_state') == 'terminal_claimed'
            and row.get('terminal_gray_verified') is True
            and len(row.get('terminal_samples', ())) >= 2)


def goal_complete(row):
    return row_terminal(row) if 'series_state' in row else row.get('completed') is True


def series_summary(rows):
    """Keep tier receipts separate from a visually proved terminal series."""
    from hyol_training_policy import goal_unit
    groups = defaultdict(list)
    for row in rows:
        task = row.get('task')
        unit = goal_unit(task, row.get('description',''))
        key = task+':'+unit if task else 'unsupported:'+row.get('key','unknown')
        groups[key].append(row)
    result = {}
    for key, goals in groups.items():
        ambiguous = any(row.get('identity_ambiguous') for row in goals)
        terminal = not ambiguous and all(row_terminal(row) for row in goals)
        claimable = any(row.get('claimable') for row in goals)
        active = any(row.get('progress_known') and not row.get('claimed') and not row.get('tier_claimed')
                     and not row.get('claimable') and row.get('current',0) < row.get('target',0)
                     for row in goals)
        highest = max((row['target'] for row in goals if type(row.get('target')) is int
                       and row.get('progress_known')), default=None)
        result[key] = dict(task=goals[0].get('task'), unit=goal_unit(goals[0].get('task'),goals[0].get('description','')),
                           state='unknown' if ambiguous else 'terminal_claimed' if terminal else
                                 'claimable' if claimable else 'in_progress' if active else 'unknown',
                           highest_observed_target=highest, final_target=highest if terminal else None,
                           terminal_evidence=[path for row in goals for path in row.get('terminal_samples',())]
                                             if terminal else [],
                           goal_keys=[row.get('key') for row in goals])
    return result


def _guarded_page(r):
    return r.scheduler.content_guard(r.account, ['training_record_task_tab.bmp'], anchor_threshold=.95)


def _confirm_rows(r, rows, frame, evidence, *, terminal):
    """A terminal stamp proves one row. A tier boundary needs the entire selection."""
    s = r.scheduler
    s.wait_interruptible(.2)
    fresh = _guarded_page(r)
    if not layout(r, fresh) or terminal and not s.verify_identity(r.account, fresh)[0]:
        raise TrainingPending('修行录最终灰态复核时账号或页面变化' if terminal else '修行录目标行复核时页面变化')

    verified = []
    for row in rows:
        box = row['proof_box']
        same = frame.crop(box).tobytes() == fresh.crop(box).tobytes()
        if terminal:
            if not (same and terminal_gray(fresh, row['terminal_gray_roi'])
                    and hs.visible(s, 'training_record_claimed.bmp', row['status_roi'], fresh, threshold=.98)):
                continue
        elif not same or hs.visible(s, 'training_record_claim.bmp', row['status_roi'], fresh, threshold=.98):
            return False
        verified.append(row)
    if not verified:
        return False
    label = 'training_terminal_gray' if terminal else 'training_focused_target_stable'
    second = str(s.save_raw_evidence(fresh, r.account, label, 'verified'))
    for row in verified:
        row['terminal_samples' if terminal else 'boundary_samples'] = [evidence, second]
        if terminal:
            row.update(series_state='terminal_claimed', terminal_gray_verified=True,
                       completed=True, reason='最终灰态及已领取标记已核实')
    return True


def verify_terminal_rows(r, rows, frame, evidence):
    candidates = [row for row in rows if row.get('terminal_gray_candidate') and not row.get('identity_ambiguous')]
    if candidates:
        _confirm_rows(r, candidates, frame, evidence, terminal=True)


def observe_page(r, body, frame):
    data=recognize(frame.crop(body))
    rows=parse_rows(data)
    points_column = [word for line in data.get('lines',()) for word in line.get('words',())
                     if 390 <= word['x'] <= 450]
    for row in rows:
        hint=row.get('counter_hint')
        if hint:
            candidate=counter_candidate(frame,body,hint)
            if candidate:
                row.update(description=hint['description'],current=candidate[0],target=candidate[1],
                           counter_candidate=list(candidate),progress_known=False,
                           reason='计数候选等待另一帧复核')
                row['key']=hashlib.sha256(row['description'].encode()).hexdigest()[:16]
                row['task'] = _task_for_description(row['description'])
        y=body[1]+row['y']
        if (not row.get('task') and row['description'].startswith('竞')
                and '获胜' in row['description']):
            # Recover only the fixed task label in this exact row. Counters,
            # claim status and quotas remain independently verified.
            label_roi=(body[0]+28,max(body[1],int(y-4)),body[0]+93,min(body[3],int(y+24)))
            label=r.scheduler.template('training_record_arena_label_20261101.bmp',label_roi,frame,threshold=.99)
            if label[0]:
                row.update(task='arena',task_label='竞技场',
                           task_label_proof=dict(asset='training_record_arena_label_20261101.bmp',
                                                 roi=label_roi,score=label[1]))
        roi=(body[0]+430,max(body[1],int(y-30)),body[2],min(body[3],int(y+45)))
        claimed=hs.visible(r.scheduler, 'training_record_claimed.bmp',roi,frame,threshold=.98)
        claim=r.scheduler.template('training_record_claim.bmp',roi,frame,threshold=.98)
        achieved=row['progress_known'] and row['current']==row['target']
        gray_roi=(body[0]+200,max(body[1],int(y+20)),body[0]+280,min(body[3],int(y+32)))
        gray=claimed and terminal_gray(frame,gray_roi)
        row.update(claimed=claimed,claimable=claim[0] and not claimed,completed=False,status_roi=roi,
                   terminal_gray_roi=gray_roi,terminal_gray_candidate=gray,terminal_gray_verified=False,
                   series_state='claimable' if claim[0] and not claimed else
                                'unknown' if claimed or not row.get('progress_known') else 'in_progress')
        if claim[0]:
            row['claim_roi']=(claim[2]-2,claim[3]-2,claim[2]+101,claim[3]+33)
        row['proof_box']=(body[0]+25,max(body[1],int(y-5)),body[0]+350,min(body[3],int(y+27)))
        points={int(normalized(w['text'])) for w in points_column if abs(w['y']-row['y'])<35
                and re.fullmatch(r'\d{2,4}',normalized(w['text']))}
        point_roi=(body[0]+390,max(body[1],int(y+15)),body[0]+435,min(body[3],int(y+40)))
        visual_points=[value for value in (125,150,200) if hs.visible(
            r.scheduler,'training_record_points_'+str(value)+'.bmp',point_roi,frame,threshold=.98)]
        row['reward_points']=visual_points[0] if len(visual_points)==1 else next(iter(points)) if len(points)==1 else None
        row['xp_roi']=(body[0]-130,body[1]-28,body[0]-22,body[1]+6)
        if claimed:row['reason']='当前档已领取，最终灰态等待独立画面复核'
        elif claim[0]:row['reason']='目标已达成，准备领取修行录奖励' if achieved else '领奖前目标计数仍待核实'
        elif achieved:row['reason']='目标已达成，领奖状态尚未核实'
        receipt=reward_receipt(r,row) or {}
        if receipt.get('status')=='done' and receipt.get('method') in CLAIM_PROOFS:
            row.update(tier_claimed=True,completed=True,claimable=False,
                       reason='本轮当前档领奖已核实，继续核对后续档位或最终灰态')
        if claim[0] and len(receipt.get('attempts',[]))>=2:
            row['reason']='退出重进并尝试两次后，领奖结果仍待核实'
    return data,rows


def reconcile_claimed_rows(r, rows):
    """Refresh snapshots collected before a claim replaced that goal's tier."""
    for row in rows:
        if row.get('identity_ambiguous'):continue
        receipt=reward_receipt(r,row) or {}
        if (receipt.get('status')=='done' and receipt.get('method') in CLAIM_PROOFS
                and receipt.get('evidence')):
            if 'series_state' in row:
                row.update(tier_claimed=True,completed=True,claimable=False)
                if not row_terminal(row):
                    row.update(reason='当前档已领取，后续档位或最终灰态尚未核实')
            else:
                row.update(completed=True,claimable=False,claimed=True,reason='本轮领奖结果已核实')
    return rows


def week_xp(frame, roi):
    try:
        crop=frame.crop(roi)
        text=normalized(recognize(crop.resize((crop.width*3,crop.height*3))).get('text',''))
    except hs.PendingError:return None
    match=re.search(r'(\d{1,5})/6500',text)
    return int(match[1]) if match and 0<=int(match[1])<=6500 else None


def finish_claim(r,rec,evidence,**proof):
    if rec.get('status')=='done':return
    for attempt in rec['attempts']:
        action=attempt['action']
        if r.scheduler.state.action_status(r.account.name,action)=='pending':
            r.scheduler.commit_action(r.account,action,'同一修行录目标领奖结果确认；不按点击次数增加奖励数：'+evidence)
        attempt['status']='settled'
    checkpoint(r, rec, status='done', evidence=evidence, claimed_at=hs.now_iso(), **proof)
    r.event('training_reward_claim_verified',goal=rec['description'],evidence=evidence,**proof)


def reward_receipt(r,row,create=False):
    claims=r.record('training_record').setdefault('claims',{})
    if row['key'] in claims:return claims[row['key']]
    description = normalized(row['description']) if claims else None
    matches = [rec for rec in claims.values() if normalized(rec['description']) == description]
    TrainingPending.require(len(matches) <= 1, '修行录原领奖目标存在多个来源，未重复领取')
    if matches:return matches[0]
    if create:
        claims[row['key']]=dict(description=row['description'],status='pending',attempts=[])
        return claims[row['key']]
    return None


def verify_immediate_gain(r,row,rec,before):
    points=row.get('reward_points')
    if before is None or type(points) is not int or not 0<points<=1000 or before>=6500:return False
    expected=min(6500,before+points);frames=[]
    # This runs before any other claim or content action. A later aggregate
    # increase can never settle an earlier unknown click.
    for sample in range(3):
        frame = _guarded_page(r)
        TrainingPending.require(r.scheduler.verify_identity(r.account,frame)[0], '领奖后账号身份变化，保留原领取凭据')
        if week_xp(frame,row['xp_roi'])!=expected:return False
        frames.append(frame)
        if sample<2:r.scheduler.wait_interruptible(.2)
    samples=[str(r.scheduler.save_raw_evidence(frame,r.account,'training_reward_gain_'+str(i),'verified'))
             for i,frame in enumerate(frames,1)]
    finish_claim(r,rec,samples[-1],method='immediate_week_xp_delta',week_before=before,week_after=expected,samples=samples)
    return True


def _verify_goal(r, frame, same_goal, missing):
    s = r.scheduler
    for sample in range(3):
        s.check_stop()
        TrainingPending.require(s.verify_identity(r.account, frame)[0] and same_goal(frame), missing)
        if sample < 2:
            s.wait_interruptible(.2)
            frame = s.capture()
    return frame


def settle_reward(r, row, frame):
    rec=reward_receipt(r,row)
    if not rec or rec.get('status')=='done' or row.get('claimed') is not True:return
    proof = frame.crop(row['proof_box']).tobytes()
    def same_goal(fresh):
        return (fresh.crop(row['proof_box']).tobytes() == proof
                and hs.visible(r.scheduler, 'training_record_claimed.bmp',row['status_roi'],fresh,threshold=.98))
    frame = _verify_goal(r, frame, same_goal, '原修行录目标已领取印章未连续三帧核实，保留领奖凭据')
    evidence=str(r.scheduler.save_raw_evidence(frame,r.account,'training_reward_'+row['key'],'verified'))
    finish_claim(r,rec,evidence,method='claimed_stamp')


def claim_visible(r, row, frame, visit):
    s=r.scheduler
    if row.get('identity_ambiguous'):return False
    if row.get('claimed'):
        settle_reward(r,row,frame);return False
    if not (row.get('claimable') and row.get('progress_known') and row['current']==row['target']):return False
    rec=reward_receipt(r,row,create=True)
    attempts=rec['attempts']
    if rec.get('status')=='done' or len(attempts)>=2 or attempts and attempts[-1]['visit']==visit:return False
    if attempts:
        TrainingPending.require(attempts[-1].get('closed_verified'), '原领奖后尚未核实退出并重新进入，未重复点击')
        delay=10-(time.time()-attempts[-1]['sent_at'])
        if delay>0:s.wait_interruptible(delay)
    roi=row['claim_roi'];box=row['proof_box']
    proof = frame.crop(box).tobytes()
    xp_proof = frame.crop(row['xp_roi']).tobytes() if row.get('xp_roi') else None
    def same_goal(fresh):
        return (fresh.crop(box).tobytes() == proof
                and (xp_proof is None or fresh.crop(row['xp_roi']).tobytes() == xp_proof)
                and hs.visible(s, 'training_record_task_tab.bmp',hs.VIEW,fresh,threshold=.95)
                and hs.visible(s, 'training_record_claim.bmp',roi,fresh,threshold=.98)
                and not hs.visible(s, 'training_record_claimed.bmp',roi,fresh,threshold=.98))
    frame = _verify_goal(r, frame, same_goal, '修行录领奖前身份、目标或领取按钮未连续核实，未点击')
    number=len(attempts)+1;action=f'training_claim_{row["key"]}_attempt_{number}'
    before=week_xp(frame,row['xp_roi']) if row.get('xp_roi') else None
    attempt=dict(action=action,visit=visit,sent_at=time.time(),status='pending',
                 before_evidence=str(s.save_raw_evidence(frame,r.account,action,'before')))
    attempts.append(attempt);r.save()
    try:
        r.click('training_record_claim.bmp',roi,49,15,action,['training_record_task_tab.bmp'],
                irreversible=True,threshold=.98,anchor_threshold=.95,frame_predicate=same_goal)
    except (hs.AccountOffline, hs.BattleStalled):
        raise
    except hs.PendingError as exc:
        attempt['last_error']=str(exc);r.save()
    r.event('training_reward_claim_requested',goal=row['description'],attempt=number,reentered=number>1,
            detail='最多两次；第二次须先核实退出和重新进入，不在原页连点')
    verify_immediate_gain(r,row,rec,before)
    return True


def arena_goal_request(rows, record):
    saved=record.get('training_goal_request')
    if isinstance(saved,dict):
        if (saved.get('mode')!='wins' or type(saved.get('wins')) is not int
                or not 1<=saved['wins']<=hs.ARENA_MAX_ATTEMPTS):
            raise TrainingPending('修行录竞技场原胜场请求无法核实，未重建请求')
        return saved
    # Existing work keeps its original budget, including an older daily request.
    if record.get('status','new')!='new' or record.get('task_completed'):
        return None
    goals=[row for row in rows if row.get('task')=='arena' and row.get('progress_known')
           and not row.get('completed') and not row.get('claimable')
           and '获胜' in row.get('description','') and row['current']<row['target']]
    if not goals:return None
    wins=max(row['target']-row['current'] for row in goals)
    TrainingPending.require(1<=wins<=hs.ARENA_MAX_ATTEMPTS, '修行录竞技场所需胜场超出可验证范围')
    saved=dict(mode='wins',wins=wins,goals=[dict(key=row['key'],current=row['current'],
        target=row['target'],evidence=row.get('evidence','')) for row in goals])
    record['training_goal_request']=saved
    return saved


def additional_arena_goal(snapshot,record):
    """A settled request may advance only to a proven higher, newly unlocked tier."""
    if not complete(record):return None
    proposal=arena_goal_request(snapshot.get('rows',[]),{'status':'new'})
    if not proposal:return None
    previous=record.get('training_goal_request')
    if not previous:return proposal  # An existing daily request may fill its first training goal.
    if snapshot.get('scan_complete') is not True or snapshot.get('rewards_complete') is not True:return None
    goals=previous.get('goals',[]) if isinstance(previous,dict) else []
    if not goals or any(type(goal.get('target')) is not int or goal['target']<=0 for goal in goals):return None
    target=max(goal['target'] for goal in goals)
    # The fresh counter must prove the old tier was reached. A changed OCR key
    # or the same incomplete goal cannot reopen a completed battle budget.
    if any(goal['target']<=target or goal['current']<target for goal in proposal['goals']):return None
    return proposal


def layout(r,frame):
    found, _, x, y = hs.locate_template(r.scheduler, 'training_record_task_tab.bmp', hs.VIEW, frame, .95)
    if not found:
        return None
    close=(x+100,y-20,min(1919,x+260),y+60)
    if not hs.visible(r.scheduler, 'training_record_close.bmp',close,frame,threshold=.95):
        return None
    return (max(1,x-485),y+72,min(1919,x+148),min(1031,y+463)),close


def entry_text_match(s, frame):
    """White glyphs stay fixed when the map behind the sidebar changes."""
    if not hs.visible(s, 'training_record_sidebar_title.bmp',(1700,335,1900,385),frame,threshold=.98):
        return False,0.,0,0
    # Keep screen coordinates and include the matcher's scaled-search margins.
    roi = (1690, 340, 1919, 450)
    sx, sy = getattr(s.templates, 'resize_scale', (1., 1.))
    px, py = round(abs(sx-1)*frame.width), round(abs(sy-1)*frame.height)
    box = (max(0, roi[0]-px), max(0, roi[1]-py), min(frame.width, roi[2]+px), min(frame.height, roi[3]+py))
    mask = Image.new('L', frame.size)
    if box[2] > box[0] and box[3] > box[1]:
        mask.paste(Image.fromarray(neutral_mask(frame.crop(box), 200)), box[:2])
    return s.templates.match(mask, hs.ASSETS/'training_record_entry_textmask.bmp', roi, threshold=.98)


def open_record(r):
    s=r.scheduler
    frame=s.capture()
    found=layout(r,frame)
    if found:
        return found
    shell=hs.visible(s, 'training_record_title.bmp',(390,120,770,280),frame,threshold=.97)
    if not shell:
        if not s.main_ready(frame):
            r.return_to_main();frame=s.capture()
        if hs.visible(s, 'training_record_entry.bmp',(1690,340,1919,450),frame,threshold=.94):
            r.click('training_record_entry.bmp',(1690,340,1919,450),45,7,'training_open_record',
                    ['anchor_top_menu.bmp'],threshold=.94)
        else:
            ok,_score,x,y=entry_text_match(s,frame)
            TrainingPending.require(ok, '修行录侧栏标题和入口文字未同时确认')
            s.click_point(r.account,x+45,y+7,'training_open_record',
                          ['training_record_sidebar_title.bmp'],anchor_threshold=.98,
                          frame_predicate=lambda fresh: s.main_ready(fresh)
                              and (hit := entry_text_match(s,fresh))[0] and hit[2:]==(x,y))
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        frame=s.capture();found=layout(r,frame)
        if found:return found
        title=hs.visible(s, 'training_record_title.bmp',(390,120,770,280),frame,threshold=.97)
        closed=hs.visible(s, 'training_record_close.bmp',(1350,215,1420,290),frame,threshold=.95)
        if title and closed and hs.visible(s, 'training_record_task_inactive.bmp',(1170,220,1320,285),frame,threshold=.95):
            r.click('training_record_task_inactive.bmp',(1170,220,1320,285),36,15,
                    'training_open_tasks',['training_record_title.bmp'],threshold=.95,anchor_threshold=.97)
        s.wait_interruptible(.2)
    evidence=str(s.save_raw_evidence(s.capture(),r.account,'training_open_tasks_timeout','pending'))
    raise TrainingPending('修行录任务页和关闭按钮尚未同时确认：'+evidence)


def scroll(r,body,delta,*,steps=1):
    s=r.scheduler
    hs.pending_if(s.no_content_clicks, '本次调用禁止修行录内容滚动')
    frame = _guarded_page(r)
    found=layout(r,frame)
    hs.pending_if(not found or found[0]!=body, '修行录页面已变化，未滚动')
    if s._generic_active_tab_x(frame)!=r.account.tab_x:
        raise hs.SafetyError('修行录选中的账号标签已变化')
    point = body[2]-30, (body[1]+body[3])//2
    x, y = s.screen_point(*point)
    def before_wheel():
        s.check_input_pause()
        if s.screen_point(*point) != (x, y):
            raise hs.SafetyError('修行录滚动期间窗口位置变化')
    for index in range(steps):
        s.check_input_pause()
        if hs.Win32.foreground()!=s.hwnd:
            raise hs.SafetyError('修行录滚动期间游戏失去前台')
        if index and index%8==0:
            _guarded_page(r)
        hs.Win32.wheel(x,y,120 if delta>0 else -120, expected_hwnd=s.hwnd, before_down=before_wheel)
        s.wait_interruptible(.025)
    s.wait_interruptible(.35)


def _observe_scan_page(r, body, label, index, prior, *, focused=False):
    """Use the same identity, page, glyph and terminal proof gates for both scans."""
    s = r.scheduler
    frame = _guarded_page(r)
    if not layout(r, frame):
        raise TrainingPending('修行录定向检查期间页面发生变化' if focused else '修行录翻页期间页面未确认')
    evidence = str(s.save_raw_evidence(frame, r.account, f'training_{label}_{index}', 'observed'))
    data, current = observe_page(r, body, frame)
    if not current:
        raise TrainingPending('修行录定向检查未识别到完整任务行' if focused else '修行录当前页未识别到完整任务，不能视为空列表')
    masks = [row_visual_mask(frame, body, row) for row in current]
    recover_visual_rows(current, masks, prior, evidence)
    verify_terminal_rows(r, current, frame, evidence)
    return frame, evidence, data, current, masks


def _close_record(r, close, *, focused=False):
    r.click('training_record_close.bmp', close, 14, 14, 'training_close_record',
            ['training_record_task_tab.bmp'], threshold=.95)
    if not r.scheduler.wait_until_main(8):
        raise TrainingPending('修行录定向检查后尚未核实木叶主界面' if focused else '修行录退出后尚未核实木叶主界面')


def _scan_pages(r, body, label, prior, visit, *, collect_rewards, task=None, hint=None):
    """Keep one page history per visit. Only full scans certify the list end."""
    focused = hint is not None
    scope = dict(scope='task', task=task) if focused else {}
    seek_again = focused and hint != 0
    pages, rows, previous = [], {}, []
    claims_sent = repeated = 0
    last, counter_recheck = None, False
    phase = '检查可领奖目标' if collect_rewards else '复核目标列表'
    for index in range(72):
        yield
        if not focused:
            r.scheduler.check_input_pause()
        frame, evidence, data, current, masks = _observe_scan_page(r, body, label, index, prior, focused=focused)
        previous = merge_scan_page(rows, previous, current, masks, evidence)
        pages.append(dict(index=index, **scope, evidence=evidence, ocr=data, rows=current))
        if focused:
            selected = [row for row in current if row.get('task') == task and not row.get('identity_ambiguous')]
            if any(row.get('counter_candidate') and not row.get('progress_known') for row in selected):
                continue
            signature = tuple((row.get('text'), int(row.get('y', 0))) for row in current)
        else:
            selected = current
            r.event('training_scan_progress', task='training_record', observation=index+1, goals=len(rows),
                    detail=f'{phase}：第{index+1}次页面观察，已识别{len(rows)}项目标')
            signature = tuple((int(row.get('y', 0)), mask.tobytes() if mask is not None else row['text'])
                              for row, mask in zip(current, masks))
        repeated = repeated+1 if signature == last else 0
        last = signature
        # The full scan revisits a damaged counter once before scrolling.
        if not focused and not counter_recheck and any(row.get('counter_candidate') and
                not row.get('progress_known') and not row.get('completed') for row in current):
            counter_recheck = True
            continue
        counter_recheck = False
        if collect_rewards and any(claim_visible(r, row, frame, visit) for row in selected):
            claims_sent += 1
            if focused:
                TrainingPending.require(claims_sent <= MAX_REWARD_SWEEPS, '修行录连续解锁档位超过本次观察边界，保留原领奖凭据')
                seek_again = True
            last, repeated = None, 0
            continue  # Re-read the changed page before touching another row.
        if focused:
            pending = _pending_claims(r.record('training_record'))
            usable = all(row_terminal(row) or row.get('progress_known') and row['current'] < row['target']
                         and not row.get('claimed') and not row.get('claimable') for row in selected)
            if selected and usable and not pending and _confirm_rows(r, selected, frame, evidence, terminal=False):
                return selected, pages, claims_sent
            if pending and any(row.get('claimed') or row.get('claimable') for row in selected):
                raise TrainingPending('本任务原领奖结果仍待核实，未继续操作或重建目标')
            if not selected and seek_again:
                yield from _seek_record_top(r, body)
                seek_again = False
                rows, previous, last, repeated = {}, [], None, 0
                continue
        if repeated >= 2:
            if focused:
                break
            return list(rows.values()), pages, claims_sent
        scroll(r, body, -120, steps=8)
    raise TrainingPending('修行录本任务的新档位或最终灰态未确认，保留目标，不重复执行' if focused else
                          '修行录72次观察内未确认列表末尾或领取结果，保留未扫描目标')


def scan_steps(r,label,*,collect_rewards=False,_reward_pass=0,keep_open_after_claims=False):
    visit=uuid.uuid4().hex
    prior=_RowIndex(prior_goal_proofs(r))
    body,close=open_record(r)
    yield from _seek_record_top(r, body, focused=False)
    rows, pages, claims_sent = yield from _scan_pages(r, body, label, prior, visit, collect_rewards=collect_rewards)
    frame=r.scheduler.capture()
    TrainingPending.require(layout(r,frame), '修行录退出前页面未确认')
    claims=r.record('training_record').get('claims',{}) if collect_rewards else {}
    keep_open=(keep_open_after_claims and collect_rewards and claims_sent>0
               and not any(claim.get('status')!='done' for claim in claims.values()))
    if keep_open:
        r.event('training_scan_panel_reused',task='training_record',
                detail='本次领奖均已核实，沿当前任务页复核新档位，省略关闭再打开')
    else:
        _close_record(r, close)
    retry=False
    for rec in claims.values():
        attempts=rec.get('attempts',[])
        if rec.get('status')!='done' and attempts and attempts[-1]['visit']==visit:
            attempts[-1]['closed_verified']=True
            retry=retry or len(attempts)<2
    if collect_rewards:r.save()
    if retry and _reward_pass==0:
        r.event('training_reward_reenter',detail='领奖未确认；已退出并确认主界面，重新进入后核实同一目标再重试')
        following=yield from scan_steps(r,label+'_reenter',collect_rewards=True,_reward_pass=1)
        following['pages']=pages+following['pages']
        following['claims_sent']=claims_sent+following.get('claims_sent',0)
        return following
    return dict(rows=reconcile_claimed_rows(r,rows),pages=pages,scan_complete=True,
                scan_version=2,claims_sent=claims_sent,panel_open=keep_open,scope='full',at=hs.now_iso())


def drain_steps(iterator):
    while True:
        try:next(iterator)
        except StopIteration as result:return result.value


def scan(r,label,*,collect_rewards=False,_reward_pass=0,keep_open_after_claims=False):
    return drain_steps(scan_steps(r,label,collect_rewards=collect_rewards,_reward_pass=_reward_pass,
                                 keep_open_after_claims=keep_open_after_claims))


def refresh_goals(r,label):
    return drain_steps(refresh_goal_steps(r,label,scanner=scan))


def _pending_claims(rec):
    return [key for key,claim in rec.get('claims',{}).items() if claim.get('status')!='done']


def _retain_claims(rec, remaining, pending, reason):
    if pending:
        known = {row.get('key') for row in remaining}
        remaining.extend(dict(key=key, description=rec['claims'][key]['description'], task=None,
                              completed=False, reason=reason) for key in pending if key not in known)


def refresh_goal_steps(r,label,*,scanner=scan_steps):
    """Only a separate, complete scan after all claims may authorize new work.

    A claim can replace a tier or unlock a row on a page already visited. The
    collector's mixed snapshots are evidence of claims, never a task plan.
    Unknown receipts retain their original two-attempt budget in scan().
    """
    rec=r.record('training_record')
    checkpoint(r, rec, rewards_complete=False, phase='collecting_rewards')
    def stop(reason):
        collection['status']='pending'
        checkpoint(r, rec, status='pending', phase='claim_pending', task_completed=False)
        raise TrainingPending(reason)

    def observe(name, **options):
        result = scanner(r, name, **options)
        return result if scanner is scan else (yield from result)

    options = {'keep_open_after_claims':True} if scanner in (scan_steps,scan) else {}
    for sweep in range(1,MAX_REWARD_SWEEPS+1):
        collection=dict(label=label,sweep=sweep,status='collecting')
        checkpoint(r, rec, reward_collection=collection)
        collected=yield from observe(f'{label}_claim_{sweep}',collect_rewards=True,**options)
        TrainingPending.require(collected.get('scan_complete') is True, '修行录领奖列表尚未完整遍历，未生成日常计划')
        pending = _pending_claims(rec)
        unchanged=(collected.get('scan_version')==2 and collected.get('claims_sent')==0
                   and not pending and not any(row.get('claimable') for row in collected['rows']))
        collection.update(status='verified' if unchanged else 'rescanning',claim_scan_at=collected['at'],
                          reused_complete_scan=unchanged)
        if unchanged:
            fresh=collected
        else:
            checkpoint(r, rec, phase='scanning_after_rewards')
            fresh=yield from observe(f'{label}_fresh_{sweep}')
        TrainingPending.require(fresh.get('scan_complete') is True, '修行录领奖后的独立复扫未完成，未生成日常计划')
        if not unchanged:
            pending = _pending_claims(rec)
        claimable=[row for row in fresh['rows'] if row.get('claimable') and not row.get('completed')]
        collection.update(scan_at=fresh['at'],claimable=len(claimable),pending_claims=pending)
        rec.update(latest=fresh,remaining=[row for row in fresh['rows'] if not goal_complete(row)])
        if pending:
            _retain_claims(rec, rec['remaining'], pending, '原领奖结果仍未核实，暂停重新排日常')
            stop('修行录原领奖结果仍未核实，保留凭据并暂停重新排日常')
        if claimable:
            if any(not row.get('progress_known') or row.get('current')!=row.get('target') for row in claimable):
                stop('修行录仍有可领取目标，但领奖前计数未核实，暂停重新排日常')
            collection['status']='more_rewards';r.save()
            # Newly unlocked tiers are collected before any new task starts.
            continue
        collection['status']='verified'
        fresh['rewards_complete']=True
        checkpoint(r, rec, rewards_complete=True)
        r.event('training_rewards_cleared',sweeps=sweep,summary=goal_summary(fresh['rows']),
                detail=('完整扫描未发生领奖且无未决凭据，直接复用目标，省略重复全扫' if unchanged else
                        '全页领奖后已独立复扫，当前无可领取奖励及未决领奖凭据'))
        return fresh
    stop('修行录连续出现可领取目标，尚未确认领完，未生成日常计划')


def task_scan_hint(snapshot, task):
    pages = snapshot.get('pages', ())
    matches = [page.get('index', 0) for page in pages
               if page.get('scope', 'full') == 'full'
               and any(row.get('task') == task and not row.get('completed')
                       for row in page.get('rows', ()))]
    return min(matches, default=0)


def _seek_record_top(r, body, *, focused=True):
    # Ignore animated reward icons. Focused scans require a proven list origin.
    previous = None
    right = body[0]+350 if focused else min(body[2], body[0]+350)
    strip = (body[0]+25, body[1], right, body[3])
    for _ in range(10):
        current = hs.image_hash(r.scheduler.capture().crop(strip))
        if current == previous:
            return
        previous = current
        scroll(r, body, 120, steps=8)
        yield
    if focused:
        raise TrainingPending('修行录定向检查未确认列表顶部，未猜测目标行')


def scan_task_steps(r, task, label, snapshot):
    """Inspect one series at its unlock boundary; a moved row is searched once.

    The previous full snapshot remains evidence for other series. A final full
    scan, owned by the coordinator, is mandatory before all-goals completion.
    """
    body, close = open_record(r)
    yield from _seek_record_top(r, body)
    hint = task_scan_hint(snapshot, task)
    for _ in range(min(hint, 70)):
        scroll(r, body, -120, steps=8)
        yield
    result, pages, claims_sent = yield from _scan_pages(
        r, body, label + '_focused', _RowIndex(prior_goal_proofs(r)), uuid.uuid4().hex,
        collect_rewards=True, task=task, hint=hint)
    _close_record(r, close, focused=True)
    # Historical pages are immutable and retained by reference below. Deep-copy
    # only mutable plan data so changing a new goal never edits the prior scan.
    retained = [row for row in snapshot.get('rows', ()) if row.get('task') != task]
    combined = deepcopy(dict(snapshot, pages=None, rows=retained))
    combined['rows'].extend(result)
    combined.update(at=hs.now_iso(), scope='task', focused_task=task, rewards_complete=True,
                    full_scan_at=snapshot.get('full_scan_at', snapshot.get('at')),
                    scan_complete=True, scan_version=2)
    combined['pages'] = [*snapshot.get('pages', ())[-72:], *pages]
    combined.setdefault('task_scans', {})[task] = dict(at=combined['at'], claims_sent=claims_sent,
                                                      pages=len(pages), evidence=pages[-1]['evidence'])
    parent = r.record('training_record')
    checkpoint(r, parent, latest=combined, rewards_complete=True,
               remaining=[row for row in combined['rows'] if not goal_complete(row)])
    r.event('training_series_boundary_verified', task=task, claims_sent=claims_sent,
            detail='仅复核当前任务的新档位或最终灰态，其他任务沿用原完整扫描')
    return combined


def daily_plan(r,snapshot,order,day,attempted,errors):
    """Describe only this account's post-claim deficits; never sum overlapping goals."""
    from hyol_daily_tasks import calendar_task_plan
    from hyol_training_policy import quantity_plan, local_day, selected_arena_policy
    if (snapshot.get('scan_complete') is not True or snapshot.get('rewards_complete') is not True
            or any(row.get('claimable') and not row.get('completed') for row in snapshot.get('rows',[]))):
        raise TrainingPending('修行录尚未确认全页领完并独立复扫，未生成本号日常计划')
    rows=snapshot['rows']
    by_task = _goals_by_task(rows)
    calendar = calendar_task_plan(_ordered_tasks(by_task, order), day)
    tasks=[]
    policy = selected_arena_policy(r) if calendar['requested_tasks'] else None
    for task in calendar['requested_tasks']:
        goals=[dict(key=row['key'],description=row['description'],current=row['current'],
                    target=row['target'],remaining=row['target']-row['current'],evidence=row.get('evidence',''))
               for row in by_task[task]]
        record=getattr(r,'records',{}).get(task,{})
        extend=task=='arena' and task in attempted and additional_arena_goal(snapshot,record) is not None
        status=('not_open' if task in calendar['calendar_skipped'] else 'pending' if task in errors
                else 'checked' if task in attempted and not extend else 'ready')
        item=dict(task=task,status=status,goals=goals,**quantity_plan(
            task,goals,day or local_day(),policy))
        if task=='arena':
            wins = [goal['remaining'] for goal in goals if '获胜' in goal['description']]
            if wins:
                item['required_wins'] = max(wins)
            item['max_battles_per_run']=(None if getattr(r.scheduler,'arena_calendar_policy_enabled',False)
                                         else hs.ARENA_MAX_BATTLES_PER_RUN)
            remaining=getattr(r.scheduler,'arena_attempts_remaining',None)
            if callable(remaining):
                available=remaining(r.account)
                if type(available) is int:
                    item['attempts_remaining']=available
                    if available==0 and task not in errors:
                        item.update(status='deferred',reason='本轮竞技场已达3场，目标保留下次继续')
        tasks.append(item)
    account=getattr(r,'account',None)
    plan=dict(account=getattr(account,'name',''),execution_day=calendar['execution_day'],
              basis='after_rewards',snapshot_at=snapshot.get('at',''),
              rewards_complete=snapshot.get('rewards_complete') is True,tasks=tasks)
    return plan,calendar


def current_goal_rows(r):
    return current_goal_snapshot(r).get('rows',[])


def current_goal_snapshot(r):
    rec=r.record('training_record')
    return rec.get('latest',rec.get('before',{}))


def execute_supported(r,task):
    rec=r.record(task)
    if task=='arena' and complete(rec):
        extra=additional_arena_goal(current_goal_snapshot(r),rec)
        if extra:
            if rec.get('training_goal_request'):
                rec.setdefault('training_goal_request_history',[]).append(dict(
                    request=deepcopy(rec['training_goal_request']),evidence=rec.get('evidence',''),
                    finished_at=rec.get('finished_at','')))
            else:
                rec.setdefault('daily_completion_before_training',{key:rec[key] for key in (
                    'status','task_completed','home_returned','finished_at','completed','evidence') if key in rec})
            rec.update(status='pending',task_completed=False,home_returned=False)
            rec['training_goal_request']=extra
            r.save()
            r.event('training_arena_additional_goal',wins=extra['wins'],
                    detail='前一请求已完成；仅按领奖后新解锁档位的可靠缺口追加胜场，原请求与战斗凭据保留')
    if complete(rec):
        r.event('training_task_preserved',task=task,detail='本轮已有完成与回村记录')
        return
    original_tasks,original_current=r.selected_tasks,r.current
    original_accounts=getattr(r.scheduler,'accounts',None)
    original_arena=None
    if task=='arena':
        request=arena_goal_request(current_goal_rows(r),rec)
        if request:
            original_arena=r.arena_wins,r.arena_target_mode
            r.arena_wins,r.arena_target_mode=request['wins'],request['mode']
    r.selected_tasks=(task,);r.current=task
    checkpoint(r, rec, status='running')
    observation=r.scheduler.begin_task_observation(r.account,task)
    try:
        finished=rec.get('task_completed') is True
        if task=='ranking':finished=finished and rec.get('zero_verified') is True
        if task=='puzzle':
            from hyol_puzzle import progress_complete
            finished=finished and progress_complete(rec.get('puzzle'))
        if task=='daruma':
            from hyol_daruma_task import verified
            finished=finished and verified(rec)
        if finished and task=='survival':
            r.scheduler.reconcile_survival_result_confirmations(r.account)
        if not finished:getattr(r,task)()
        checkpoint(r, rec, task_completed=True)
        r.return_to_main()
        evidence=str(r.scheduler.save_raw_evidence(r.scheduler.capture(),r.account,'training_'+task+'_complete','verified'))
        rec.update(status='done',home_returned=True,evidence=evidence,finished_at=hs.now_iso(),last_error='')
    except Exception as exc:
        rec.update(status='pending',last_error=str(exc))
        raise
    finally:
        r.scheduler.end_task_observation(observation,complete=rec.get('task_completed',False))
        if original_accounts is not None:
            r.scheduler.accounts=original_accounts
        if original_arena is not None:r.arena_wins,r.arena_target_mode=original_arena
        r.selected_tasks=original_tasks;r.current=original_current;r.save()


def unresolved_supported_tasks(r):
    """Find this parent's original subtask receipts before navigating elsewhere."""
    records=getattr(r,'records',{})
    if not isinstance(records,dict) or not records:
        return ()
    accounts=getattr(getattr(r.scheduler,'state',None),'accounts',{})
    owner=accounts.get(r.account.name,{}) if isinstance(accounts,dict) else {}
    actions=owner.get('actions',{})
    result=[]
    pending = set(pending_action_tasks(actions, r.account.name, ACTION_ROUTES))
    for task in TASK_ORDER:
        record=records.get(task,{})
        active=record.get('active')
        pending_active=isinstance(active,dict) and active.get('status')!='done'
        pending_active=pending_active or (task=='escort' and bool(record.get('legs'))
                                         and not record.get('task_completed'))
        pending_phase=(record.get('status')=='pending'
                       and record.get('phase','ready') not in ('ready','new','done','verified'))
        if pending_active or pending_phase or task in pending:
            result.append(task)
    return tuple(result)


def run(r):
    if getattr(getattr(r,'scheduler',None),'training_cooperative_enabled',False):
        from hyol_training_coordinator import run_single
        return run_single(r)
    return run_legacy(r)


def run_legacy(r):
    from hyol_task_order import load as load_order
    rec=r.record('training_record')
    original=set(rec.get('planned_tasks',()))
    pending=unresolved_supported_tasks(r)
    attempted=set()
    TrainingPending.require(len(pending) <= 1, '多个原子任务仍有未决动作，未打开修行录或推断当前场景')
    for task in pending:
        if task not in original:
            raise TrainingPending(f'原{task}仍有未决任务，未打开修行录或执行其他目标')
        checkpoint(r, rec, status='pending', phase='resuming_supported', current_task=task)
        try:
            execute_supported(r,task)
            attempted.add(task)
        except hs.PendingError as exc:
            rec.update(status='pending',task_completed=False,last_error=str(exc))
            rec.setdefault('errors',{})[task]=str(exc)
            r.save()
            raise TrainingPending(f'先恢复修行录原{task}：{exc}') from exc
    checkpoint(r, rec, status='running', phase='collecting_rewards', task_completed=False, all_goals_complete=False,
               rewards_complete=False, daily_plan=dict(rewards_complete=False,tasks=[]))
    before=refresh_goals(r,'before')
    order=load_order(hs.ROOT)['order']['solo']
    day=getattr(getattr(getattr(r,'scheduler',None),'state',None),'day',None)
    day=day if isinstance(day,str) else None
    rec.update(before=before,before_summary=goal_summary(before['rows']),remaining=[row for row in before['rows'] if not goal_complete(row)],
               planned_tasks=[],errors={},current_task='')
    errors={};snapshot=before
    # Daily handlers keep their original journal. Arena alone can advance to
    # a higher proven tier, preserving every settled request's original budget.
    for _ in range(len(TASK_ORDER)+hs.ARENA_MAX_ATTEMPTS):
        plan,calendar=daily_plan(r,snapshot,order,day,attempted,errors)
        next_tasks=[item['task'] for item in plan['tasks'] if item['status']=='ready']
        checkpoint(r,rec,daily_plan=plan,latest=snapshot,next_tasks=next_tasks,
                   not_open_tasks=list(calendar['calendar_skipped']),
                   planned_tasks=list(dict.fromkeys((*rec['planned_tasks'],*calendar['effective_tasks']))),
                   phase='executing' if next_tasks else 'rechecked',errors=errors)
        r.event('training_plan_detected',tasks=next_tasks,summary=goal_summary(snapshot['rows']),plan=plan,
                detail='已领完奖励；按该账号最新目标缺口安排日常，每完成一项重新领取并计算')
        if not next_tasks:break
        task=next_tasks[0]
        attempted.add(task)
        checkpoint(r, rec, current_task=task)
        r.event('training_supported_task_started',task=task)
        try:
            execute_supported(r,task)
        except (hs.AccountOffline,hs.BattleStalled):
            raise
        except hs.PendingError as exc:
            errors[task]=str(exc)
            if (unresolved_supported_tasks(r)
                    or not r.scheduler.main_ready(r.scheduler.capture())):
                checkpoint(r, rec, status='pending', errors=errors)
                raise TrainingPending(f'修行录支持任务{task}待核实：{exc}') from exc
        checkpoint(r, rec, phase='collecting_rewards', errors=errors, current_task='')
        snapshot=refresh_goals(r,'after_'+task)
        checkpoint(r, rec, after=snapshot, after_summary=goal_summary(snapshot['rows']))
    else:
        errors['planning']='本轮连续解锁目标达到观察上限，保留当前新档位，下次按原凭据继续'
    after=snapshot
    for row in after['rows']:
        if row.get('task') in calendar['calendar_skipped'] and not row.get('completed'):
            row['reason']='执行日活动未开放，保留待处理'
        elif (row.get('task') in attempted and not row.get('completed')
                and not row.get('claimable') and row.get('task') not in errors):
            row['reason']='本轮对应任务已执行，修行录目标仍未达成'
    remaining=[row for row in after['rows'] if not goal_complete(row)]
    _retain_claims(rec, remaining, _pending_claims(rec), '原领奖结果仍未核实；最多两次且重试前重新进入')
    checkpoint(r,rec,after=after,after_summary=goal_summary(after['rows']),remaining=remaining,errors=errors,
               phase='pending' if remaining or errors else 'verified',
               supported_tasks_complete=not errors,all_goals_complete=not remaining and not errors)
    r.event('training_goals_rechecked',completed=sum(row.get('completed') is True for row in after['rows']),remaining=len(remaining),
            detail='；'.join(row['description'] for row in remaining[:6]))
    if remaining or errors:
        checkpoint(r, rec, status='pending', task_completed=False)
        raise TrainingPending(f'修行录已复查：{len(remaining)}项目标待完成或领奖；支持任务已优先处理，详见逐号记录')
