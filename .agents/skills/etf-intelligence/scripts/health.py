"""Distinguish planned, executed, mocked, delivered and missing checks."""
import os
from datetime import datetime, timedelta, timezone

from alerts import dispatch, enqueue, setup
from cloud_state import NativeState, native_root
from ledger import entries
from market import NY
from research import STRATEGY
from schedule import times


def readiness():
    state = ["ETF_STATE_REPO","ETF_STATE_TOKEN"]
    telegram = ["TELEGRAM_BOT_TOKEN","TELEGRAM_CHAT_ID"]
    local = native_root()
    packet_present = None
    if local is not None:
        private = NativeState(local)
        packet_present = private.file("inputs/packet.json").is_file()
        state = []
    missing = [name for name in state+telegram if not os.environ.get(name)]
    return {"status":"configuration required" if missing or packet_present is False else "configuration present; run a delivery test",
            "storage":"private cloud directory" if local else "private GitHub repository",
            "input_packet_present":packet_present, "missing_bindings":missing,"store_configured":not any(k in missing for k in state),
            "telegram_configured":not any(k in missing for k in telegram),
            "checks":"presence only; calendars, prices, access rights and Telegram delivery require verification"}


def daily_receipts(db,packet,day,now,midday):
    setup(db)
    runs = dict(entries(db,"scheduled_result"))
    records = []
    for slot,at in times(packet,day,midday).items():
        key = "/".join((packet.data["mode"],STRATEGY["version"],day,slot))
        run = runs.get(key)
        if run:
            receipts = []
            for aid in run.get("alert_ids",[]):
                row = db.execute("SELECT category,state,receipt FROM alert_outbox WHERE alert_id=?",(aid,)).fetchone()
                if row:
                    receipts.append(dict(zip(("category","state","telegram_message_id"),row)))
            state = ("delivered" if receipts and all(r["state"]=="sent" and r["telegram_message_id"] for r in receipts)
                     else "mocked" if receipts and all(r["state"]=="mocked" for r in receipts) else "delivery incomplete")
        else:
            end = min(at+timedelta(minutes=40),packet.closes[day]) if slot!="weekly" else at+timedelta(minutes=40)
            state = "missed" if now>=end else "due" if now>=at else "scheduled window ahead"
            receipts = []
        records.append({"slot":slot,"scheduled_et":at.isoformat(),"run":key,"status":state,
                        "research_status":run.get("status") if run else None,"receipts":receipts})
    return {"session":day,"mode":packet.data["mode"],"slots":records,
            "verified_live_slots":sum(r["status"]=="delivered" for r in records)}


def smoke(db,day,live,checkpoint=lambda:None,sender=None):
    with db:
        identity=enqueue(db,"telegram-routing/"+day+("/live" if live else "/mock"),"delivery_test",
                         f"ETF Intelligence delivery test | {day} | This is a routing check.")
    checkpoint()
    dispatch(db,live=live,checkpoint=checkpoint,only=identity,**({"sender":sender} if sender else {}))
    checkpoint()
    state,receipt=db.execute("SELECT state,receipt FROM alert_outbox WHERE alert_id=?",(identity,)).fetchone()
    return {"status":state,"telegram_message_id":receipt}
