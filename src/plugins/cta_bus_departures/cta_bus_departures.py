from plugins.base_plugin.base_plugin import BasePlugin
from plugins.cta_bus_departures import gtfs_static
from datetime import datetime
import requests
import logging
import json
import os

logger = logging.getLogger(__name__)

CTA_BASE_URL = "https://ctabustracker.com/bustime/api/v2"
CACHE_TTL_HOURS = 168  # 7 days
# Runtime state (caches, saved stops, later the GTFS index). Gitignored.
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
ROUTES_CACHE_FILE = os.path.join(DATA_DIR, "routes_cache.json")
STOPS_DB_FILE = os.path.join(DATA_DIR, "stops_db.json")

CTA_RED = "#CC0000"


# ── routes cache ──────────────────────────────────────────────────────────────

def _load_routes_cache():
    try:
        if not os.path.exists(ROUTES_CACHE_FILE):
            return None
        age_hours = (datetime.now().timestamp() - os.path.getmtime(ROUTES_CACHE_FILE)) / 3600
        if age_hours > CACHE_TTL_HOURS:
            return None
        with open(ROUTES_CACHE_FILE, "r") as f:
            data = json.load(f)
        if data:
            return data
    except Exception as e:
        logger.warning(f"Could not read routes cache: {e}")
    return None


def _save_routes_cache(routes):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(ROUTES_CACHE_FILE, "w") as f:
            json.dump(routes, f)
    except Exception as e:
        logger.warning(f"Could not write routes cache: {e}")


def _fetch_routes(api_key):
    resp = requests.get(
        f"{CTA_BASE_URL}/getroutes",
        params={"key": api_key, "format": "json"},
        timeout=15,
    )
    resp.raise_for_status()
    raw = resp.json().get("bustime-response", {}).get("routes", [])
    return [
        {"rt": r["rt"], "rtnm": r.get("rtnm", r["rt"]), "rtclr": r.get("rtclr", CTA_RED)}
        for r in raw
    ]


def _get_routes(api_key):
    routes = _load_routes_cache()
    if routes:
        return routes
    routes = _fetch_routes(api_key)
    if routes:
        _save_routes_cache(routes)
    return routes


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


# ── plugin class ──────────────────────────────────────────────────────────────

class CtaBusDepartures(BasePlugin):

    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params["style_settings"] = True
        # Refresh the static GTFS index in the background (no-op if checked today).
        gtfs_static.ensure_index_async(DATA_DIR)
        # Both populated from on-disk cache/db — empty on very first run
        template_params["routes_json"] = json.dumps(_load_routes_cache() or [])
        template_params["stops_db_json"] = json.dumps(load_stops_db())
        return template_params

    def generate_image(self, settings, device_config):
        gtfs_static.ensure_index_async(DATA_DIR)
        api_key = device_config.load_env_key("CTA_BUS_API_KEY")
        if not api_key:
            raise RuntimeError(
                "CTA Bus Tracker API key not found. "
                "Add CTA_BUS_API_KEY to your InkyPi environment settings."
            )

        watches_json = settings.get("watches", "[]")
        try:
            watches = json.loads(watches_json)
        except (json.JSONDecodeError, TypeError):
            watches = []

        if not watches:
            raise RuntimeError("Add at least one stop to your board.")

        max_arrivals = int(settings.get("max_arrivals", 8))
        min_minutes = int(settings.get("min_minutes", 0))

        now = datetime.now()
        updated = now.strftime("%-I:%M %p")

        routes = _get_routes(api_key)
        route_index = {r["rt"]: r for r in routes}

        stop_groups = []
        per_group = max(1, max_arrivals // len(watches))

        for watch in watches:
            stop_id = watch.get("stop_id", "").strip()
            route_filter = watch.get("route_filter", "").strip() or None
            direction_filter = watch.get("direction_filter", "").strip() or None
            display_name = watch.get("display_name", "").strip()

            if not stop_id:
                continue

            try:
                predictions, stop_name = _fetch_predictions(
                    api_key, stop_id, route=route_filter, top=max_arrivals
                )
            except Exception as e:
                logger.warning(f"No service data for stop {stop_id}: {e}")
                predictions, stop_name = [], None

            label = display_name or stop_name or f"Stop {stop_id}"

            arrivals = []
            for prd in predictions:
                if direction_filter and prd.get("rtdir", "") != direction_filter:
                    continue

                countdown = prd.get("prdctdn", "")
                is_due = countdown == "DUE"
                minutes = 0 if is_due else int(countdown) if countdown.isdigit() else None
                if minutes is None:
                    continue
                if minutes < min_minutes:
                    continue

                rt = prd.get("rt", "?")
                route_info = route_index.get(rt, {})
                arrivals.append({
                    "route": rt,
                    "route_name": route_info.get("rtnm", ""),
                    "destination": prd.get("des", ""),
                    "direction": prd.get("rtdir", ""),
                    "minutes": minutes,
                    "is_due": is_due,
                    "delayed": prd.get("dly", False),
                    "color": route_info.get("rtclr", CTA_RED),
                })

            arrivals.sort(key=lambda a: a["minutes"])

            subtitle_parts = [f"Stop #{stop_id}"]
            if route_filter:
                route_info = route_index.get(route_filter, {})
                route_name = route_info.get("rtnm", "")
                subtitle_parts.append(
                    f"Rt {route_filter} {route_name}".strip() if route_name else f"Rt {route_filter}"
                )
            if direction_filter:
                subtitle_parts.append(direction_filter)

            stop_groups.append({
                "name": label,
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
