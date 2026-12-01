"""Optional offline manual-fill journal. No scheduler, reporting or outbound dependencies."""
import json
import sqlite3

from ledger import private_path
from market import instant, number


class PrivateTradeStore:
    """Use a distinct private encrypted volume. This adapter never transmits records."""
    APP_ID = 1179208773

    def __init__(self, path):
        self.db = sqlite3.connect(private_path(path))
        app = self.db.execute("PRAGMA application_id").fetchone()[0]
        tables = self.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        if app != self.APP_ID and (app or tables):
            self.db.close()
            raise ValueError("separate confidential database required")
        self.db.execute(f"PRAGMA application_id={self.APP_ID}")
        self.db.execute("CREATE TABLE IF NOT EXISTS manual_fills(fill_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")

    def record(self, fill_id, symbol, side, quantity, price, executed_at, precleared_at):
        if not fill_id or not symbol or side not in {"buy","sell"} or min(number(quantity),number(price))<=0:
            raise ValueError("invalid manual record")
        if instant(precleared_at)>instant(executed_at):
            raise ValueError("employer pre-clearance must precede trading")
        row = json.dumps([symbol,side,quantity,price,executed_at,precleared_at])
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO manual_fills VALUES(?,?)",(fill_id,row))
            if self.db.execute("SELECT payload FROM manual_fills WHERE fill_id=?",(fill_id,)).fetchone()[0]!=row:
                raise ValueError("manual fill ID conflict")
