"""Record public intelligence and dated holdings coverage before a price packet exists."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import re
from urllib.error import HTTPError
import xml.etree.ElementTree as ET
import zipfile

from cloud_state import NativeState, native_root
from ledger import connect, put
from market import NY, digest
from schedule import store_evidence
from sources import collect, fetch


FUNDS = ("SPY", "XLK", "XLF", "XLV")
HOLDINGS = "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-{}.xlsx"


def holdings_report(symbol, getter, now, *, include_exposures=False):
    url = HOLDINGS.format(symbol.lower())
    with zipfile.ZipFile(BytesIO(getter(url))) as book:
        def sheet(name):
            if book.getinfo(name).file_size > 12_000_000:
                raise ValueError("oversize issuer worksheet")
            raw = book.read(name)
            if b"<!DOCTYPE" in raw.upper():
                raise ValueError("unexpected worksheet declaration")
            return ET.fromstring(raw)
        strings = ["".join(e.itertext()) for e in sheet("xl/sharedStrings.xml")]
        rows = []
        for row in sheet("xl/worksheets/sheet1.xml").findall(".//{*}row"):
            values = {}
            for cell in row.findall("{*}c"):
                value = cell.findtext("{*}v")
                if value is not None:
                    column = cell.attrib["r"].rstrip("0123456789")
                    values[column] = strings[int(value)] if cell.get("t") == "s" else value
            rows.append(values)
    if (len(rows) < 5 or rows[1].get("B") != symbol or rows[2].get("A") != "Holdings:"
            or rows[3].get("B") != "Ticker" or rows[3].get("C") != "Identifier"):
        raise ValueError("unrecognized issuer workbook")
    date = datetime.strptime(rows[2]["B"], "As of %d-%b-%Y").date()
    age = now.astimezone(NY).date() - date
    identifiers = {r["C"] for r in rows[4:] if r.get("C") and r.get("B") and r.get("E")}
    if not identifiers or age < timedelta(0):
        raise ValueError("invalid holdings disclosure")
    result = {"status": "ok" if age <= timedelta(days=120) else "stale",
            "distinct_issuers": len({i[:6] for i in identifiers if re.fullmatch(r"[A-Z0-9]{8}[0-9]", i)}),
            "as_of": date.isoformat(), "security_identifiers": len(identifiers), "url": url}
    if include_exposures:
        if rows[3].get("E") != "Weight":
            raise ValueError("unrecognized issuer weight column")
        disclosed = [{"company": r["A"], "weight": float(r["E"]) / 100}
                     for r in rows[4:] if r.get("A") and re.fullmatch(r"[A-Z0-9]{8}[0-9]", r.get("C", ""))
                     and r.get("E") and float(r["E"]) > 0]
        result["top_disclosed"] = sorted(disclosed, key=lambda h: -h["weight"])[:20]
    return result


def public_intake(slot, clock=lambda: datetime.now(timezone.utc)):
    store = NativeState(native_root())
    control = json.loads(store.file("config/control.json").read_text())
    batch = collect(control.get("providers"), control.get("ciks", []))
    now = clock()
    holdings = {}
    for symbol in FUNDS:
        try:
            holdings[symbol] = holdings_report(symbol, fetch, now)
        except (ValueError, OSError, IndexError, KeyError, ET.ParseError, zipfile.BadZipFile) as exc:
            holdings[symbol] = {"status": "unavailable", "error": exc.code if isinstance(exc, HTTPError)
                                else type(exc).__name__, "url": HOLDINGS.format(symbol.lower())}
    result = {"observed_at": now.isoformat(), "slot": slot, "coverage": batch["coverage"],
              "observations": len(batch["events"]), "holdings": holdings,
              "edgar_ciks_configured": len(control.get("ciks", []))}
    identity = digest(result)
    with closing(connect(store.ledger(None))) as db:
        store_evidence(db, batch)
        with db:
            put(db, "public_intake", identity, result)
        store.checkpoint(db)
    return {"intake_id": identity, **result}
