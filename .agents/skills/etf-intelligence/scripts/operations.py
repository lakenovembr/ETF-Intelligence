"""CLI glue for the hosted worker and the equivalent local, credential-free rehearsal."""
import argparse
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from alerts import dispatch, enqueue, preview
from cloud_state import NativeState, PrivateState, native_root
from intake import public_intake
from urllib.error import HTTPError
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError
from recovery import scheduled_backup
from ledger import connect, entries, put
from health import daily_receipts, readiness, smoke
from market import NY, Packet, digest, instant
from memory import evaluate_history
from prices import refresh
from packet_builder import ensure_packet, rights_reviewed
from research import STRATEGY, known_history, research_scan
from roles import role_packets
from schedule import due_slot, ingest, process, with_evidence
from sources import collect
from supplemental import import_public
from validation import paired_replay


def load(path):
    return json.loads(Path(path).read_text())


def utcnow():
    return datetime.now(timezone.utc)


def archive_prices(db, packet, enriched):
    with db:
        for row in enriched.data["bars"][len(packet.data["bars"]):]:
            put(db,"market_bar",row["symbol"]+"/"+row["session"],row)
        for row in enriched.data["quotes"][len(packet.data.get("quotes",[])):]:
            key = digest([row["symbol"],row["observed_at"],row["source"]])
            if not db.execute("SELECT 1 FROM events WHERE kind='market_quote' AND identity=?",(key,)).fetchone():
                put(db,"market_quote",key,row)


def restore_prices(db, packet):
    data = dict(packet.data)
    bars = dict(packet.bars)
    quotes = list(data.get("quotes",[]))
    from prices import CITATION
    data["sources"] = {**data["sources"],"iex-market":CITATION}
    for _,r in entries(db,"market_bar"):
        key = (r["symbol"],r["session"])
        existing = bars.get(key)
        if existing and existing!=r:
            raise ValueError("input history conflicts with archived bar")
        bars[key] = r
    quotes.extend(r for _,r in entries(db,"market_quote"))
    data.update(bars=list(bars.values()),quotes=quotes)
    return Packet(data)


def prepare_roles(db,packet,at,slot):
    if slot=="weekly":
        raise ValueError("weekly review uses tick")
    mature = [d for d in packet.sessions if packet.cutoff(d)<=at]
    with db:
        evaluate_history(db,packet,mature[-1],at)
    history = [r for _,r in entries(db,"trajectory")]
    run = research_scan(packet,at,slot,history)
    role_history = known_history(history,at,run["mode"],STRATEGY["version"])
    return {"run":run,"briefs":{s:role_packets(run,s,[r for r in role_history if r["symbol"]==s])
                               for s in run["ranked"][:STRATEGY["top"]]}}


def configured_store():
    local = native_root()
    if local is not None:
        return NativeState(local)
    return PrivateState(os.environ.get("ETF_STATE_REPO",""),os.environ.get("ETF_STATE_TOKEN",""),
                        os.environ.get("ETF_STATE_BRANCH") or "main")


def hosted_worker(prepare=False, opinions=None, expected_slot=None):
    store = configured_store()
    with tempfile.TemporaryDirectory() as directory:
        path,data,control = store.restore(directory)
        packet = Packet(data)
        db = connect(path)
        try:
            live = control.get("live_telegram") is True
            if live and packet.data["mode"]!="research":
                raise ValueError("use mock delivery for synthetic packets")
            checkpoint = lambda:store.checkpoint(db)
            def deliver():
                if live and not readiness()["telegram_configured"]:
                    return [{"state":"pending; Telegram runtime bindings missing"}]
                return dispatch(db,live=live,checkpoint=checkpoint)

            at = utcnow()
            slot = due_slot(packet,at,control.get("midday") is True)
            if not slot or (expected_slot and expected_slot!=slot):
                return {"status":"outside scheduled window"}
            try:
                packet = restore_prices(db,packet)
                day = at.astimezone(NY).date().isoformat()
                key = "/".join((packet.data["mode"],STRATEGY["version"],day,slot))
                frozen = dict(entries(db,"prepared")).get(key)
                done = db.execute("SELECT 1 FROM events WHERE kind='scheduled_result' AND identity=?",(key,)).fetchone()
                if not (frozen or done):
                    if rights_reviewed(control) and slot!="weekly":
                        updated = refresh(packet,at,{**control,"iex_rights_reviewed": True},clock=utcnow)
                        archive_prices(db,packet,updated)
                        packet = restore_prices(db,packet)
                    if slot!="midday":
                        batch = collect(control.get("providers"),control.get("ciks",[]))
                        packet = ingest(db,packet,batch)
                        with db:
                            put(db,"source_check",digest(batch["coverage"]),batch["coverage"])
                            for provider,info in batch["coverage"].items():
                                if info["status"]!="ok":
                                    enqueue(db,f"{day}/{slot}/{provider}","system_failure",
                                            f"{day} {slot}: {provider} unavailable. Coverage is incomplete.")
                    else:
                        packet = with_evidence(db,packet)
                else:
                    packet = with_evidence(db,packet)
                if due_slot(packet,utcnow(),control.get("midday") is True)!=slot:
                    raise ValueError("research window expired during preparation")
                cutoff = instant(frozen["as_of"]) if frozen else utcnow()
                if prepare and slot!="weekly" and not done:
                    report = prepare_roles(db,packet,cutoff,slot)
                    with db:
                        put(db,"prepared",key,{"as_of":cutoff.isoformat(),
                                               "digest":report["run"].get("evidence_digest")})
                    checkpoint()
                    return report
                if opinions and not frozen:
                    raise ValueError("first prepare and freeze the hosted packet")
                result = process(db,packet,cutoff,slot,opinions)
            except (ValueError,KeyError,TypeError,OSError) as exc:
                # Never put exception text, HTTP URLs or private packet contents in logs.
                with db:
                    enqueue(db,f"{at.date()}/{slot}/{type(exc).__name__}","system_failure",
                            f"{at.date()} {slot}: research failed ({type(exc).__name__}). Inspect private inputs.")
                checkpoint()
                deliver()
                checkpoint()
                raise RuntimeError("hosted research failed; inspect private source and system status") from None
            checkpoint()
            receipts = deliver()
            checkpoint()
            return {"status":result["status"], "run":result["run"],
                    "delivery_states":[r["state"] for r in receipts], "backup":scheduled_backup()}
        finally:
            db.close()


