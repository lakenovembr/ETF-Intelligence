"""Opt-in IEX market-data adapter. Read only the market-data host. No accounts/orders API."""
import json
import os
from datetime import timedelta
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from market import NY, Packet, instant, number
from sources import NoRedirect

DATA = "https://data.alpaca.markets"
CITATION = {"url":"https://docs.alpaca.markets/docs/historical-stock-data-1",
            "usage":"Private entitled IEX equity market data; operator verified coverage and storage rights"}


def market_get(path,params):
    key = os.environ.get("ETF_DATA_KEY")
    secret = os.environ.get("ETF_DATA_SECRET")
    if not (key and secret):
        raise ValueError("market-data credentials missing")
    req = Request(DATA+path+"?"+urlencode(params), headers={"APCA-API-KEY-ID":key,
                  "APCA-API-SECRET-KEY":secret,"User-Agent":"ETF-Intelligence market research"})
    with build_opener(NoRedirect()).open(req,timeout=20) as response:
        raw = response.read(4_000_001)
    if len(raw)>4_000_000:
        raise ValueError("market-data response too large")
    return json.loads(raw)


def refresh(packet, at, control, getter=market_get, clock=None):
    """Bootstrap from a qualified packet. Explicit action factors cover every imported date."""
    if control.get("iex_rights_reviewed") is not True or packet.data["mode"]!="research":
        raise ValueError("private research IEX use and retention must be reviewed")
    day = at.astimezone(NY).date().isoformat()
    universe = packet.universe(day,at)
    symbols = sorted({"SPY",*universe,*(f["benchmark"] for f in universe.values() if f.get("benchmark"))})
    if len(symbols)>100:
        raise ValueError("pilot market-data batch exceeds 100 symbols")
    actions = {(a["symbol"],a["session"]):a for a in packet.data.get("corporate_actions",[])
               if instant(a["known_at"])<=at and a["source"] in packet.data["sources"]}
    def factor(symbol,date):
        row = actions.get((symbol,date))
        if not row or number(row["split"])<=0 or number(row["dividend"])<0:
            return None
        return row
    data = {**packet.data,"sources":{**packet.data["sources"],"iex-market":CITATION},
            "quotes":list(packet.data.get("quotes",[])),"bars":list(packet.data["bars"])}
    common = {"feed":"iex","symbols":",".join(symbols)}
    prior = [d for d in packet.sessions if d<day and packet.cutoff(d)<at][-64:]
    missing = {d for d in prior for s in symbols if (s,d) not in packet.bars and factor(s,d)}
    if missing:
        params = {**common,"timeframe":"1Day","start":min(missing),"end":day,
                  "adjustment":"raw","limit":10000}
        reply = getter("/v2/stocks/bars",params)
        if reply.get("next_page_token"):
            raise ValueError("incomplete daily history response")
        seen = (clock() if clock else at).isoformat()
        for symbol,rows in reply.get("bars",{}).items():
            for row in rows:
                date = instant(row["t"]).astimezone(NY).date().isoformat()
                action = factor(symbol,date)
                if date not in missing or (symbol,date) in packet.bars or not action:
                    continue
                data["bars"].append({"session":date,"symbol":symbol,"open":row["o"],"high":row["h"],
                                     "low":row["l"],"close":row["c"],"volume":row["v"],"split":action["split"],
                                     "dividend":action["dividend"],"known_at":seen,"source":"iex-market"})
    reply = getter("/v2/stocks/trades/latest",common)
    seen = (clock() if clock else at).isoformat()
    for symbol,row in reply.get("trades",{}).items():
        action = factor(symbol,day)
        if action and instant(row["t"])<=instant(seen):
            data["quotes"].append({"symbol":symbol,"price":row["p"],"observed_at":row["t"],"known_at":seen,
                                   "split_since_close":action["split"],"source":"iex-market"})
    return Packet(data)
