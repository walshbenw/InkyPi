"""CTA static GTFS: download the schedule zip and index the bus parts into SQLite.

Built for a Pi Zero 2 W (512 MB). The zip is about 50 MB and stop_times.txt is about
200 MB / 3M rows unzipped, so everything is streamed row by row and only the small
per-trip lookups live in memory while building. The finished index is a few MB.

Facts about CTA's feed that this relies on (checked against the 2026-11 feed):
- Bus stop_id / route_id equal Bus Tracker's stpid / rt, so saved stops carry over.
- trips.txt has a non-standard `direction` column ("North", "South", ...). Bus
  Tracker says "Northbound", so we normalise to that.
- There is no trip_headsign. The destination is stop_times.stop_headsign, which is
  blank at a trip's final stops, so we take the first non-blank one by stop_sequence.
- stop_times.txt is NOT grouped by trip_id.
"""

import csv
import io
import logging
import os
import sqlite3
import threading
import time
import zipfile
from email.utils import formatdate

import requests

logger = logging.getLogger(__name__)

GTFS_URL = "https://www.transitchicago.com/downloads/sch_data/google_transit.zip"
CHECK_INTERVAL_S = 24 * 3600     # CTA asks for at most a daily check
RETRY_AFTER_FAILURE_S = 3600     # don't hammer CTA when downloads keep failing
BUS_ROUTE_TYPE = "3"
DB_NAME = "gtfs.sqlite"
ZIP_NAME = "google_transit.zip"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE routes (route_id TEXT PRIMARY KEY, short_name TEXT, long_name TEXT, color TEXT);
CREATE TABLE stops (stop_id TEXT PRIMARY KEY, name TEXT);
CREATE TABLE trips (trip_id TEXT PRIMARY KEY, route_id TEXT, direction TEXT, headsign TEXT);
CREATE TABLE route_dir_stops (
    route_id TEXT, direction TEXT, stop_id TEXT, seq INTEGER,
    PRIMARY KEY (route_id, direction, stop_id)
) WITHOUT ROWID;
"""


class IndexNotReady(RuntimeError):
    """The index hasn't been built yet (first run, or the first build is in progress)."""


def normalize_direction(raw):
    """'North' -> 'Northbound' to match Bus Tracker. Leaves other values alone."""
    raw = (raw or "").strip()
    if raw in ("North", "South", "East", "West"):
        return raw + "bound"
    return raw


def db_path(data_dir):
    return os.path.join(data_dir, DB_NAME)


def index_ready(data_dir):
    return os.path.exists(db_path(data_dir))


# ── build ─────────────────────────────────────────────────────────────────────

def _rows(zf, name):
    """Stream a CSV member of the zip as dicts. utf-8-sig drops a BOM if present."""
    with zf.open(name) as raw:
        yield from csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))


