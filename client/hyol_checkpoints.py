"""Shared task ledgers and durable, evidence-based cross-day continuations."""
from __future__ import annotations

from bisect import bisect_left
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re


class CheckpointError(ValueError):
    pass


def decode_checkpoint(path, raw):
    """Validate exactly the bytes used to identify a durable snapshot."""
    if raw is None:
        return {}
    try:
        value = json.loads(raw.decode('utf-8'))
    except ValueError as exc:
        raise CheckpointError(f'断点无法读取，保留原文件：{path}') from exc
    if not isinstance(value, dict):
        raise CheckpointError(f'断点格式异常，保留原文件：{path}')
    return value


def read_checkpoint(path, *, with_bytes=False):
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raw = None
    except (OSError, ValueError) as exc:
        raise CheckpointError(f'断点无法读取，保留原文件：{path}') from exc
    value = decode_checkpoint(path, raw)
    return (value, raw) if with_bytes else value


def complete(record):
    return (isinstance(record, dict) and record.get('status') == 'done'
            and record.get('task_completed') is True and record.get('home_returned') is True)


def merge_records(records):
    """Unverified disagreement survives migration; a legacy 'done' alone is insufficient."""
    merged = {}
    for source, ledger in records:
        for task, incoming in ledger.items():
            if not isinstance(incoming, dict) or task.startswith('_'):
                continue
            value = deepcopy(incoming)
            if value.get('status') == 'done' and not complete(value):
                value.update(status='pending', last_error='旧完成记录缺少结果和回村证据')
            old = merged.get(task)
            if old is None or old.get('status', 'new') == 'new':
                merged[task] = value
            elif value.get('status', 'new') != 'new' and old != value:
                # Never move a persisted treasure deadline forward during migration.
                deadlines = [row for row in (old, value) if row.get('deadline_at') is not None]
                chosen = min(deadlines, key=lambda row: row['deadline_at']) if deadlines else old
                chosen = deepcopy(chosen)
                if not (complete(old) and complete(value)):
                    chosen.update(status='pending', task_completed=False,
                                  last_error='入口断点存在不同记录，需要原流程对账')
                    chosen['checkpoint_conflict'] = [old, value]
                merged[task] = chosen
            merged[task].setdefault('checkpoint_sources', [])
            if str(source) not in merged[task]['checkpoint_sources']:
                merged[task]['checkpoint_sources'].append(str(source))
    return merged


TASK_SUFFIXES = ('_tasks.json', '_multi_solo.json', '_daily_client.json', '_team_client.json')


def load_tasks(state, name):
    restore = getattr(state, 'restore_history', True)
    if restore:
        from hyol_history import is_isolated
        isolated = read_checkpoint(state.directory / 'historical_isolations.json')
    account_path = state.account_paths[name]
    path = account_path.with_name(account_path.stem + TASK_SUFFIXES[0])
    if not restore or path.exists():
        return path, read_checkpoint(path)
    sources = (account_path.with_name(account_path.stem + suffix) for suffix in TASK_SUFFIXES[1:])
    records = merge_records([(source, read_checkpoint(source)) for source in sources])
    # Read the newest dated ledger per task, including completed records that
    # supersede older pending snapshots. Daily completed counters are not copied.
    seen = {key for key, value in records.items() if value.get('status', 'new') != 'new'}
    for directory in sorted(state.directory.glob('????-??-??'), reverse=True):
        if not directory.is_dir() or directory.name >= state.day:
            continue
        sources = [source for suffix in TASK_SUFFIXES
                   if (source := directory / (account_path.stem + suffix)).exists()]
        if not sources:
            continue
        # A canonical journal supersedes alternate entrances. Never open stale secondary files.
        canonical = sources[0].name == path.name
        snapshots = [(p, read_checkpoint(p)) for p in (sources[:1] if canonical else sources)]
        previous = snapshots[0][1] if canonical else merge_records(snapshots)
        for task, rec in previous.items():
            if task in seen or not isinstance(rec, dict) or task.startswith('_'):
                continue
            seen.add(task)
            task_sources = [(source, ledger) for source, ledger in snapshots if task in ledger]
            if task_sources and all(is_isolated(isolated, source, 'task:'+task, ledger[task])
                                    for source, ledger in task_sources):
                continue
            if complete(rec) or rec.get('status', 'new') == 'new':
                continue
            records[task] = deepcopy(rec)
            records[task].update(status='pending', continuation_day=directory.name,
                                 task_completed=False)
    return path, records


