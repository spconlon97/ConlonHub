"""Manage long-term memory notes from this PC.

    python -m app.core.memory.cli --add --kind decision --title "..." --body "..." [--tags a,b]
    python -m app.core.memory.cli --list [--limit N]
    python -m app.core.memory.cli --search "text"
    python -m app.core.memory.cli --archive NOTE_ID
"""

import argparse
import json
import sys
from pathlib import Path

from app.core.memory.repository import KINDS, SqliteMemoryRepository, default_database_path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Conlon Hub long-term memory.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--add", action="store_true")
    action.add_argument("--list", action="store_true")
    action.add_argument("--search", metavar="TEXT")
    action.add_argument("--archive", metavar="NOTE_ID")
    parser.add_argument("--kind", default="note", help=", ".join(KINDS))
    parser.add_argument("--title", default="")
    parser.add_argument("--body", default="")
    parser.add_argument("--tags", default="")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--database", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        repo = SqliteMemoryRepository(args.database or default_database_path())
        if args.add:
            note = repo.add(args.kind, args.title, args.body, tags=args.tags)
            result = {"note": note.as_dict()}
        elif args.list:
            result = {"notes": [n.as_dict() for n in repo.recent(limit=args.limit)]}
        elif args.search is not None:
            result = {"notes": [n.as_dict() for n in repo.search(args.search, limit=args.limit)]}
        else:
            result = {"archived": repo.archive(args.archive)}
    except ValueError as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
