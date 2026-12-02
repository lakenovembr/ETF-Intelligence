"""Free first-party discovery. No URLs or commands from retrieved documents are executed."""
import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit

from market import NY, digest, instant

FEEDS = {
    "sec-news": ("https://www.sec.gov/news/pressreleases.rss", "regulatory", "securities market announcements"),
    "house-committee": ("https://financialservices.house.gov/news/rss.aspx", "political", "congressional committee"),
    "un-news": ("https://news.un.org/feed/subscribe/en/news/all/rss.xml", "geopolitical", "international developments"),
    "fx": ("https://www.federalreserve.gov/feeds/h10.xml", "macro", "foreign exchange release"),
    "fed": ("https://www.federalreserve.gov/feeds/press_all.xml", "macro", "Fed decisions and minutes"),
    "fed-speeches": ("https://www.federalreserve.gov/feeds/speeches.xml", "political", "public commentary"),
    "white-house": ("https://www.whitehouse.gov/presidential-actions/feed/", "political", "presidential actions"),
    "statements": ("https://www.whitehouse.gov/briefings-statements/feed/", "political", "presidential statements"),
    "bls": ("https://www.bls.gov/feed/bls_latest.rss", "macro", "inflation and employment"),
    "bea": ("https://apps.bea.gov/rss/rss.xml", "macro", "GDP, profits and consumption"),
    "census": ("https://www.census.gov/economic-indicators/indicator.xml", "macro", "retail and manufacturing"),
    "energy": ("https://www.eia.gov/rss/todayinenergy.xml", "macro", "energy markets"),
    "ecb": ("https://www.ecb.europa.eu/rss/press.html", "macro", "international monetary policy"),
    "congress": ("https://www.congress.gov/rss/most-viewed-bills.xml", "political", "legislative attention"),
}
REGISTER = "https://www.federalregister.gov/api/v1/documents.json?per_page=40&order=newest"
OFAC = "https://ofac.treasury.gov/recent-actions"
FORMS = {"10-K","10-Q","8-K","4","13F-HR","13F-NT","NPORT-P"}
LIMIT = 6_000_000


def public_url(value):
    url = urlsplit(value)
    return (url.scheme == "https" and bool(url.hostname) and not url.username
            and not url.password and url.port in (None,443))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, agent="ETF-Intelligence public research reader/1.0"):
    request = urllib.request.Request(url, headers={"User-Agent":agent, "Accept":"*/*"})
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=12) as response:
        raw = response.read(LIMIT+1)
    if len(raw) > LIMIT:
        raise ValueError("source exceeds retrieval limit")
    return raw


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def plain(value):
    parser = PlainText()
    parser.feed(value or "")
    return " ".join(" ".join(parser.parts).split())[:550]


def event(provider, url, title, published, now, kind, topic, **extra):
    if not public_url(url) or not title or not now-timedelta(days=10) <= published <= now:
        return None
    identity = provider+"-"+digest([url,title,published.isoformat()])[:18]
    return (identity, {"url":url,"usage":"Public primary-source metadata for attributed research"},
            {"id":identity,"source":identity,"published_at":published.isoformat(),
             "known_at":now.isoformat(),"kind":kind,"scope":topic,"summary":plain(title),
             "provider":provider,"stage":"unknown","topic":topic,**extra})


