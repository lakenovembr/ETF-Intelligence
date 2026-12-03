"""Regression tests for the native timer's missing-packet path."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/".agents/skills/etf-intelligence/scripts"))
from cloud_state import NativeState
from market import instant
from packet_builder import actions, ensure_packet


class PacketBuilderTests(unittest.TestCase):
    def test_action_factors_require_complete_data(self):
        sessions = ["2026-12-01", "2026-12-02"]
        reply = {"corporate_actions":{"cash_dividends":[
            {"symbol":"SPY","ex_date":sessions[1],"rate":1.25}]}}
        rows = actions(["SPY"], sessions, lambda *_: reply)
        self.assertEqual([r["dividend"] for r in rows], [0,1.25])
        with self.assertRaises(ValueError):
            actions(["SPY"], sessions, lambda *_: {**reply, "next_page_token":"more"})

    def test_generate_once_and_preserve_manual_packet(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "ETF_DATA_KEY":"fixture", "ETF_DATA_SECRET":"fixture","ETF_IEX_RIGHTS_REVIEWED":"true"}):
            store = NativeState(tmp)
            for d in ("inputs","config"):
                (Path(tmp)/d).mkdir()
            store.file("config/control.json").write_text("{}")
            at = instant("2026-12-02T15:35:00Z")
            def issuer(s,day):
                return {"symbol":s,"effective":day,"source":"actions","known_at":at.isoformat()}, {}
            with patch("packet_builder.actions",return_value=[]) as getter, patch("packet_builder.issuer_record",side_effect=issuer):
                ensure_packet(store,"morning",at)
                ensure_packet(store,"morning",at)
                getter.assert_called_once()
                path = store.file("inputs/packet.json")
                self.assertEqual(len(json.loads(path.read_text())["funds"]),4)
                path.write_text('{"manual":true}')
                ensure_packet(store,"morning",at)
                self.assertEqual(path.read_text(),'{"manual":true}')
