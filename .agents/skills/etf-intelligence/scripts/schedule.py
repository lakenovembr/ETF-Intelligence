"""Exchange-calendar gates and immutable slot histories. All public outputs are research-only."""
from datetime import datetime, time, timedelta, timezone

from alerts import enqueue, fund_message, setup
from ledger import entries, put, save_run
from market import NY, Packet, digest, eligible, instant
from memory import evaluate_history, weekly_learning
from research import STRATEGY, research_scan


def times(packet, day, midday=False):
    today = datetime.fromisoformat(day).date()
    local = lambda hour, minute: datetime.combine(today,time(hour,minute),NY)
    if today.weekday()==6:
        return {"weekly":local(18,0)}
    if day not in packet.closes:
        if not packet.sessions[0] <= day <= packet.sessions[-1] and today.weekday()<5:
            raise ValueError("exchange calendar does not cover the requested day")
        return {}
    close = packet.closes[day].astimezone(NY)
    afternoon = min(local(15,15), close-timedelta(minutes=45))
    result = {"morning":local(10,30),"afternoon":afternoon}
    if midday and local(12,30)<afternoon:
        result["midday"] = local(12,30)
    return dict(sorted(((k,v) for k,v in result.items() if v<close), key=lambda pair:pair[1]))


def due_slot(packet, at, midday=False):
    day = at.astimezone(NY).date().isoformat()
    for name,start in times(packet,day,midday).items():
        end = start+timedelta(minutes=40)
        if name!="weekly":
            end = min(end,packet.closes[day])
        if start<=at<end:
            return name
    return None


def active_signals(db, packet, run):
    """Compare each open research thesis against its own original levels and current eligibility."""
    at = instant(run["as_of"])
    session = run["session"]
    outcomes = []
    watched = set()
    terminal = {r["signal_id"] for _,r in entries(db,"signal_status") if r["state"]=="exit_condition"}
    for key,previous in entries(db,"run"):
        if (previous["mode"]!=run["mode"] or previous["strategy"]["version"]!=run["strategy"]["version"]
                or instant(previous["as_of"])>=at or not previous["candidates"]):
            continue
        if previous["session"] not in packet.closes:
            raise ValueError("session archive incomplete for active signal review")
        start = packet.sessions.index(previous["session"])
        current = packet.sessions.index(session)
        for symbol in previous["candidates"]:
            signal = key+"/"+symbol
            if signal in terminal:
                continue
            item = previous["analysis"][symbol]
            state,explanation = "setup_update","Original research conditions remain under observation."
            fund = packet.universe(session,at).get(symbol)
            quote = run["marks"].get(symbol)
            price = quote["price"] if quote else None
            if current-start>=10:
                state,explanation = "exit_condition","Ten-session research horizon reached."
            elif not fund or fund["fund_id"]!=item["fund"]["fund_id"] or eligible(fund,session):
                state,explanation = "deterioration","Current eligibility or identity could not be verified."
            elif not quote:
                state,explanation = "deterioration","A current mark is missing; price levels cannot be verified."
            else:
                # Adjust original price levels into today's share units before comparison.
                factor = 1.0
                if current>start:
                    try:
                        for row in packet.window(symbol,packet.sessions[start+1:current],at) if current>start+1 else []:
                            factor *= row["split"]
                        factor *= quote["split_since_close"]
                    except ValueError:
                        factor = None
                if factor is None:
                    state,explanation = "deterioration","Corporate-action continuity could not be established."
                elif price<=item["scenario"]["stop"]/factor or price>=item["scenario"]["target"]/factor:
                    state,explanation = "exit_condition","Observed price crossed an original split-adjusted research boundary."
                elif symbol not in run["analysis"] or run.get("market_risk") or run["analysis"][symbol]["veto"]:
                    state,explanation = "deterioration","Trend, liquidity, risk or evidence gate deteriorated."
            if state!="exit_condition":
                watched.add(symbol)
            outcomes.append((signal,symbol,state,explanation,previous,item))
    return outcomes, watched


