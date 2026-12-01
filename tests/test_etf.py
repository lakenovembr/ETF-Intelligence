from datetime import datetime, timezone
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from synthetic import fixture
SCRIPTS = Path(__file__).resolve().parents[1]/".agents/skills/etf-intelligence/scripts"
sys.path.insert(0,str(SCRIPTS))
from market import Packet, features, screen
from evaluation import portfolio_path, total_return, outcome, validate
from ledger import connect, entries, save_run
from etf import main, review
from treasury import curve
from news import releases


class Research(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.p = Packet(self.data)
        self.day = self.p.sessions[35]

    def test_screen(self):
        r = screen(self.p,self.day)
        self.assertIn("LEV",r["rejected"])
        self.assertTrue(r["candidates"])
        self.assertIn("fixture",r["citations"])
        for s in r["candidates"]:
            x = r["analysis"][s]["scenario"]
            self.assertAlmostEqual((x["target"]-x["reference"])/(x["reference"]-x["stop"]),2)

    def test_future_observations_do_not_change_score(self):
        original = screen(self.p,self.day)
        for row in self.data["bars"]:
            if row["session"] > self.day:
                row["volume"] = 0
        self.data["events"].append(dict(self.data["events"][0], known_at="2025-01-01T00:00:00Z"))
        self.data["funds"].append(dict(self.data["funds"][0],inverse=True,known_at="2025-01-01T00:00:00Z"))
        self.assertEqual(original,screen(Packet(self.data),self.day))

    def test_expired_and_unknown_mandate(self):
        self.data["funds"][0]["end"] = self.day
        del self.data["funds"][1]["inverse"]
        r = screen(Packet(self.data),self.day)
        self.assertFalse(r["candidates"])

    def test_late_data(self):
        self.p.bars["AAA",self.day]["known_at"]="2025-01-01T00:00:00Z"
        self.assertIn("incomplete or stale",screen(self.p,self.day)["rejected"]["AAA"])
        self.p.bars["SPY",self.day]["known_at"]="2025-01-01T00:00:00Z"
        self.assertEqual(screen(self.p,self.day)["status"],"abstain")

    def test_duplicate_and_inconsistent_prices(self):
        self.data["bars"].append(self.data["bars"][0])
        with self.assertRaises(ValueError):
            Packet(self.data)
        self.data["bars"].pop()
        self.data["bars"][0]["low"]=99999
        with self.assertRaises(ValueError):
            Packet(self.data)

    def test_total_return_actions(self):
        rows=[{"open":100,"close":100},{"close":49,"split":2,"dividend":1}]
        self.assertEqual(total_return(rows),0)
        self.assertAlmostEqual(total_return([{"open":50,"close":51,"dividend":3}]),0.02)

    def test_next_open_and_maturity(self):
        r=screen(self.p,self.day)
        self.assertIsNone(outcome(self.p,r,"AAA",5,self.p.sessions[39]))
        out=outcome(self.p,r,"AAA",5,self.p.sessions[40])
        self.assertEqual(out["entry_session"],self.p.sessions[36])
        self.assertEqual(out["exit_session"],self.p.sessions[40])
        self.assertAlmostEqual(out["gross"]-out["net"],0.002)

    def test_immutable_across_reopened_connections(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"private.sqlite"
            r=screen(self.p,self.day)
            for _ in range(2):
                db=connect(path)
                with db:
                    save_run(db,r)
                db.close()
            db=connect(path)
            self.assertEqual(len(entries(db,"run")),1)
            with self.assertRaises(ValueError),db:
                save_run(db,dict(r,regime="revised"))
            with self.assertRaises(sqlite3.IntegrityError),db:
                db.execute("DELETE FROM events")
            self.assertEqual(entries(db,"run")[0][1]["regime"],r["regime"])
            db.close()

    def test_review_citations(self):
        with tempfile.TemporaryDirectory() as d:
            db=connect(Path(d)/"private.sqlite")
            with db:
                run=screen(self.p,self.day)
                key=save_run(db,run)
                role={"argument":"test","invalidation":"test","citations":["fixture"]}
                body={"symbol":"BBB","decision":"watch","method":"sequential","bull":role,"bear":role,"arbiter":role}
                review(db,key,body)
                with self.assertRaises(ValueError):
                    review(db,key,dict(body,bear=dict(role,citations=["unknown"])))
            db.close()

    def test_cli_learning_and_conflicting_outcomes(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"input.json"
            path.write_text(json.dumps(self.data))
            base=["--packet",str(path),"--db",d+"/memory"]
            for i in (35,40):
                main(["screen",*base,"--day",self.p.sessions[i]])
            cmd=["evaluate",*base,"--through",self.p.sessions[60]]
            first=main(cmd)
            self.assertGreater(first["mature_verified"],0)
            self.assertEqual(first,main(cmd))
            result=main(["learn","--db",d+"/memory","--mode","synthetic"])
            self.assertTrue(result["observations"])
            self.assertFalse(main(["learn","--db",d+"/memory","--mode","research"])["observations"])
            self.p.bars["BBB",self.p.sessions[45]]["volume"]+=1
            path.write_text(json.dumps(self.data))
            with self.assertRaisesRegex(ValueError,"conflicting historical outcome"):
                main(cmd)

    def test_oos_gates_and_folds(self):
        v=validate(self.p,self.p.sessions[48],self.p.sessions[78],self.p.sessions[105])
        self.assertEqual(set(v["folds"]),{"development","validation","untouched_holdout"})
        self.assertTrue(v["folds"]["untouched_holdout"]["screen_5"]["count"])
        self.data["membership"]="current-only"
        with self.assertRaisesRegex(ValueError,"dated universe"):
            validate(self.p,self.p.sessions[48],self.p.sessions[78],self.p.sessions[105])

    def test_financial_metric_values(self):
        rows=[{"open":100,"close":100,"high":102,"low":98,"volume":100,
               "dividend":0,"split":1} for _ in range(21)]
        metrics=features(rows)
        self.assertEqual(metrics["volatility"],0)
        self.assertEqual(metrics["momentum20"],0)
        self.assertAlmostEqual(metrics["atr_fraction"],0.04)
        self.assertEqual(metrics["volume_ratio"],1)

    def test_actual_holiday_gap_counts_supplied_sessions(self):
        removed=self.p.sessions[37]
        self.data["calendar"]=[r for r in self.data["calendar"] if r["session"]!=removed]
        self.data["bars"]=[r for r in self.data["bars"] if r["session"]!=removed]
        revised=Packet(self.data)
        result=outcome(revised,screen(revised,self.day),"BBB",5,self.p.sessions[41])
        self.assertEqual(result["exit_session"],self.p.sessions[41])

    def test_release_timing_and_duplicates(self):
        item="<item><pubDate>Tue, 02 Jan 2024 12:00:00 GMT</pubDate><title>Test release</title><link>https://www.federalreserve.gov/test</link></item>"
        raw=("<rss><channel>"+item+item+item.replace("02 Jan","05 Jan")+"</channel></rss>").encode()
        now=datetime(2024,1,3,tzinfo=timezone.utc)
        r=releases(lambda _:raw, now)
        self.assertEqual(r["fresh_items"],1)
        self.assertEqual(r["events"][0]["known_at"],now.isoformat())

    def test_closure_is_unresolved(self):
        run=screen(self.p,self.day)
        revised=dict(self.data["funds"][0],effective=self.p.sessions[36],end=self.p.sessions[37])
        self.data["funds"].append(revised)
        with self.assertRaisesRegex(ValueError,"closure"):
            outcome(Packet(self.data),run,"AAA",5,self.p.sessions[40])

    def test_cash_sleeve_return(self):
        path=portfolio_path(self.p,{35:["BBB"]},5,35,40,0)
        expected=outcome(self.p,screen(self.p,self.day),"BBB",5,self.p.sessions[40])["gross"]/5
        self.assertAlmostEqual(path["net_return"],expected)
        self.assertEqual(path["sleeves_filled"],1)

    def test_research_rights_check(self):
        self.data["mode"]="research"
        with self.assertRaisesRegex(ValueError,"usage rights"):
            Packet(self.data)

    def test_research_candidate_cannot_change_active_screen(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"packet.json"
            version=Path(d)/"candidate.json"
            p.write_text(json.dumps(self.data))
            version.write_text(json.dumps({"version":"trial","min_relative20":100}))
            report=main(["backtest","--packet",str(p),"--train-end",self.p.sessions[48],
                "--holdout-start",self.p.sessions[78],"--through",self.p.sessions[105],
                "--db",d+"/db","--candidate",str(version)])
            self.assertEqual(report["folds"]["untouched_holdout"]["screen_5"]["count"],0)
            result=main(["screen","--packet",str(p),"--day",self.day,"--db",d+"/db"])
            self.assertTrue(result["packet"]["candidates"])
            self.assertEqual(result["packet"]["strategy"]["version"],"pilot-1")

    def test_private_path(self):
        with self.assertRaisesRegex(ValueError,"outside Git"):
            connect(SCRIPTS/"private.db")

    def test_curve_stale(self):
        raw=b"<feed><properties><NEW_DATE>2024-01-02</NEW_DATE><BC_2YEAR>5.0</BC_2YEAR><BC_10YEAR>4.5</BC_10YEAR></properties></feed>"
        r=curve("2024-01-03",lambda url:raw)
        self.assertFalse(r["fresh_for_requested_day"])
        self.assertEqual(r["slope_bps"],-50)


if __name__=="__main__":
    unittest.main()
