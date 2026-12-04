"""A live map of the stations heard, in any browser: on this computer, a phone or a big screen in the shack.

Read only and with nothing to install in the browser: one page (Leaflet and OpenStreetMap), refreshed every few
seconds from a small JSON call. It shows where the radio hears – the stations heard straight (green lines), what
each digipeater covers, the farthest station in each direction (the reach) and range rings – in the spirit of
APRS PropView, next to the stations seen on APRS-IS.

  GET /                       the map page
  GET /api/stations?hours=1   our station, the stations heard in the last hours, the reach and the counts
  GET /symbols/<p|s|o>/<hex>.png   the aprs.fi symbol pictures the app has

Only the standard library, as the objects' API (objects_api.py): a browser asks every few seconds, no web
framework needed. Positions on APRS are public, so the page has no password; it listens on this computer only
unless Settings › Web map opens it to the network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import time
import urllib.parse
from importlib import resources
from typing import TYPE_CHECKING, Any

from . import rfpaths

if TYPE_CHECKING:
    from .engine import Engine

_LOGGER = logging.getLogger(__name__)

DEFAULT_PORT = 8090
TIMEOUT = 15.0
MAX_HOURS = 24  # the stations' list keeps a day (station.HEARD_KEEP)
SECTORS = 16  # the reach: the farthest station heard straight in each 22.5° of the compass
TRACK_POINTS = 60  # at most this many points of a trail go to the browser
_SYMBOL = re.compile(r"^/symbols/([pso])/([0-9a-f]{2})\.png$")
_PAGE: bytes | None = None


# ─── the numbers ─────────────────────────────────────────────────────────────

def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance (haversine)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def bearing(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Initial course from a to b, degrees from north (0–360)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = math.cos(lat1) * math.sin(lat2) - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def how_heard(entry: dict[str, Any], now: float, max_age: float) -> str:
    """direct: our radio heard it straight; digi: through a digipeater; gated: by radio, but relayed by an iGate
    (a third-party packet); internet: only on APRS-IS (or not by radio in the time asked)."""
    if now - (entry.get("last_rf") or 0) > max_age:
        return "internet"
    if entry.get("gated_by"):
        return "gated"
    if any(str(h).endswith("*") for h in entry.get("path") or ()):
        return "digi"
    return "direct"


def _pos(entry: dict[str, Any] | None) -> tuple[float, float] | None:
    if entry and entry.get("latitude") is not None and entry.get("longitude") is not None:
        with _quiet():
            return float(entry["latitude"]), float(entry["longitude"])
    return None


class _quiet:
    """A garbled number in one station must not end the whole answer."""

    def __enter__(self):
        return self

    def __exit__(self, kind, _value, _tb):
        return kind in (TypeError, ValueError)


def _symbol_urls(table: str | None, code: str | None) -> tuple[str | None, str | None]:
    """The pictures' addresses: the alternate table's symbol with an overlay character drawn over it (as aprs.fi)."""
    if not code or len(code) != 1 or not 33 <= ord(code) <= 126:
        return None, None
    table = table or "/"
    if table == "/":
        return f"/symbols/p/{ord(code):02x}.png", None
    overlay = f"/symbols/o/{ord(table):02x}.png" if table.isalnum() and table.isascii() else None
    return f"/symbols/s/{ord(code):02x}.png", overlay


def station_json(entry: dict[str, Any], me: tuple[float, float] | None, now: float, max_age: float,
                 trail_since: float) -> dict[str, Any] | None:
    pos = _pos(entry)
    if pos is None:
        return None
    table, code = entry.get("symbol_table"), entry.get("symbol")
    icon, overlay = _symbol_urls(table, code)
    via = how_heard(entry, now, max_age)
    out: dict[str, Any] = {
        "call": entry.get("call"), "lat": round(pos[0], 5), "lon": round(pos[1], 5),
        "symbol": f"{table or '/'}{code or ''}", "icon": icon, "overlay": overlay,
        "via": via, "digis": rfpaths.digis(entry.get("path")) if via != "internet" else [],
        "path": ",".join(str(h) for h in entry.get("path") or ()),
        "comment": (entry.get("comment") or "")[:200], "status": (entry.get("status") or "")[:200],
        "last_heard": entry.get("last_heard"), "age": round(now - (entry.get("last_heard") or now)),
        "count": entry.get("count") or 0,
    }
    for key in ("object_of", "gated_by", "speed", "course", "altitude", "device"):
        if entry.get(key) not in (None, ""):
            out[key] = entry[key]
    if isinstance(entry.get("weather"), dict):
        out["weather"] = {k: v for k, v in entry["weather"].items() if isinstance(v, (int, float, str))}
    if me:
        out["km"] = round(distance_km(me, pos), 1)
        out["bearing"] = round(bearing(me, pos))
    track = [[round(p[1], 5), round(p[2], 5)] for p in entry.get("track") or ()
             if isinstance(p, (list, tuple)) and len(p) >= 3 and p[0] >= trail_since]
    if len(track) > 1:
        out["track"] = track[-TRACK_POINTS:]
    return out


def snapshot(heard: dict[str, dict[str, Any]], me_call: str, me_pos: tuple[float, float] | None,
             now: float | None = None, hours: float = 1.0) -> dict[str, Any]:
    """What the page draws: the stations heard in the last `hours` with a position, the digipeaters' coverage,
    the reach in each direction and the counts."""
    now = time.time() if now is None else now
    hours = min(max(float(hours), 0.25), MAX_HOURS)
    max_age = hours * 3600
    stations = []
    for entry in list(heard.values()):
        if now - (entry.get("last_heard") or 0) > max_age:
            continue
        item = station_json(entry, me_pos, now, max_age, now - max_age)
        if item:
            stations.append(item)
    stations.sort(key=lambda s: s["age"])

    # each digipeater with a known position: the stations it was the first to repeat
    by_call = {s["call"]: s for s in stations}
    coverage: dict[str, dict[str, Any]] = {}
    for s in stations:
        if s["via"] != "digi" or not s["digis"] or s.get("object_of"):
            continue
        first = s["digis"][0]
        d = by_call.get(first) or by_call.get(first.split("-")[0])
        if d is None:
            where = _pos(heard.get(first)) or _pos(heard.get(first.split("-")[0]))
        else:
            where = (d["lat"], d["lon"])
        if where is None or where == (s["lat"], s["lon"]):
            continue
        c = coverage.setdefault(first, {"lat": where[0], "lon": where[1], "reached": []})
        c["reached"].append(s["call"])

    # the reach: the farthest station heard straight in each sector, objects left out (they are places,
    # not transmitters)
    reach: list[dict[str, Any] | None] = [None] * SECTORS
    direct = [s for s in stations if s["via"] == "direct" and "km" in s and not s.get("object_of")]
    for s in direct:
        i = int(((s["bearing"] + 360 / SECTORS / 2) % 360) // (360 / SECTORS))
        if reach[i] is None or s["km"] > reach[i]["km"]:
            reach[i] = {"call": s["call"], "km": s["km"], "bearing": s["bearing"]}

    # the counts are of stations: objects (repeaters, events…) are places another station announces
    counts = {k: sum(1 for s in stations if s["via"] == k and not s.get("object_of"))
              for k in ("direct", "digi", "gated", "internet")}
    counts["objects"] = sum(1 for s in stations if s.get("object_of"))
    farthest = max(direct, key=lambda s: s["km"], default=None)
    return {
        "app": "APRS & Packet", "time": now, "hours": hours,
        "me": {"call": me_call, "lat": me_pos[0], "lon": me_pos[1]} if me_pos else {"call": me_call},
        "stations": stations, "coverage": coverage, "reach": reach, "counts": counts,
        "farthest_direct": {"call": farthest["call"], "km": farthest["km"]} if farthest else None,
    }


# ─── the server ─────────────────────────────────────────────────────────────

def page() -> bytes:
    global _PAGE  # noqa: PLW0603 - read once
    if _PAGE is None:
        _PAGE = resources.files("aprs_kiss_core").joinpath("webmap.html").read_bytes()
    return _PAGE


def symbol_png(folder: str, hex_code: str) -> bytes | None:
    """One of the app's aprs.fi symbol pictures (aprs_kiss_app/aprs_symbols), or None without the app."""
    try:
        return resources.files("aprs_kiss_app").joinpath(f"aprs_symbols/{folder}/{hex_code}.png").read_bytes()
    except (ModuleNotFoundError, FileNotFoundError, OSError):
        return None


