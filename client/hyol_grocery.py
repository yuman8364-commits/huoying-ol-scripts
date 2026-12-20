"""Selected moon-seal goods only, with durable quotes and stock/balance reconciliation."""
import re
import time
import uuid
from functools import lru_cache

import numpy as np
from PIL import Image, ImageOps
from hyol_bond_goals import digit_columns, digit_variants, exact_digits
from hyol_daily_common import checkpoint, run_with_task_deadline
from hyol_team_controls import captain_proof
from hyol_vision import channel_bounds
import hyol_ocr
import hyol_scheduler as hs
from hyol_errors import TaskUnavailable

ITEMS = {
    'practice_potion': ('修行药水', 200), 'secret_pages': ('秘卷残页', 300),
    'myoboku_harvest': ('妙木山的收获', 200), 'myoboku_training': ('妙木山的训练', 200),
    'myoboku_orb': ('妙木山的灵球', 200), 'cultivation_ticket': ('修炼券', 200),
    'mantra_elixir': ('真言合剂', 400),
}
TITLE = 'grocery_title_current.bmp'
TITLE_ROI = (800, 80, 1110, 190)
TOOLBAR = (1400, 890, 1910, 1030)
BALANCE = (714, 209, 779, 226)
BODY = (500, 260, 1345, 970)


def validate_items(items):
    if (not isinstance(items, (list, tuple)) or any(type(x) is not str or x not in ITEMS for x in items)
            or len(set(items)) != len(items)):
        raise ValueError('杂货屋商品选择无效')
    return tuple(code for code in ITEMS if code in items)


def _compact(value):
    return ''.join(value.split())


def text(image):
    data = hyol_ocr.recognize(image)
    return _compact(data.get('text') or ''.join(row.get('text', '') for row in data.get('lines', [])))


def _button(data, box, labels, dx, dy):
    hits = [(int(box[0] + min(w['x'] for w in row['words']) + dx),
             int(box[1] + min(w['y'] for w in row['words']) + dy))
            for row in data.get('lines', ()) if row.get('words') and _compact(row.get('text', '')) in labels]
    return hits[0] if len(hits) == 1 else None


def _white(image, threshold):
    low, high = channel_bounds(image)
    return (low > threshold) & (high - low < 35)


def number(image, *, threshold=190):
    mask = _white(image, threshold)
    groups = digit_columns(mask)
    if not 1 <= len(groups) <= 9 or any(len(group) > 12 for group in groups):
        return None
    rows = np.flatnonzero(mask.any(axis=1))
    if rows[-1] - rows[0] >= 18:
        return None
    digits = exact_digits(mask, groups, number_glyphs())
    if digits is not None:
        return int(digits)
    glyph = mask[rows[0]:rows[-1]+1, groups[0].start:groups[-1].stop]
    reference=hs.ASSETS/'grocery_quantity_one.bmp'
    if reference.is_file():
        with Image.open(reference) as image:
            ref = np.asarray(image.convert('L')) > 127
        if ref.shape==glyph.shape and np.array_equal(ref,glyph):return 1
    clean=ImageOps.expand(Image.fromarray(np.where(mask,0,255).astype('uint8')),12,fill=255)
    clean=clean.resize((clean.width*2,clean.height*2))
    value = text(clean)
    return int(value) if re.fullmatch(r'\d{1,9}', value) and len(value)==len(groups) else None


@lru_cache(maxsize=1)
def number_glyphs():
    return digit_variants(hs.ASSETS / 'grocery_number_glyphs.json', required=True)


def stock_number(value):
    match = re.fullmatch(r'库存[:：]?(\d{1,4})', _compact(value))
    return int(match[1]) if match else None


def purchase_quantity(stock, balance, price):
    if any(type(v) is not int for v in (stock, balance, price)) or not 0 <= stock <= 999 or balance < 0 or price <= 0:
        raise hs.PendingError('商品库存、价格或月之印余额未可靠识别')
    return stock if stock * price <= balance else 0


