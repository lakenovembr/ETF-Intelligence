"""Point-in-time intraday research. Completed daily bars and intraday marks have distinct roles."""
import math
from datetime import datetime, timedelta, timezone
from statistics import mean

from indicators import technicals
from market import POLICY, NY, digest, eligible, instant, number, screen

HORIZONS = (1, 3, 5, 10, 20)
WEIGHTS = {"technical":18,"relative_strength":17,"regime":8,"catalyst":9,"macro":6,
           "political":5,"sector_rotation":9,"liquidity":7,"history":5,"downside":11,"agreement":5}
STRATEGY = {**POLICY, "version":"intraday-1", "factor_weights":WEIGHTS, "threshold":62,
            "cost_bps":{"commission_round_trip":0,"spread_round_trip":8,"slippage_per_side":6},
            "quote_max_minutes":20, "evaluation_horizons":list(HORIZONS)}
MANUAL = "Manual decision and execution only. Obtain employer pre-clearance before any actual trade."
SOCIAL = {"social","reddit","commentary","sentiment"}
POLITICAL = {"political","regulatory","geopolitical","legislation","congressional"}
STAGES = {"unknown","rhetoric","proposal","issued rule","issued document","enacted","implemented"}
CHANNELS = (
    (("semiconductor","chip export","export control"),("technology","semiconductors"),"Export access can change addressable sales and compliance costs."),
    (("crude oil","natural gas","petroleum","oil supply"),("energy","transportation"),"Input prices and producer margins can move in opposite directions."),
    (("interest rate","fomc","monetary policy","credit","regulation z"),("financials","real estate"),"Financing costs and lending margins can change."),
    (("tariff","supply chain","manufacturing"),("industrials","materials"),"Input costs and order volumes can change."),
    (("sanction","designations"),("energy","financials"),"Counterparty restrictions may alter financing or commodity supply."),
)


def score_policy(changes):
    policy = {**STRATEGY, **changes}
    if set(changes) - {"version","factor_weights","threshold","cost_bps"}:
        raise ValueError("unsupported intraday research policy field")
    if not isinstance(policy["version"],str) or not policy["version"].strip() or "/" in policy["version"]:
        raise ValueError("invalid strategy version")
    weights = policy["factor_weights"]
    if set(weights)!=set(WEIGHTS) or any(number(w)<0 for w in weights.values()) or sum(weights.values())<=0:
        raise ValueError("factor weights must cover the eleven documented factors")
    if not 0 <= number(policy["threshold"]) <= 100:
        raise ValueError("invalid research threshold")
    costs = policy["cost_bps"]
    if set(costs)!=set(STRATEGY["cost_bps"]) or any(number(v)<0 for v in costs.values()):
        raise ValueError("unsupported cost assumptions")
    policy["round_trip_bps"] = costs["commission_round_trip"]+costs["spread_round_trip"]+2*costs["slippage_per_side"]
    return policy


def latest_marks(packet, at, max_minutes):
    """Ignore future revisions and unsourced marks. Never substitute the day's final bar."""
    result = {}
    for row in packet.data.get("quotes",[]):
        observed, known = instant(row["observed_at"]), instant(row["known_at"])
        if observed > known or row["source"] not in packet.data["sources"] or number(row["price"]) <= 0:
            raise ValueError("invalid quote observation")
        if number(row["split_since_close"]) <= 0:
            raise ValueError("unknown intraday corporate-action basis")
        if (known > at or observed.astimezone(NY).date() != at.astimezone(NY).date()
                or at-observed > timedelta(minutes=max_minutes)):
            continue
        rank = (observed,known)
        symbol = row["symbol"]
        if symbol in result and rank == result[symbol][0] and row != result[symbol][1]:
            raise ValueError("conflicting intraday marks")
        if symbol not in result or rank > result[symbol][0]:
            result[symbol] = (rank,row)
    return {s:r for s,(_,r) in result.items()}


def terms(items):
    return {str(i).strip().casefold() for i in items if i}


def known_history(history, at, mode, version):
    return [r for r in history if r["mode"]==mode and r["version"]==version and
            instant(r["available_at"]) <= at and r["horizon"]==5 and r.get("study_origin")!="reconstruction"]