def build_index(zip_path, out_db_path, last_modified=""):
    """Build the SQLite index from a GTFS zip. Writes to a temp file, then renames it
    into place so readers never see a half-built index."""
    tmp_path = out_db_path + ".tmp"
    if os.path.exists(tmp_path):
        os.remove(tmp_path)

    started = time.time()
    conn = sqlite3.connect(tmp_path)
    try:
        # Throwaway file until the rename, so durability doesn't matter here.
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("PRAGMA synchronous=OFF")
        conn.executescript(SCHEMA)

        with zipfile.ZipFile(zip_path) as zf:
            bus_routes = set()
            route_rows = []
            for r in _rows(zf, "routes.txt"):
                if r.get("route_type") != BUS_ROUTE_TYPE:
                    continue
                bus_routes.add(r["route_id"])
                color = (r.get("route_color") or "").strip()
                route_rows.append((
                    r["route_id"],
                    r.get("route_short_name") or r["route_id"],
                    r.get("route_long_name") or "",
                    f"#{color}" if color else "",
                ))
            conn.executemany("INSERT INTO routes VALUES (?,?,?,?)", route_rows)

            # trip_id -> (route_id, direction). One representative trip per
            # (route, direction, shape) is enough to list every stop on a pattern.
            trip_info = {}
            rep_trips = set()
            seen_patterns = set()
            for t in _rows(zf, "trips.txt"):
                if t["route_id"] not in bus_routes:
                    continue
                direction = normalize_direction(t.get("direction")) or t.get("direction_id", "")
                trip_info[t["trip_id"]] = (t["route_id"], direction)
                pattern = (t["route_id"], direction, t.get("shape_id", ""))
                if pattern not in seen_patterns:
                    seen_patterns.add(pattern)
                    rep_trips.add(t["trip_id"])

            # One pass over stop_times: headsign per trip, and stops per pattern.
            headsign = {}   # trip_id -> (seq, headsign) for the lowest-seq non-blank headsign
            pattern_stops = {}  # (route, dir, stop_id) -> min seq
            used_stops = set()
            for st in _rows(zf, "stop_times.txt"):
                trip_id = st["trip_id"]
                info = trip_info.get(trip_id)
                if info is None:
                    continue  # rail
                seq = int(st["stop_sequence"])
                hs = (st.get("stop_headsign") or "").strip()
                if hs:
                    prev = headsign.get(trip_id)
                    if prev is None or seq < prev[0]:
                        headsign[trip_id] = (seq, hs)
                if trip_id in rep_trips:
                    key = (info[0], info[1], st["stop_id"])
                    if key not in pattern_stops or seq < pattern_stops[key]:
                        pattern_stops[key] = seq
                    used_stops.add(st["stop_id"])

            conn.executemany(
                "INSERT INTO trips VALUES (?,?,?,?)",
                ((tid, rt, d, headsign.get(tid, (0, ""))[1]) for tid, (rt, d) in trip_info.items()),
            )
            conn.executemany(
                "INSERT INTO route_dir_stops VALUES (?,?,?,?)",
                ((rt, d, sid, seq) for (rt, d, sid), seq in pattern_stops.items()),
            )
            del trip_info, headsign, pattern_stops

            conn.executemany(
                "INSERT INTO stops VALUES (?,?)",
                ((s["stop_id"], (s.get("stop_name") or "").strip())
                 for s in _rows(zf, "stops.txt") if s["stop_id"] in used_stops),
            )

        conn.executemany("INSERT INTO meta VALUES (?,?)", [
            ("last_modified", last_modified or ""),
            ("built_at", str(int(time.time()))),
            ("last_checked", str(int(time.time()))),
        ])
        conn.commit()
    except BaseException:
        conn.close()
        os.remove(tmp_path)
        raise
    conn.close()

    os.replace(tmp_path, out_db_path)
    logger.info(f"CTA GTFS index built in {time.time() - started:.1f}s -> {out_db_path}")


# ── download / refresh ────────────────────────────────────────────────────────

_build_lock = threading.Lock()
_last_failure = None  # time of the last failed refresh, for backoff


def _read_meta(path):
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()


def _set_last_checked(path, ts):
    conn = sqlite3.connect(path)
    try:
        conn.execute("INSERT OR REPLACE INTO meta VALUES ('last_checked', ?)", (str(int(ts)),))
        conn.commit()
    finally:
        conn.close()


def ensure_index(data_dir, session=None, now=None, url=GTFS_URL):
    """Download and rebuild the index if it's missing or CTA has published a newer feed.

    Checks CTA at most once per CHECK_INTERVAL_S, using If-Modified-Since so an
    unchanged feed costs one tiny request. Returns True if it rebuilt the index.
    Safe to call from several threads: a check already in progress makes others return.
    """
    global _last_failure
    session = session or requests
    now = time.time() if now is None else now

    if not _build_lock.acquire(blocking=False):
        return False
    try:
        os.makedirs(data_dir, exist_ok=True)
        path = db_path(data_dir)
        meta = _read_meta(path) if os.path.exists(path) else None

        if meta is not None and now - float(meta.get("last_checked", 0)) < CHECK_INTERVAL_S:
            return False
        if _last_failure is not None and now - _last_failure < RETRY_AFTER_FAILURE_S:
            return False

        headers = {}
        if meta and meta.get("last_modified"):
            headers["If-Modified-Since"] = meta["last_modified"]

        zip_path = os.path.join(data_dir, ZIP_NAME)
        part_path = zip_path + ".part"
        try:
            with session.get(url, headers=headers, stream=True, timeout=60) as resp:
                if resp.status_code == 304:
                    _set_last_checked(path, now)
                    logger.info("CTA GTFS feed unchanged")
                    return False
                resp.raise_for_status()
                last_modified = resp.headers.get("Last-Modified") or formatdate(now, usegmt=True)
                with open(part_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=256 * 1024):
                        f.write(chunk)
            os.replace(part_path, zip_path)
            build_index(zip_path, path, last_modified)
            return True
        except Exception:
            _last_failure = now
            logger.exception("CTA GTFS refresh failed; keeping the existing index")
            return False
        finally:
            # The zip is only needed for the build. Don't leave 50 MB on the SD card.
            for p in (part_path, zip_path):
                if os.path.exists(p):
                    os.remove(p)
    finally:
        _build_lock.release()


