"""Read the Federal Reserve's public releases and emit citable packet fragments."""
import hashlib
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

FEED = "https://www.federalreserve.gov/feeds/press_all.xml"


def releases(fetch=None, retrieved=None):
    if fetch is None:
        request = urllib.request.Request(FEED, headers={"User-Agent":"ETF-Intelligence research reader/1.0", "Accept":"application/rss+xml, application/xml, */*"})
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(2_000_001)
    else:
        raw = fetch(FEED)
    if len(raw) > 2_000_000:
        raise ValueError("oversize release feed")
    now = retrieved or datetime.now(timezone.utc)
    sources, events = {}, []
    for item in ET.fromstring(raw).findall("./channel/item"):
        link = item.findtext("link", "").strip()
        url = urlsplit(link)
        title = item.findtext("title", "").strip()
        stamp = item.findtext("pubDate")
        if url.scheme != "https" or url.hostname != "www.federalreserve.gov" or not title or not stamp:
            continue
        published = parsedate_to_datetime(stamp)
        if published.tzinfo is None or not now-timedelta(days=10) <= published <= now:
            continue
        key = "fed-" + hashlib.sha256(link.encode()).hexdigest()[:20]
        if key in sources:
            continue
        sources[key] = {"url":link, "usage":"Federal Reserve public release title and source citation"}
        events.append({"id":key,"kind":"news","scope":item.findtext("category","US monetary policy"),
                       "summary":title, "published_at":published.isoformat(),
                       "known_at":now.isoformat(),"source":key})
    return {"feed":FEED,"retrieved_at":now.isoformat(),"sources":sources,"events":events,
            "coverage":"recent Fed releases only","fresh_items":len(events)}