class WebMap:
    """The HTTP server, run by the engine while Settings › Web map has it on."""

    def __init__(self, engine: Engine, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
        self.engine, self.host, self.port = engine, host, port
        self.server: asyncio.base_events.Server | None = None
        self.error = ""
        self.requests = 0

    async def start(self) -> None:
        try:
            self.server = await asyncio.start_server(self._client, self.host, self.port)
            self.port = self.server.sockets[0].getsockname()[1]
            self.error = ""
            _LOGGER.info("Web map on http://%s:%d/", self.host, self.port)
        except OSError as err:
            self.error = str(err)
            _LOGGER.warning("Web map not started: %s", err)

    async def stop(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    def handle(self, method: str, target: str) -> tuple[int, str, bytes, str]:
        """One request: (status, content type, body, cache-control)."""
        if method not in ("GET", "HEAD"):
            return 405, "text/plain; charset=utf-8", b"GET only", "no-store"
        split = urllib.parse.urlsplit(target)
        path = split.path
        if path in ("/", "/index.html"):
            return 200, "text/html; charset=utf-8", page(), "no-cache"
        if path == "/api/stations":
            query = urllib.parse.parse_qs(split.query)
            try:
                hours = float((query.get("hours") or ["1"])[0])
                if not math.isfinite(hours):
                    raise ValueError
            except ValueError:
                return 400, "application/json", b'{"error": "hours: a number"}', "no-store"
            engine = self.engine
            data = snapshot(engine.station.heard, str(engine.me) if engine.config.configured else "",
                            engine.my_position(), hours=hours)
            return 200, "application/json; charset=utf-8", json.dumps(data, ensure_ascii=False).encode(), "no-store"
        m = _SYMBOL.match(path)
        if m:
            png = symbol_png(m.group(1), m.group(2))
            if png:
                return 200, "image/png", png, "public, max-age=86400"
        return 404, "text/plain; charset=utf-8", b"Not found", "no-store"

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = (await asyncio.wait_for(reader.readline(), TIMEOUT)).decode("latin-1").strip()
            while True:  # the headers: nothing in them matters here
                h = await asyncio.wait_for(reader.readline(), TIMEOUT)
                if h in (b"\r\n", b"\n", b""):
                    break
            method, target, _version = line.split(" ", 2)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError,
                ValueError):
            writer.close()
            return
        self.requests += 1
        try:
            status, kind, body, cache = self.handle(method, target)
        except Exception:  # noqa: BLE001 - a bug must not end the server
            _LOGGER.exception("Web map")
            status, kind, body, cache = 500, "text/plain; charset=utf-8", b"Internal error", "no-store"
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 405: "Method Not Allowed",
                  500: "Internal Server Error"}.get(status, "")
        head = [f"HTTP/1.1 {status} {reason}", "Connection: close", f"Content-Type: {kind}",
                f"Content-Length: {len(body)}", f"Cache-Control: {cache}", "X-Content-Type-Options: nosniff"]
        try:
            writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + (b"" if method == "HEAD" else body))
            await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()
