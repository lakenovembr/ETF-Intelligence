"""Paired replay of the actual morning/afternoon scanner with embargoed temporal folds."""
from datetime import timedelta
from statistics import mean

from evaluation import outcome, summary
from market import digest
from research import STRATEGY, research_scan, score_policy
from schedule import times


def paired_replay(packet, train_end, holdout_start, through, changes):
    if packet.data["membership"]!="dated":
        raise ValueError("historical membership with closed funds required")
    if changes.get("version") in (None,STRATEGY["version"]):
        raise ValueError("name a distinct experimental version")
    candidate = score_policy(changes)
    first,hold,stop = (packet.sessions.index(s) for s in (train_end,holdout_start,through))
    if first<45 or hold-first<26 or stop-hold<12:
        raise ValueError("insufficient dates for purged intraday folds")
    folds = {}
    # Split all symbols on common sessions and purge the longest comparison endpoint (10).
    for name,start,end in (("development",34,first),("validation",first+2,hold-2),("holdout",hold,stop)):
        arms = {}
        for arm,policy in (("baseline",STRATEGY),("candidate",candidate)):
            labels = {h:[] for h in (5,10)}
            unresolved = {h:0 for h in labels}
            slots = gaps = 0
            daily = {h:[] for h in labels}
            for i in range(start,end-9):
                day = packet.sessions[i]
                for slot,at in times(packet,day).items():
                    slots += 1
                    run = research_scan(packet,at,slot,policy=policy)
                    if run.get("reason"):
                        gaps += 1
                        continue
                    for h in labels:
                        cohort = []
                        for s in run["candidates"]:
                            try:
                                r = outcome(packet,run,s,h,packet.sessions[end],packet.cutoff(packet.sessions[end]))
                            except ValueError:
                                unresolved[h] += 1
                                continue
                            labels[h].append(r)
                            cohort.append(r["net"])
                        if len(cohort)==len(run["candidates"]):
                            daily[h].append(mean(cohort) if cohort else 0.0)
            arms[arm] = {"slots":slots,"missing_benchmark":gaps,
                         **{str(h):{**summary(rows),"unresolved":unresolved[h],"complete_slots":len(daily[h]),
                                    "equal_weight_slot_mean_net":mean(daily[h]) if daily[h] else None}
                            for h,rows in labels.items()}}
        baseline,trial = arms["baseline"]["5"],arms["candidate"]["5"]
        supported = (baseline["count"] and trial["count"] and not arms["candidate"]["missing_benchmark"]
                     and not (baseline["unresolved"] or trial["unresolved"])
                     and baseline["complete_slots"]==trial["complete_slots"])
        delta = trial["equal_weight_slot_mean_net"]-baseline["equal_weight_slot_mean_net"] if supported else None
        folds[name] = {**arms,"primary_net_delta":delta,
                       "candidate_higher_on_this_sample":delta>0 if delta is not None else None}
    return {"baseline":STRATEGY,"candidate":candidate,"mode":packet.data["mode"],"data":digest(packet.data),
            "train_end":train_end,"holdout_start":holdout_start,"through":through,"folds":folds,
            "scope":"frozen deterministic scores on archived quotes; narrative opinions and adaptive history excluded",
            "activation":"disabled; require prospective and manual validation"}