def _valid_quote(quote):
    return (isinstance(quote, dict) and isinstance(quote.get('code'), str) and quote['code'] in ITEMS
            and all(type(quote.get(k)) is int for k in ('price', 'quantity', 'stock', 'balance'))
            and quote['price'] == ITEMS[quote['code']][1] and 0 < quote['quantity'] <= quote['stock'] <= 999
            and quote['price'] * quote['quantity'] <= quote['balance'])


def reconciled(quote, offer, balance):
    return (_valid_quote(quote) and isinstance(offer, dict) and offer.get('code') == quote['code']
            and type(offer.get('price')) is int and offer['price'] == quote['price']
            and type(offer.get('stock')) is int and offer['stock'] == quote['stock'] - quote['quantity']
            and type(balance) is int and balance == quote['balance'] - quote['quantity'] * quote['price'])


def _quantity_box(offer):
    x, y = offer['x'], offer['y']
    return x - 25, y + 69, x + 29, y + 105


class Grocery:
    def __init__(self, runner):
        self.r, self.s, self.account = runner, runner.scheduler, runner.account
        self.selected = validate_items(getattr(self.s, 'grocery_items', ()))
        self.rec, self.ledger = runner.record('grocery'), None
        self.deadline=time.monotonic()+600

    def check(self):
        self.s.check_stop()
        hs.pending_if(time.monotonic()>getattr(self,'deadline',float('inf')), '杂货屋本次处理已到10分钟上限，保留当前报价与原操作')

    def save(self):
        (self.ledger if self.ledger is not None else self.r).save()

    def ready(self, frame):
        return hs.visible(self.s, TITLE, TITLE_ROI, frame)

    def click_asset(self, name, roi, label, *, irreversible=False, predicate=None):
        self.check()
        from hyol_identity_overlays import clear_hover_preview
        clear_hover_preview(self.s)
        frame = self.s.capture()
        if name in ('grocery_scroll_up.bmp','grocery_scroll_down.bmp'):
            box = (1352,255,1375,284) if name.endswith('_up.bmp') else (1352,934,1375,958)
            with Image.open(hs.ASSETS/name) as im:
                mask = _white(im, 180)
            def verified(current):
                return self.ready(current) and mask.sum() >= 10 and np.array_equal(mask, _white(current.crop(box), 180))
            if not verified(frame):raise hs.PendingError('杂货屋滚动箭头未确认')
            self.s.click_point(self.account,(box[0]+box[2])//2,(box[1]+box[3])//2,label,
                               [TITLE,'grocery_close_current.bmp'],frame_predicate=verified)
            return
        ok, _, x, y = self.s.template(name, roi, frame, threshold=.96)
        hs.require_observation(ok, '杂货屋控件未确认：' + name)
        with hs.Image.open(hs.ASSETS / name) as im:
            width, height = im.size
        self.s.click_point(self.account, x + width//2, y + height//2, label, [TITLE],
                           irreversible=irreversible, frame_predicate=lambda f:
                           hs.visible(self.s, name, (x-2,y-2,x+width+2,y+height+2), f, threshold=.96)
                           and (predicate(f) if predicate else True))

    def open(self):
        frame = self.s.capture()
        if not self.ready(frame):
            hs.require_observation(self.s.main_ready(frame), '杂货屋入口前尚未确认主界面')
            ok, _, x, y = self.s.template('grocery_toolbar.bmp', TOOLBAR, frame, threshold=.96)
            options = {}
            if ok:
                point = (x + 28, y + 25)
                options['frame_predicate'] = lambda f: hs.visible(
                    self.s, 'grocery_toolbar.bmp', (x-2, y-2, x+60, y+65), f, threshold=.96)
            else:
                point = _button(hyol_ocr.recognize(frame.crop(TOOLBAR)), TOOLBAR, ('杂货屋',), 20, 5)
                hs.require_observation(point, '主界面杂货屋按钮未唯一识别')
            self.s.click_point(self.account, *point, 'grocery_entry', ['anchor_top_menu.bmp'], **options)
            hs.require_observation(self.s.wait_template(TITLE, TITLE_ROI, 12), '杂货屋页面未打开')
        self.click_asset('grocery_moon_tab.bmp', (1310,110,1470,205), 'grocery_moon_tab')
        self.s.wait_interruptible(.4)

    def balance(self, frame):
        ok, _, x, y = self.s.template('grocery_moon_balance.bmp', (640,190,820,245), frame, threshold=.96)
        if not ok or not self.ready(frame):
            return None
        return number(frame.crop((x+29,y+5,x+94,y+22)),threshold=210)

    def offer(self, code, frame):
        ok, _, x, y = self.s.template('grocery_item_'+code+'.bmp', BODY, frame, threshold=.96)
        if not ok or y + 115 > 958 or not self.ready(frame):
            return None
        good, _, cx, cy = self.s.template('grocery_moon_price.bmp', (x+40,y-10,x+135,y+45), frame, threshold=.96)
        hs.require_observation(good, ITEMS[code][0]+'未确认使用月之印')
        price = number(frame.crop((cx+27,cy-3,cx+90,cy+23)))
        stock = stock_number(text(frame.crop((cx-2,cy+23,cx+94,cy+50))))
        if stock is None and hs.visible(self.s, 'grocery_stock_label.bmp',(cx-5,cy+20,cx+40,cy+51),frame,threshold=.96):
            stock=number(frame.crop((cx+29,cy+23,cx+94,cy+50)))
        hs.require_observation(type(price) is int and price == ITEMS[code][1] and type(stock) is int,
                               ITEMS[code][0]+'价格或库存未确认，未提交购买')
        return dict(code=code, x=x, y=y, price=price, stock=stock)

    def seek(self, code):
        # Inspect the current shelf first; adjacent selected goods share a page.
        current=self.offer(code,self.s.capture())
        if current is not None:return current
        for direction in ('down', 'up'):
            previous = None
            for _ in range(64):
                from hyol_identity_overlays import clear_hover_preview
                clear_hover_preview(self.s)
                frame = self.s.capture()
                offer = self.offer(code, frame)
                if offer is not None:
                    return offer
                current = hs.image_hash(frame.crop(BODY))
                if current == previous:
                    break
                previous = current
                self.click_asset('grocery_scroll_'+direction+'.bmp', (1345,248,1380,975), 'grocery_scroll_'+direction)
                self.s.wait_interruptible(.15)
        raise TaskUnavailable(ITEMS[code][0]+'当前商品列表中未找到，已保留未购买状态')

    def set_quantity(self, offer, quantity):
        x, y = offer['x'], offer['y']
        box = _quantity_box(offer)
        current = number(self.s.capture().crop(box))
        hs.require_observation(type(current) is int and 1 <= current <= 999, '购买数量框未识别，未点击购买')
        direction = 'up' if current < quantity else 'down'
        for _ in range(abs(quantity-current)):
            self.click_asset('grocery_quantity_'+direction+'.bmp', (x+24,y+60,x+65,y+112),
                             'grocery_quantity_'+direction,
                             predicate=lambda f: self.offer(offer['code'], f) == offer)
        hs.pending_if(number(self.s.capture().crop(box)) != quantity, '购买数量未达到所选库存，未提交购买')

    def confirmation(self, frame, quote):
        box = (550,300,1390,820)
        data = hyol_ocr.recognize(frame.crop(box))
        content = _compact(data.get('text', ''))
        name = ITEMS[quote['code']][0]
        qty, total = quote['quantity'], quote['quantity'] * quote['price']
        amounts = set(re.findall(r'\d+', content))
        if name not in content or '月之印' not in content or not {str(qty), str(total)} <= amounts:
            return None
        return _button(data, box, ('确定', '确认购买'), 15, 8)

    def _payment(self, frame, quote):
        try:
            offer, balance = self.offer(quote['code'], frame), self.balance(frame)
        except hs.PendingError:
            return None
        return (offer, balance) if reconciled(quote, offer, balance) else None

    def settle(self, tx):
        if tx.get('phase')=='done':return
        hs.require_observation(_valid_quote(tx.get('quote')), '原购买报价缺失或数量、价格无效，保留原凭据')
        quote, code = tx['quote'], tx['quote']['code']
        buy, confirm = tx['action'], tx['action']+'_confirm'
        for _ in range(8):
            self.check()
            frame = self.s.content_guard(self.account,[TITLE])
            point = self.confirmation(frame, quote)
            if point:
                if self.s.state.action_status(self.account.name, buy) == 'pending':
                    self.s.commit_action(self.account, buy, '已确认原购买报价弹窗，尚未确认付款')
                if self.s.state.action_status(self.account.name, confirm) == 'new':
                    checkpoint(self, tx, phase='confirming')
                    self.s.click_point(self.account, *point, confirm, [TITLE], irreversible=True,
                                       frame_predicate=lambda f: self.confirmation(f, quote) == point)
                    self.save()
            else:
                if payment := self._payment(frame, quote):
                    offer, balance = payment
                    self.s.wait_interruptible(.3)
                    fresh = self.s.capture()
                    second = self._payment(fresh, quote)
                    if (hs.image_hash(frame.crop(BALANCE)) != hs.image_hash(fresh.crop(BALANCE))
                            or not self.s.verify_identity(self.account, fresh)[0] or not second):
                        continue
                    proof = captain_proof(self.r, fresh, f'grocery_{code}_purchased')
                    for action in (buy, confirm):
                        if self.s.state.action_status(self.account.name, action) == 'pending':
                            self.s.commit_action(self.account, action, '库存与月之印余额变化一致：'+proof)
                    tx.update(phase='done', evidence=proof, balance_after=balance, stock_after=offer['stock'])
                    self.rec['purchased'][code] = self.rec['purchased'].get(code, 0) + quote['quantity']
                    self.save()
                    original=tx.get('origin_run')!=getattr(getattr(self.s,'diagnostics',None),'identifier',None)
                    self.r.event('grocery_purchase_reconciled' if original else 'grocery_purchase_verified',
                                 task='grocery', item=code, quantity=quote['quantity'],evidence=proof,
                                 detail=f'{ITEMS[code][0]}'+('原购买' if original else '本次购买')+f'{quote["quantity"]}个，库存和月之印扣款已核实')
                    return
            self.s.wait_interruptible(.4)
        raise hs.PendingError('杂货屋原购买结果尚未核实，保留原凭据，不重复购买')

    def run(self):
        if not self.selected:
            raise TaskUnavailable('杂货屋尚未选择商品；请在桌面二级设置中选择，本次未购买')
        from hyol_current_team_state import CurrentTeamLedger
        self.ledger = CurrentTeamLedger(self.r, 'grocery', dict(currency='moon'))
        self.rec = self.ledger.record
        self.rec.setdefault('transactions', [])
        self.rec.setdefault('purchased', {})
        checkpoint(self, self.rec, task_completed=False, home_returned=False, phase='shopping', status='running',
                   unavailable_items={}, selected_items=list(self.selected), evaluated_items={}, budget_skipped_items={})
        pending = [tx for tx in self.rec['transactions'] if tx.get('phase') not in ('done','not_sent')]
        if len(pending)>1:raise hs.PendingError('存在多项原购买未决，保留全部凭据并停止购买')
        if pending:
            tx=pending[0]
            hs.require_observation(_valid_quote(tx.get('quote')) and tx.get('action'), '原购买报价缺失或数量、价格无效，保留原凭据')
            if all(self.s.state.action_status(self.account.name, tx['action'] + suffix) == 'new' for suffix in ('', '_confirm')):
                checkpoint(self, tx, phase='not_sent', reason='原意图保存后没有发送购买输入，重新核对当前报价')
            else:
                frame=self.s.capture()
                if not self.ready(frame) and self.s.main_ready(frame):
                    self.open();self.seek(tx['quote']['code'])
                self.settle(tx)
        self.open()
        for code in self.selected:
            self.s.check_stop()
            try:
                offer = self.seek(code)
                frame=self.s.content_guard(self.account,[TITLE]);balance = self.balance(frame)
                before_balance=hs.image_hash(frame.crop(BALANCE))
                self.s.wait_interruptible(.3)
                fresh=self.s.capture()
                hs.require_observation(type(balance) is int and self.balance(fresh) == balance
                                       and hs.image_hash(fresh.crop(BALANCE)) == before_balance,
                                       '月之印余额未稳定，等待公告或遮挡消失后继续；未购买')
                quantity = purchase_quantity(offer['stock'], balance, offer['price'])
                terms = dict(stock=offer['stock'], price=offer['price'], balance=balance, quantity=quantity)
                if not quantity:
                    current = self.offer(code, fresh)
                    hs.require_observation(current and all(current[k] == offer[k] for k in ('code', 'stock', 'price')),
                                           '跳过购买前库存或价格变化，保留本项待核实')
                    reason='stock_empty' if offer['stock']==0 else 'insufficient_balance'
                    proof = captain_proof(self.r, fresh, f'grocery_{code}_{reason}')
                    evaluated = dict(terms, reason=reason, evidence=proof)
                    self.rec['evaluated_items'][code]=evaluated
                    if reason=='insufficient_balance':self.rec['budget_skipped_items'][code]=evaluated
                    self.save()
                    self.r.event('grocery_stock_empty' if reason=='stock_empty' else 'grocery_budget_skipped',
                        task='grocery',item=code,evidence=proof,
                        detail=ITEMS[code][0]+('库存已为零' if reason=='stock_empty' else '整项库存总价超过月之印余额，已按设置跳过，未购买'))
                    continue
                self.set_quantity(offer, quantity)
                fresh = self.s.capture()
                hs.require_observation(self.offer(code, fresh) == offer and self.balance(fresh) == balance,
                                       '购买前库存或余额变化，未按旧报价下单')
                quote = dict(terms, code=code, balance_hash=hs.image_hash(fresh.crop(BALANCE)))
                tx = dict(quote=quote, phase='intent', action='grocery_buy_'+code+'_'+uuid.uuid4().hex[:12],
                          origin_run=self.s.diagnostics.identifier,
                          before_evidence=captain_proof(self.r, fresh, f'grocery_{code}_quote', 'before'))
                self.rec['transactions'].append(tx); self.save()
                self.click_asset('grocery_buy.bmp', (offer['x']+50,offer['y']+60,offer['x']+165,offer['y']+115),
                                 tx['action'], irreversible=True,
                                 predicate=lambda f: self.offer(code, f) == offer
                                 and self.balance(f) == quote['balance']
                                 and hs.image_hash(f.crop(BALANCE))==quote['balance_hash']
                                 and number(f.crop(_quantity_box(offer))) == quantity)
                self.save()
                self.settle(tx)
                self.rec['evaluated_items'][code] = dict(terms, reason='purchased', evidence=tx['evidence'],
                                                         balance_after=tx['balance_after'])
                self.save()
            except TaskUnavailable as exc:
                self.rec['unavailable_items'][code] = str(exc); self.save()
                self.r.event('grocery_item_unavailable', task='grocery', item=code, detail=str(exc))
        self.click_asset('grocery_close_current.bmp', (1570,110,1660,205), 'grocery_close')
        self.r.return_to_main()
        checkpoint(self, self.rec, home_returned=True, phase='ready')
        if self.rec['unavailable_items']:
            raise TaskUnavailable('；'.join(self.rec['unavailable_items'].values()))
        hs.pending_if(set(self.rec['evaluated_items'])!=set(self.selected), '所选商品尚未逐项核实，保留待处理')


def run(runner):
    raise TaskUnavailable('杂货屋购买已按用户要求暂缓，本版不执行购买；原报价、扣款凭据和未决记录保留')


def _run_preserved_purchase(runner):
    # Tiny spinner changes are below the generic idle threshold. All input guards stay active.
    return run_with_task_deadline(runner, lambda r: Grocery(r).run())
