"""Private append-only analytical memory. SQLite owns concurrency and rollback."""
import json
import os
from pathlib import Path
import sqlite3
from datetime import datetime, timezone

from market import POLICY, digest

SKILL_DIRECTORY = Path(__file__).resolve().parent.parent


def private_path(path):
    path = Path(path).expanduser().resolve()
    if path.is_relative_to(SKILL_DIRECTORY) or any((p / ".git").is_file() or (p / ".git/HEAD").exists() for p in path.parents):
        raise ValueError("choose a private ledger path outside Git")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    if path.stat().st_mode & 0o077:
        raise ValueError("ledger must be accessible only to its owner")
    return path


def connect(path):
    db = sqlite3.connect(private_path(path),timeout=15)
    db.execute("PRAGMA trusted_schema=OFF")
    if db.execute("PRAGMA application_id").fetchone()[0] not in (0,1380275027):
        db.close()
        raise ValueError("analytical ledger required")
    db.execute("PRAGMA application_id=1380275027")
    db.execute("""CREATE TABLE IF NOT EXISTS events(
        kind TEXT, identity TEXT, recorded_at TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY(kind,identity))""")
    for op in ("UPDATE","DELETE"):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS forbid_{op} BEFORE {op} ON events
                       BEGIN SELECT RAISE(ABORT,'immutable history'); END""")
    return db


def put(db,kind,key,obj):
    raw = json.dumps(obj,sort_keys=True,allow_nan=False)
    result = db.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?)",
                        (kind,key,datetime.now(timezone.utc).isoformat(),raw))
    if result.rowcount == 0:
        old = db.execute("SELECT payload FROM events WHERE kind=? AND identity=?",(kind,key)).fetchone()[0]
        if old != raw:
            raise ValueError("conflicting historical "+kind+"; preserve the original and investigate")
    return key


def entries(db,kind):
    return [(key,json.loads(raw)) for key,raw in db.execute(
        "SELECT identity,payload FROM events WHERE kind=? ORDER BY identity",(kind,))]


def save_run(db,run):
    key = "/".join((run["mode"],run["strategy"]["version"],run["session"]))
    if run.get("slot"):
        key += "/"+run["slot"]
    put(db,"strategy",run["strategy"]["version"],run["strategy"])
    put(db,"run",key,run)
    for symbol in run["candidates"]:
        rationale = ("Passed verified mandate, freshness, risk and multi-factor research gates."
                     if run.get("slot") else "Passed trend and liquidity gates; ranked on relative returns.")
        put(db,"recommendation",key+"/"+symbol,{"run":key,"as_of":run["as_of"],"symbol":symbol,
             "score":run["analysis"][symbol]["score"],"rationale":rationale,
             "scenario":run["analysis"][symbol]["scenario"]})
    return key