def ensure_index_async(data_dir):
    """Kick off ensure_index in a daemon thread so page loads and renders never wait.
    Returns immediately. Does nothing if a check is already running."""
    if _build_lock.locked():
        return
    threading.Thread(target=ensure_index, args=(data_dir,), name="cta-gtfs-index", daemon=True).start()


# ── queries ───────────────────────────────────────────────────────────────────

def _query(data_dir, sql, params=()):
    path = db_path(data_dir)
    if not os.path.exists(path):
        raise IndexNotReady("Building CTA schedule data…")
    # Fresh read-only connection per query: the file may be swapped by a rebuild.
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _route_sort_key(route_id):
    """Number order by leading digits (8, 8A, 22, 81W, 111A), then letter-prefixed
    routes (J14, N5, X9) after them."""
    lead = ""
    for c in route_id:
        if not c.isdigit():
            break
        lead += c
    return (0, int(lead), route_id) if lead else (1, 0, route_id)


def get_routes(data_dir):
    """Bus routes in the same shape Bus Tracker's getroutes produced: rt, rtnm, rtclr."""
    rows = _query(data_dir, "SELECT route_id, long_name, color FROM routes")
    rows.sort(key=lambda r: _route_sort_key(r[0]))
    return [{"rt": rt, "rtnm": name or rt, "rtclr": color or "#CC0000"} for rt, name, color in rows]


def get_directions(data_dir, route_id):
    rows = _query(data_dir, "SELECT DISTINCT direction FROM route_dir_stops WHERE route_id=? "
                            "ORDER BY direction", (route_id,))
    return [r[0] for r in rows]


def get_stops(data_dir, route_id, direction):
    """Stops on a route/direction in travel order, shaped like Bus Tracker's getstops."""
    rows = _query(
        data_dir,
        "SELECT rds.stop_id, s.name FROM route_dir_stops rds "
        "LEFT JOIN stops s ON s.stop_id = rds.stop_id "
        "WHERE rds.route_id=? AND rds.direction=? ORDER BY rds.seq, s.name",
        (route_id, direction),
    )
    return [{"stpid": sid, "stpnm": name or f"Stop {sid}"} for sid, name in rows]


def _query_in(data_dir, sql_prefix, ids):
    """Run `sql_prefix IN (...)` in chunks under SQLite's bound-parameter limit."""
    ids = list(dict.fromkeys(ids))
    rows = []
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        rows += _query(data_dir, f"{sql_prefix} IN ({','.join('?' * len(chunk))})", chunk)
    return rows


def get_trips(data_dir, trip_ids):
    """{trip_id: {route, direction, headsign}} for the ids found. Used to label GTFS-RT
    updates, which carry only trip/stop ids."""
    rows = _query_in(data_dir, "SELECT trip_id, route_id, direction, headsign FROM trips WHERE trip_id",
                     trip_ids)
    return {tid: {"route": rt, "direction": d, "headsign": hs} for tid, rt, d, hs in rows}


def get_trip(data_dir, trip_id):
    return get_trips(data_dir, [trip_id]).get(trip_id)


def get_stop_names(data_dir, stop_ids):
    """{stop_id: name} for the ids found."""
    return dict(_query_in(data_dir, "SELECT stop_id, name FROM stops WHERE stop_id", stop_ids))


def get_meta(data_dir):
    return dict(_query(data_dir, "SELECT key, value FROM meta"))
