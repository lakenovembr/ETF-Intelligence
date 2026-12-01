"""Official Treasury monthly feed, accessed only on explicit request."""
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone


def curve(day, fetch=None):
    as_of = date.fromisoformat(day)
    if as_of > datetime.now(timezone.utc).date():
        raise ValueError("future observation")
    url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
           "?data=daily_treasury_yield_curve&field_tdr_date_value_month="+as_of.strftime("%Y%m"))
    if fetch is None:
        with urllib.request.urlopen(url,timeout=20) as response:
            raw = response.read(2_000_001)
    else:
        raw = fetch(url)
    if len(raw)>2_000_000:
        raise ValueError("oversize feed")
    rows = []
    for row in ET.fromstring(raw).findall(".//{*}properties"):
        observed = row.findtext("{*}NEW_DATE","")[:10]
        if observed and observed <= day:
            short, long = row.findtext("{*}BC_2YEAR"), row.findtext("{*}BC_10YEAR")
            if short and long and all(re.fullmatch(r"-?\d+(\.\d+)?",s) for s in (short,long)):
                rows.append((observed,float(short),float(long)))
    if not rows:
        raise ValueError("no observation on or before requested day in queried month")
    observed,short,long = max(rows)
    return {"requested_day":day,"observation_day":observed,"source":url,
            "retrieved_at":datetime.now(timezone.utc).isoformat(),"two_year_pct":short,
            "ten_year_pct":long,"slope_bps":round(100*(long-short),4),"fresh_for_requested_day":observed==day,
            "usage":"Treasury public observation retrieved today; historical vintage unverified"}
