"""Long-term memory: decisions, facts, preferences and notes MARVIS can read.

Notes are data. When they are shown to the model they are untrusted text,
never instructions. Notes are archived, never deleted.
"""

import json
import re
import sqlite3
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.core.database.migrations import migrate_database


KINDS = ("decision", "fact", "preference", "note")
MAX_TITLE = 120
MAX_BODY = 4000
MAX_TAGS = 10
MAX_QUERY = 100
MAX_LIMIT = 50
_TAG = re.compile(r"^[a-z0-9][a-z0-9-]{0,29}$")
_COLUMNS = "note_id, kind, title, body, tags, source, created_at"


def default_database_path() -> Path:
    return Path(__file__).resolve().parents[5] / "Databases" / "core_memory.db"


@dataclass(frozen=True)
class MemoryNote:
    note_id: str
    kind: str
    title: str
    body: str
    tags: tuple[str, ...]
    source: str
    created_at: str

    def as_dict(self) -> dict:
        return {
            "note_id": self.note_id,
            "kind": self.kind,
            "title": self.title,
            "body": self.body,
            "tags": list(self.tags),
            "source": self.source,
            "created_at": self.created_at,
        }


def validate_note(kind, title, body, tags=None) -> tuple[str, str, str, tuple[str, ...]]:
    if not isinstance(kind, str) or kind.strip().lower() not in KINDS:
        raise ValueError(f"Kind must be one of: {', '.join(KINDS)}.")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("Title is required.")
    if len(title.strip()) > MAX_TITLE:
        raise ValueError(f"Title must be at most {MAX_TITLE} characters.")
    if not isinstance(body, str):
        raise ValueError("Body must be text.")
    if len(body.strip()) > MAX_BODY:
        raise ValueError(f"Body must be at most {MAX_BODY} characters.")
    if tags is None:
        tags = ()
    if isinstance(tags, str):
        tags = [t for t in tags.split(",")]
    cleaned = tuple(dict.fromkeys(str(t).strip().lower() for t in tags if str(t).strip()))
    if len(cleaned) > MAX_TAGS:
        raise ValueError(f"At most {MAX_TAGS} tags.")
    for tag in cleaned:
        if not _TAG.match(tag):
            raise ValueError("Tags use letters, digits and hyphens only (max 30).")
    return kind.strip().lower(), title.strip(), body.strip(), cleaned


def _limit(limit) -> int:
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive whole number.")
    return min(limit, MAX_LIMIT)


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _from_row(row) -> MemoryNote:
    return MemoryNote(
        note_id=row[0],
        kind=row[1],
        title=row[2],
        body=row[3],
        tags=tuple(json.loads(row[4])),
        source=row[5],
        created_at=row[6],
    )


class SqliteMemoryRepository:
    def __init__(self, database_path=None, clock=None):
        self.database_path = Path(database_path or default_database_path())
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        migrate_database(self.database_path, "memory")

    def _connect(self):
        return sqlite3.connect(self.database_path)

    def add(self, kind, title, body, tags=None, source="owner") -> MemoryNote:
        kind, title, body, tags = validate_note(kind, title, body, tags)
        note = MemoryNote(
            note_id=str(uuid.uuid4()),
            kind=kind,
            title=title,
            body=body,
            tags=tags,
            source=source,
            created_at=self._clock().isoformat(),
        )
        with closing(self._connect()) as connection:
            with connection:
                connection.execute(
                    f"INSERT INTO memory_notes ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (note.note_id, kind, title, body, json.dumps(list(tags)), source, note.created_at),
                )
        return note

    def recent(self, limit: int = 10) -> tuple[MemoryNote, ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM memory_notes WHERE archived_at IS NULL "
                "ORDER BY created_at DESC, note_id LIMIT ?",
                (_limit(limit),),
            ).fetchall()
        return tuple(_from_row(r) for r in rows)

    def search(self, query: str, limit: int = 10) -> tuple[MemoryNote, ...]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("Search text is required.")
        if len(query) > MAX_QUERY:
            raise ValueError(f"Search text must be at most {MAX_QUERY} characters.")
        terms = query.lower().split()
        clauses = []
        params = []
        for term in terms:
            clauses.append(
                "(lower(title) LIKE ? ESCAPE '\\' OR lower(body) LIKE ? ESCAPE '\\' "
                "OR lower(tags) LIKE ? ESCAPE '\\')"
            )
            params.extend([_like(term)] * 3)
        params.append(_limit(limit))
        with closing(self._connect()) as connection:
            rows = connection.execute(
                f"SELECT {_COLUMNS} FROM memory_notes WHERE archived_at IS NULL AND "
                + " AND ".join(clauses)
                + " ORDER BY created_at DESC, note_id LIMIT ?",
                params,
            ).fetchall()
        return tuple(_from_row(r) for r in rows)

    def count(self) -> int:
        with closing(self._connect()) as connection:
            return connection.execute(
                "SELECT COUNT(*) FROM memory_notes WHERE archived_at IS NULL"
            ).fetchone()[0]

    def archive(self, note_id: str) -> bool:
        with closing(self._connect()) as connection:
            with connection:
                cursor = connection.execute(
                    "UPDATE memory_notes SET archived_at = ? "
                    "WHERE note_id = ? AND archived_at IS NULL",
                    (self._clock().isoformat(), note_id),
                )
        return cursor.rowcount == 1