def add_commands(subs):
    specs = {"public-intake":[], "timer":["expected-slot"], "doctor":[], "delivery-test":["db"], "status":["packet","db","day"], "cloud-status":[], "cloud-delivery-test":[], "import-public":["db","file"],"collect":[], "tick":["packet","db","at"], "prepare":["packet","db","at"],
             "alerts":["db"],"deliver":["db"],"cloud-run":[], "cloud-prepare":[],
             "compare":["packet","db","candidate","train-end","holdout-start","through"]}
    for name,required in specs.items():
        p = subs.add_parser(name)
        for field in required:
            p.add_argument("--"+field,required=True)
        if name in {"tick","prepare"}:
            p.add_argument("--midday",action="store_true")
            p.add_argument("--opinions")
        if name=="status":
            p.add_argument("--midday",action="store_true")
        if name=="cloud-run":
            p.add_argument("--opinions")
        if name=="collect":
            p.add_argument("--providers",nargs="+")
            p.add_argument("--cik",action="append",default=[])
        if name in {"deliver","delivery-test","cloud-delivery-test"}:
            p.add_argument("--live",action="store_true")
    return specs


def command(args):
    if args.op=="public-intake":
        return public_intake("on-demand")
    if args.op=="timer":
        if args.expected_slot not in {"morning","midday","afternoon","weekly"}:
            raise ValueError("invalid timer slot")
        health = readiness()
        if health["store_configured"] and health["storage"] == "private cloud directory":
            try:
                blocked = ensure_packet(configured_store(), args.expected_slot, utcnow())
            except (OSError, ValueError, TypeError, KeyError, BadZipFile, ParseError) as exc:
                blocked = {"research_status": "blocked generating market inputs",
                           "error": type(exc).__name__}
                if isinstance(exc, HTTPError):
                    blocked["http_status"] = exc.code
            if blocked:
                if "research_status" in blocked:
                    blocked["public_intake"] = public_intake(args.expected_slot)
                    blocked["backup"] = scheduled_backup()
                return blocked
            health = readiness()
        if not health["store_configured"] or health.get("input_packet_present") is False:
            details = {}
            if health["store_configured"] and health["input_packet_present"] is False:
                details["public_intake"] = public_intake(args.expected_slot)
                details["backup"] = scheduled_backup()
            return {**health,**details,"expected_slot":args.expected_slot,"checked_at":utcnow().isoformat(),
                    "research_status":"blocked before market scan","telegram_status":"no delivery"}
        return hosted_worker(prepare=True,expected_slot=args.expected_slot)
    if args.op=="doctor":
        return readiness()
    if args.op in {"cloud-status","cloud-delivery-test"}:
        store = configured_store()
        with tempfile.TemporaryDirectory() as directory:
            day = utcnow().astimezone(NY).date().isoformat()
            if args.op=="cloud-delivery-test":
                db = connect(store.ledger(directory))
                try:
                    return smoke(db,day,args.live,lambda:store.checkpoint(db))
                finally:
                    db.close()
            if readiness().get("input_packet_present") is False:
                return {**readiness(),"session":day,"research_status":"waiting for a qualified packet", "verified_live_slots":0}
            path,data,control = store.restore(directory)
            db = connect(path)
            try:
                return daily_receipts(db,Packet(data),day,utcnow(),control.get("midday") is True)
            finally:
                db.close()
    if args.op in {"cloud-run","cloud-prepare"}:
        path = getattr(args,"opinions",None)
        return hosted_worker(args.op=="cloud-prepare",load(path) if path else None)
    if args.op=="collect":
        return collect(args.providers,args.cik)
    db = connect(args.db)
    try:
        if args.op=="import-public":
            from schedule import store_evidence
            batch = import_public(load(args.file))
            store_evidence(db,batch)
            return {"admitted":len(batch["events"])}
        if args.op=="alerts":
            return preview(db)
        if args.op=="delivery-test":
            return smoke(db,utcnow().astimezone(NY).date().isoformat(),args.live)
        if args.op=="deliver":
            return dispatch(db,live=args.live)
        packet = with_evidence(db,Packet(load(args.packet)))
        if args.op=="status":
            return daily_receipts(db,packet,args.day,utcnow(),args.midday)
        if args.op=="compare":
            if packet.cutoff(args.through)>utcnow():
                raise ValueError("future validation cutoff")
            result = paired_replay(packet,args.train_end,args.holdout_start,args.through,load(args.candidate))
            with db:
                put(db,"strategy",result["candidate"]["version"],result["candidate"])
                put(db,"validation",digest(result),result)
            return result
        at = instant(args.at)
        if at>utcnow():
            raise ValueError("future scan cutoff")
        slot = due_slot(packet,at,args.midday)
        if not slot:
            return {"status":"outside scheduled window"}
        if args.op=="prepare":
            return prepare_roles(db,packet,at,slot)
        result = process(db,packet,at,slot,load(args.opinions) if args.opinions else None)
        return result
    finally:
        db.close()
