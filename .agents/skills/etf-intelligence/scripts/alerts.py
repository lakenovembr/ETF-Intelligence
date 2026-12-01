"""Durable research outbox. No credentials in payloads, logs, state or exceptions."""
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from market import digest
from research import MANUAL
from sources import NoRedirect, public_url

CATEGORIES = {"new_setup","setup_update","deterioration","exit_condition","market_risk",
              "no_opportunities","daily_summary","weekly_review","system_failure","check_complete","delivery_test"}


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS alert_outbox(
        alert_id TEXT PRIMARY KEY, category TEXT NOT NULL, body TEXT NOT NULL,
        state TEXT DEFAULT 'pending', attempts INTEGER DEFAULT 0, retry_after REAL DEFAULT 0,
        receipt TEXT, last_error TEXT)""")


def enqueue(db, event_id, category, text):
    if category not in CATEGORIES:
        raise ValueError("unknown alert category")
    setup(db)
    identity = digest([event_id,category])
    text = text.encode("utf-16-le")[:7600].decode("utf-16-le",errors="ignore")+"\n"+MANUAL
    existing = db.execute("SELECT body FROM alert_outbox WHERE alert_id=?",(identity,)).fetchone()
    if existing and existing[0]!=text:
        raise ValueError("immutable alert content conflict")
    db.execute("INSERT OR IGNORE INTO alert_outbox(alert_id,category,body) VALUES(?,?,?)",(identity,category,text))
    return identity


def preview(db):
    setup(db)
    return [{"id":i,"category":c,"state":s,"text":t} for i,c,s,t in
            db.execute("SELECT alert_id,category,state,body FROM alert_outbox ORDER BY rowid")]


def fund_message(run,symbol,item,category,detail=None):
    fund, scenario = item["fund"],item["scenario"]
    mark = run.get("marks",{}).get(symbol)
    proof = fund["verification"]
    mappings = item.get("mapped",[])
    opinion = item.get("opinion")
    score = item.get("score")
    lines = [f'{category} | {symbol} — {fund["name"]}', f'{run["mode"]} research | {run["as_of"]}',
             f'Eligible at original screen: diversified US-listed long-only ETF, {proof["distinct_issuers"]} issuers. Holdings as of {proof["holdings_as_of"]}.',
             f'Current reference: {mark["price"]} USD at {mark["observed_at"]}' if mark else 'Fresh reference unavailable.',
             f'Original scenario: {scenario["reference"]:.2f} USD. Research score {score:.1f}/100. Horizon 5–10 trading sessions.',
             f'Upside {scenario["target"]:.2f} ({scenario["upside_pct"]:+.1%}), downside {scenario["stop"]:.2f} ({scenario["downside_pct"]:+.1%}), reward/risk {scenario["reward_risk"]:.2f}.',
             "Bull: "+item["bull"][:220], "Bear: "+item["bear"][:220],
             "Invalidation: "+(opinion["arbiter"]["invalidation"][:220] if opinion else "break below the downside level or loss of mandate, liquidity or relative strength."),
             "Review: "+(opinion["method"] if opinion else "deterministic scenarios; independent opinions unavailable")]
    if detail:
        lines.append(detail[:300])
    lines.append("Evidence: "+(", ".join(m["headline"][:115]+" ("+m["published_at"]+")" for m in mappings[:2])
                               or "dated price trend and relative strength; no mapped catalyst"))
    lines.append("Upcoming risks: "+(", ".join(str(m["risk_date"]) for m in mappings if m.get("risk_date"))[:180] or ", ".join(e["summary"]+" "+e["date"] for e in run.get("upcoming",[])[:2])[:180] or "calendar coverage unavailable"))
    sources = [proof["objective"],proof["prospectus"],proof["holdings"]]
    if mark:
        sources.append(mark["source"])
    sources.extend(m["source"] for m in mappings[:2])
    for key in dict.fromkeys(sources):
        source = run["citations"].get(key)
        if source and public_url(source["url"]):
            lines.append(source["url"][:320])
    return "\n".join(lines)


def telegram(token,chat,text):
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+",token) or not re.fullmatch(r"-?\d+",chat):
        raise ValueError("invalid Telegram configuration")
    payload = json.dumps({"chat_id":chat,"text":text,"link_preview_options":{"is_disabled":True}}).encode()
    req = Request("https://api.telegram.org/bot"+token+"/sendMessage",data=payload,
                  headers={"Content-Type":"application/json"})
    try:
        with build_opener(NoRedirect()).open(req,timeout=15) as response:
            body = json.loads(response.read(64000))
    except HTTPError as exc:
        if exc.code==429:
            try:
                after = int(json.loads(exc.read(8192))["parameters"]["retry_after"])
            except (ValueError,KeyError,TypeError):
                after = 60
            return "retry",max(1,min(86400,after))
        return ("failed" if 400<=exc.code<500 else "uncertain"),f"HTTP {exc.code}"
    except (OSError,ValueError):
        return "uncertain","no trustworthy acknowledgement"
    result = body.get("result",{})
    if body.get("ok") is True and type(result.get("message_id")) is int and str(result.get("chat",{}).get("id"))==chat:
        return "sent",str(result["message_id"])
    return "uncertain","unverified delivery acknowledgement"


def dispatch(db, *, live=False, sender=telegram, checkpoint=lambda:None, now=time.time, only=None):
    """Persist the claim before POST. A crash leaves 'sending' for manual reconciliation."""
    setup(db)
    token,chat = os.environ.get("TELEGRAM_BOT_TOKEN"),os.environ.get("TELEGRAM_CHAT_ID")
    if live and not (token and chat):
        raise ValueError("live Telegram delivery needs configured private credentials")
    result = []
    for identity,body in db.execute("SELECT alert_id,body FROM alert_outbox WHERE state IN ('pending','retry') AND retry_after<=? ORDER BY rowid",(now(),)).fetchall():
        if only is not None and identity!=only:
            continue
        with db:
            state = "sending" if live else "mocked"
            claim = db.execute("UPDATE alert_outbox SET state=?,attempts=attempts+1 WHERE alert_id=? AND state IN ('pending','retry')",(state,identity))
            if not claim.rowcount:
                continue
        if live:
            checkpoint()
            try:
                state,value = sender(token,chat,body)
            except Exception:
                state,value = "uncertain","transport interrupted"
            attempts = db.execute("SELECT attempts FROM alert_outbox WHERE alert_id=?",(identity,)).fetchone()[0]
            if state=="retry" and attempts>=4:
                state,value = "failed","retry budget exhausted"
            with db:
                db.execute("UPDATE alert_outbox SET state=?,retry_after=?,receipt=?,last_error=? WHERE alert_id=?",
                           (state,now()+int(value) if state=="retry" else 0,str(value) if state=="sent" else None,
                            None if state=="sent" else ("rate limited" if state=="retry" else str(value)),identity))
            checkpoint()
        result.append({"id":identity,"state":state})
    return result
