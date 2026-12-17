#!/usr/bin/env python3
"""Smoke tests for the pt.webuy.com MCP server.

Offline tests (always run):
    python3 tests/test_smoke.py

Live tests against the real CeX PT APIs (opt-in, needs network):
    CEX_LIVE=1 python3 tests/test_smoke.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cex_client import map_box, map_hit  # noqa: E402

LIVE = os.environ.get("CEX_LIVE") == "1"


class TestMapping(unittest.TestCase):
    def test_map_hit(self):
        hit = {
            "boxId": "0045496478766",
            "boxName": "Legend of Zelda: Tears of the Kingdom",
            "categoryName": "Switch Jogos",
            "sellPrice": 50,
            "cashPriceCalculated": 24,
            "exchangePriceCalculated": 30,
            "inStockOnline": 1,
        }
        m = map_hit(hit, {"currency": "EUR"})
        self.assertEqual(m["buyPrice"], 50)
        self.assertEqual(m["sellCashPrice"], 24)
        self.assertEqual(m["sellExchangePrice"], 30)
        self.assertEqual(m["currency"], "EUR")
        self.assertIn("product-detail", m["url"])

    def test_map_box(self):
        box = {
            "boxId": "0045496478766",
            "boxName": "Legend of Zelda: Tears of the Kingdom",
            "sellPrice": 50,
            "cashPrice": 24,
            "exchangePrice": 30,
            "firstPrice": 60,
            "inStockOnline": 1,
        }
        m = map_box(box)
        self.assertEqual(m["buyPrice"], 50)
        self.assertEqual(m["sellCashPrice"], 24)
        self.assertEqual(m["sellExchangePrice"], 30)
        self.assertEqual(m["firstPrice"], 60)

    def test_map_numeric_strings(self):
        m = map_box({"boxId": "X", "sellPrice": "50.0", "cashPrice": None})
        self.assertEqual(m["buyPrice"], 50)
        self.assertIsNone(m["sellCashPrice"])


class TestServerProtocol(unittest.TestCase):
    """Drive server.py over stdio exactly like an MCP client would."""

    @classmethod
    def setUpClass(cls):
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "server.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    @classmethod
    def tearDownClass(cls):
        try:
            cls.proc.stdin.close()
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()

    def _send(self, obj) -> dict:
        self.proc.stdin.write(json.dumps(obj) + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        self.assertTrue(line, "server closed stdout")
        return json.loads(line)

    def test_01_initialize(self):
        resp = self._send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smoke", "version": "0"},
                },
            }
        )
        result = resp["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertEqual(result["serverInfo"]["name"], "pt-webuy-mcp")
        self.assertIn("tools", result["capabilities"])

    def test_02_tools_list(self):
        # Send the initialized notification first (like a real MCP client):
        # notifications must NOT produce a response, and the next request
        # must still line up correctly.
        self.proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"
        )
        self.proc.stdin.flush()
        resp = self._send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(resp["id"], 2, "notification must not consume a response slot")
        names = {t["name"] for t in resp["result"]["tools"]}
        self.assertEqual(names, {"search_products", "get_prices", "cex_health"})
        for tool in resp["result"]["tools"]:
            self.assertIn("inputSchema", tool)

    def test_03_ping(self):
        resp = self._send({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual(resp["result"], {})

    def test_04_unknown_tool_is_error_result(self):
        resp = self._send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            }
        )
        self.assertTrue(resp["result"]["isError"])

    def test_05_missing_argument(self):
        resp = self._send(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "get_prices", "arguments": {}},
            }
        )
        self.assertTrue(resp["result"]["isError"])
        self.assertIn("Missing required", resp["result"]["content"][0]["text"])


@unittest.skipUnless(LIVE, "set CEX_LIVE=1 to run live API tests")
class TestLive(unittest.TestCase):
    def test_health(self):
        from cex_client import CeXClient

        h = CeXClient().health()
        self.assertEqual(h["status"], "healthy", msg=str(h))
        self.assertEqual(h["currency"], "EUR")

    def test_get_prices_by_ean(self):
        from cex_client import CeXClient

        r = CeXClient().resolve_and_price("0045496478766")
        self.assertEqual(r["prices"]["buy"]["value"], 50)
        self.assertEqual(r["prices"]["sell"]["cash"], 24)
        self.assertEqual(r["prices"]["sell"]["exchangeVoucher"], 30)
        self.assertEqual(r["prices"]["buy"]["source"], "https://pt.webuy.com")
        self.assertEqual(r["prices"]["sell"]["source"], "https://pt.webuy.com/sell")

    def test_get_prices_by_name(self):
        from cex_client import CeXClient

        r = CeXClient().resolve_and_price("zelda tears of the kingdom")
        self.assertIn("Zelda", r["product"]["name"])
        self.assertIsNotNone(r["prices"]["buy"]["value"])

    def test_search(self):
        from cex_client import CeXClient

        hits = CeXClient().search("playstation", limit=3)
        self.assertGreaterEqual(len(hits), 1)
        self.assertTrue(all(h["boxId"] for h in hits))


if __name__ == "__main__":
    unittest.main(verbosity=2)
