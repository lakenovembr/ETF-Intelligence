"""Deterministic fictional research packet for tests, never market evidence."""
import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def fixture():
    src = {"url":"https://example.invalid/synthetic","usage":"fictional test only"}
    data = {"mode":"synthetic","membership":"dated","sources":{"fixture":src},"calendar":[],
            "calendar_source":{"source":"fixture"},"bars":[],"funds":[],"events":[]}
    previous = {"AAA":50,"BBB":30,"SPY":100}
    day = date(2024,1,2)
    for i in range(110):
        if day.weekday() == 5:
            day += timedelta(days=2)
        session = day.isoformat()
        close = datetime.combine(day,time(16),ZoneInfo("America/New_York"))
        known = close + timedelta(minutes=30)
        data["calendar"].append({"session":session,"close":close.isoformat()})
        for symbol in previous:
            start = previous[symbol]
            move = {"AAA":0.003 if i%35<25 else -0.006,"BBB":0.0018,"SPY":0.001}[symbol]
            end = start*(1+move+0.0002*(i%3))
            data["bars"].append({"symbol":symbol,"session":session,"open":start,"high":max(start,end)*1.005,
                "low":min(start,end)*0.995,"close":end,"volume":200000,"dividend":0,"split":1,
                "known_at":known.isoformat(),"source":"fixture"})
            previous[symbol] = end
        day += timedelta(days=1)
    for symbol in ("AAA","BBB","LEV"):
        data["funds"].append({"symbol":symbol,"fund_id":"fiction-"+symbol,"country":"US","currency":"USD",
            "sector":"industry-"+symbol,"type":"ETF","mandate":"equity-index","effective":"2024-01-01",
            "known_at":"2024-01-01T12:00:00Z","benchmark":"SPY","leverage":2 if symbol=="LEV" else 1,
            "inverse":False,"single_stock":False,"derivative_strategy":False,"source":"fixture"})
    for fund in data["funds"]:
        fund.update(name="Fictional diversified "+fund["symbol"], verification={
            "objective":"fixture", "prospectus":"fixture", "holdings":"fixture",
            "holdings_as_of":"2023-12-31", "verified_at":fund["known_at"],
            "distinct_issuers":12, "diversified":True, "synthetic_single_company":False},
            exposures=[{"company":"Fictional manufacturer","industry":"equipment",
                        "sector":fund["sector"], "weight":0.12}])
    # Dated refresh maintains archived eligibility later in the fictional sample.
    from copy import deepcopy
    for original in list(data["funds"]):
        refresh = deepcopy(original)
        refresh.update(effective="2024-04-01", known_at="2024-04-01T12:00:00Z")
        refresh["verification"].update(holdings_as_of="2024-03-28", verified_at=refresh["known_at"])
        data["funds"].append(refresh)
    data["events"].append({"source":"fixture","id":"test-release","kind":"macro","scope":"US",
        "summary":"Fictional release for testing only","published_at":"2024-02-01T12:00:00Z",
        "known_at":"2024-02-01T13:00:00Z"})
    return data


def intraday_fixture():
    data = fixture()
    calendars = data["calendar"]
    data["quotes"] = []
    for bar in data["bars"]:
        day = datetime.fromisoformat(bar["session"]).date()
        for hour,minute in [(10,29),(12,29),(15,14)]:
            stamp = datetime.combine(day,time(hour,minute),ZoneInfo("America/New_York"))
            data["quotes"].append({"symbol":bar["symbol"],"price":bar["open"]*1.001,
                                   "observed_at":stamp.isoformat(),"known_at":stamp.isoformat(),
                                   "source":"fixture","split_since_close":1})
    for i in range(0,len(calendars),5):
        day = calendars[i]["session"]
        stamp = day+"T12:00:00+00:00"
        for kind,scope,name in [("macro","US","Fictional macro release"),("corporate","equipment","Fictional earnings release")]:
            data["events"].append({"id":kind+day,"topic":kind,"scope":scope,"summary":name,
                "companies":["Fictional manufacturer"] if kind=="corporate" else [],
                "verification":"primary","direction":"supportive","source":"fixture",
                "known_at":stamp,"published_at":stamp,"kind":kind})
    return data


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--intraday",action="store_true")
    print(json.dumps(intraday_fixture() if parser.parse_args().intraday else fixture()))