def map_event(event, fund, mark, last_close, history):
    topic = event.get("topic",event["scope"])
    text = (event["summary"]+" "+topic).casefold()
    sectors, industries, companies = (terms(event.get(k,[])) for k in ("sectors","industries","companies"))
    mechanism = event.get("mechanism")
    for keywords, inferred, channel in CHANNELS:
        if any(word in text for word in keywords):
            sectors.update(inferred)
            mechanism = mechanism or channel
    held = []
    for h in fund.get("exposures",[]):
        names = terms([h.get("company"),h.get("cik"),h.get("industry"),h.get("sector")])
        if names & (companies|industries|sectors) or any(
                len(n)>=4 and n in text for n in terms([h.get("company"),h.get("industry")])):
            held.append(h)
    sector_match = fund["sector"].casefold() in sectors
    direct = fund["symbol"] in event.get("etfs",[])
    weight = sum(h["weight"] for h in held)
    if not (direct or sector_match or weight >= .01):
        return None
    stage = event.get("stage","unknown")
    if stage not in STAGES:
        raise ValueError("invalid policy stage")
    delayed = event.get("delayed_disclosure",False) or event.get("kind")=="congressional" or event.get("form") in {"4","13F-HR","13F-NT","NPORT-P"}
    supplementary = event["kind"] in SOCIAL
    direction = event.get("direction","unknown")
    # A curated direction is an assessment. Raw headlines never imply long or short.
    assessment = {"supportive":1.0,"adverse":0.0,"mixed":0.5}.get(direction)
    if event.get("verification") not in ("primary","corroborated"):
        assessment = None
    if delayed or supplementary or stage in ("proposal","rhetoric") or (event["kind"] in POLITICAL and stage not in {"enacted","implemented","issued rule"}):
        assessment = None
    analogues = [r for r in history if topic in r["topics"] and r["sector"]==fund["sector"]]
    prior = mark["price"]*mark["split_since_close"]/last_close-1 if mark and last_close else None
    after_publication = mark and instant(mark["observed_at"]) >= instant(event["published_at"])
    return {"event":event["id"],"source":event["source"],"published_at":event["published_at"],
            "precision":event.get("precision","timestamp"),"known_at":event["known_at"],"headline":event["summary"],
            "topic":topic,"kind":event["kind"],"stage":stage,"sectors":sorted(sectors),
            "industries":sorted(industries),"companies":sorted(companies | terms(h.get("company") for h in held)),
            "reported_weight":weight if held else None,"match":"reported holdings" if held else "issuer or sector mandate",
            "holdings_as_of":fund["verification"]["holdings_as_of"],
            "mechanism":mechanism or "A disclosed holding or mandate is affected. Verify earnings, discount-rate or demand transmission.",
            "assessment":assessment,"delayed_disclosure":delayed,"supplementary":supplementary,
            "repricing":{"change_since_prior_close":prior if after_publication else None,
                         "assessment":"Price response alone cannot isolate the event or establish full pricing."},
            "analogues":{"count":len(analogues),"mean_net_excess":mean(r["excess"] for r in analogues) if len(analogues)>=5 else None},
            "bull":"Upside requires favorable transmission to the disclosed exposures and sustained relative strength.",
            "bear":"Costs, adverse policy or anticipated benefits already reflected in price can impair the thesis.",
            "invalidation":"Recheck the mandate, event status, exposures and price invalidation level.",
            "risk_date":event.get("risk_date") or event.get("next_release")}


def bounded(value):
    return max(0.0,min(1.0,value))


def component_score(metrics, tech, mapped, macro, rotation, regime, history, agreement, policy):
    def assessed(items):
        values = [m["assessment"] for m in items if m["assessment"] is not None]
        return mean(values) if values else None
    technical = mean([float(metrics["close"]>=tech["sma20"]),float(40<=tech["rsi14"]<=75),
                      float(tech["macd_12_26"]>=tech["macd_signal9"])]) if tech["macd_signal9"] is not None else None
    factors = {"technical":technical, "relative_strength":bounded(.5+5*(metrics["rs5"]+metrics["rs20"])),
               "regime":{"advancing":1.0,"volatile advance":.5,"declining":0.0}.get(regime),
               "catalyst":assessed([e for e in mapped if e["kind"] not in POLITICAL|SOCIAL|{"macro"}]),
               "macro":mean(macro) if macro else None,
               "political":assessed([e for e in mapped if e["kind"] in POLITICAL]),
               "sector_rotation":bounded(.5+5*rotation), "liquidity":bounded(metrics["dollar_volume"]/(5*policy["dollar_volume"])),
               "history":bounded(.5+10*mean(r["excess"] for r in history)) if len(history)>=5 else None,
               "downside":bounded(1-abs(tech["drawdown"])/.20), "agreement":agreement}
    weights = policy["factor_weights"]
    total = sum(weights.values())
    points = {k:(v or 0)*weights[k]/total*100 for k,v in factors.items()}
    return {"score":sum(points.values()),"inputs":factors,"points":points,
            "evidence_coverage":sum(weights[k] for k,v in factors.items() if v is not None)/total,
            "missing":[k for k,v in factors.items() if v is None]}


