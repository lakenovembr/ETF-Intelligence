"""Read an explicitly licensed, dated research packet. No network or broker access."""
import hashlib
import json
import math
from datetime import date, datetime, timedelta, timezone
from statistics import mean, stdev
from urllib.parse import parse_qsl, urlparse
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
POLICY = {"version": "pilot-1", "lookbacks": [5, 20], "top": 3, "dollar_volume": 1_000_000,
          "round_trip_bps": 20, "benchmark": "SPY", "atr_stop": 1.5, "atr_target": 3,
          "horizons": [5, 10], "weights": [1, 1, 1]}


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()


def instant(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        raise ValueError("timezone required")
    return moment.astimezone(timezone.utc)


def number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("expected a finite number")
    return value


class Packet:
    def __init__(self, data):
        self.data = data
        if data["mode"] not in ("synthetic", "research") or data["membership"] not in ("dated", "current-only"):
            raise ValueError("unknown provenance mode")
        for source in data["sources"].values():
            url = urlparse(source["url"])
            secret_keys = {"token","key","apikey","api_key","access_token","signature","x-amz-signature"}
            if (url.scheme != "https" or not url.hostname or url.username or url.password
                    or any(k.lower() in secret_keys for k,_ in parse_qsl(url.query))
                    or not source["usage"].strip()):
                raise ValueError("source URL and use basis required")
        self.sessions = []
        self.closes = {}
        for row in data["calendar"]:
            day = date.fromisoformat(row["session"])
            close = instant(row["close"])
            if day != close.astimezone(NY).date() or day.weekday() > 4 or row["session"] in self.closes:
                raise ValueError("invalid calendar session")
            self.sessions.append(day.isoformat())
            self.closes[day.isoformat()] = close
        if self.sessions != sorted(self.closes) or not self.sessions:
            raise ValueError("calendar must be chronological")
        if data["mode"] == "research" and data.get("usage_reviewed") is not True:
            raise ValueError("confirm data usage rights before research")
        for f in data["funds"]:
            date.fromisoformat(f["effective"])
            if f.get("end"):
                date.fromisoformat(f["end"])
            instant(f["known_at"])
        for f in data["funds"]:
            proof = f.get("verification") or {}
            for key in ("objective", "prospectus", "holdings"):
                if key in proof and proof[key] not in data["sources"]:
                    raise ValueError("unrecognized eligibility citation")
            if proof:
                if instant(proof["verified_at"]) > instant(f["known_at"]):
                    raise ValueError("fund record predates eligibility verification")
                if date.fromisoformat(proof["holdings_as_of"]) > instant(proof["verified_at"]).date():
                    raise ValueError("holdings postdate verification")
            weights = f.get("exposures", [])
            if any(not 0 < number(row["weight"]) <= 1 for row in weights) or sum(row["weight"] for row in weights) > 1.00001:
                raise ValueError("invalid disclosed portfolio weights")
        self.bars = {}
        for bar in data["bars"]:
            key = (bar["symbol"], bar["session"])
            if key in self.bars:
                raise ValueError("duplicate bar")
            prices = [number(bar[k]) for k in ("low", "open", "close", "high")]
            if min(prices) <= 0 or min(prices) != prices[0] or max(prices) != prices[-1]:
                raise ValueError("invalid raw OHLC")
            if number(bar["volume"]) < 0 or number(bar["split"]) <= 0 or number(bar["dividend"]) < 0:
                raise ValueError("invalid volume or corporate action")
            if instant(bar["known_at"]) < self.closes[bar["session"]]:
                raise ValueError("final bar predates close")
            self.bars[key] = bar
        for row in [*data["bars"], *data["funds"], *data["events"], data["calendar_source"]]:
            if row["source"] not in data["sources"]:
                raise ValueError("unknown source")
        for row in data["events"]:
            if instant(row["published_at"]) > instant(row["known_at"]):
                raise ValueError("event known before publication")

    def cutoff(self, session):
        return self.closes[session] + timedelta(hours=2)

    def window(self, symbol, days, cutoff):
        rows = [self.bars.get((symbol, day)) for day in days]
        if not rows or any(r is None or instant(r["known_at"]) > cutoff for r in rows):
            raise ValueError(f"{symbol}: incomplete or stale session data")
        return rows

    def universe(self, session, cutoff=None):
        cutoff = cutoff or self.cutoff(session)
        result = {}
        for row in self.data["funds"]:
            if row["effective"] > session or instant(row["known_at"]) > cutoff:
                continue
            key = row["symbol"]
            rank = (row["effective"], instant(row["known_at"]))
            if key in result and rank == result[key][0]:
                raise ValueError("ambiguous mandate")
            if key not in result or rank > result[key][0]:
                result[key] = (rank, row)
        return {k: v[1] for k, v in result.items()}

    def evidence(self, session, cutoff=None):
        cutoff = cutoff or self.cutoff(session)
        items = {}
        for row in self.data["events"]:
            published = instant(row["published_at"])
            if cutoff - timedelta(days=10) <= published <= instant(row["known_at"]) <= cutoff:
                items[(row["source"], row["id"])] = row
        return [items[k] for k in sorted(items)]


def eligible(fund, session):
    conditions = {"country": "US", "currency": "USD", "type": "ETF", "mandate": "equity-index",
                  "leverage": 1, "inverse": False, "single_stock": False, "derivative_strategy": False}
    for k, v in conditions.items():
        if type(fund.get(k)) is not type(v) or fund[k] != v:
            return "unverified or excluded " + k
    if fund.get("end") and session >= fund["end"]:
        return "inactive"
    if not fund.get("fund_id") or not fund.get("sector") or not fund.get("benchmark"):
        return "incomplete mandate"
    proof = fund.get("verification") or {}
    if not fund.get("name") or not all(proof.get(k) for k in ("objective","prospectus","holdings","verified_at","holdings_as_of")):
        return "missing issuer mandate, prospectus or dated holdings evidence"
    if proof.get("diversified") is not True or proof.get("synthetic_single_company") is not False:
        return "unverified diversification or synthetic single-company exposure"
    if type(proof.get("distinct_issuers")) is not int or proof["distinct_issuers"] < 2:
        return "insufficient verified holdings"
    if (date.fromisoformat(session) - date.fromisoformat(proof["holdings_as_of"])).days > 120:
        return "holdings verification older than 120 days"
    return None


def features(rows):
    """Raw OHLC, split = new/old shares, dividend per post-split share on ex-date."""
    returns, ranges = [], []
    for prev, curr in zip(rows, rows[1:]):
        comparable = prev["close"] / curr["split"]
        returns.append((curr["close"] + curr["dividend"]) / comparable - 1)
        ranges.append(max(curr["high"] - curr["low"], abs(curr["high"] - comparable),
                          abs(curr["low"] - comparable)) / curr["close"])
    level = [1.0]
    for ret in returns:
        level.append(level[-1] * (1 + ret))
    last = rows[-1]
    return {"momentum5": level[-1] / level[-6] - 1, "momentum20": level[-1] / level[-21] - 1,
            "trend": level[-1] / mean(level[-20:]) - 1,
            "mean_reversion5": mean(level[-5:]) / level[-1] - 1,
            "volatility": stdev(returns[-20:]) * math.sqrt(252),
            "atr_fraction": mean(ranges[-14:]),
            "dollar_volume": mean(r["volume"] * r["close"] for r in rows[-20:]),
            "volume_ratio": last["volume"] / max(1, mean(r["volume"] for r in rows[-21:-1])),
            "close": last["close"]}


def intelligence(events):
    """Separate missing coverage from neutral commentary. Never infer news polarity."""
    result = {}
    for kind in ("macro", "news", "catalyst", "sentiment"):
        items = [e for e in events if e["kind"] == kind]
        result[kind] = {"coverage":"observations supplied" if items else "unknown",
                        "items":[{"id":e["id"],"scope":e["scope"],"source":e["source"],
                                  "summary":e["summary"]} for e in items]}
    return result


def regime(metrics):
    if metrics["trend"] < 0:
        return "declining"
    return "volatile advance" if metrics["volatility"] > 0.25 else "advancing"


def screen(packet, day, policy=POLICY, *, decision_day=None, as_of=None):
    index = packet.sessions.index(day)
    if index < 21:
        raise ValueError("22 sessions required for regime comparison")
    days = packet.sessions[index-21:index+1]
    cutoff = as_of or packet.cutoff(day)
    decision_day = decision_day or day
    if cutoff > datetime.now(timezone.utc):
        raise ValueError("cutoff has not occurred")
    broad = policy["benchmark"]
    try:
        market = packet.window(broad, days, cutoff)
    except ValueError as exc:
        calendar_source = packet.data["calendar_source"]["source"]
        return {"session":day, "as_of":cutoff.isoformat(), "mode":packet.data["mode"],
                "membership":packet.data["membership"], "strategy":policy, "status":"abstain",
                "reason":str(exc), "regime":"unknown", "candidates":[], "ranked":[],
                "analysis":{}, "rejected":{}, "citations":{calendar_source:packet.data["sources"][calendar_source]}}

    current = features(market[1:])
    previous = features(market[:-1])
    reject, pool, rotation, inputs = {}, {}, {}, {broad: digest(market)}
    evidence_ids = {packet.data["calendar_source"]["source"], *(r["source"] for r in market)}
    for symbol, fund in sorted(packet.universe(decision_day, cutoff).items()):
        reason = eligible(fund, decision_day)
        if reason:
            reject[symbol] = reason
            continue
        try:
            rows = packet.window(symbol, days[1:], cutoff)
            ref = fund["benchmark"] if fund["benchmark"] != symbol else broad
            reference = packet.window(ref, days[1:], cutoff)
        except ValueError as exc:
            reject[symbol] = str(exc)
            continue
        inputs[symbol] = digest(rows)
        evidence_ids.update(r["source"] for r in rows + reference)
        inputs["reference:" + ref] = digest(reference)
        m, b = features(rows), features(reference)
        m.update(rs5=m["momentum5"]-b["momentum5"], rs20=m["momentum20"]-b["momentum20"],
                 broad20=m["momentum20"]-current["momentum20"])
        rotation.setdefault(fund["sector"], []).append((m["broad20"], m["momentum5"]-current["momentum5"]))
        if "min_relative20" in policy and m["rs20"] < policy["min_relative20"]:
            reject[symbol] = "relative-strength gate"
            continue
        if m["dollar_volume"] < policy["dollar_volume"] or m["trend"] <= 0 or m["atr_fraction"] <= 0:
            reject[symbol] = "liquidity, trend or range gate"
            continue
        atr = m["atr_fraction"] * m["close"]
        risk = policy["atr_stop"] * atr
        if risk >= m["close"]:
            reject[symbol] = "nonpositive scenario stop"
            continue
        pool[symbol] = {"fund": fund, "metrics": m, "scenario": {
            "reference": m["close"], "stop": m["close"]-risk, "target": m["close"]+policy["atr_target"]*atr,
            "reward_risk": policy["atr_target"]/policy["atr_stop"],
            "entry": "next session open for evaluation", "expiry_sessions": [5, 10]}}
    for item in pool.values():
        ranks = []
        for col in ("rs5", "rs20", "broad20"):
            v = item["metrics"][col]
            values = [p["metrics"][col] for p in pool.values()]
            ranks.append((sum(x < v for x in values) + 0.5*sum(x == v for x in values))/len(values))
        item["score"] = mean(ranks)
    ranked = sorted(pool, key=lambda s: (-pool[s]["score"], s))
    events = packet.evidence(decision_day, cutoff)
    evidence_ids.update(r["source"] for r in events)
    mandates = packet.universe(decision_day, cutoff)
    evidence_ids.update(f["source"] for f in mandates.values())
    for fund in mandates.values():
        proof = fund.get("verification", {})
        evidence_ids.update(proof[k] for k in ("objective","prospectus","holdings") if k in proof)
    return {"session": day, "as_of": cutoff.isoformat(), "mode": packet.data["mode"],
            "status":"screened" if ranked else "abstain", "membership": packet.data["membership"], "strategy": policy, "regime": regime(current),
            "previous_regime": regime(previous), "market": current, "events": events, "intelligence": intelligence(events),
            "sector_strength": sorted(({"sector":s, "relative20":mean(x[0] for x in v),
                "relative5":mean(x[1] for x in v), "funds":len(v)} for s,v in rotation.items()),
                key=lambda row:-row["relative20"]),
            "ranked": ranked, "candidates": ranked[:policy["top"]], "analysis": pool, "rejected": reject,
            "citations": {k:packet.data["sources"][k] for k in sorted(evidence_ids)},
            "universe_digest": digest(mandates), "bar_digests": inputs,
            "calendar_digest": digest([(d,packet.closes[d].isoformat()) for d in days])}