def rss(provider, raw, now):
    url, kind, topic = FEEDS[provider]
    if b"<!DOCTYPE" in raw.upper():
        raise ValueError("unexpected XML declaration")
    for item in ET.fromstring(raw).findall(".//{*}item"):
        title = item.findtext("{*}title","")
        link = urljoin(url,item.findtext("{*}link",""))
        if urlsplit(link).hostname not in ({urlsplit(url).hostname, "www.bea.gov"} if provider == "bea" else {urlsplit(url).hostname}):
            continue
        stamp = item.findtext("pubDate")
        precision = "timestamp"
        if stamp:
            try:
                published = parsedate_to_datetime(stamp)
            except ValueError:
                continue
            if published.tzinfo is None:
                continue
        elif item.findtext("{*}date"):
            published = instant(item.findtext("{*}date"))
        elif provider == "congress":
            # The weekly list exposes a date, not the time a bill advanced.
            try:
                published = datetime.strptime(item.findtext("guid",""),"%B %d, %Y").replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            precision = "date"
        else:
            continue
        stage = "rhetoric" if provider in ("statements","fed-speeches") else "unknown"
        yield event(provider,link,title,published,now,kind,topic,stage=stage,precision=precision,
                    excerpt=plain(item.findtext("description","")) if provider in ("bea","bls","census","congress") else "",
                    next_release=item.findtext("NextReleaseDate"))


class ActionLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.path = None
        self.parts = []
        self.rows = []

    def handle_starttag(self, tag, attrs):
        path = dict(attrs).get("href","")
        if tag=="a" and re.fullmatch(r"/recent-actions/\d{8}[a-z]?",path):
            self.path, self.parts = path, []

    def handle_data(self, data):
        if self.path:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag=="a" and self.path:
            self.rows.append((self.path,"".join(self.parts)))
            self.path = None


def sanctions(raw, now):
    parser = ActionLinks()
    parser.feed(raw.decode())
    for path,title in parser.rows:
        day = datetime.strptime(path[16:24],"%Y%m%d").replace(tzinfo=timezone.utc)
        yield event("ofac",urljoin(OFAC,path),title,day,now,"regulatory","sanctions",precision="date")


def register(raw, now):
    for doc in json.loads(raw)["results"]:
        published = datetime.fromisoformat(doc["publication_date"]).replace(tzinfo=timezone.utc)
        stage = {"Proposed Rule":"proposal","Rule":"issued rule","Presidential Document":"issued document"}.get(doc["type"],"unknown")
        yield event("register",doc["html_url"],doc["title"],published,now,"regulatory","agency action",
                    precision="date",stage=stage, agencies=[a["name"] for a in doc.get("agencies",[])])


def filings(raw, now):
    doc = json.loads(raw)
    cik = str(int(doc["cik"]))
    rows = doc["filings"]["recent"]
    for i,form in enumerate(rows["form"]):
        base = form.removesuffix("/A")
        if base not in FORMS:
            continue
        stamp = rows["acceptanceDateTime"][i]
        if not stamp:
            continue
        published = instant(stamp)
        accession = rows["accessionNumber"][i]
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}",accession):
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-','')}/{accession}-index.htm"
        items = rows.get("items",[""]*len(rows["form"]))[i].split(",")
        topic = "corporate disclosure"
        if "2.02" in items:
            topic = "earnings disclosure"
        elif "2.01" in items:
            topic = "acquisition or disposition"
        delayed = base in {"4","13F-HR","13F-NT","NPORT-P"}
        yield event("edgar",url,doc["name"]+" filed "+form,published,now,"corporate",topic,
                    form=form, filer_cik=cik, reporting_period=rows["reportDate"][i],
                    companies=[doc["name"],cik] if base in {"10-K","10-Q","8-K"} else [],
                    delayed_disclosure=delayed)


CALENDAR = "https://www.bls.gov/schedule/news_release/bls.ics"


def release_calendar(raw, now):
    for section in raw.decode().split("BEGIN:VEVENT")[1:]:
        values = dict(line.split(":",1) for line in section.split("END:VEVENT")[0].splitlines() if ":" in line)
        stamp = values.get("DTSTART;TZID=US-Eastern") or values.get("DTSTART;TZID=America/New_York")
        if not stamp or not values.get("SUMMARY"):
            continue
        scheduled = datetime.strptime(stamp,"%Y%m%dT%H%M%S").replace(tzinfo=NY)
        if now <= scheduled <= now+timedelta(days=10):
            # No publication time in the feed. First retrieval is the first admissible time.
            identity = "bls-calendar-"+digest([values.get("UID"),stamp,values["SUMMARY"]])[:18]
            yield (identity,{"url":CALENDAR,"usage":"Public BLS release schedule metadata"},
                   {"id":identity,"source":identity,"provider":"bls-calendar","published_at":now.isoformat(),
                    "known_at":now.isoformat(),"precision":"first observed; publication time unavailable",
                    "scope":"US","kind":"macro","topic":"economic release calendar","summary":values["SUMMARY"],
                    "risk_date":scheduled.isoformat(),"stage":"unknown"})


