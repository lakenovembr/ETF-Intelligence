"""Import licensed or lawful public observations from a private, reviewed JSON export."""
from datetime import date

from market import instant
from sources import public_url

TYPES = {"news","corporate","political","regulatory","geopolitical","congressional","legislation",
         "macro","catalyst","sentiment","social","reddit","commentary","issuer","fund_flow","positioning"}


def import_public(batch):
    if batch.get("public_use_reviewed") is not True:
        raise ValueError("public-use and retention review required")
    sources = {}
    for key,row in batch["sources"].items():
        if not public_url(row["url"]) or not row.get("usage"):
            raise ValueError("permitted public source and usage basis required")
        sources[key] = {"url":row["url"],"usage":row["usage"]}
    events = []
    for raw in batch["events"]:
        allowed = {"id","source","summary","published_at","known_at","kind","scope","topic","companies",
                   "industries","sectors","etfs","stage","direction","verification","mechanism","risk_date",
                   "reporting_period","public_identity_verified","observed_value","units","precision","form"}
        if set(raw)-allowed:
            raise ValueError("unexpected public observation fields")
        row = dict(raw)
        if (row["source"] not in sources or row["kind"] not in TYPES or not row["id"] or not row["scope"]
                or not row["summary"] or instant(row["published_at"])>instant(row["known_at"])):
            raise ValueError("invalid public observation")
        if row["kind"]=="social" and row.get("public_identity_verified") is not True:
            raise ValueError("unverified public social account")
        if row["kind"] in {"social","reddit","sentiment","commentary"}:
            row.update(direction="unknown",verification="supplementary")
        if row["kind"] in {"congressional","positioning"} or row.get("form") in {"4","13F-HR","13F-NT","NPORT-P"}:
            if not row.get("reporting_period"):
                raise ValueError("date the underlying report and its disclosure separately")
            date.fromisoformat(row["reporting_period"])
            row.update(delayed_disclosure=True,direction="unknown")
        events.append(row)
    return {"sources":sources,"events":events,"coverage":{"authorized-import":{"status":"ok","items":len(events)}}}