def action_family(action):
    network = re.fullmatch(r'(.+)_network_\d+', action)
    if network:
        action = network.group(1)
    for prefixes in (('arena_', 'daily_arena_'), ('ranking_', 'daily_ranking_'),
                     ('survival_', 'daily_survival_'), ('treasure_', 'daily_treasure_'),
                     ('sealed_',), ('daruma_', 'daily_weekend_', 'puzzle_'),
                     ('inventory_', 'mail_capacity_')):
        if action.startswith(prefixes):
            return prefixes
    return (action,)


def guard_legacy_local_unresolved(scheduler):
    """Changing the shared ledger must never abandon unidentifiable local intent."""
    if getattr(scheduler, 'run_context', None):
        return
    import hyol_scheduler as hs
    shared = Path(getattr(scheduler, 'shared_state_directory', hs.STATE_DIR)).resolve()
    local = hs.STATE_DIR.resolve()
    if shared == local or not local.exists():
        return
    resolved = read_resolutions(shared)
    from hyol_history import is_isolated,isolate_local_anonymous
    isolate_local_anonymous(scheduler)
    isolated = read_checkpoint(shared / 'historical_isolations.json')
    rows = []
    for path in local.rglob('*.json'):
        data = read_checkpoint(path)
        if not str(data.get('account', '')).startswith('当前窗口标签'):
            continue
        pending = [key for key, value in data.get('actions', {}).items()
                   if isinstance(value, dict) and value.get('status') == 'pending'
                   and source_token(path, key, value) not in resolved
                   and not is_isolated(isolated,path,key,value)]
        if pending:
            rows.append({'source':str(path), 'account':data['account'], 'actions':pending})
    if rows:
        report = hs.LOGS / 'legacy_checkpoint_unlinked.json'
        hs.atomic_json(report, {'status':'pending', 'sources':rows,
                               'detail':'原本地匿名未决动作保留，须核实角色和原结果后才能关联共享账本'})
        raise hs.PendingError('旧入口有未关联角色的匿名断点，未重启任务；先对账原结果：'+str(report))


def source_token(path, action, record, *, resolved_path=None):
    if record.get('origin', {}).get('token'):
        return record['origin']['token']
    value = (resolved_path or str(Path(path).resolve())) + '|' + action + '|' + str(record.get('updated_at', ''))
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _action_identity(record):
    token = record.get('origin', {}).get('token')
    return ('origin', token) if token else ('legacy', json.dumps(
        record, sort_keys=True, ensure_ascii=False, separators=(',', ':')))


def action_versions(record):
    """Return independent copies of the distinct intents in a conflict tree."""
    return [{k: deepcopy(v) for k, v in row.items()} for row in _action_views(record)]


def _action_views(record):
    """Validate every child in source order. Nested evidence is read-only here."""
    if isinstance(record, dict) and 'checkpoint_conflict' not in record and 'origin' not in record:
        return [dict(record)]  # One local receipt has no other version to compare.
    pending = [record]
    versions, seen = [], set()
    while pending:
        value = pending.pop()
        if not isinstance(value, dict):
            raise CheckpointError('动作冲突记录格式异常，保留原文件')
        version = dict(value)
        conflict = version.pop('checkpoint_conflict', None)
        identity = _action_identity(version)
        if identity not in seen:
            seen.add(identity)
            versions.append(version)
        if conflict is not None:
            pending.extend(reversed(conflict) if isinstance(conflict, list) else (conflict,))
    return dedupe_action_context(versions) if len(versions) > 1 else versions


def dedupe_action_context(versions):
    """A historical context copy is the same intent as its proven source."""
    def clean(row):
        return {k: v for k, v in row.items() if k not in ('origin', 'continuation_context')}

    def context(row):
        day = row.get('continuation_context')
        return day if isinstance(day, str) and not row.get('origin') else None

    days = {day: [] for row in versions if (day := context(row))}
    if not days:
        return list(versions)
    for row in versions:
        path = row.get('origin', {}).get('path')
        if path and (day := Path(path).parent.name) in days:
            days[day].append(clean(row))
    return [row for row in versions if not (day := context(row)) or clean(row) not in days[day]]


def combine_action_versions(versions):
    """Keep remaining intents distinct after exact historical versions are archived."""
    if not versions:
        return None
    versions = dedupe_action_context(deepcopy(versions))
    pending = [i for i, row in enumerate(versions) if row.get('status') == 'pending']
    primary = pending[0] if pending else max(
        range(len(versions)), key=lambda i: str(versions[i].get('updated_at', '')))
    result = versions.pop(primary)
    if versions:
        result['checkpoint_conflict'] = versions
    return result


