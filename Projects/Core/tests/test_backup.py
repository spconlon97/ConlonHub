import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core import backup
from app.core.database.migrations import migrate_database


START = datetime(2026, 11, 15, 3, 0, 0, tzinfo=timezone.utc)


def make_databases(directory: Path) -> None:
    migrate_database(directory / "core_auth.db", "auth")
    migrate_database(directory / "core_audit.db", "audit")
    with closing(sqlite3.connect(directory / "notes.db")) as connection:
        with connection:
            connection.execute("CREATE TABLE notes (body TEXT)")
            connection.executemany(
                "INSERT INTO notes VALUES (?)", [("one",), ("two",)]
            )


def note_bodies(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[0] for row in connection.execute("SELECT body FROM notes ORDER BY body")]


class BackupTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.databases = root / "Databases"
        self.databases.mkdir()
        self.backups = root / "backups"
        make_databases(self.databases)
        self.now = START

    def tearDown(self):
        self._tmp.cleanup()

    def clock(self):
        return self.now

    def make_backup(self, **kwargs):
        result = backup.create_backup(
            self.databases, self.backups, clock=self.clock, **kwargs
        )
        self.now += timedelta(days=1)
        return result


class CreateBackupTests(BackupTestCase):
    def test_backup_copies_every_database_with_a_manifest(self):
        result = self.make_backup()

        self.assertEqual(result.path.name, "20261115-030000")
        self.assertEqual(
            sorted(p.name for p in result.path.glob("*.db")),
            ["core_audit.db", "core_auth.db", "notes.db"],
        )
        manifest = json.loads((result.path / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["format"], 1)
        notes = manifest["databases"]["notes.db"]
        self.assertEqual(notes["integrity"], "ok")
        self.assertEqual(notes["tables"], {"notes": 2})
        self.assertEqual(len(notes["sha256"]), 64)
        self.assertEqual(
            manifest["databases"]["core_auth.db"]["schema_versions"]["auth"],
            migrate_database(self.databases / "core_auth.db", "auth"),
        )
        self.assertEqual(note_bodies(result.path / "notes.db"), ["one", "two"])

    def test_backup_is_consistent_while_a_write_is_open(self):
        writer = sqlite3.connect(self.databases / "notes.db", isolation_level=None)
        try:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("INSERT INTO notes VALUES ('uncommitted')")
            result = self.make_backup()
        finally:
            writer.execute("ROLLBACK")
            writer.close()

        self.assertEqual(note_bodies(result.path / "notes.db"), ["one", "two"])
        backup.verify_backup(result.path)

    def test_backup_does_not_modify_the_source_databases(self):
        before = {p.name: p.read_bytes() for p in self.databases.iterdir()}
        self.make_backup()
        after = {p.name: p.read_bytes() for p in self.databases.iterdir()}
        self.assertEqual(before, after)

    def test_success_writes_status_file(self):
        result = self.make_backup()
        status = json.loads((self.backups / "last_backup.json").read_text("utf-8"))
        self.assertEqual(status["status"], "success")
        self.assertEqual(status["path"], str(result.path))
        self.assertEqual(status["databases"], 3)

    def test_unreadable_database_fails_without_leaving_a_backup(self):
        first = self.make_backup()
        (self.databases / "broken.db").write_bytes(b"not a database" * 100)

        with self.assertRaises(backup.BackupError):
            self.make_backup()

        self.assertEqual(
            [p.name for p in self.backups.iterdir() if p.is_dir()], [first.path.name]
        )
        status = json.loads((self.backups / "last_backup.json").read_text("utf-8"))
        self.assertEqual(status["status"], "failed")

    def test_empty_databases_folder_is_an_error(self):
        for path in self.databases.iterdir():
            path.unlink()
        with self.assertRaises(backup.BackupError):
            self.make_backup()


class PruneTests(BackupTestCase):
    def test_keeps_only_the_newest_backups(self):
        made = [self.make_backup(keep=3).path.name for _ in range(5)]
        remaining = sorted(
            p.name for p in self.backups.iterdir() if p.is_dir()
        )
        self.assertEqual(remaining, made[-3:])

    def test_never_removes_unknown_files_or_folders(self):
        self.backups.mkdir()
        (self.backups / "keep-me").mkdir()
        (self.backups / "notes.txt").write_text("mine", "utf-8")
        # Matches the name pattern but has no manifest: not ours.
        (self.backups / "20200101-000000").mkdir()

        for _ in range(3):
            self.make_backup(keep=1)

        names = {p.name for p in self.backups.iterdir()}
        self.assertTrue({"keep-me", "notes.txt", "20200101-000000"} <= names)
        self.assertEqual(
            len([n for n in names if n.startswith("2026")]), 1
        )

    def test_keep_must_be_positive(self):
        with self.assertRaises(ValueError):
            backup.prune_backups(self.backups, keep=0)


class VerifyTests(BackupTestCase):
    def test_verify_passes_for_an_intact_backup(self):
        result = self.make_backup()
        manifest = backup.verify_backup(result.path)
        self.assertEqual(len(manifest["databases"]), 3)

    def test_verify_fails_on_changed_bytes(self):
        result = self.make_backup()
        path = result.path / "notes.db"
        data = bytearray(path.read_bytes())
        data[-1] ^= 0xFF
        path.write_bytes(bytes(data))
        with self.assertRaises(backup.BackupError):
            backup.verify_backup(result.path)

    def test_verify_fails_on_missing_or_extra_database(self):
        result = self.make_backup()
        (result.path / "notes.db").unlink()
        with self.assertRaises(backup.BackupError):
            backup.verify_backup(result.path)

        other = self.make_backup()
        (other.path / "extra.db").write_bytes(b"")
        with self.assertRaises(backup.BackupError):
            backup.verify_backup(other.path)

    def test_verify_does_not_modify_the_backup(self):
        result = self.make_backup()
        before = {p.name: p.read_bytes() for p in result.path.iterdir()}
        backup.verify_backup(result.path)
        after = {p.name: p.read_bytes() for p in result.path.iterdir()}
        self.assertEqual(before, after)

    def test_latest_backup_ignores_unknown_folders(self):
        self.backups.mkdir()
        (self.backups / "29991231-235959").mkdir()
        self.make_backup()
        newest = self.make_backup()
        self.assertEqual(backup.latest_backup(self.backups), newest.path)

    def test_latest_backup_is_none_when_empty(self):
        self.assertIsNone(backup.latest_backup(self.backups))


class RestoreTests(BackupTestCase):
    def restore(self, path, running=False):
        return backup.restore_backup(
            path,
            self.databases,
            self.backups,
            clock=self.clock,
            marvis_running=lambda: running,
        )

    def test_round_trip_restores_the_backed_up_data(self):
        result = self.make_backup()
        with closing(sqlite3.connect(self.databases / "notes.db")) as connection:
            with connection:
                connection.execute("DELETE FROM notes")
                connection.execute("INSERT INTO notes VALUES ('changed')")

        self.restore(result.path)

        self.assertEqual(note_bodies(self.databases / "notes.db"), ["one", "two"])

    def test_restore_saves_a_safety_copy_first(self):
        result = self.make_backup()
        with closing(sqlite3.connect(self.databases / "notes.db")) as connection:
            with connection:
                connection.execute("INSERT INTO notes VALUES ('latest')")

        outcome = self.restore(result.path)

        safety = Path(outcome["safety_backup"])
        self.assertTrue(safety.name.startswith("pre-restore-"))
        self.assertEqual(note_bodies(safety / "notes.db"), ["latest", "one", "two"])
        backup.verify_backup(safety)

    def test_restore_refuses_while_marvis_is_running(self):
        result = self.make_backup()
        before = (self.databases / "notes.db").read_bytes()
        with self.assertRaises(backup.BackupError):
            self.restore(result.path, running=True)
        self.assertEqual((self.databases / "notes.db").read_bytes(), before)

    def test_restore_refuses_a_corrupted_backup(self):
        result = self.make_backup()
        (result.path / "notes.db").write_bytes(b"garbage")
        before = (self.databases / "notes.db").read_bytes()
        with self.assertRaises(backup.BackupError):
            self.restore(result.path)
        self.assertEqual((self.databases / "notes.db").read_bytes(), before)

    def test_restore_leaves_databases_not_in_the_backup(self):
        result = self.make_backup()
        migrate_database(self.databases / "core_approvals.db", "approvals")
        self.restore(result.path)
        self.assertTrue((self.databases / "core_approvals.db").exists())

    def test_safety_copies_are_never_pruned(self):
        result = self.make_backup(keep=1)
        self.restore(result.path)
        for _ in range(3):
            self.make_backup(keep=1)
        self.assertEqual(
            len(list(self.backups.glob("pre-restore-*"))), 1
        )


class CopyToTests(BackupTestCase):
    def test_copy_to_writes_a_verified_copy(self):
        result = self.make_backup()
        drive = Path(self._tmp.name) / "usb"
        drive.mkdir()

        copied = backup.copy_backup(result.path, drive)

        self.assertEqual(copied, drive / "ConlonHubBackups" / result.path.name)
        backup.verify_backup(copied)

    def test_copy_to_requires_an_existing_destination(self):
        result = self.make_backup()
        with self.assertRaises(backup.BackupError):
            backup.copy_backup(result.path, Path(self._tmp.name) / "missing")

    def test_copy_to_refuses_to_overwrite(self):
        result = self.make_backup()
        drive = Path(self._tmp.name) / "usb"
        drive.mkdir()
        backup.copy_backup(result.path, drive)
        with self.assertRaises(backup.BackupError):
            backup.copy_backup(result.path, drive)

    def test_copy_to_refuses_a_corrupted_backup(self):
        result = self.make_backup()
        (result.path / "notes.db").write_bytes(b"garbage")
        drive = Path(self._tmp.name) / "usb"
        drive.mkdir()
        with self.assertRaises(backup.BackupError):
            backup.copy_backup(result.path, drive)
        self.assertFalse((drive / "ConlonHubBackups").exists())


class CommandLineTests(BackupTestCase):
    def run_cli(self, *args):
        return backup.main(
            ["--databases", str(self.databases), "--backup-root", str(self.backups), *args],
            clock=self.clock,
            marvis_running=lambda: False,
        )

    def test_backup_then_verify(self):
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.run_cli("--verify"), 0)

    def test_verify_with_no_backups_fails(self):
        self.assertEqual(self.run_cli("--verify"), 1)

    def test_restore_requires_typed_confirmation(self):
        result = self.make_backup()
        self.assertEqual(self.run_cli("--restore", str(result.path)), 1)
        self.assertEqual(
            self.run_cli("--restore", str(result.path), "--confirm", "yes"), 1
        )
        self.assertEqual(
            self.run_cli("--restore", str(result.path), "--confirm", "RESTORE"), 0
        )


if __name__ == "__main__":
    unittest.main()
