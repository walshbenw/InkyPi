"""CTA GTFS-Realtime TripUpdates -> upcoming arrivals at the watched stops.

One feed request per refresh covers every watched stop. The feed carries only ids
(trip, route, stop), so labels such as headsign and direction come from the static
GTFS index (gtfs_static).

CTA hadn't published the feed URL or how the key is passed when this was written
(2026-12). Both come from .env, so filling them in needs no code change:
  CTA_GTFS_RT_TRIPUPDATES_URL  feed URL
  CTA_GTFS_RT_KEY              API key
  CTA_GTFS_RT_KEY_MODE         "query:<param>" (default "query:key") or "header:<Name>"
"""

import logging
from dataclasses import dataclass

import requests
from google.transit import gtfs_realtime_pb2 as rt

logger = logging.getLogger(__name__)

ENV_URL = "CTA_GTFS_RT_TRIPUPDATES_URL"
ENV_KEY = "CTA_GTFS_RT_KEY"
ENV_KEY_MODE = "CTA_GTFS_RT_KEY_MODE"
DEFAULT_KEY_MODE = "query:key"

DUE_SECONDS = 60           # under a minute away shows as DUE, like Bus Tracker
DEPARTED_GRACE_S = 30      # keep a just-passed prediction briefly; buses run a bit late
DELAYED_SECONDS = 300      # GTFS-RT has no "delayed" flag, so 5+ min behind schedule counts
STALE_AFTER_S = 600        # a feed this old is treated as down, so `auto` falls back
MAX_FEED_BYTES = 32 * 1024 * 1024  # guard the Pi Zero's RAM against a runaway response

_SKIP_TRIP = {rt.TripDescriptor.CANCELED, rt.TripDescriptor.DELETED}
_SKIP_STOP = {
    rt.TripUpdate.StopTimeUpdate.SKIPPED,
    rt.TripUpdate.StopTimeUpdate.NO_DATA,
}


class RtNotConfigured(RuntimeError):
    pass


@dataclass(frozen=True)
class RtConfig:
    url: str
    key: str
    key_mode: str = DEFAULT_KEY_MODE

    @classmethod
    def from_env(cls, load_env_key):
        """Build from InkyPi's env loader. Returns None when no URL is set (GTFS-RT
        not set up), and raises if the URL is set but the key or mode is unusable."""
        url = (load_env_key(ENV_URL) or "").strip()
        if not url:
            return None
        key = (load_env_key(ENV_KEY) or "").strip()
        if not key:
            raise RtNotConfigured(f"{ENV_URL} is set but {ENV_KEY} is missing")
        cfg = cls(url, key, (load_env_key(ENV_KEY_MODE) or DEFAULT_KEY_MODE).strip())
        cfg.request_kwargs()  # validate the mode now, not at fetch time
        return cfg

    def request_kwargs(self):
        kind, _, name = self.key_mode.partition(":")
        if kind == "query" and name:
            return {"params": {name: self.key}}
        if kind == "header" and name:
            return {"headers": {name: self.key}}
        raise RtNotConfigured(f"{ENV_KEY_MODE} must be 'query:<param>' or 'header:<Name>'")


def fetch_feed(cfg, session=None, timeout=15):
    """Return the raw TripUpdates bytes.

    Errors never include the URL: with query-string auth it holds the API key, and
    requests puts the full URL in its exception messages, which end up in the logs.
    """
    session = session or requests
    try:
        resp = session.get(cfg.url, timeout=timeout, **cfg.request_kwargs())
    except requests.RequestException as e:
        raise RuntimeError(f"GTFS-RT request failed ({type(e).__name__})") from None
    if resp.status_code != 200:
        raise RuntimeError(f"GTFS-RT feed returned HTTP {resp.status_code}")
    data = resp.content
    if len(data) > MAX_FEED_BYTES:
        raise RuntimeError(f"GTFS-RT feed too large ({len(data)} bytes)")
    return data


def extract_stop_times(feed_bytes, stop_ids, now):
    """Pick out the predictions for `stop_ids` from a TripUpdates feed.

    Returns a small list of dicts: stop_id, trip_id, route_id, seconds (until arrival)
    and delay (seconds behind schedule, 0 if unknown). Cancelled trips, skipped stops
    and departed buses are dropped. The decoded feed is discarded on return.
    """
    feed = rt.FeedMessage()
    try:
        feed.ParseFromString(feed_bytes)
    except Exception:
        raise RuntimeError("GTFS-RT feed could not be decoded") from None

    if feed.header.timestamp and now - feed.header.timestamp > STALE_AFTER_S:
        raise RuntimeError(f"GTFS-RT feed is stale ({int(now - feed.header.timestamp)}s old)")

    out = []
    for entity in feed.entity:
        if not entity.HasField("trip_update") or entity.is_deleted:
            continue
        tu = entity.trip_update
        if tu.trip.schedule_relationship in _SKIP_TRIP:
            continue
        for stu in tu.stop_time_update:
            # TODO: if CTA identifies stops only by stop_sequence, we'd need
            # stop_times to map them; check once the real feed is available.
            if stu.stop_id not in stop_ids or stu.schedule_relationship in _SKIP_STOP:
                continue
            event = None
            for name in ("arrival", "departure"):
                if stu.HasField(name) and getattr(stu, name).time:
                    event = getattr(stu, name)
                    break
            if event is None:
                continue  # delay-only updates need the schedule; not worth it here
            seconds = event.time - now
            if seconds < -DEPARTED_GRACE_S:
                continue
            out.append({
                "stop_id": stu.stop_id,
                "trip_id": tu.trip.trip_id,
                "route_id": tu.trip.route_id,
                "seconds": seconds,
                "delay": event.delay if event.HasField("delay") else 0,
            })
    return out


def build_arrivals(stop_times, trips, route_index, default_color):
    """Turn extract_stop_times() output into the arrival dicts the template renders,
    grouped by stop_id. `trips` comes from gtfs_static.get_trips()."""
    by_stop = {}
    for st in stop_times:
        trip = trips.get(st["trip_id"], {})
        route = st["route_id"] or trip.get("route", "?")
        route_info = route_index.get(route, {})
        is_due = st["seconds"] < DUE_SECONDS
        by_stop.setdefault(st["stop_id"], []).append({
            "route": route,
            "route_name": route_info.get("rtnm", ""),
            "destination": trip.get("headsign", ""),
            "direction": trip.get("direction", ""),
            "minutes": 0 if is_due else int(st["seconds"] // 60),
            "is_due": is_due,
            "delayed": st["delay"] >= DELAYED_SECONDS,
            "color": route_info.get("rtclr", default_color),
        })
    return by_stop
