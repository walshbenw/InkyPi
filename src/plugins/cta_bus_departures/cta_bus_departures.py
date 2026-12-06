from plugins.base_plugin.base_plugin import BasePlugin
from plugins.cta_bus_departures import gtfs_rt, gtfs_static
from datetime import datetime
import requests
import logging
import json
import os
import time

logger = logging.getLogger(__name__)

CTA_BASE_URL = "https://ctabustracker.com/bustime/api/v2"
# Runtime state (saved stops, GTFS index). Gitignored.
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
STOPS_DB_FILE = os.path.join(DATA_DIR, "stops_db.json")

CTA_RED = "#CC0000"


# ── saved stops DB ────────────────────────────────────────────────────────────

def load_stops_db():
    """Load the saved stops list from disk."""
    try:
        if not os.path.exists(STOPS_DB_FILE):
            return []
        with open(STOPS_DB_FILE, "r") as f:
            return json.load(f)
    except Exception as e:
        logger.warning(f"Could not read stops DB: {e}")
        return []


def save_stops_db(stops):
    """Persist the stops list to disk."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(STOPS_DB_FILE, "w") as f:
            json.dump(stops, f, indent=2)
    except Exception as e:
        logger.warning(f"Could not write stops DB: {e}")


def add_stop_to_db(stop_obj):
    """
    Add a stop to the DB if the (stop_id, route, direction) combo doesn't exist.
    Returns the updated list.
    """
    stops = load_stops_db()
    duplicate = any(
        s["stop_id"] == stop_obj["stop_id"]
        and s.get("route") == stop_obj.get("route")
        and s.get("direction") == stop_obj.get("direction")
        for s in stops
    )
    if not duplicate:
        stops.append(stop_obj)
        save_stops_db(stops)
    return stops


def remove_stop_from_db(stop_id, route=None, direction=None):
    """
    Remove matching entries from the DB. Matches on stop_id; if route and
    direction are provided they narrow the match further.
    Returns the updated list.
    """
    stops = load_stops_db()
    stops = [
        s for s in stops
        if not (
            s["stop_id"] == stop_id
            and (route is None or s.get("route") == route)
            and (direction is None or s.get("direction") == direction)
        )
    ]
    save_stops_db(stops)
    return stops


# ── predictions ───────────────────────────────────────────────────────────────

def _fetch_predictions(api_key, stop_id, route=None, top=10):
    params = {
        "key": api_key,
        "stpid": stop_id,
        "top": top,
        "format": "json",
    }
    if route:
        params["rt"] = route

    resp = requests.get(f"{CTA_BASE_URL}/getpredictions", params=params, timeout=15)
    resp.raise_for_status()

    body = resp.json().get("bustime-response", {})

    if "error" in body:
        errors = body["error"]
        if isinstance(errors, list):
            msgs = [e.get("msg", "") for e in errors]
            no_service_phrases = ("No arrival times", "No service scheduled", "not in service", "no service")
            if any(any(p.lower() in m.lower() for p in no_service_phrases) for m in msgs):
                return [], None
            msg = msgs[0] if msgs else "Unknown error"
        else:
            msg = str(errors)
        raise RuntimeError(f"CTA API error: {msg}")

    predictions = body.get("prd", [])
    stop_name = predictions[0].get("stpnm", f"Stop {stop_id}") if predictions else f"Stop {stop_id}"
    return predictions, stop_name


# ── arrival sources ───────────────────────────────────────────────────────────
# Each returns one (arrivals, stop_name) per watch, with arrivals in the shape the
# template renders. Filtering, sorting and trimming happen in generate_image.

def _bustracker_arrival(prd, route_index):
    countdown = prd.get("prdctdn", "")
    is_due = countdown == "DUE"
    if not is_due and not countdown.isdigit():
        return None
    rt = prd.get("rt", "?")
    route_info = route_index.get(rt, {})
    return {
        "route": rt,
        "route_name": route_info.get("rtnm", ""),
        "destination": prd.get("des", ""),
        "direction": prd.get("rtdir", ""),
        "minutes": 0 if is_due else int(countdown),
        "is_due": is_due,
        "delayed": bool(prd.get("dly", False)),
        "color": route_info.get("rtclr", CTA_RED),
    }


def _arrivals_bustracker(api_key, watches, route_index, top):
    """One Bus Tracker call per watch. A failing stop shows as empty, not an error."""
    results = []
    for w in watches:
        stop_id = w["stop_id"].strip()
        route_filter = (w.get("route_filter") or "").strip() or None
        try:
            predictions, stop_name = _fetch_predictions(api_key, stop_id, route=route_filter, top=top)
        except Exception as e:
            logger.warning(f"No service data for stop {stop_id}: {e}")
            predictions, stop_name = [], None
        arrivals = [a for a in (_bustracker_arrival(p, route_index) for p in predictions) if a]
        results.append((arrivals, stop_name))
    return results


def _arrivals_gtfs(cfg, watches, route_index):
    """One GTFS-RT request for every watch. Raises if the feed or index is unusable,
    so the caller can fall back."""
    if cfg is None:
        raise gtfs_rt.RtNotConfigured(f"{gtfs_rt.ENV_URL} not set")
    if not gtfs_static.index_ready(DATA_DIR):
        raise gtfs_static.IndexNotReady("CTA schedule index not built yet")

    stop_ids = {w["stop_id"].strip() for w in watches}
    feed = gtfs_rt.fetch_feed(cfg)
    stop_times = gtfs_rt.extract_stop_times(feed, stop_ids, time.time())
    del feed
    trips = gtfs_static.get_trips(DATA_DIR, [st["trip_id"] for st in stop_times])
    names = gtfs_static.get_stop_names(DATA_DIR, stop_ids)
    by_stop = gtfs_rt.build_arrivals(stop_times, trips, route_index, CTA_RED)

    results = []
    for w in watches:
        sid = w["stop_id"].strip()
        # Copy per watch: two watches on the same stop must not share filtered lists.
        results.append((list(by_stop.get(sid, [])), names.get(sid)))
    return results


def _rt_configured(load_env_key):
    return bool((load_env_key(gtfs_rt.ENV_URL) or "").strip())


def _collect_arrivals(watches, source, load_env_key, route_index, top):
    """Pick the data source. Returns (results, source_used).

    auto:       GTFS-RT, falling back to Bus Tracker if RT is unset or failing.
    gtfs:       GTFS-RT only; a failure raises (InkyPi keeps the previous image).
    bustracker: Bus Tracker only.
    """
    if source in ("auto", "gtfs"):
        try:
            cfg = gtfs_rt.RtConfig.from_env(load_env_key)
            results = _arrivals_gtfs(cfg, watches, route_index)
            logger.info("CTA arrivals from GTFS-RT")
            return results, "gtfs"
        except Exception as e:
            if source == "gtfs":
                raise RuntimeError(f"CTA GTFS-RT unavailable: {e}") from None
            if _rt_configured(load_env_key):
                logger.warning(f"GTFS-RT failed, falling back to Bus Tracker: {e}")
            else:
                logger.debug("GTFS-RT not set up; using Bus Tracker")

    api_key = load_env_key("CTA_BUS_API_KEY")
    if not api_key:
        raise RuntimeError(
            "No CTA data source available. Set CTA_GTFS_RT_TRIPUPDATES_URL and "
            "CTA_GTFS_RT_KEY, or CTA_BUS_API_KEY, in InkyPi's .env."
        )
    return _arrivals_bustracker(api_key, watches, route_index, top), "bustracker"


def _routes_or_empty():
    try:
        return gtfs_static.get_routes(DATA_DIR)
    except gtfs_static.IndexNotReady:
        return []


# ── plugin class ──────────────────────────────────────────────────────────────

class CtaBusDepartures(BasePlugin):

    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params["style_settings"] = True
        # Refresh the static GTFS index in the background (no-op if checked today).
        gtfs_static.ensure_index_async(DATA_DIR)
        # Empty while the first index build runs; the page then polls /routes.
        template_params["routes_json"] = json.dumps(_routes_or_empty())
        template_params["stops_db_json"] = json.dumps(load_stops_db())
        return template_params

    def generate_image(self, settings, device_config):
        gtfs_static.ensure_index_async(DATA_DIR)

        try:
            watches = json.loads(settings.get("watches", "[]"))
        except (json.JSONDecodeError, TypeError):
            watches = []
        watches = [w for w in watches if (w.get("stop_id") or "").strip()]
        if not watches:
            raise RuntimeError("Add at least one stop to your board.")

        max_arrivals = int(settings.get("max_arrivals", 8))
        min_minutes = int(settings.get("min_minutes", 0))
        source = settings.get("data_source", "auto")

        now = datetime.now()
        updated = now.strftime("%-I:%M %p")

        # Names and colours for the badges. Missing until the first index build
        # finishes; arrivals still render, with the default colour.
        route_index = {r["rt"]: r for r in _routes_or_empty()}

        results, used = _collect_arrivals(
            watches, source, device_config.load_env_key, route_index, max_arrivals
        )
        # Show on the panel when `auto` had to fall back, so a dead RT feed is noticed.
        if source == "auto" and used == "bustracker" and _rt_configured(device_config.load_env_key):
            updated += " · BT"

        stop_groups = []
        per_group = max(1, max_arrivals // len(watches))

        for watch, (arrivals, stop_name) in zip(watches, results):
            stop_id = watch["stop_id"].strip()
            route_filter = (watch.get("route_filter") or "").strip() or None
            direction_filter = (watch.get("direction_filter") or "").strip() or None
            display_name = (watch.get("display_name") or "").strip()

            arrivals = [
                a for a in arrivals
                if (not route_filter or a["route"] == route_filter)
                and (not direction_filter or a["direction"] == direction_filter)
                and a["minutes"] >= min_minutes
            ]
            arrivals.sort(key=lambda a: a["minutes"])

            subtitle_parts = [f"Stop #{stop_id}"]
            if route_filter:
                route_name = route_index.get(route_filter, {}).get("rtnm", "")
                subtitle_parts.append(f"Rt {route_filter} {route_name}".strip())
            if direction_filter:
                subtitle_parts.append(direction_filter)

            stop_groups.append({
                "name": display_name or stop_name or f"Stop {stop_id}",
                "subtitle": " · ".join(subtitle_parts),
                "arrivals": arrivals[:per_group],
            })

        dimensions = device_config.get_resolution()
        if device_config.get_config("orientation") == "vertical":
            dimensions = dimensions[::-1]

        return self.render_image(
            dimensions,
            "cta_bus_departures.html",
            "cta_bus_departures.css",
            {
                "stop_groups": stop_groups,
                "updated": updated,
                "plugin_settings": settings,
            },
        )
