"""Back up, verify and restore the Conlon Hub SQLite databases.

Backups use SQLite's online backup API, so they are consistent while MARVIS
is running. Each backup folder holds one copy per database plus a
manifest.json (SHA-256, size, integrity result, row counts and schema
versions). Only folders this module created are ever pruned.

    python -m app.core.backup                 # back up now
    python -m app.core.backup --verify [PATH] # restore-test into a temp folder
    python -m app.core.backup --copy-to E:\\   # copy newest verified backup
    python -m app.core.backup --restore PATH --confirm RESTORE
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


MANIFEST = "manifest.json"
STATUS_FILE = "last_backup.json"
MANIFEST_FORMAT = 1
DEFAULT_KEEP = 30
COPY_FOLDER = "ConlonHubBackups"
SAFETY_PREFIX = "pre-restore-"
CONFIRM_WORD = "RESTORE"
_BACKUP_NAME = re.compile(r"^\d{8}-\d{6}$")


class BackupError(Exception):
    pass


@dataclass(frozen=True)
class BackupResult:
    path: Path
    manifest: dict


def default_databases_dir() -> Path:
    return Path(__file__).resolve().parents[4] / "Databases"


def default_backup_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "ConlonHub" / "backups"


def _now() -> datetime:
    return datetime.now().astimezone()


def marvis_is_running(host: str = "127.0.0.1", port: int = 8000) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _describe(connection: sqlite3.Connection) -> dict:
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    tables = {}
    names = [
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    for name in names:
        tables[name] = connection.execute(
            f"SELECT COUNT(*) FROM {_quote(name)}"
        ).fetchone()[0]
    versions = {}
    if "schema_migrations" in tables:
        versions = {
            component: version
            for component, version in connection.execute(
                "SELECT component, MAX(version) FROM schema_migrations GROUP BY component"
            )
        }
    return {"integrity": integrity, "tables": tables, "schema_versions": versions}


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(temporary, path)


def _source_databases(databases_dir: Path) -> list[Path]:
    if not databases_dir.is_dir():
        raise BackupError(f"Databases folder not found: {databases_dir}")
    databases = sorted(p for p in databases_dir.glob("*.db") if p.is_file())
    if not databases:
        raise BackupError(f"No databases found in {databases_dir}")
    return databases


def create_backup(
    databases_dir: Path | None = None,
    backup_root: Path | None = None,
    *,
    clock: Callable[[], datetime] = _now,
    keep: int = DEFAULT_KEEP,
    prefix: str = "",
    record_status: bool = True,
    prune: bool = True,
) -> BackupResult:
    databases_dir = Path(databases_dir or default_databases_dir())
    backup_root = Path(backup_root or default_backup_root())
    started = clock()
    name = prefix + started.strftime("%Y%m%d-%H%M%S")
    final = backup_root / name
    partial = backup_root / f".partial-{name}"
    created_partial = False

    try:
        databases = _source_databases(databases_dir)
        if final.exists() or partial.exists():
            raise BackupError(f"Backup {name} already exists.")
        backup_root.mkdir(parents=True, exist_ok=True)
        partial.mkdir()
        created_partial = True

        entries = {}
        for source_path in databases:
            target_path = partial / source_path.name
            try:
                source = sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)
                with closing(source), closing(sqlite3.connect(target_path)) as target:
                    source.backup(target)
                    details = _describe(target)
            except sqlite3.Error as error:
                raise BackupError(f"Could not back up {source_path.name}: {error}") from error
            if details["integrity"] != "ok":
                raise BackupError(f"Integrity check failed for {source_path.name}.")
            entries[source_path.name] = {
                **details,
                "sha256": _sha256(target_path),
                "size": target_path.stat().st_size,
            }

        manifest = {
            "format": MANIFEST_FORMAT,
            "created_at": started.isoformat(),
            "source": str(databases_dir),
            "databases": entries,
        }
        _write_json(partial / MANIFEST, manifest)
        partial.rename(final)
    except BackupError as error:
        if created_partial and partial.exists():
            shutil.rmtree(partial)
        if record_status:
            _record_status(backup_root, {
                "status": "failed",
                "attempted_at": started.isoformat(),
                "error": str(error),
            })
        raise
    except OSError as error:
        if created_partial and partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        if record_status:
            _record_status(backup_root, {
                "status": "failed",
                "attempted_at": started.isoformat(),
                "error": f"File error: {error.strerror or error}",
            })
        raise BackupError(f"File error: {error}") from error

    if record_status:
        _record_status(backup_root, {
            "status": "success",
            "created_at": started.isoformat(),
            "path": str(final),
            "databases": len(entries),
        })
    if prune:
        prune_backups(backup_root, keep=keep)
    return BackupResult(path=final, manifest=manifest)


def _record_status(backup_root: Path, status: dict) -> None:
    try:
        backup_root.mkdir(parents=True, exist_ok=True)
        _write_json(backup_root / STATUS_FILE, status)
    except OSError:
        pass


def _load_manifest(path: Path) -> dict | None:
    try:
        manifest = json.loads((path / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
        return None
    if not isinstance(manifest.get("databases"), dict):
        return None
    return manifest


def _own_backups(backup_root: Path) -> list[Path]:
    """Backup folders this module created, oldest first."""
    if not backup_root.is_dir():
        return []
    return sorted(
        p
        for p in backup_root.iterdir()
        if p.is_dir() and _BACKUP_NAME.match(p.name) and _load_manifest(p) is not None
    )


def latest_backup(backup_root: Path | None = None) -> Path | None:
    backups = _own_backups(Path(backup_root or default_backup_root()))
    return backups[-1] if backups else None


def prune_backups(backup_root: Path, keep: int = DEFAULT_KEEP) -> list[Path]:
    if keep < 1:
        raise ValueError("keep must be at least 1.")
    backups = _own_backups(Path(backup_root))
    removed = backups[:-keep] if len(backups) > keep else []
    for path in removed:
        shutil.rmtree(path)
    return removed


def verify_backup(path: Path) -> dict:
    """Restore-test a backup into a temporary folder; raise if anything differs."""
    path = Path(path)
    manifest = _load_manifest(path)
    if manifest is None:
        raise BackupError(f"No valid manifest in {path}.")

    expected = set(manifest["databases"])
    present = {p.name for p in path.glob("*.db")}
    if present != expected:
        missing = sorted(expected - present)
        extra = sorted(present - expected)
        raise BackupError(f"Backup contents differ from manifest (missing {missing}, extra {extra}).")

    with tempfile.TemporaryDirectory(prefix="conlonhub-verify-") as scratch:
        for name, entry in sorted(manifest["databases"].items()):
            source = path / name
            if _sha256(source) != entry.get("sha256"):
                raise BackupError(f"{name} does not match its recorded SHA-256.")
            trial = Path(scratch) / name
            shutil.copyfile(source, trial)
            try:
                with closing(sqlite3.connect(trial)) as connection:
                    details = _describe(connection)
            except sqlite3.Error as error:
                raise BackupError(f"{name} could not be opened: {error}") from error
            if details["integrity"] != "ok":
                raise BackupError(f"Integrity check failed for {name}.")
            if details["tables"] != entry.get("tables"):
                raise BackupError(f"Row counts for {name} differ from the manifest.")
            if details["schema_versions"] != entry.get("schema_versions"):
                raise BackupError(f"Schema versions for {name} differ from the manifest.")
    return manifest


def copy_backup(path: Path, destination: Path) -> Path:
    path = Path(path)
    destination = Path(destination)
    verify_backup(path)
    if not destination.is_dir():
        raise BackupError(f"Destination not found: {destination}")
    folder = destination / COPY_FOLDER
    target = folder / path.name
    partial = folder / f".partial-{path.name}"
    if target.exists() or partial.exists():
        raise BackupError(f"{target} already exists.")
    try:
        folder.mkdir(exist_ok=True)
        shutil.copytree(path, partial)
        verify_backup(partial)
        partial.rename(target)
    except (OSError, BackupError) as error:
        if partial.exists():
            shutil.rmtree(partial, ignore_errors=True)
        if isinstance(error, BackupError):
            raise
        raise BackupError(f"Copy failed: {error}") from error
    return target


def restore_backup(
    path: Path,
    databases_dir: Path | None = None,
    backup_root: Path | None = None,
    *,
    clock: Callable[[], datetime] = _now,
    marvis_running: Callable[[], bool] = marvis_is_running,
) -> dict:
    path = Path(path)
    databases_dir = Path(databases_dir or default_databases_dir())
    backup_root = Path(backup_root or default_backup_root())

    if marvis_running():
        raise BackupError("Stop MARVIS before restoring.")
    manifest = verify_backup(path)

    for name in manifest["databases"]:
        for suffix in ("-journal", "-wal"):
            if (databases_dir / (name + suffix)).exists():
                raise BackupError(
                    f"{name} has an unfinished write ({name}{suffix}). "
                    "Start and stop MARVIS once, then retry."
                )

    safety = None
    if databases_dir.is_dir() and any(databases_dir.glob("*.db")):
        safety = create_backup(
            databases_dir,
            backup_root,
            clock=clock,
            prefix=SAFETY_PREFIX,
            record_status=False,
            prune=False,
        ).path

    databases_dir.mkdir(parents=True, exist_ok=True)
    restored = []
    for name in sorted(manifest["databases"]):
        temporary = databases_dir / f".restore-{name}.tmp"
        shutil.copyfile(path / name, temporary)
        os.replace(temporary, databases_dir / name)
        restored.append(name)

    return {
        "restored": restored,
        "from": str(path),
        "safety_backup": str(safety) if safety else None,
    }


def main(
    argv: list[str] | None = None,
    *,
    clock: Callable[[], datetime] = _now,
    marvis_running: Callable[[], bool] = marvis_is_running,
) -> int:
    parser = argparse.ArgumentParser(description="Back up Conlon Hub databases.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--verify", nargs="?", const="", metavar="PATH")
    action.add_argument("--restore", metavar="PATH")
    action.add_argument("--copy-to", metavar="DIR")
    parser.add_argument("--confirm", default="")
    parser.add_argument("--databases", type=Path)
    parser.add_argument("--backup-root", type=Path)
    parser.add_argument("--keep", type=int, default=DEFAULT_KEEP)
    args = parser.parse_args(argv)

    databases_dir = args.databases or default_databases_dir()
    backup_root = args.backup_root or default_backup_root()

    try:
        if args.verify is not None:
            path = Path(args.verify) if args.verify else latest_backup(backup_root)
            if path is None:
                raise BackupError("No backups found.")
            manifest = verify_backup(path)
            result = {"verified": str(path), "databases": len(manifest["databases"])}
        elif args.restore:
            if args.confirm != CONFIRM_WORD:
                raise BackupError(f"Restore not confirmed; pass --confirm {CONFIRM_WORD}.")
            result = restore_backup(
                Path(args.restore),
                databases_dir,
                backup_root,
                clock=clock,
                marvis_running=marvis_running,
            )
        elif args.copy_to:
            path = latest_backup(backup_root)
            if path is None:
                raise BackupError("No backups found.")
            result = {"copied": str(copy_backup(path, Path(args.copy_to)))}
        else:
            created = create_backup(databases_dir, backup_root, clock=clock, keep=args.keep)
            result = {
                "backup": str(created.path),
                "databases": len(created.manifest["databases"]),
            }
    except (BackupError, ValueError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1

    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
