"""Exercise only synthetic observations in native private storage. Print hashes and presence flags."""
import argparse
import hashlib
import json
import os
import secrets
import sqlite3
from datetime import datetime, timezone

from cloud_state import NativeState, native_root
from ledger import private_path


def probe(phase, trial):
    store = NativeState(native_root())
    path = private_path(store.file("memory/synthetic-probes.sqlite"))
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS probes(trial TEXT PRIMARY KEY, nonce TEXT, written TEXT, verified TEXT)")
            now = datetime.now(timezone.utc).isoformat()
            if phase == "write":
                db.execute("INSERT OR IGNORE INTO probes VALUES(?,?,?,NULL)", (trial,secrets.token_hex(32),now))
            row = db.execute("SELECT nonce,written FROM probes WHERE trial=?", (trial,)).fetchone()
            if not row:
                raise ValueError("scheduled writer record missing")
            if phase == "read":
                db.execute("UPDATE probes SET verified=COALESCE(verified,?) WHERE trial=?", (now,trial))
        return {"phase":phase, "trial":trial, "sha256":hashlib.sha256(row[0].encode()).hexdigest(),
                "written_at":row[1],"checked_at":now,
                "bindings_present":{k:bool(os.environ.get(k)) for k in ("TELEGRAM_BOT_TOKEN","TELEGRAM_CHAT_ID")}}
    finally:
        db.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=("write","read"))
    p.add_argument("trial")
    a = p.parse_args()
    print(json.dumps(probe(a.phase,a.trial)))
