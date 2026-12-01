"""Evaluate every frozen model candidate, whether anyone acted on it or not."""
import math
from collections import Counter, defaultdict
from statistics import mean, stdev

from market import POLICY, digest, eligible, instant, screen


def total_return(rows):
    start, last = rows[0], rows[-1]
    growth = start["close"] / start["open"]
    for prev, curr in zip(rows, rows[1:]):
        growth *= curr["split"] * (curr["close"] + curr["dividend"]) / prev["close"]
    return growth - 1


def outcome(packet, run, symbol, horizon, through, available_by=None):
    i = packet.sessions.index(run["session"])
    end = i + horizon
    if end >= len(packet.sessions) or packet.sessions[end] > through:
        return None
    days = packet.sessions[i+1:end+1]
    cutoff = available_by or packet.cutoff(days[-1])
    original = packet.universe(run["session"],instant(run["as_of"])).get(symbol)
    frozen = run.get("analysis",{}).get(symbol,{}).get("fund")
    if frozen and (not original or frozen["fund_id"] != original["fund_id"]):
        raise ValueError(f"{symbol}: original fund identity mismatch")
    if original:
        active = packet.universe(days[-1]).get(symbol)
        if not active or active["fund_id"] != original["fund_id"] or (active.get("end") and active["end"] <= days[-1]):
            raise ValueError(f"{symbol}: closure or identity change needs reconciliation")
    bars = packet.window(symbol, days, cutoff)
    ref = packet.window(run["strategy"]["benchmark"], days, cutoff)
    gross = total_return(bars)
    net = gross - run["strategy"]["round_trip_bps"]/10000
    benchmark = total_return(ref)
    return {"signal_session":run["session"], "entry_session":days[0], "exit_session":days[-1],
            "horizon":horizon, "symbol":symbol, "entry_open":bars[0]["open"], "exit_close":bars[-1]["close"],
            "sources_at_exit":{r["source"]:packet.data["sources"][r["source"]]["url"] for r in bars+ref},
            "bar_digest":digest([bars,ref]), "gross":gross, "net":net, "benchmark":benchmark, "excess":net-benchmark,
            "beat_benchmark":net > benchmark, "positive":net > 0,
            "regime":run["regime"], "sources":sorted({r["source"] for r in bars+ref})}


def summary(records):
    if not records:
        return {"count":0}
    net = [r["net"] for r in records]
    return {"count":len(net), "net_mean":mean(net), "mean_excess":mean(r["excess"] for r in records),
            "direction_hit_rate":mean(r["positive"] for r in records),
            "benchmark_hit_rate":mean(r["beat_benchmark"] for r in records),
            "net_mean_over_dispersion":mean(net)/stdev(net) if len(net)>1 and stdev(net)>0 else None}


def postmortem(records):
    groups = defaultdict(list)
    for r in records:
        groups[(r["horizon"], r["regime"])].append(r)
    observations = []
    for (h, regime), values in sorted(groups.items()):
        misses = [r for r in values if not r["beat_benchmark"]]
        wins = [r for r in values if r["beat_benchmark"]]
        failures = Counter()
        for item in misses:
            if item["gross"] > item["benchmark"]:
                failures["gross edge consumed by modeled costs"] += 1
            elif item["gross"] <= 0 < item["benchmark"]:
                failures["negative ETF return in a rising benchmark"] += 1
            else:
                failures["gross ETF return trailed or matched benchmark"] += 1
        dominant = failures.most_common(1)[0][0] if failures else None
        if dominant == "gross edge consumed by modeled costs":
            proposal = "Test a stricter liquidity floor and doubled cost assumptions."
        elif dominant:
            proposal = "Test a positive relative-strength threshold against this regime cohort."
        else:
            proposal = "Check whether apparent wins survive doubled costs in a new forward period."
        ordered = sorted(values,key=lambda r:r["excess"])
        extremes = [ordered[0],ordered[-1]] if len(ordered)>1 else ordered
        scaled = [r["net_over_expected_vol"] for r in values if r["net_over_expected_vol"] is not None]
        observations.append({
            "regime":regime, "horizon":h, "metrics":summary(values),
            "misses":len(misses), "wins":len(wins), "miss_attribution":dict(failures),
            "mean_realized_r":mean(r["net_r_multiple"] for r in values),
            "mean_risk_scaled_return":mean(scaled) if scaled else None,
            "examples":[{"symbol":r["symbol"],"session":r["signal_session"],"excess":r["excess"]}
                        for r in extremes],
            "lesson":f"{len(misses)} of {len(values)} missed the benchmark after costs."
                     + (f" Most common observed miss: {dominant}." if dominant else ""),
            "proposal":proposal, "status":"hypothesis only; requires new validation and human review"})
    return observations


