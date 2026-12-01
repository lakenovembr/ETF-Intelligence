"""Research signal trajectories and postmortems. Preserve the original pilot outcome contract."""
from collections import defaultdict
from statistics import mean

from evaluation import outcome, postmortem
from ledger import entries, put
from market import digest, instant
from research import HORIZONS


def excursion(rows):
    """Extrema of total wealth from next-session open, in entry-price units."""
    start = rows[0]["open"]
    units = 1.0
    favorable = adverse = 0.0
    for i, row in enumerate(rows):
        dividend = 0.0
        if i:
            units *= row["split"]
            dividend = row["dividend"]
        favorable = max(favorable, units*(row["high"]+dividend)/start-1)
        adverse = min(adverse, units*(row["low"]+dividend)/start-1)
        units *= 1+dividend/row["close"]
    return favorable, adverse


def evaluate_history(db, packet, through, as_of=None):
    resolved = pending = 0
    unavailable = []
    recorded_times = dict(db.execute("SELECT identity,recorded_at FROM events WHERE kind='run'"))
    for key,run in entries(db,"run"):
        if run["mode"]!=packet.data["mode"] or run["session"]>through:
            continue
        for symbol in run["candidates"]:
            item = run["analysis"][symbol]
            for horizon in HORIZONS:
                try:
                    result = outcome(packet,run,symbol,horizon,through,as_of if run.get("slot") else None)
                except ValueError as exc:
                    unavailable.append([key,symbol,horizon,str(exc)])
                    continue
                if result is None:
                    pending += 1
                    continue
                metrics = item["metrics"]
                vol = metrics["volatility"]
                result["net_r_multiple"] = result["net"]/(metrics["atr_fraction"]*run["strategy"]["atr_stop"])
                result["net_over_expected_vol"] = result["net"]/(vol*(horizon/252)**.5) if vol else None
                identity = f"{key}/{symbol}/{horizon}"
                # Keep byte-compatible pilot records, including existing mature outcomes.
                if horizon in run["strategy"]["horizons"]:
                    put(db,"outcome",identity,result)
                last = packet.sessions.index(result["exit_session"])
                days = packet.sessions[last-horizon+1:last+1]
                cutoff = (as_of if run.get("slot") else None) or packet.cutoff(days[-1])
                bars = packet.window(symbol,days,cutoff)
                refs = packet.window(run["strategy"]["benchmark"],days,cutoff)
                available = max(packet.cutoff(days[-1]),*(instant(b["known_at"]) for b in bars+refs))
                mfe,mae = excursion(bars)
                ref = item["scenario"]["reference"]
                first = bars[0]
                signal_to_open = (first["open"]+first["dividend"])*first["split"]/ref
                # Explicit mark-to-exit total return includes the first ex-date distribution.
                basis = ref
                wealth = 1.0
                for row in bars:
                    wealth *= row["split"]*(row["close"]+row["dividend"])/basis
                    basis = row["close"]
                tech = item.get("technicals",{})
                record = {**result, "signal_id":f"{key}/{symbol}", "mode":run["mode"],
                          "version":run["strategy"]["version"], "available_at":available.isoformat(),
                          "study_origin":("synthetic" if run["mode"]=="synthetic" else
                              "reconstruction" if (instant(recorded_times[key])-instant(run["as_of"])).total_seconds()>3600
                              else "contemporaneous"),
                          "reference":ref, "mark_to_exit":wealth-1, "mark_to_open":signal_to_open-1,
                          "mfe":mfe,"mae":mae,"sector":item["fund"]["sector"],
                          "topics":sorted({e["topic"] for e in item.get("mapped",[])}),
                          "indicator_values":{"momentum5":metrics["momentum5"],"rs20":metrics["rs20"],
                                              "rsi14":tech.get("rsi14"),"volume_ratio":metrics["volume_ratio"],
                                              "volatility":vol,"mean_reversion5":metrics["mean_reversion5"]},
                          "assumptions":{"positive absolute trend":result["positive"],
                                         "outperformance after costs":result["beat_benchmark"]},
                          "thesis_outcome":"outperformed" if result["beat_benchmark"] else "underperformed"}
                put(db,"trajectory",identity,record)
                resolved += 1
    return {"mature_verified":resolved,"pending":pending,"unavailable":unavailable}


def weekly_learning(db, mode, version, at):
    groups = defaultdict(list)
    rows = [r for _,r in entries(db,"trajectory") if r["mode"]==mode and r["version"]==version
            and instant(r["available_at"])<=at]
    misses = defaultdict(int)
    for r in rows:
        # Keep distinct holding periods; a 20-session return is not a five-session observation.
        groups[("sector",r["sector"],r["horizon"])].append(r)
        groups[("regime",r["regime"],r["horizon"])].append(r)
        for topic in r["topics"]:
            groups[("catalyst",topic,r["horizon"])].append(r)
        for name,value in r["assumptions"].items():
            if not value:
                misses[(name,r["horizon"])] += 1
    cohorts = [{"dimension":dim,"value":name,"horizon":h,"count":len(values),
                "mean_net_excess":mean(r["excess"] for r in values),
                "hit_rate":mean(r["beat_benchmark"] for r in values)}
               for (dim,name,h),values in sorted(groups.items())]
    indicators = []
    primary = [r for r in rows if r["horizon"]==5]
    for name in sorted({k for r in primary for k in r["indicator_values"]}):
        values = sorted((r["indicator_values"][name],r["excess"]) for r in primary if r["indicator_values"][name] is not None)
        size = len(values)//3
        separated = size and values[size-1][0]<values[-size][0]
        delta = mean(y for _,y in values[-size:])-mean(y for _,y in values[:size]) if size>=3 and separated else None
        indicators.append({"name":name,"count":len(values),"upper_minus_lower_tercile_net_excess":delta})
    return {"mode":mode,"version":version,"as_of":at.isoformat(),"count":len(rows),"primary_count":len(primary),
            "cohorts":cohorts,"indicator_comparison":sorted(indicators,key=lambda x:(
                x["upper_minus_lower_tercile_net_excess"] is None,-(x["upper_minus_lower_tercile_net_excess"] or 0))),
            "failed_assumptions":[{"assumption":n,"horizon":h,"count":c} for (n,h),c in sorted(misses.items())],
            "postmortems":postmortem(rows), "source_digest":digest(rows),
            "interpretation":"Descriptive, overlapping research cohorts. Validate proposed changes out of sample."}
