# Web map

A live map of the stations the app hears, in any browser: on the same computer, a phone, a tablet or a big
screen in the shack. It shows **where your radio hears**, in the spirit of APRS PropView:

- **green lines** to the stations heard straight, with no digipeater on the way;
- **dashed lines** from each digipeater to the stations it was the first to repeat (its coverage);
- **the reach**: a shape through the farthest station heard straight in each direction (16 sectors), so a band
  opening shows as the shape growing;
- **range rings** (10, 25, 50, 100 and 250 km, or 10–200 mi) around your station;
- every station's **APRS symbol**, coloured by how it was heard: **direct**, **via digi**, **via iGate**
  (heard by radio as a third-party packet) or **internet** (APRS-IS only);
- a **list** with the distance, bearing and path, sortable and searchable; a click opens the station on the map
  with its path, comment, weather and a link to aprs.fi;
- **trails** of moving stations, three map styles (dark, streets, topo) and a time window from 15 minutes to 24
  hours.

It is read only: it cannot transmit or change anything in the app. It refreshes itself every 10 seconds.

## Switching it on

**Settings › Web map › Show the web map**, then **Save**. *Open the map* opens it in your browser.

- By default only **this computer** can open it (`http://127.0.0.1:8090/`). *Also from other computers in the
  network* opens it to your network (`http://<this computer>:8090/`); the address is shown in Settings.
- The port is **8090** unless you change it.
- There is no password: positions on APRS are public. Do not forward the port to the internet all the same.
- It runs while the app runs: the desktop app or the [station server on a Raspberry Pi](RASPBERRY.md) (best for a
  screen that shows it all the time). On the Pi, tick *Also from other computers in the network* in the web
  Settings and open `http://aprs.local:8090/`.

The browser loads the map library (Leaflet) and the map tiles (OpenStreetMap, OpenTopoMap) from the internet;
the stations come from the app.

## For other programs

The page reads one JSON call, which another program can use too:

```
GET /api/stations?hours=1
```

`hours` is 0.25–24. The answer:

```json
{
  "me": {"call": "N0CALL-10", "lat": 42.96, "lon": -78.74},
  "hours": 1.0,
  "counts": {"direct": 8, "digi": 3, "gated": 1, "internet": 3, "objects": 1},
  "farthest_direct": {"call": "K2ROC", "km": 94.6},
  "stations": [
    {"call": "KD2VIA", "lat": 42.1, "lon": -79.24, "via": "digi", "digis": ["KC2DIG-1"],
     "path": "KC2DIG-1*,WIDE2-1", "km": 104.8, "bearing": 203, "age": 120, "symbol": "/>", "comment": "…"}
  ],
  "coverage": {"KC2DIG-1": {"lat": 42.48, "lon": -79.33, "reached": ["KD2VIA"]}},
  "reach": [{"call": "KD2ABC", "km": 22.4, "bearing": 13}, null, "…16 sectors from north, clockwise"]
}
```

`via` is `direct`, `digi`, `gated` or `internet`. A station heard by radio longer ago than `hours` (and on
APRS-IS since) counts as `internet`. Objects (repeaters, events…) carry `object_of` and are left out of the counts'
stations and of the reach.
