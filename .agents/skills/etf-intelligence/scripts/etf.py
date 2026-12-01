"""CLI entry point for the etf-intelligence Codex skill."""
import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from xml.etree.ElementTree import ParseError

from market import POLICY, Packet, digest, number, screen
from evaluation import outcome, postmortem, validate
from ledger import connect, entries, put, save_run
from memory import evaluate_history
from treasury import curve
from news import releases
from operations import add_commands, command


def read(path):
    return json.loads(Path(path).read_text())


def review(db, key, body):
    runs = dict(entries(db,"run"))
    run = runs[key]
    symbol = body["symbol"]
    if symbol not in run["candidates"] or body["decision"] not in ("watch","veto","candidate"):
        raise ValueError("unknown candidate or review decision")
    if body["method"] not in ("isolated","sequential"):
        raise ValueError("specify review isolation")
    for name in ("bull","bear","arbiter"):
        role = body[name]
        if not all(isinstance(role.get(k),str) and role[k].strip() for k in ("argument","invalidation")):
            raise ValueError("each role needs a thesis and invalidation")
        if not role["citations"] or not set(role["citations"]) <= run["citations"].keys():
            raise ValueError("citation missing from frozen packet")
    return put(db,"review",key+"/"+symbol,body)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="op",required=True)
    for op,fields in {
        "screen":["packet","day","db"],"evaluate":["packet","through","db"],"history":["db","kind"],
        "learn":["db","mode"],"review":["db","run","file"],"backtest":["packet","train-end","holdout-start","through"],
        "treasury":["day"], "fed-news":[]}.items():
        p = subs.add_parser(op)
        if op == "backtest":
            p.add_argument("--candidate",help="JSON research-only version and parameter overrides")
            p.add_argument("--db",help="archive the immutable validation report in private analytical memory")
        for f in fields:
            p.add_argument("--"+f,required=True)
    extended = add_commands(subs)
    args = parser.parse_args(argv)
    if args.op in extended:
        return command(args)
    if args.op == "fed-news":
        return releases()
    if args.op == "treasury":
        return curve(args.day)
    packet = Packet(read(args.packet)) if hasattr(args,"packet") else None
    if packet and hasattr(args,"through") and packet.cutoff(args.through) > datetime.now(timezone.utc):
        raise ValueError("evaluation cutoff has not occurred")
    if args.op == "backtest":
        policy = POLICY
        if args.candidate:
            patch = read(args.candidate)
            allowed = {"version","min_relative20","round_trip_bps","dollar_volume"}
            if set(patch)-allowed or not isinstance(patch.get("version"),str) or patch["version"] in ("",POLICY["version"]):
                raise ValueError("candidate requires a distinct version and supported parameters")
            for k,v in patch.items():
                if k != "version" and (number(v) < 0 and k != "min_relative20"):
                    raise ValueError("invalid candidate parameter")
            policy = {**POLICY,**patch}
        report = validate(packet,args.train_end,args.holdout_start,args.through,policy)
        report["packet_digest"] = digest(packet.data)
        if args.db:
            db = connect(args.db)
            try:
                with db:
                    put(db,"strategy",policy["version"],policy)
                    put(db,"validation",digest(report),report)
            finally:
                db.close()
        return report
    db = connect(args.db)
    try:
        with db:
            if args.op == "screen":
                run = screen(packet,args.day)
                key = save_run(db,run)
                return {"run":key,"packet":run}
            if args.op == "history":
                return entries(db,args.kind)
            if args.op == "review":
                return {"review":review(db,args.run,read(args.file))}
            if args.op == "learn":
                if args.mode not in ("research","synthetic"):
                    raise ValueError("unknown mode")
                records = [v for k,v in entries(db,"outcome") if k.startswith(args.mode+"/"+POLICY["version"]+"/")]
                report = {"mode":args.mode,"strategy":POLICY["version"],"records_digest":digest(records),
                          "observations":postmortem(records)}
                put(db,"lesson",digest(report),report)
                return report
            return evaluate_history(db,packet,args.through)
    finally:
        db.close()


if __name__ == "__main__":
    try:
        print(json.dumps(main(),indent=2,allow_nan=False))
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error,URLError,ParseError) as exc:
        if "cloud-run" in sys.argv or isinstance(exc, URLError):
            sys.exit("ETF research error: "+type(exc).__name__)
        sys.exit("ETF research error: "+str(exc))
