"""Compare warm progress against a full rebuild and digit readings against known values.

The reference is v24. An empty source going away triggers its documented
full source-ordered rebuild. Only temporary files and synthetic images are used.
"""
import argparse
from collections import Counter
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import random
from tempfile import TemporaryDirectory

from PIL import Image
from offline import CURRENT, Source, offline, progress_fixture

DAY = '2026-11-01'
RUN = '20261101_fixture'
SEEDS = (199, 31856, 101, 7239, 3479, 17, 71462, 42, 123, 221)
KINDS = (
    'multi_solo_task_started', 'survival_first_run_archived', 'irreversible_committed',
    'arena_victory_confirmed', 'account_bound', 'account_offline', 'multi_solo_managed_pending',
    'unknown_event', 'daily_task_complete', 'arena_attempt_victory_1', 'daily_task_started',
    'return_leaf_verified', 'navigation_pending', 'multi_solo_task_complete', 'mail_claimed',
    'multi_solo_run_started', 'multi_solo_run_end', 'daily_summary', 'account_verified',
    'multi_solo_survival_no_reset_needed')
TARGETS = ('survival_battle_step_1', 'survival_battle_step_2', 'arena_attempt_victory_1', 'defeat', 'other', None)


def edits(rng, log, accounts):
    paths = [log, *(log.with_name(f'HYOL_Scheduler_20261101_{s}.jsonl') for s in ('a', 'b', 'zz'))]
    events = [dict(run_id=RUN if n % 11 else 'unknown_run', ts=f'{rng.randrange(6):07d}',
                   event=rng.choice(KINDS), task=rng.choice(['survival', 'arena', 'mail', 'notask', None]),
                   account=rng.choice([*accounts, None, 'unknown']), target=rng.choice(TARGETS),
                   tab_index=rng.randint(1, 6), index=rng.choice([2, True, 1, None]), evidence='p'+str(n % 4))
              for n in range(60)]
    for tick in range(80):
        op = rng.choice(('append',)*8 + ('duplicate', 'overwrite', 'remove', 'bad', 'copy', 'rewrite', 'empty'))
        path = rng.choice(paths)
        if op == 'remove':
            path.unlink(missing_ok=True)
        elif op == 'empty':
            path.write_bytes(b'')
        elif op == 'copy':
            if log.exists():
                path.write_bytes(log.read_bytes())
        elif op == 'rewrite':
            if path.exists():
                stamp = path.stat().st_mtime_ns
                path.write_bytes(path.read_bytes().replace(b'unknown', b'unkn0wn'))
                os.utime(path, ns=(stamp, stamp))
        else:
            with path.open('wb' if op == 'overwrite' else 'ab') as stream:
                if op == 'bad':
                    stream.write(rng.choice([b'{partial', b'\n', b'null\n', b'bad\n', b'"array"\n', b'\xef\xbb\xbf{}\n']))
                else:
                    for _ in range(rng.randrange(1, 4)):
                        event = rng.choice(events)
                        if op == 'duplicate':
                            event = dict(event, detail=str(tick))
                        stream.write((json.dumps(event)+'\n').encode())
        yield tick, op, RUN if tick % 19 in (15, 16, 17) else None


def snapshot(reader, view):
    data = dict(reader.load(DAY, view))
    if reader.index is None:
        raise RuntimeError(data['warnings'])
    rows = list(reader.index.connection.execute('SELECT * FROM events ORDER BY key'))
    return data.pop('warnings'), data, rows


def replay(trees, seed):
    rng = random.Random(seed)
    differences = [Counter(display=0, warnings=0, records=0) for _ in trees]
    for batch in range(6):
        with TemporaryDirectory() as temp, ExitStack() as stack:
            folder = Path(temp)
            log, names = progress_fixture(folder, 8, 20)
            latest = folder/'state'/'multi_solo_latest.json'
            latest.write_text(json.dumps(dict(updated_at=DAY+'T14:35', tab_count=6)))
            empty = folder/'empty'
            empty.touch()
            limit = rng.choice([2, 4, 8, 32])

            def make_reader(tree):
                tree.activate()
                return tree.task_progress.ProgressReader(folder, log_roots=[log.parent])

            readers = [stack.enter_context(closing(make_reader(tree))) for tree in trees]
            for reader in readers:
                reader.max_cache_entries = limit
            for tick, op, view in edits(rng, log, names):
                with closing(make_reader(trees[0])) as full:
                    full._ensure_index().sync([empty], (DAY, view), [])
                    reference = snapshot(full, view)
                    if not full.index.rebuilds:
                        raise RuntimeError('Reference did not fully rebuild')
                for tree, reader, counts in zip(trees, readers, differences):
                    tree.activate()
                    observed = snapshot(reader, view)
                    for key, a, b in zip(('warnings', 'display', 'records'), observed, reference):
                        if a != b:
                            counts[key] += 1
                            if tree is trees[1]:
                                raise AssertionError((seed, batch, tick, op, key))
    return dict(seed=seed, snapshots=480, before=differences[0], after=differences[1])


def digit_readings(tree):
    tree.activate()
    rng = random.Random(112)
    assets = tree.scheduler.ASSETS
    correct = {}
    for part in ('balance', 'price'):
        prefix = f'market_{part}_digit_'
        store = tree.vision.TemplateStore(.98)
        correct[part] = 0
        for n in range(240):
            digits = (rng.choice(['4678', '9527', '110', '99385', '4678', '12345'])
                      if n < 8 else str(rng.randint(10, 99999)))
            gap = rng.randint(0, 4)
            page = Image.new('RGB', (80, 30), rng.choice(['black', 'gray', (10, 20, 30), (22, 110, 138)]))
            x = 2
            for digit in digits:
                with Image.open(assets / f'{prefix}{digit}.bmp') as label:
                    page.paste(label, (x, 5))
                    x += label.width + gap
            store.begin_frame(page)
            try:
                value = tree.vision.read_template_digits(page, store, assets, prefix, (0, 0, 80, 30), .65)
            except tree.scheduler.PendingError:
                value = None
            correct[part] += value == int(digits)
    return correct


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('before', type=Path)
    parser.add_argument('--seed', type=int, action='append')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.before.resolve() == CURRENT:
        parser.error('Supply the pristine original tree as the first argument')
    offline()
    trees = Source(args.before), Source(CURRENT)
    results = {'progress': []}
    for seed in args.seed or SEEDS:
        item = replay(trees, seed)
        print(item, flush=True)
        results['progress'].append(item)
    results['digits'] = dict(per_kind=240, before=digit_readings(trees[0]), after=digit_readings(trees[1]))
    print(results['digits'])
    if results['digits']['after'] != dict(balance=240, price=240):
        raise AssertionError('Synthetic digit mismatch')
    if args.output:
        args.output.write_text(json.dumps(results, indent=2)+'\n', encoding='utf8')


if __name__ == '__main__':
    main()