def merge_pending_action(present, carried):
    """Repeated recovery is idempotent; a conflict never becomes a new budget."""
    primary = present if present.get('status') == 'pending' else carried
    secondary = carried if primary is present else present
    merged = action_versions(primary)
    if secondary:
        # Each input is already unique internally. Only compare across them.
        known = {_action_identity(value) for value in merged}
        merged.extend(value for value in action_versions(secondary) if _action_identity(value) not in known)
        merged = dedupe_action_context(merged)
    result = merged[0]
    if len(merged) > 1:
        result['checkpoint_conflict'] = merged[1:]
    return result


def restore_navigation(current, history, canonical_name, unique=True):
    """Carry the newest unfinished navigation without replaying old requests.

    A current-day record is authoritative. The first historical record per
    navigation key decides whether older pending work is still unresolved;
    a newer done record is a tombstone, not permission to copy old pending.
    """
    if re.fullmatch(r'(当前窗口标签\d+|第\d+标签|标签\d+|当前窗口)', canonical_name):
        return
    navigation = current.get('navigation', {})
    if not isinstance(navigation, dict):
        raise CheckpointError('导航记录格式异常，保留原断点')
    seen = {key for key, value in navigation.items()
            if isinstance(value, dict) and value.get('status') in ('pending', 'done')}
    for path, previous in reversed(history):
        old_navigation = previous.get('navigation', {})
        if not isinstance(old_navigation, dict):
            raise CheckpointError(f'导航记录格式异常：{path}')
        for key in ('hot_spring_exit', 'return_leaf'):
            if key in seen:
                continue
            record = old_navigation.get(key)
            if record is None:
                continue
            if not isinstance(record, dict):
                raise CheckpointError(f'导航阶段格式异常：{path}')
            status = record.get('status')
            if status not in ('pending', 'done'):
                continue
            seen.add(key)
            if status == 'done':
                continue
            if not unique:
                raise CheckpointError('导航断点的实名账号映射不唯一，禁止恢复')
            carried = deepcopy(record)
            carried.setdefault('source_day', record.get('continuation_day', path.parent.name))
            carried.setdefault('continuation_day', path.parent.name)
            carried.setdefault('source_path', str(path))
            current.setdefault('navigation', {})[key] = carried


def _has_prefix(keys, prefix):
    """Check all sorted action names under one prefix without rescanning them."""
    i = bisect_left(keys, prefix)
    return i < len(keys) and keys[i].startswith(prefix)


def _continuation_groups(previous, current, pending):
    """Place each context before the earliest pending action with its prefix."""
    groups = [[] for _ in pending]
    if not pending:
        return groups
    first = {}
    for i, key in enumerate(pending):
        for prefix in action_family(key):
            first.setdefault(prefix, i)
    lengths = {len(prefix) for prefix in first}
    for key, row in previous.items():
        if key not in current and isinstance(row, dict) and row.get('status') != 'pending':
            group = min(first.get(key[:n], len(groups)) for n in lengths)
            if group < len(groups):
                groups[group].append((key, row))
    return groups


def _retry_count(record, path):
    # Preserve excess counts for the retry gate to block, never reset them.
    if not isinstance(record, dict) or type(record.get('attempts')) is not int or record['attempts'] < 0:
        raise CheckpointError(f'网络重试次数格式异常：{path}')
    return record['attempts']


