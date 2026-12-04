"""The web map: how each station was heard, the digipeaters' coverage, the reach, and the page over real HTTP."""

import asyncio
import json
import pathlib
import tempfile
import unittest

from aprs_kiss_core import webmap
from aprs_kiss_core.config import Config
from aprs_kiss_core.engine import Engine

NOW = 1_800_000_000.0
ME = (42.90, -78.80)  # Buffalo


def entry(call, lat, lon, path=(), rf=True, age=60, **more):
    e = {"call": call, "latitude": lat, "longitude": lon, "path": list(path), "count": 3,
         "symbol_table": "/", "symbol": "-", "last_heard": NOW - age}
    if rf:
        e["last_rf"] = NOW - age
    else:
        e["last_is"] = NOW - age
    e.update(more)
    return e


class SnapshotTest(unittest.TestCase):
    def heard(self):
        stations = [
            entry("W2DIR", 43.10, -78.80),                                  # direct, ~22 km north
            entry("K2FAR", 42.90, -77.90),                                  # direct, ~73 km east
            entry("N2DIG-10", 43.00, -78.50, path=("WIDE2-1",)),            # the digipeater, heard direct
            entry("KD2VIA", 43.30, -78.20, path=("N2DIG-10*", "WIDE2*")),   # through N2DIG-10
            entry("KC2GAT", 42.50, -79.30, gated_by="W2IGT"),               # relayed by an iGate
            entry("VE3NET", 43.65, -79.38, path=("TCPIP*", "qAC", "T2CAN"), rf=False),  # APRS-IS only
            entry("OLD", 42.0, -78.0, age=5 * 3600),                        # older than the hour asked
            {"call": "NOPOS", "last_heard": NOW - 10, "last_rf": NOW - 10, "path": []},
            entry("REPTR", 44.50, -78.80, object_of="W2DIR"),               # an object: a place, not a reach
        ]
        return {e["call"]: e for e in stations}

    def test_how_heard(self):
        snap = webmap.snapshot(self.heard(), "N2UGS", ME, now=NOW, hours=1)
        via = {s["call"]: s["via"] for s in snap["stations"]}
        self.assertEqual(via["W2DIR"], "direct")
        self.assertEqual(via["KD2VIA"], "digi")
        self.assertEqual(via["KC2GAT"], "gated")
        self.assertEqual(via["VE3NET"], "internet")
        self.assertNotIn("OLD", via)
        self.assertNotIn("NOPOS", via)
        self.assertEqual(snap["counts"], {"direct": 3, "digi": 1, "gated": 1, "internet": 1, "objects": 1})
        kd = next(s for s in snap["stations"] if s["call"] == "KD2VIA")
        self.assertEqual(kd["digis"], ["N2DIG-10"])

    def test_wider_window_and_limits(self):
        snap = webmap.snapshot(self.heard(), "N2UGS", ME, now=NOW, hours=6)
        self.assertIn("OLD", {s["call"] for s in snap["stations"]})
        self.assertEqual(webmap.snapshot({}, "N2UGS", ME, now=NOW, hours=999)["hours"], webmap.MAX_HOURS)

    def test_rf_long_ago_counts_as_internet_now(self):
        e = entry("MIXED", 43.0, -78.0, age=30)
        e["last_rf"] = NOW - 2 * 3600  # radio two hours ago, internet half a minute ago
        snap = webmap.snapshot({"MIXED": e}, "N2UGS", ME, now=NOW, hours=1)
        self.assertEqual(snap["stations"][0]["via"], "internet")

    def test_coverage(self):
        snap = webmap.snapshot(self.heard(), "N2UGS", ME, now=NOW)
        self.assertEqual(snap["coverage"], {"N2DIG-10": {"lat": 43.0, "lon": -78.5, "reached": ["KD2VIA"]}})

    def test_reach_and_farthest(self):
        snap = webmap.snapshot(self.heard(), "N2UGS", ME, now=NOW)
        self.assertEqual(len(snap["reach"]), webmap.SECTORS)
        found = {r["call"] for r in snap["reach"] if r}
        self.assertEqual(found, {"W2DIR", "K2FAR", "N2DIG-10"})  # the object REPTR is not a reach
        self.assertEqual(snap["farthest_direct"]["call"], "K2FAR")
        north = snap["reach"][0]
        self.assertEqual(north["call"], "W2DIR")

    def test_distance_and_bearing(self):
        self.assertAlmostEqual(webmap.distance_km((0, 0), (0, 1)), 111.19, places=1)
        self.assertAlmostEqual(webmap.bearing(ME, (43.5, -78.80)), 0, places=3)
        self.assertAlmostEqual(webmap.bearing(ME, (42.90, -77.0)), 90, delta=1)
        snap = webmap.snapshot(self.heard(), "N2UGS", ME, now=NOW)
        w = next(s for s in snap["stations"] if s["call"] == "W2DIR")
        self.assertAlmostEqual(w["km"], 22.2, delta=0.2)

    def test_no_position_of_ours(self):
        snap = webmap.snapshot(self.heard(), "N2UGS", None, now=NOW)
        self.assertEqual(snap["me"], {"call": "N2UGS"})
        self.assertTrue(all("km" not in s for s in snap["stations"]))
        self.assertEqual(snap["reach"], [None] * webmap.SECTORS)

    def test_symbols_and_garbage(self):
        heard = {
            "A": entry("A", 43, -78, symbol_table="\\", symbol="#"),
            "B": entry("B", 43, -78, symbol_table="L", symbol="#"),  # an overlay character over the alternate table
            "C": entry("C", "garbage", -78),
        }
        snap = webmap.snapshot(heard, "N2UGS", ME, now=NOW)
        by = {s["call"]: s for s in snap["stations"]}
        self.assertEqual(by["A"]["icon"], "/symbols/s/23.png")
        self.assertIsNone(by["A"]["overlay"])
        self.assertEqual(by["B"]["overlay"], "/symbols/o/4c.png")
        self.assertNotIn("C", by)

    def test_trail_only_in_the_window(self):
        e = entry("MOVER", 43.2, -78.6)
        e["track"] = [[NOW - 7200, 42.0, -78.0], [NOW - 600, 43.1, -78.7], [NOW - 60, 43.2, -78.6]]
        s = webmap.snapshot({"MOVER": e}, "N2UGS", ME, now=NOW, hours=1)["stations"][0]
        self.assertEqual(s["track"], [[43.1, -78.7], [43.2, -78.6]])


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.engine = Engine(Config(callsign="N2UGS-10", latitude=ME[0], longitude=ME[1]).validate(),
                             pathlib.Path(tmp.name))
        import time
        w = entry("W2DIR", 43.1, -78.8, comment="<script>alert(1)</script>")
        w["last_heard"] = w["last_rf"] = time.time()
        self.engine.station.heard["W2DIR"] = w
        self.map = webmap.WebMap(self.engine, port=0)
        await self.map.start()
        self.addAsyncCleanup(self.map.stop)

    async def get(self, path, method="GET"):
        r, w = await asyncio.open_connection("127.0.0.1", self.map.port)
        w.write(f"{method} {path} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        await w.drain()
        raw = await r.read()
        w.close()
        head, _, body = raw.partition(b"\r\n\r\n")
        lines = head.decode().split("\r\n")
        headers = dict(line.split(": ", 1) for line in lines[1:])
        return int(lines[0].split(" ")[1]), headers, body

    async def test_page(self):
        status, headers, body = await self.get("/")
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("text/html"))
        self.assertIn(b"leaflet", body)
        self.assertIn(b"/api/stations", body)

    async def test_stations(self):
        status, headers, body = await self.get("/api/stations?hours=1")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["me"]["call"], "N2UGS-10")
        self.assertEqual([s["call"] for s in data["stations"]], ["W2DIR"])
        self.assertEqual(data["stations"][0]["via"], "direct")
        self.assertEqual(headers["Cache-Control"], "no-store")
        status, _h, _b = await self.get("/api/stations?hours=nan")
        self.assertEqual(status, 400)
        status, _h, _b = await self.get("/api/stations?hours=x")
        self.assertEqual(status, 400)

    async def test_symbols(self):
        status, headers, body = await self.get("/symbols/p/2d.png")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertTrue(body.startswith(b"\x89PNG"))
        for bad in ("/symbols/p/../../config.png", "/symbols/x/2d.png", "/symbols/p/2D.png", "/symbols/p/zz.png"):
            status, _h, _b = await self.get(bad)
            self.assertEqual(status, 404, bad)

    async def test_other(self):
        self.assertEqual((await self.get("/nothing"))[0], 404)
        self.assertEqual((await self.get("/", method="POST"))[0], 405)
        status, headers, body = await self.get("/", method="HEAD")
        self.assertEqual((status, body), (200, b""))
        self.assertGreater(int(headers["Content-Length"]), 0)

    async def test_engine_starts_it(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        engine = Engine(Config(callsign="N2UGS", tnc_enabled=False, webmap_enabled=True).validate(),
                        pathlib.Path(tmp.name))
        engine.config.webmap_port = 0  # validate() keeps a port in 1–65535; 0 (the default, patched) picks a free one
        from unittest import mock
        with mock.patch.object(webmap, "DEFAULT_PORT", 0):
            await engine.start()
        try:
            self.assertIsNotNone(engine.webmap)
            self.assertIsNotNone(engine.webmap.server)
            self.assertEqual(engine.webmap.host, "127.0.0.1")
        finally:
            await engine.stop()
        self.assertIsNone(engine.webmap)


if __name__ == "__main__":
    unittest.main()