def process(db, packet, at, slot, opinions=None, policy=STRATEGY):
    """Commit the scan, all signals, monitoring observations and alerts in one transaction."""
    day = at.astimezone(NY).date().isoformat()
    planned = times(packet,day,midday=True).get(slot)
    if planned is None or not planned<=at<planned+timedelta(minutes=40) or (slot!="weekly" and at>=packet.closes[day]):
        raise ValueError("outside exchange schedule window")
    if at > datetime.now(timezone.utc):
        raise ValueError("future research time")
    prefix = "/".join((packet.data["mode"],policy["version"],day,slot))
    db.execute("BEGIN IMMEDIATE")
    with db:
        existing = db.execute("SELECT 1 FROM events WHERE kind='scheduled_result' AND identity=?",(prefix,)).fetchone()
        if existing:
            return {"run":prefix,"status":"already recorded"}
        setup(db)
        before = db.execute("SELECT COALESCE(MAX(rowid),0) FROM alert_outbox").fetchone()[0]
        mature = [d for d in packet.sessions if packet.cutoff(d)<=at]
        if not mature:
            raise ValueError("no completed research session")
        evaluation = evaluate_history(db,packet,mature[-1],at)
        if slot=="weekly":
            report = weekly_learning(db,packet.data["mode"],policy["version"],at)
            put(db,"weekly_review",prefix,report)
            proposals = report["postmortems"]
            example = proposals[0]["proposal"] if proposals else "Awaiting mature observations."
            enqueue(db,prefix,"weekly_review",f'{packet.data["mode"]} weekly review | {at.isoformat()}\n'
                    f'{report["primary_count"]} five-session outcomes. {len(evaluation["unavailable"])} unresolved endpoints. {example}')
            result = {"run":prefix,"status":"weekly","evaluation":evaluation,"review":report}
        else:
            history = [r for _,r in entries(db,"trajectory")]
            run = research_scan(packet,at,slot,history,opinions,policy)
            prior, watched = active_signals(db,packet,run)
            for signal,symbol,state,reason,original,item in prior:
                status = {"signal_id":signal,"state":state,"as_of":run["as_of"],"reason":reason}
                put(db,"signal_status",prefix+"/"+signal,status)
                if state!="setup_update" or symbol not in run["candidates"]:
                    combined = {**run,"citations":{**original["citations"],**run["citations"]}}
                    enqueue(db,prefix+"/"+signal,state,fund_message(combined,symbol,item,state,reason))
            save_run(db,run)
            for symbol in run["candidates"]:
                kind = "setup_update" if symbol in watched else "new_setup"
                enqueue(db,prefix+"/"+symbol,kind,fund_message(run,symbol,run["analysis"][symbol],kind))
            if run.get("market_risk") or (run.get("previous_regime") and run["previous_regime"]!=run["regime"]):
                enqueue(db,prefix,"market_risk",f'{run["mode"]} | {run["as_of"]} | Benchmark regime {run["regime"]}, latest move {run.get("market_move",0):+.2%}.')
            if run.get("reason"):
                enqueue(db,prefix,"system_failure",f'{run["mode"]} | {run["as_of"]} | '+run["reason"])
            if slot!="midday" and not run["candidates"]:
                enqueue(db,prefix,"no_opportunities",f'{run["mode"]} | {run["as_of"]} | No supported opportunity. '+run.get("reason","Insufficient score, eligibility, freshness or risk coverage."))
            if slot=="afternoon":
                enqueue(db,prefix,"daily_summary",f'{prefix} | {run["as_of"]} | '+str(len(run["candidates"]))+
                        f' supported setups, {len(prior)} prior signals reviewed, {evaluation["pending"]} pending endpoints.')
            if slot!="afternoon":
                enqueue(db,prefix,"check_complete",f'{run["mode"]} | {prefix} | {run["as_of"]} | '
                        f'{slot} check: {len(run["candidates"])} qualifying, {len(prior)} reassessed. '
                        +run.get("reason","See the dated research record for coverage."))
            result = {"run":prefix,"status":run["status"],"ranked":run["ranked"],"candidates":run["candidates"],
                      "reassessed":len(prior),"evaluation":evaluation}
        result["alert_ids"] = [r[0] for r in db.execute("SELECT alert_id FROM alert_outbox WHERE rowid>? ORDER BY rowid",(before,))]
        put(db,"scheduled_result",prefix,result)
        return result


def store_evidence(db, batch):
    """Store first-seen public fragments once; a corrected article is a new observation."""
    with db:
        for event in batch["events"]:
            source = batch["sources"][event["source"]]
            ignored = {"known_at"}
            if event.get("precision","").startswith("first observed"):
                ignored.add("published_at")
            identity = digest([event["id"],{k:v for k,v in event.items() if k not in ignored},source])
            if not db.execute("SELECT 1 FROM events WHERE kind='public_evidence' AND identity=?",(identity,)).fetchone():
                put(db,"public_evidence",identity,{"event":event,"source":source})


def ingest(db, packet, batch):
    store_evidence(db,batch)
    return with_evidence(db,packet)


def with_evidence(db, packet):
    data = {**packet.data,"events":list(packet.data["events"]),"sources":dict(packet.data["sources"])}
    for _,record in entries(db,"public_evidence"):
        row = record["event"]
        source = row["source"]
        if source in data["sources"] and data["sources"][source]!=record["source"]:
            raise ValueError("source identifier collision")
        data["events"].append(row)
        data["sources"][source] = record["source"]
    return Packet(data)