def restore_actions(state):
    """Carry pending intent and its original flow context, never yesterday's module completion."""
    resolved = read_resolutions(state.directory)
    from hyol_history import is_isolated
    isolated = read_checkpoint(state.directory / 'historical_isolations.json')
    from collections import Counter
    aliases = getattr(state, 'aliases', {})
    counts = Counter(aliases.get(name, name) for name in state.accounts)
    for name, current in state.accounts.items():
        stem = state.account_paths[name].stem
        actions = current.setdefault('actions', {})
        canonical_name = aliases.get(name, name)
        history = []
        for path in sorted(state.directory.glob(f'????-??-??/{stem}.json')):
            if path.parent.name >= state.day:
                continue
            previous = read_checkpoint(path)
            if previous.get('account') != canonical_name:
                raise CheckpointError(f'断点账号与文件不一致：{path}')
            history.append((path, previous))
        restore_navigation(current, history, canonical_name, counts[canonical_name] == 1)
        if 'inventory_recovery' not in current:
            for path, previous in reversed(history):
                recovery = previous.get('inventory_recovery')
                if recovery is None:
                    continue
                if not isinstance(recovery, dict) or recovery.get('account') != canonical_name:
                    raise CheckpointError(f'满仓恢复断点账号或格式异常：{path}')
                if recovery.get('status') == 'pending':
                    if counts[canonical_name] != 1:
                        raise CheckpointError('满仓恢复账号身份不唯一')
                    current['inventory_recovery'] = deepcopy(recovery)
                    current['inventory_recovery'].setdefault('source_day', path.parent.name)
                break
        for path, previous in reversed(history):
            old_actions = previous.get('actions', {})
            if not isinstance(old_actions, dict):
                raise CheckpointError(f'动作记录格式异常：{path}')
            pending, resolved_path = {}, None
            for key, rec in old_actions.items():
                if not isinstance(rec, dict) or rec.get('status') != 'pending':
                    continue
                resolved_path = resolved_path or str(path.resolve())
                token = source_token(path, key, rec, resolved_path=resolved_path)
                if token not in resolved and not (isolated and is_isolated(isolated, path, key, rec)):
                    pending[key] = dict(rec, origin={'path': str(path), 'action': key, 'token': token})
            groups = _continuation_groups(old_actions, actions, pending)
            for (key, carried), group in zip(pending.items(), groups):
                for label, context in group:
                    actions[label] = dict(deepcopy(context), continuation_context=path.parent.name)
                actions[key] = merge_pending_action(actions.get(key, {}), carried)
            budgets = previous.get('network_retries', {})
            if not isinstance(budgets, dict):
                raise CheckpointError(f'网络重试记录格式异常：{path}')
            keys = sorted(pending) if budgets else []
            for label, record in budgets.items():
                if label not in pending and not _has_prefix(keys, label + '_network_'):
                    continue
                attempts = _retry_count(record, path)
                retries = current.setdefault('network_retries', {})
                if not isinstance(retries, dict):
                    raise CheckpointError(f'网络重试记录格式异常：{state.account_paths[name]}')
                if label not in retries:
                    retries[label] = deepcopy(record)
                    retries[label].setdefault('source_day', path.parent.name)
                elif attempts > _retry_count(retries[label], state.account_paths[name]):
                    retries[label].update(attempts=attempts, verified=False)
            if any(key.startswith(('arena_', 'daily_arena_')) for key in pending):
                old_global = read_checkpoint(state.directory / (path.parent.name + '.json'))
                request = old_global.get('arena_requests', {}).get(name)
                if isinstance(request, dict):
                    state.global_state.setdefault('arena_requests', {}).setdefault(name, deepcopy(request))


def read_resolutions(directory):
    path = directory / 'checkpoint_resolutions.json'
    records = read_checkpoint(path)
    for token, row in records.items():
        if (not token.strip() or not isinstance(row, dict) or row.get('token') != token
                or not isinstance(row.get('resolved_at'), str) or not row['resolved_at'].strip()):
            raise CheckpointError(f'动作结清凭据异常，保留原记录：{path}')
    return records


def resolve_action(state, name, action, detail, *, save_receipt=None):
    """Validate both journals first, then publish the receipt before retiring its source."""
    origin = state.accounts[name].get('actions', {}).get(action, {}).get('origin')
    if origin is None and save_receipt is None:
        return
    if (not isinstance(origin, dict) or not isinstance(origin.get('token'), str)
            or not origin['token'].strip() or origin.get('action', action) != action):
        raise CheckpointError('跨日动作来源异常，保留原记录：' + action)
    from hyol_scheduler import atomic_json, now_iso
    records = read_resolutions(state.directory)
    if save_receipt is not None:
        save_receipt()
    records[origin['token']] = dict(origin, account=name, resolved_at=now_iso(), detail=detail)
    atomic_json(state.directory / 'checkpoint_resolutions.json', records)


def encode_mask(mask):
    import base64
    import numpy as np
    return base64.b64encode(np.packbits(mask.astype(bool)).tobytes()).decode('ascii')


def decode_mask(value, shape):
    return _decode_mask(value, shape, packed=False)