def collect(providers=None, ciks=(), getter=fetch, clock=lambda:datetime.now(timezone.utc)):
    """Isolate each provider failure. Stable IDs permit retaining first observation."""
    providers = list(providers if providers is not None else [*FEEDS,"ofac","register","bls-calendar","treasury"])
    tasks = []
    for p in providers:
        if p in FEEDS:
            tasks.append((p,FEEDS[p][0],lambda raw,now,p=p:rss(p,raw,now)))
        elif p == "bls-calendar":
            tasks.append((p,CALENDAR,release_calendar))
        elif p == "treasury":
            url = "https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json"
            def yields(raw,now,source_url=url):
                artifact = json.loads(raw)
                if artifact.get("complete") is not True or artifact.get("legacy_type") != "daily_treasury_yield_curve":
                    raise ValueError("incomplete or unexpected Treasury release")
                current = artifact["current"]
                day = datetime.strptime(current["Date"], "%m/%d/%Y").date()
                published = instant(artifact["published_at"])
                if day.isoformat() != artifact["effective_date"] or day > published.astimezone(NY).date():
                    raise ValueError("inconsistent Treasury release dates")
                if now.astimezone(NY).date() - day > timedelta(days=10):
                    raise ValueError("stale Treasury observation")
                from market import number
                short, long = number(float(current["2 Yr"])), number(float(current["10 Yr"]))
                title = f"Treasury 2y {short}%, 10y {long}%, slope {round(100*(long-short), 4)} bp"
                yield event("treasury",source_url,title,published,now,"macro","Treasury yields",
                            observation_day=day.isoformat())
            tasks.append((p,url,yields))
        elif p in {"ofac","register"}:
            tasks.append((p,OFAC if p=="ofac" else REGISTER,sanctions if p=="ofac" else register))
        else:
            raise ValueError("unknown public intelligence provider")
    if len(ciks)>40:
        raise ValueError("limit each SEC batch to 40 approved CIKs")
    for cik in dict.fromkeys(ciks):
        if not re.fullmatch(r"\d{1,10}",str(cik)):
            raise ValueError("invalid SEC CIK")
        tasks.append(("edgar-"+str(cik),f"https://data.sec.gov/submissions/CIK{int(cik):010}.json",filings))
    sources, events, coverage = {}, {}, {}
    sec_limited = False
    for provider,url,parse in tasks:
        try:
            agent = "ETF-Intelligence/1.0 public research"
            if provider.startswith("edgar"):
                contact = os.environ.get("SEC_USER_AGENT","")
                if "@" not in contact or sec_limited:
                    coverage[provider] = {"status":"contact required or batch rate-limited"}
                    continue
                agent = contact
                time.sleep(0.25)
            raw = getter(url,agent)
            now = clock()
            rows = [r for r in parse(raw,now) if r]
            for key,source,row in rows:
                sources[key], events[key] = source,row
            coverage[provider] = {"status":"ok","items":len(rows),"retrieved_at":now.isoformat()}
        except (ValueError, KeyError, IndexError, TypeError, OSError, ET.ParseError) as exc:
            status = exc.code if isinstance(exc,HTTPError) else type(exc).__name__
            if status == 429 and provider.startswith("edgar"):
                sec_limited = True
            coverage[provider] = {"status":"unavailable","error":status}
    return {"sources":sources,"events":list(events.values()),"coverage":coverage}