def portfolio_path(packet, signals, horizon, first, last, cost_bps):
    """Long-only equal sleeves, marked daily. Stop reporting if any held bar is unavailable."""
    cash, peak, max_dd, nav = 1.0, 1.0, 0.0, 1.0
    lots = []
    bought = 0
    series = []
    for i in range(first,last+1):
        day = packet.sessions[i]
        cutoff = packet.cutoff(day)
        names = signals.get(i-1,[])
        sleeve = min(nav/horizon,cash)
        for symbol in names:
            row = packet.window(symbol,[day],cutoff)[0]
            budget = sleeve/len(names)
            units = budget / (row["open"]*(1+cost_bps/20000))
            cash -= budget
            lots.append((symbol,units,i,i+horizon-1))
            bought += 1
        active = []
        value = 0.0
        for symbol,units,entry,expiry in lots:
            row = packet.window(symbol,[day],cutoff)[0]
            if i > entry:
                fund = packet.universe(day).get(symbol)
                origin = packet.universe(packet.sessions[entry-1]).get(symbol)
                if not fund or not origin or fund["fund_id"] != origin["fund_id"] or (fund.get("end") and day >= fund["end"]):
                    raise ValueError(f"{symbol}: reconcile held fund identity")
                units *= row["split"]
                cash += units*row["dividend"]
            if expiry == i:
                cash += units*row["close"]*(1-cost_bps/20000)
            else:
                active.append((symbol,units,entry,expiry))
                value += units*row["close"]
        lots = active
        marked = cash+value
        series.append(marked/nav-1)
        nav = marked
        peak = max(peak,nav)
        max_dd = max(max_dd,1-nav/peak)
    return {"net_return":nav-1, "max_drawdown":max_dd, "sleeves_filled":bought,
            "annualized_sharpe_rf0":mean(series)/stdev(series)*math.sqrt(252) if len(series)>1 and stdev(series)>0 else None}


def validate(packet, train_end, holdout_start, through, policy=POLICY):
    """Frozen-rule walk-forward. Decision dates shared across the entire fund panel."""
    sessions = packet.sessions
    train, hold, stop = (sessions.index(x) for x in (train_end,holdout_start,through))
    if packet.data["membership"] != "dated":
        raise ValueError("dated universe including inactive funds required for validation")
    if train < 31 or hold-train < 22 or stop-hold < 10:
        raise ValueError("insufficient disjoint development, validation or holdout sessions")
    per_fold = {}
    for label, first, last in (("development",21,train),("validation",train+2,hold-2),
                               ("untouched_holdout",hold,stop)):
        signals = {}
        missing_market_sessions = 0
        records = defaultdict(list)
        cohort_returns = defaultdict(list)
        unavailable = Counter()
        # Use common 10-session purge even for primary 5-session endpoint.
        for i in range(first,last-9):
            day = sessions[i]
            run = screen(packet,day,policy)
            if run.get("reason") and run["regime"] == "unknown":
                missing_market_sessions += 1
            signals[i] = run["candidates"]
            universe = [s for s,f in packet.universe(day).items() if not eligible(f,day)]
            momentum = sorted(run["analysis"],key=lambda s:(-run["analysis"][s]["metrics"]["momentum20"],s))
            arms = {"screen":run["candidates"], "eligible_equal_weight":universe,
                    "momentum":momentum[:policy["top"]], "market":[policy["benchmark"]]}
            for arm, names in arms.items():
                for h in policy["horizons"]:
                    daily = []
                    for symbol in names:
                        try:
                            item = outcome(packet,run,symbol,h,through)
                        except ValueError:
                            unavailable[(arm,h)] += 1
                            continue
                        records[(arm,h)].append(item)
                        daily.append(item["net"])
                    if len(daily) == len(names):
                        cohort_returns[(arm,h)].append(mean(daily) if daily else 0.0)
        per_fold[label] = {f"{arm}_{h}":{**summary(records[(arm,h)]),"unresolved":unavailable[(arm,h)],
                            "complete_session_mean_net":mean(cohort_returns[(arm,h)]) if cohort_returns[(arm,h)] else None,
                            "complete_sessions":len(cohort_returns[(arm,h)])}
                            for arm in arms for h in policy["horizons"]}
        per_fold[label]["missing_market_sessions"] = missing_market_sessions
        for h in policy["horizons"]:
            try:
                portfolio = portfolio_path(packet,signals,h,first,last,policy["round_trip_bps"])
            except ValueError as exc:
                portfolio = {"unavailable":str(exc)}
            per_fold[label][f"screen_{h}"]["portfolio"] = portfolio
    return {"policy":policy,"mode":packet.data["mode"],"train_end":train_end,"holdout_start":holdout_start,
            "through":through,"folds":per_fold,"trial_count":1,"activation":"research only",
            "unit":"per-signal endpoint returns; overlapping cohorts, no compound portfolio return"}