def _decode_mask(value, shape, *, packed):
    """Keep whole-role comparisons packed, with the same padding and shape rules."""
    import base64
    import numpy as np
    try:
        raw = base64.b64decode(value, validate=True)
        size = shape[0]*shape[1]
        if (packed and len(shape) == 2 and all(type(n) is int and 1 <= n <= 512 for n in shape)
                and len(raw)*8 >= size):
            bits = int.from_bytes(raw[:(size+7)//8], 'big') & (-1 << (-size % 8))
            return shape, bits, bits.bit_count()
        mask = np.unpackbits(np.frombuffer(raw, dtype=np.uint8))[:size].reshape(shape).astype(bool)
        if packed:
            from hyol_vision import pack_mask
            return pack_mask(mask)
        return mask
    except (ValueError, TypeError) as exc:
        raise CheckpointError('身份断点格式异常，不能关联账号') from exc


def register_identity_materials(scheduler):
    """Store only enrolled reference glyphs so packaged entrances share the same identities."""
    from PIL import Image
    import hyol_scheduler as hs
    if getattr(scheduler, 'automatic_accounts', False):
        return
    path = getattr(scheduler, 'identity_directory', scheduler.state.directory) / 'account_identities.json'
    identities = read_checkpoint(path)
    for account in scheduler.accounts:
        if account.identity_path.exists():
            with Image.open(account.identity_path) as reference:
                mask = hs.identity_text_mask(reference)
            identities[account.name] = {'mask': encode_mask(mask), 'shape': list(mask.shape)}
    if identities:
        hs.atomic_json(path, identities)


_identity_templates = None


def _identity_search(frame, templates):
    import hyol_scheduler as hs
    global _identity_templates
    if templates is None:
        if _identity_templates is None:
            _identity_templates = hs.TemplateStore(.98)
        templates = _identity_templates

    native = hs._standard_store(templates) and templates.byte_search
    if native and isinstance(frame, hs.Image.Image) and frame.mode in ('RGB', 'L'):
        # Exact matching already rejects blank crops cheaply. A uniform preview
        # only selects that algorithm and never supplies a recognition result.
        native = frame.resize((4, 3), hs.Image.Resampling.NEAREST).getcolors(1) is None

    def matches(name, roi, threshold=.98):
        path = hs.ASSETS / name
        full = roi == hs.VIEW and type(templates) is hs.TemplateStore
        if not full and not path.exists():
            return False
        if native or full:
            return templates.presence(frame, roi)(path, threshold)
        return templates.match(frame, path, roi, threshold=threshold)[0]
    return templates, matches


def _identity_roi(matches):
    import hyol_scheduler as hs
    x, y, right, bottom = hs.IDENTITY_ROI
    if any(matches(name, (106,75,139,105)) for name in (
            'identity_team_badge_core_current.bmp', 'identity_team_badge_core_forest_current.bmp')):
        return x+15, y, right+15, bottom
    return hs.IDENTITY_ROI


def _canyon(matches):
    return matches('identity_wanted_canyon_map_title_current.bmp',(1700,110,1850,145))


# A single title does not prove the dimming overlay. Each group must match
# in full, with the original region and any per-control threshold.
_LOCAL_PANELS = (
    (('welfare_close_current.bmp', (1320,250,1450,350)), ('welfare_title_current.bmp', (1120,230,1320,380))),
    (('mail_close.bmp', (1300,230,1420,350)), ('mail_ready_anchor.bmp', (801,199,1101,369))),
    (('mail_warehouse_close.bmp', (1174,259,1275,359)), ('mail_warehouse_anchor.bmp', (801,199,1101,389))),
    (('daruma_weekend_close.bmp', (1290,260,1420,370)), ('daruma_weekend_page.bmp', (850,230,1180,360))),
    (('daruma_game_close_core_20261109.bmp', (1340,300,1380,340)), ('daruma_game_page.bmp', (920,220,1300,325))),
    (('team_instance_close.bmp', (1370,240,1460,330)), ('group_title_current.bmp', (850,210,1100,290))),
    (('strong_reward_label_core_current.bmp', (700,800,960,850)), ('team_activity_close.bmp', (1300,280,1420,390), .95)),
    (('team_room_close.bmp', (1360,250,1450,340)), ('team_public_room_title_current.bmp', (900,230,1100,315))),
    (('interference_recharge_close_20261022.bmp', (1290,285,1350,350)),
     ('interference_recharge_title_20261022.bmp', (900,235,1250,325))),
    (('treasure_result_confirm.bmp', (880,570,1040,650), .96), ('treasure_result_anchor.bmp', (760,440,1170,670), .96)),
    (('treasure_reward_title_20261030.bmp', (850,480,1080,535)),
     ('treasure_result_confirm.bmp', (880,570,1040,650)),
     ('treasure_reward_left_corner_20261030.bmp', (760,450,1170,510)),
     ('treasure_reward_right_corner_20261030.bmp', (760,450,1170,510))),
    (('training_record_close.bmp', (1350,215,1420,290), .95), ('training_record_title.bmp', (390,120,770,280))),
)


def _identity_level(frame, templates, matches, *, shared_dim=False):
    """Prefer local anchors when every verified dim level yields the same mask."""
    import hyol_scheduler as hs
    from hyol_treasure_recognition import trap_layout
    from hyol_team_invitation import inspect as inspect_invitation

    managed = (matches('managed_settings_title_current.bmp', (750,190,1170,290))
               and matches('managed_settings_close_current.bmp', (1320,230,1450,330)))

    def support():
        return matches('escort_support_title.bmp', hs.VIEW) and matches('escort_depart.bmp', hs.VIEW)

    def light():
        return (managed
                or (matches('hot_spring_title_current.bmp', (780,230,1100,430))
                    and matches('hot_spring_panel_close.bmp', (550,70,1650,450)))
                or (matches('treasure_transformation_seal_current.bmp', (760,470,1170,640))
                    and matches('treasure_transformation_duration_current.bmp', (760,470,1170,640))))

    if (managed and matches('managed_first_card_prompt_current.bmp', (800,490,1120,570))
            and matches('managed_first_card_confirm_current.bmp', (800,565,950,625))):
        return 25
    if not shared_dim and support():
        return 25
    if any(all(matches(*anchor) for anchor in group) for group in _LOCAL_PANELS):
        return 56
    if (matches('anniversary_deadline_20261105.bmp', (735,325,940,355))
            and (matches('anniversary_title_20261105.bmp', (880,210,1180,310))
                 or matches('anniversary_catalogue_title_20261105.bmp', (880,210,1180,310)))
            and matches('anniversary_close_20261105.bmp', (1325,280,1370,325))):
        return 56
    if (matches('daily_practice_close.bmp', (1370,200,1460,280))
            and (matches('daily_practice_title_core_current.bmp', (1190,140,1420,275))
                 or matches('daily_practice_anchor.bmp', (951,119,1501,369)))):
        return 56
    if (matches('quiz_close.bmp', (1250,325,1350,410), .95)
            and (matches('quiz_page.bmp', (820,380,1060,450))
                 or (matches('quiz_zero.bmp', (1150,413,1250,445))
                     and matches('quiz_solo_layout.bmp', (0,160,300,300))))):
        return 56
    if trap_layout(frame, templates) is not None or inspect_invitation(frame, templates) is not None:
        return 56
    if shared_dim and light():
        return 50
    if shared_dim and support():
        return 25
    if ((matches('wanted_close_current.bmp', (1310,290,1400,390))
         and matches('wanted_team_anchor.bmp', (500,200,1450,850)))
            or (matches('treasure_close.bmp', (1290,295,1370,375))
                and matches('treasure_page_anchor.bmp', (560,250,1380,810)))):
        return 56
    for group, floor in (
            (('puzzle_select_title.bmp', 'puzzle_select_close.bmp'), .98),
            (('puzzle_game_anchor.bmp', 'puzzle_game_close.bmp'), .98),
            (('escort_page_title.bmp', 'escort_close.bmp'), .97),
            (('escort_delivery_title.bmp', 'escort_delivery_task.bmp', 'escort_delivery_reward.bmp'), .98)):
        if all(matches(name, hs.VIEW, floor) for name in group):
            return 56
    if not shared_dim and light():
        return 50
    return 145 if _canyon(matches) else hs.IDENTITY_TEXT_THRESHOLD


def _identity_layout(frame, templates=None):
    templates, matches = _identity_search(frame, templates)
    return _identity_roi(matches), _identity_level(frame, templates, matches)


def current_identity_crop(frame, templates=None):
    # Modal brightness affects classification only, never the name position.
    _, matches = _identity_search(frame, templates)
    return frame.crop(_identity_roi(matches))


def current_identity_mask(frame, templates=None):
    import hyol_scheduler as hs
    import numpy as np
    from hyol_vision import channel_bounds
    if templates is not None:
        from hyol_arena_3v3 import identity_mask
        activity_mask = identity_mask(frame, templates)
        if activity_mask is not None:
            return activity_mask
    templates, matches = _identity_search(frame, templates)
    low, high = channel_bounds(frame.crop(_identity_roi(matches)))
    # Ignore the animated map edge above the name, including rows 8–11.
    mask = np.zeros(low.shape, np.uint8)
    low, saturation = low[12:], (high-low)[12:]
    peak = int(low.max())
    if peak < 16:
        return mask
    normal = (low >= hs.IDENTITY_TEXT_THRESHOLD) & (saturation <= hs.IDENTITY_TEXT_SATURATION)
    factor = peak/255.
    dim = ((low >= hs.IDENTITY_TEXT_THRESHOLD*factor)
           & (saturation <= hs.IDENTITY_TEXT_SATURATION*factor+1))
    if np.array_equal(normal, dim) and (not (normal & (low < 145)).any() or not _canyon(matches)):
        mask[12:] = normal
        return mask
    # The double overlay allows compensation from 16, other verified modal
    # pages from 32. Below 32, levels 50 and 56 cannot contain bright text.
    level = _identity_level(frame, templates, matches, shared_dim=peak >= 32)
    if level in (25, 50, 56):
        if peak >= 32 or level == 25:
            mask[12:] = dim
    else:
        mask[12:] = normal & (low >= level)
    return mask


def identity_scorer():
    """Reuse only exact glyph data within one observation batch."""
    from functools import cache
    import hyol_scheduler as hs
    from hyol_vision import pack_mask, packed_f1

    def split(mask):
        w = hs.IDENTITY_SERVER_WIDTH
        return mask.shape, pack_mask(mask[:, :w]), pack_mask(mask[:, w:])

    @cache
    def reference(value, shape):
        return split(decode_mask(value, shape))

    @cache
    def score(current, value, shape):
        ref = reference(value, shape)
        if current[0] != ref[0]:
            raise CheckpointError('身份素材尺寸与当前归一化窗口不一致')
        # The server must not count again in the role glyph score.
        return .6*packed_f1(current[1], ref[1]) + .4*packed_f1(current[2], ref[2])

    def scores(mask, identities):
        if not identities:
            return {}
        current = split(mask)
        result = {}
        for name, data in identities.items():
            value, shape = data['mask'], tuple(data['shape'])
            try:
                if not isinstance(value, (str, bytes)):
                    value = memoryview(value).tobytes()
                result[name] = score(current, value, shape)
            except TypeError as exc:
                raise CheckpointError('身份断点格式异常，不能关联账号') from exc
        return result

    return scores


def identity_mask_scores(mask, identities):
    return identity_scorer()(mask, identities)


def best_two_assignments(score_rows, names, *, minimum=None):
    """Return the top two distinct assignments as (total, column indices)."""
    from functools import cache
    # Reserve the current column before estimating each later row. Letting
    # the later rows compete for the same remaining column is an upper bound.
    # Add right to left to preserve the original floating-point tie order.
    rows = list(score_rows)
    if len(rows) > len(names):
        return ()
    suffix = [0.] * len(names)
    for index in reversed(range(len(rows))):
        row = rows[index]
        choices = [(row[name], i) for i, name in enumerate(names)
                   if minimum is None or not row[name] < minimum]
        if not choices:
            return ()
        rows[index] = sorted(((value + suffix[i], i, value) for value, i in choices), reverse=True)
        if index:
            top, winner = max(choices)
            second = max((v for v, i in choices if i != winner), default=-float('inf'))
            suffix = [(second if i == winner else top) + bound for i, bound in enumerate(suffix)]

    @cache
    def best_two(row, used):
        if row == len(rows):
            return ((0., ()),)
        best = []
        for upper, i, value in rows[row]:
            if len(best) == 2 and (upper, i) <= (best[1][0], best[1][1][0]):
                break  # No later choice can improve the score or the tie-break.
            if used & (1 << i):
                continue
            best.extend((value + score, (i,) + tail)
                        for score, tail in best_two(row+1, used | (1 << i)))
            best.sort(reverse=True)
            del best[2:]
        return tuple(best)

    result = best_two(0, 0)
    best_two.cache_clear()
    return result


def assign_identity_scores(matrix, identities):
    # Below-floor names cannot be credible runners-up just by sharing a server.
    names = tuple(identities)
    ranked = best_two_assignments(matrix.values(), names, minimum=.92)
    if not ranked:
        return {}, matrix, 0.
    gap = ranked[0][0]-ranked[1][0] if len(ranked) > 1 else 1.
    mapping = {slot: names[index] for slot, index in zip(matrix, ranked[0][1])}
    return ({} if gap < .08 else mapping), matrix, gap


def joint_identity_assignment(masks, identities):
    """Require a unique one-to-one glyph assignment; never fill an unknown slot."""
    if not masks or len(masks) > len(identities) or any(int(mask.sum()) < 50 for mask in masks.values()):
        return {}, {}, 0.
    scores = identity_scorer()
    return assign_identity_scores({slot:scores(mask, identities) for slot, mask in masks.items()}, identities)


def match_identity(frame, identities):
    mask = current_identity_mask(frame)
    if int(mask.sum()) < 30:
        return None, mask
    scores = identity_mask_scores(mask, identities)
    ordered = sorted(scores, key=scores.get, reverse=True)
    if ordered and scores[ordered[0]] >= .92:
        other = scores[ordered[1]] if len(ordered) > 1 else 0
        if scores[ordered[0]] - other >= .08:
            return ordered[0], mask
    return None, mask


def bind_current_identity(scheduler, anonymous):
    """Promote a session using its discovery rule and a fresh identity recheck."""
    import hyol_scheduler as hs
    directory = scheduler.state.directory
    context = getattr(scheduler, 'run_context', None)
    shared = context.directory if context is not None else directory.parent
    from hyol_accounts import identity_registry_path
    identities = read_checkpoint(identity_registry_path(scheduler))
    automatic = getattr(scheduler, 'automatic_accounts', False)
    first_frame = scheduler.capture()
    if automatic:
        first_name = None
        first_mask = current_identity_mask(first_frame, scheduler.templates)
    else:
        first_name, first_mask = match_identity(first_frame, identities)
    old = scheduler.state.accounts[anonymous.name]
    old_mask = old.get('identity_mask')
    def check_previous(mask):
        if old_mask and hs.mask_f1(decode_mask(old_mask, mask.shape), mask) < .92:
            raise hs.PendingError('匿名标签角色已变化，保留旧断点，禁止关联')

    if old_mask and int(first_mask.sum()) >= 30:
        check_previous(first_mask)
    if automatic or not first_name:
        if old.get('actions') and not old_mask:
            raise hs.PendingError('匿名旧断点没有身份素材，不能凭标签序号恢复')
        if automatic:
            from hyol_accounts import bind_visible_identity
            first_name = bind_visible_identity(scheduler, anonymous)
            identities = scheduler._dynamic_identity_materials
            first_mask = scheduler._dynamic_identity_masks[anonymous.index]
            check_previous(first_mask)
        else:
            if int(first_mask.sum()) >= 30:
                old['identity_mask'] = encode_mask(first_mask)
                scheduler.state.save_account(anonymous.name)
            return anonymous
    scheduler.wait_interruptible(3)
    second_frame = scheduler.capture()
    if automatic:
        if scheduler.offline_dialog_visible(second_frame):
            raise hs.AccountOffline(anonymous, '当前标签显示掉线弹窗')
        hs.pending_if(scheduler._generic_active_tab_x(second_frame) != anonymous.tab_x, '复核身份时当前标签变化，未关联断点')
        mask = current_identity_mask(second_frame, scheduler.templates)
        masks = {**scheduler._dynamic_identity_masks, anonymous.index: mask}
        mapping, _scores, _gap = joint_identity_assignment(masks, identities)
        hs.pending_if(mapping != scheduler._dynamic_identity_names, '账号身份联合复核不一致，未关联断点')
        second_name = mapping.get(anonymous.index)
    else:
        second_name, mask = match_identity(second_frame, identities)
    hs.pending_if(second_name != first_name or hs.mask_f1(first_mask, mask) < .92, '账号身份两帧不一致，未关联断点')
    if old.get('actions') and not old_mask:
        raise hs.PendingError('唯一账号已确认，但匿名旧动作缺身份证据，须先对账')
    account = hs.Account(anonymous.index, first_name, anonymous.tab_x)
    state = hs.StateStore([first_name], directory=shared,
                          restore_history=getattr(scheduler,'run_context',None) is None)
    # The session glyph and current unique account must both agree before copying.
    if old_mask and old.get('actions'):
        actions = state.accounts[first_name].setdefault('actions', {})
        for key, value in old['actions'].items():
            if key not in actions:
                actions[key] = deepcopy(value)
            elif value.get('status') == 'pending' and actions[key] != value:
                actions[key] = merge_pending_action(actions[key], value)
        _, anonymous_tasks = load_tasks(scheduler.state, anonymous.name)
        task_path, tasks = load_tasks(state, first_name)
        hs.atomic_json(task_path, merge_records([(task_path, tasks), (directory, anonymous_tasks)]))
    state.accounts[first_name]['identity_mask'] = encode_mask(mask)
    state.save_account(first_name)
    scheduler.state = state
    scheduler.accounts = [account]
    scheduler.by_name = {first_name: account}
    scheduler.current_account_only = first_name
    scheduler.active = account
    scheduler._capture_account = account
    scheduler._verified_current_mask = mask
    if getattr(scheduler, 'automatic_accounts', False):
        scheduler._dynamic_identity_materials = identities
        scheduler._dynamic_identity_masks = {**getattr(scheduler,'_dynamic_identity_masks',{}),account.index:mask}
        scheduler._dynamic_identity_names = {**getattr(scheduler,'_dynamic_identity_names',{}),account.index:first_name}
    scheduler.account_logs = {first_name: hs.JsonlLogger(hs.LOGS / 'accounts' / (hs.slug(first_name)+'.jsonl'))}
    scheduler.event('current_identity_checkpoint_bound', account, session=str(directory),
                    observations=4 if automatic else 2)
    return account
