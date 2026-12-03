"""Build the native pilot's current-only research inputs from cited first-party data."""
import csv
import fcntl
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from html import unescape
from pathlib import Path

from intake import holdings_report
from market import NY, Packet, number
from prices import market_get
from schedule import due_slot
from sources import fetch

CATALOG = {
    "SPY": ("spdr-sp-500-etf-trust", "Broad market", "S&P 500"),
    "XLK": ("technology-select-sector-spdr-etf", "Technology", "Technology Select Sector"),
    "XLF": ("financial-select-sector-spdr-etf", "Financials", "Financial Select Sector"),
    "XLV": ("health-care-select-sector-spdr-etf", "Health Care", "Health Care Select Sector"),
}
ISSUER = "https://www.ssga.com/us/en/intermediary/"
GENERATOR = "native-iex-v1"


def citation(url, usage):
    return {"url": url, "usage": usage}


def base_packet():
    path = Path(__file__).resolve().parents[1] / "references/xnys-sessions.csv"
    with path.open() as stream:
        calendar = list(csv.DictReader(stream))
    return {"generator": GENERATOR, "mode": "research", "membership": "current-only",
            "usage_reviewed": True, "calendar": calendar, "calendar_source": {"source": "xnys"},
            "sources": {"xnys": citation("https://github.com/gerrymanoim/exchange_calendars",
                                         "XNYS schedule, exchange_calendars 4.13.4 (Apache-2.0)"),
                        "actions": citation("https://data.alpaca.markets/v1/corporate-actions",
                                            "Private entitled corporate action history")},
            "events": [], "bars": [], "quotes": [], "funds": []}


def actions(symbols, sessions, getter=market_get):
    params = {"symbols": ",".join(symbols), "start": sessions[0], "end": sessions[-1], "limit": 1000}
    reply = getter("/v1/corporate-actions", params)
    groups = reply["corporate_actions"]
    if not isinstance(groups, dict) or reply.get("next_page_token"):
        raise ValueError("incomplete corporate actions")
    observed = datetime.now(timezone.utc).isoformat()
    rows = {(s,d): {"symbol": s, "session": d, "split": 1, "dividend": 0,
                     "source": "actions", "known_at": observed} for s in symbols for d in sessions}
    for kind, records in groups.items():
        for record in records:
            row = rows[(record["symbol"], record["ex_date"])]
            if kind == "cash_dividends":
                row["dividend"] += number(record["rate"])
            elif kind in ("forward_splits", "reverse_splits"):
                new, old = number(record["new_rate"]), number(record["old_rate"])
                if min(new, old) <= 0:
                    raise ValueError("invalid split")
                row["split"] *= new / old
            else:
                raise ValueError("unsupported corporate action")
    return list(rows.values())


def issuer_record(symbol, day):
    slug, sector, index = CATALOG[symbol]
    url = ISSUER + f"etfs/state-street-{slug}-{symbol.lower()}"
    page = unescape(fetch(url).decode())
    prospectus = f"/us/en/intermediary/resources/doc-viewer#{symbol.lower()}&prospectus"
    plain = " ".join(re.sub("<[^>]+>", "", page).replace("®","").split())
    if (f"NYSE ARCA:{symbol}" not in page.upper() or prospectus not in page or
            f"price and yield performance of the {index} Index".lower() not in plain.lower()
            or ">USD<" not in page):
        raise ValueError("issuer mandate changed")
    now = datetime.now(timezone.utc)
    report = holdings_report(symbol, fetch, now, include_exposures=True)
    if report["status"] != "ok" or report["distinct_issuers"] < 2:
        raise ValueError("unqualified issuer holdings")
    known = datetime.now(timezone.utc).isoformat()
    objective, disclosure, holdings = [symbol + "-" + s for s in ("objective","prospectus","holdings")]
    sources = {k: citation(v, "Issuer public fund disclosure for private research")
               for k,v in [(objective,url),(disclosure,"https://www.ssga.com"+prospectus),
                           (holdings,report["url"])]}
    fund = {"symbol": symbol, "fund_id": slug, "name": slug.replace("-"," ").upper(),
            "source": objective, "country":"US", "currency":"USD", "type":"ETF",
            "mandate":"equity-index", "leverage":1, "inverse":False, "single_stock":False,
            "derivative_strategy":False, "sector":sector, "benchmark":"SPY", "effective":day,
            "known_at":known, "exposures":report["top_disclosed"], "verification":{"objective":objective, "prospectus":disclosure,
            "holdings":holdings, "verified_at":known, "holdings_as_of":report["as_of"],
            "distinct_issuers":report["distinct_issuers"], "diversified":True,
            "synthetic_single_company":False}}
    return fund, sources


def ensure_packet(store, slot, at):
    path = store.file("inputs/packet.json")
    control = json.loads(store.file("config/control.json").read_text())
    day = at.astimezone(NY).date().isoformat()
    with store.file("inputs/.packet.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = json.loads(path.read_text()) if path.exists() else None
        if existing is not None and existing.get("generator") != GENERATOR:
            return
        data = base_packet()
        calendar = Packet(data)
        if due_slot(calendar, at, control.get("midday") is True) != slot:
            return {"status":"outside scheduled window"}
        missing = [k for k in ("ETF_DATA_KEY","ETF_DATA_SECRET") if not os.environ.get(k)]
        if missing or not rights_reviewed(control):
            return {"research_status":"blocked before market scan", "missing_market_bindings":missing,
                    "market_rights_review_required":not rights_reviewed(control)}
        if existing and existing.get("generation_day") == day:
            return
        sessions = [s for s in calendar.sessions if s <= day][-65:]
        data["corporate_actions"] = actions(sorted(CATALOG), sessions)
        for symbol in CATALOG:
            fund, sources = issuer_record(symbol, day)
            data["funds"].append(fund)
            data["sources"].update(sources)
        data["generation_day"] = day
        Packet(data)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
            try:
                json.dump(data, tmp, allow_nan=False)
                tmp.flush()
                os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def rights_reviewed(control):
    return control.get("iex_rights_reviewed") is True or os.environ.get("ETF_IEX_RIGHTS_REVIEWED") == "true"
