"""Check a synthetic writer's receipt in a separately dispatched cloud worker."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
import secrets
import sqlite3

from cloud_state import NativeState, native_root
from ledger import private_path


def probe(phase, trial):
    root = native_root()
    if root is None:
        raise ValueError("native private storage unavailable")
    path = NativeState(root).file("memory/synthetic-probes.sqlite")
    checked_at = datetime.now(timezone.utc).isoformat()
    if phase == "write":
        private_path(path)
    elif phase != "read":
        raise ValueError("unknown probe phase")
    if not path.is_file():
        raise ValueError("scheduled writer record missing")
    # mode=rw prevents an empty database being silently created on a reader.
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db, db:
        if phase == "write":
            db.execute("""CREATE TABLE IF NOT EXISTS probes(
                trial TEXT PRIMARY KEY, nonce TEXT, written TEXT, verified TEXT)""")
            db.execute("INSERT OR IGNORE INTO probes VALUES (?, ?, ?, NULL)",
                       (trial, secrets.token_hex(32), checked_at))
        row = db.execute("SELECT nonce, written FROM probes WHERE trial=?", (trial,)).fetchone()
        if row is None:
            raise ValueError("scheduled writer record missing")
        if phase == "read":
            db.execute("UPDATE probes SET verified=COALESCE(verified, ?) WHERE trial=?",
                       (checked_at, trial))
    return {
        "phase": phase,
        "trial": trial,
        "sha256": hashlib.sha256(row[0].encode()).hexdigest(),
        "written_at": row[1],
        "checked_at": checked_at,
        "bindings_present": {key: bool(os.environ.get(key))
                             for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("write", "read"))
    parser.add_argument("trial")
    args = parser.parse_args()
    try:
        result = probe(args.phase, args.trial)
    except (ValueError, OSError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result))
