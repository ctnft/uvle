"""Schema 6 -> 7 (V0.3.2): forward-only, transactional, preserving, with a pre-migration backup."""
from __future__ import annotations

import sqlite3
from unittest import mock

from tests.support import V7_TABLES, needs_ffmpeg, strip_schema7
from tests.test_learning import FakeLearner, _LessonCase
from tests.test_v03_acceptance_fixes import snapshot, snapshot_file
from uvle.learning.engine import LearningEngine
from uvle.orchestration import store as store_mod
from uvle.orchestration.store import SCHEMA_VERSION, ProjectStore, StoreError

def downgrade_to_6(path) -> None:
    conn = sqlite3.connect(path)
    try:
        strip_schema7(conn)
        conn.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()


def version(path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0])
    finally:
        conn.close()


@needs_ffmpeg
class Migration7Tests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()), self.run_id)
        self.path = self.ws.store.path
        self.ws.close()
        self._open.remove(self.ws)
        downgrade_to_6(self.path)
        self.before = snapshot_file(self.path)
        self.assertTrue(self.before["ai_calls"])

    def test_6_to_7_preserves_everything_and_backs_up(self):
        store = ProjectStore.open(self.path, recover=False)
        try:
            self.assertEqual(store.schema_version(), SCHEMA_VERSION)
            after = snapshot(store.conn)
            for t in V7_TABLES:
                self.assertEqual(after[t], [], t)
            for table, rows in self.before.items():
                if table == "meta":
                    continue
                if table == "ai_calls":            # two new nullable link columns, appended
                    self.assertEqual([r[:-2] for r in after[table]], rows)
                    self.assertTrue(all(r[-2:] == (None, None) for r in after[table]))
                    continue
                self.assertEqual(after[table], rows, table)
        finally:
            store.close()
        backups = sorted((self.path.parent / "backups").glob(f"pre-schema{SCHEMA_VERSION}-from6-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(version(backups[0]), 6)
        self.assertEqual(snapshot_file(backups[0]), self.before)
        store = ProjectStore.open(self.path)               # reopen: nothing to migrate, no new backup
        store.close()
        self.assertEqual(len(list((self.path.parent / "backups").glob("*.sqlite3"))), 1)

    def test_interrupted_migration_rolls_back(self):
        broken = dict(store_mod.MIGRATIONS)
        broken[7] = store_mod.MIGRATIONS[7] + "\nCREATE TABLE this_fails (x INTEGER CHECK (;"
        with mock.patch.object(store_mod, "MIGRATIONS", broken):
            with self.assertRaises(sqlite3.Error):
                ProjectStore.open(self.path, recover=False)
        self.assertEqual(version(self.path), 6)
        after = snapshot_file(self.path)
        self.assertEqual(after, self.before)                # no partial schema 7
        store = ProjectStore.open(self.path)
        try:
            self.assertEqual(store.schema_version(), SCHEMA_VERSION)
        finally:
            store.close()

    def test_newer_schema_is_refused(self):
        conn = sqlite3.connect(self.path)
        conn.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
        conn.commit()
        conn.close()
        with self.assertRaises(StoreError):
            ProjectStore.open(self.path)

    def test_clone_does_not_migrate_or_touch_the_source(self):
        from tests.support import config
        from uvle.learning.experiment import clone_workspace
        from uvle.util.hashing import sha256_file
        digest = sha256_file(self.path)
        copy = clone_workspace("test-ws", "test-copy", config(), self.root)
        try:
            self.assertEqual(copy.store.schema_version(), SCHEMA_VERSION)
            import os
            shared = []
            for f in copy.root.rglob("*"):               # default clone shares no file (no hard link) with the source
                twin = self.path.parent / f.relative_to(copy.root)
                if f.is_file() and twin.is_file() and os.path.samefile(f, twin):
                    shared.append(str(f.relative_to(copy.root)))
            self.assertEqual(shared, [])
        finally:
            copy.close()
        self.assertEqual(version(self.path), 6)
        self.assertEqual(sha256_file(self.path), digest)
        self.assertFalse((self.path.parent / "backups").exists())
