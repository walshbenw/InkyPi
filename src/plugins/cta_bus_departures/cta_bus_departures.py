from plugins.base_plugin.base_plugin import BasePlugin
from datetime import datetime
import requests
import logging
import json
import os


logger = logging.getLogger(__name__)

CTA_BASE_URL = "https://ctabustracker.com/bustime/api/v2"
CACHE_TTL_HOURS = 168  # 7 days
ROUTES_CACHE_FILE = os.path.join(os.path.dirname(__file__), "routes_cache.json")

# Fallback color when a route's color isn't in the cache yet
CTA_RED = "#CC0000"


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
        with open(ROUTES_CACHE_FILE, "w") as f:
            json.dump(routes, f)
    except Exception as e:
        logger.warning(f"Could not write routes cache: {e}")


def _fetch_routes(api_key):
    """Fetch all CTA bus routes. Returns dict keyed by route number: {rt: rtclr}."""
    resp = requests.get(
        f"{CTA_BASE_URL}/getroutes",
        params={"key": api_key, "format": "json"},
        timeout=15,
    )
    resp.raise_for_status()
    routes = resp.json().get("bustime-response", {}).get("routes", [])
    return {r["rt"]: r.get("rtclr", CTA_RED) for r in routes}


def _get_route_colors(api_key):
    """Return a route→color dict, using cache when fresh."""
    colors = _load_routes_cache()
    if colors:
        return colors
    colors = _fetch_routes(api_key)
    if colors:
        _save_routes_cache(colors)
    return colors


def _fetch_predictions(api_key, stop_id, route=None, top=10):
    """
    Fetch arrival predictions for a stop from the CTA Bus Tracker API.

    Returns a list of prediction dicts with keys:
        rt, rtdir, des, prdtm, dly, typ, stpnm
    """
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

    # API returns an error block when no predictions found instead of empty list
    if "error" in body:
        errors = body["error"]
        if isinstance(errors, list) and any(
            "No arrival times" in e.get("msg", "") for e in errors
        ):
            return [], None
        msg = errors[0].get("msg", "Unknown error") if isinstance(errors, list) else str(errors)
        raise RuntimeError(f"CTA API error: {msg}")

    predictions = body.get("prd", [])
    stop_name = predictions[0].get("stpnm", f"Stop {stop_id}") if predictions else f"Stop {stop_id}"
    return predictions, stop_name


class CtaBusDepartures(BasePlugin):

    def generate_settings_template(self):
        template_params = super().generate_settings_template()
        template_params["style_settings"] = True
        return template_params

    def generate_image(self, settings, device_config):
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

        route_colors = _get_route_colors(api_key)

        stop_groups = []
        per_group = max(1, max_arrivals // len(watches))

        for watch in watches:
            stop_id = watch.get("stop_id", "").strip()
            route_filter = watch.get("route_filter", "").strip() or None
            display_name = watch.get("display_name", "").strip()

            if not stop_id:
                continue

            try:
                predictions, stop_name = _fetch_predictions(
                    api_key, stop_id, route=route_filter, top=max_arrivals
                )
            except RuntimeError:
                raise
            except Exception as e:
                logger.error(f"Failed to fetch predictions for stop {stop_id}: {e}")
                raise RuntimeError(f"Could not fetch predictions for stop {stop_id}: {e}")

            label = display_name or stop_name or f"Stop {stop_id}"

            arrivals = []
            for prd in predictions:
                # prdctdn is the API-computed countdown string, e.g. "12" or "DUE"
                countdown = prd.get("prdctdn", "")
                is_due = countdown == "DUE"
                minutes = 0 if is_due else int(countdown) if countdown.isdigit() else None
                if minutes is None:
                    continue
                if minutes < min_minutes:
                    continue

                arrivals.append({
                    "route": prd.get("rt", "?"),
                    "destination": prd.get("des", ""),
                    "direction": prd.get("rtdir", ""),
                    "minutes": minutes,
                    "is_due": is_due,
                    "delayed": prd.get("dly", False),
                    "color": route_colors.get(prd.get("rt", ""), CTA_RED),
                })

            arrivals.sort(key=lambda a: a["minutes"])

            stop_groups.append({
                "name": label,
                "subtitle": f"Stop #{stop_id}" + (f" · Route {route_filter}" if route_filter else ""),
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