def research_scan(packet, at, slot, history=(), opinions=None, policy=STRATEGY):
    day = at.astimezone(NY).date().isoformat()
    index = packet.sessions.index(day)
    if index < 22:
        raise ValueError("at least 22 previous trading sessions required")
    prior = packet.sessions[index-1]
    run = screen(packet,prior,policy,decision_day=day,as_of=at)
    run.update(session=day, slot=slot, daily_bars_through=prior, as_of=at.isoformat(), strategy=policy)
    marks = latest_marks(packet,at,policy["quote_max_minutes"])
    run["marks"] = marks
    run["upcoming"] = [{"event":e["id"],"summary":e["summary"],"date":e["risk_date"],"source":e["source"]}
                       for e in run.get("events",[]) if e.get("risk_date") and e["risk_date"][:10]>=day]
    run["citations"].update({q["source"]:packet.data["sources"][q["source"]] for q in marks.values()})
    if run.get("reason") or policy["benchmark"] not in marks:
        run.update(status="abstain",reason=run.get("reason","no fresh intraday benchmark mark"),candidates=[],ranked=[],analysis={})
        return run
    broad = policy["benchmark"]
    run["market_move"] = marks[broad]["price"]*marks[broad]["split_since_close"]/run["market"]["close"]-1
    risk = run["market_move"] <= -.02
    run["market_risk"] = risk
    days = packet.sessions[max(0,index-63):index]
    known = known_history(history,at,run["mode"],policy["version"])
    eligible_funds = packet.universe(day,at)
    run["eligible"] = {s:f["fund_id"] for s,f in eligible_funds.items() if not eligible(f,day)}
    # Keep the research packet independent of an opinion derived from it.
    run["evidence_digest"] = digest([run["as_of"],slot,policy,run["bar_digests"],run["events"],
                                     marks,run["universe_digest"],known])
    if opinions and opinions.get("evidence_digest")!=run["evidence_digest"]:
        raise ValueError("role opinions do not match frozen evidence")
    rotation = {item["sector"]:item["relative20"] for item in run["sector_strength"]}
    mapped_events = set()
    initial_pool = set(run["analysis"])
    for s, item in list(run["analysis"].items()):
        fund = item["fund"]
        if s not in marks:
            run["rejected"][s] = "missing or stale intraday reference"
            del run["analysis"][s]
            continue
        # Require contiguous history for long indicators. Never fill gaps.
        try:
            rows = packet.window(s,days,at)
            benchmark = packet.window(broad,days,at)
        except ValueError:
            rows = packet.window(s,days[-21:],at)
            benchmark = packet.window(broad,days[-21:],at)
        tech = technicals(rows,benchmark)
        mapped = [m for e in run["events"] if (m:=map_event(e,fund,marks[s],rows[-1]["close"],known))]
        mapped_events.update(m["event"] for m in mapped)
        regional = [r for r in known if r["sector"]==fund["sector"] and r["regime"]==run["regime"]]
        macro = [{"supportive":1.0,"adverse":0.0,"mixed":.5}[e["direction"]] for e in run["events"]
                 if e["kind"]=="macro" and e.get("verification") in ("primary","corroborated") and e.get("direction") in {"supportive","adverse","mixed"} and
                 (e.get("scope") in ("US","broad market") or any(m["event"]==e["id"] for m in mapped))]
        opinion = (opinions or {}).get("funds",{}).get(s)
        agreement = None
        if opinion:
            validate_opinion(opinion,run["citations"])
            if opinion["method"]=="isolated":
                agreement = mean({"supportive":1,"mixed":.5,"adverse":0}[role["view"]]
                                 for role in (opinion["bull"],opinion["bear"]))
        rating = component_score(item["metrics"],tech,mapped,macro,rotation[fund["sector"]],run["regime"],regional,agreement,policy)
        ref = marks[s]["price"]
        atr = tech["atr14"]/marks[s]["split_since_close"]
        stop, target = ref-policy["atr_stop"]*atr, ref+policy["atr_target"]*atr
        item.update(technicals=tech,mapped=mapped,rating=rating,score=rating["score"],opinion=opinion,
                    scenario={"reference":ref,"observed_at":marks[s]["observed_at"],"stop":stop,"target":target,
                              "downside_pct":stop/ref-1,"upside_pct":target/ref-1,"reward_risk":(target-ref)/(ref-stop),
                              "entry":"next session open for comparable evaluation","expiry_sessions":[5,10]})
        item["bull"] = opinion["bull"]["argument"] if opinion else "Trend and relative strength can persist toward the upside level if liquidity holds."
        item["bear"] = opinion["bear"]["argument"] if opinion else "Mean reversion, event repricing or a break below the downside level can invalidate the setup."
        item["intraday_return"] = ref*marks[s]["split_since_close"]/rows[-1]["close"]-1
        breached = ref <= (rows[-1]["close"]-policy["atr_stop"]*tech["atr14"])/marks[s]["split_since_close"]
        item["veto"] = risk or breached or stop<=0 or tech["macd_signal9"] is None or bool(opinion and opinion["decision"]!="candidate")
    run["event_exposures"] = {}
    for s in run["eligible"]:
        if s in run["analysis"]:
            mapped = run["analysis"][s]["mapped"]
        else:
            mark = marks.get(s)
            previous_bar = packet.bars.get((s,prior))
            close = previous_bar["close"] if previous_bar and instant(previous_bar["known_at"])<=at else None
            mapped = [m for e in run["events"] if (m:=map_event(e,eligible_funds[s],mark,close,known))]
        for mapping in mapped:
            mapped_events.add(mapping["event"])
            run["event_exposures"].setdefault(mapping["event"],[]).append(
                {"symbol":s,"reported_weight":mapping["reported_weight"],"match":mapping["match"],
                 "mechanism":mapping["mechanism"]})
    run["unmapped_events"] = [e["id"] for e in run["events"] if e["id"] not in mapped_events]
    run["ranked"] = sorted(run["analysis"],key=lambda s:(-run["analysis"][s]["score"],s))
    run["candidates"] = [s for s in run["ranked"] if not run["analysis"][s]["veto"]
                         and run["analysis"][s]["score"]>=policy["threshold"]][:policy["top"]] if slot!="midday" else []
    if initial_pool and not run["analysis"]:
        run["reason"] = "No screened fund has a fresh intraday mark."
    run["status"] = "screened" if run["candidates"] else ("risk-only" if slot=="midday" else "abstain")
    return run


def validate_opinion(opinion, citations):
    if opinion["method"] not in {"isolated","sequential"} or opinion["decision"] not in {"candidate","watch","veto"}:
        raise ValueError("invalid research method or risk decision")
    specialists = opinion.get("specialists",{})
    allowed = {"technical_analyst","macroeconomic_analyst","political_regulatory_analyst",
               "corporate_sec_analyst","news_sentiment_analyst","etf_exposure_analyst",
               "quantitative_validation_researcher","trade_historian","strategy_learning_researcher"}
    if not isinstance(specialists,dict) or set(specialists)-allowed:
        raise ValueError("unknown research role")
    for claim in specialists.values():
        if not claim.get("finding") or not claim.get("citations") or not set(claim["citations"])<=citations.keys():
            raise ValueError("specialist finding needs frozen source citations")
    for name in ("bull","bear","arbiter"):
        role = opinion[name]
        if role.get("view") not in {"supportive","adverse","mixed"} or not all(
                isinstance(role.get(k),str) and role[k].strip() for k in ("argument","invalidation")):
            raise ValueError("incomplete role opinion")
        if not role.get("citations") or not set(role["citations"])<=citations.keys():
            raise ValueError("role cites evidence outside packet")
