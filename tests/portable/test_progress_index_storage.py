"""Synthetic cross-file collisions, loss corrections and a failed index transaction."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from hyol_progress_index import ProgressLogIndex, Projection


class WinnerTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.paths = [root / name for name in ('a', 'm', 'z')]
        self.index = ProgressLogIndex({'mail'}, lambda _: None)
        self.addCleanup(self.index.close)

    def append(self, path, label, **fields):
        row = dict(account='A', ts='01', event='mail_done', task='mail', run_id='R', detail=label)
        with path.open('a', encoding='utf-8') as handle:
            print(json.dumps(dict(row, **fields)), file=handle)

    def read(self, scope=None):
        paths = [p for p in reversed(self.paths) if p.exists()]
        view = self.index.sync(paths, ('2026-11-01', scope), [])
        return [r['detail'] for r in view.cells['A', 'mail']['events']]

    def test_projection_accepts_original_and_source_ordering(self):
        event = dict(ts='03', event='daily_task_started', account='A', task='mail')
        for args, kwargs, tail in [((4,), {}, (4,)), ((), dict(order=4), (4,)),
                                   (('a', 4), {}, ('a', 4)), ((), dict(source='a', ordinal=4), ('a', 4))]:
            with self.subTest(args=args, kwargs=kwargs):
                view = Projection({'mail'}, lambda _: None)
                view.consume(event, *args, **kwargs)
                self.assertEqual(view.last_key, ('03', *tail))
                self.assertEqual(view.cell_records()['A', 'mail']['events'], [event])
        with self.assertRaises(TypeError):
            view.consume(event, 'a', 4, order=1)
        with self.assertRaises(TypeError):
            view.consume(event)

    def test_restore_latest_record_of_each_preceding_source(self):
        a, m, z = self.paths
        for source in self.paths:
            self.append(source, source.name)
        self.assertEqual(self.read(), ['z'])
        self.append(a, 'a2')
        self.append(m, 'm2')
        self.append(m, 'neighbor', target='other')
        self.assertEqual(self.read(), ['neighbor', 'z'])
        z.unlink()
        self.assertEqual(self.read(), ['m2', 'neighbor'])
        self.append(m, 'm3')
        self.append(z, 'new run', run_id='S')
        self.assertEqual(self.read(), ['neighbor', 'm3', 'new run'])
        self.assertEqual(self.read('R'), ['neighbor', 'm3'])
        m.unlink()
        z.unlink()
        self.assertEqual(self.read('R'), ['a2'])

    def test_only_inter_file_duplicates_have_backup_rows(self):
        a, m, z = self.paths
        for n in range(32):
            self.append(a, str(n), target=str(n))
        for n in range(4):
            self.append(a, str(n), target='1')
            self.append(m, str(n), target='2')
            self.append(z, str(n), target='2')
        self.assertEqual(len(self.read()), 32)
        db = self.index.connection
        self.assertEqual(db.execute('SELECT count(*) FROM shadow').fetchone()[0], 2)
        self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')

    def test_failed_append_rolls_back_memory_too(self):
        a = self.paths[0]
        self.append(a, 'original')
        self.assertEqual(self.read(), ['original'])
        self.append(a, 'second', ts='02')
        self.append(a, 'third', ts='03')
        db = self.index.connection
        db.execute("""CREATE TRIGGER fail BEFORE INSERT ON events WHEN NEW.ts='03'
                   BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
        with self.assertRaises(sqlite3.Error):
            self.read()
        db.execute('DROP TRIGGER fail')
        self.assertEqual(self.read(), ['original', 'second', 'third'])

    def test_failed_promotion_keeps_previous_winner_and_cursors(self):
        a, m, _ = self.paths
        self.append(a, 'first', event='arena_victory_confirmed', index=1)
        self.append(m, 'latest', event='arena_victory_confirmed', index=2)
        self.append(a, 'loss', event='arena_defeat_recovered', index=1)
        self.assertEqual(self.read(), ['loss', 'latest'])
        self.assertEqual(self.index.arena_wins('A'), 1)
        db = self.index.connection
        db.execute("""CREATE TRIGGER fail BEFORE INSERT ON events
                   BEGIN SELECT RAISE(ABORT, 'write failed'); END""")
        m.unlink()
        with self.assertRaises(sqlite3.Error):
            self.read()
        self.assertEqual(self.index.arena_wins('A'), 1)
        db.execute('DROP TRIGGER fail')
        self.assertEqual(self.read(), ['first', 'loss'])
        self.assertEqual(self.index.arena_wins('A'), 0)
