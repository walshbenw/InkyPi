# CTA Bus Departures: move to CTA GTFS + GTFS-Realtime

## Context

The `cta_bus_departures` plugin (branch `feature/plugin-ctabus`) works end to end on the
legacy **Bus Tracker v2** API (`ctabustracker.com/bustime/api/v2`). It has a settings picker
(route → direction → stop) through server-side proxy endpoints, a saved-stops DB, and a
render template. It looked good on the dev display but **has not been deployed to the Pi**.

CTA now publishes **GTFS Schedule** (static zip, bus + rail, updated about monthly; they
advise checking daily with `Last-Modified`) and **GTFS-Realtime** (protobuf TripUpdates,
VehiclePositions and Alerts, behind a free key). The RT feed URLs and how the key is passed
are **not public**. Ben has applied for a key and is waiting. Bus Tracker is **not**
deprecated (v3 docs dated 2025-04, 100k calls/day), so it stays as a fallback.

Decisions (Ben, 2026-12-06):
- **GTFS primary, Bus Tracker fallback.** Use GTFS-RT for predictions and static GTFS for the
  picker. Keep Bus Tracker behind a setting and as an automatic fallback.
- **Target is a Pi Zero 2 W (512 MB).** Stream everything, pre-index into SQLite (stdlib),
  and never load `stop_times.txt` or the whole RT feed into Python structures at once.
- **Add `gtfs-realtime-bindings`** (pulls in `protobuf`) to both requirements files.

### Where things stand (uncommitted on the branch)
- `src/blueprints/plugin.py`: new `/plugin/cta_bus_departures/routes` proxy, plus a
  **core change**. With no `?instance=`, the plugin page now redirects to the only existing
  instance, and that affects *every* plugin.
- `cta_bus_departures.py`: "no service" errors are tolerated per stop instead of failing
  the whole render.
- Template/CSS: direction is now the bold line and destination the sub-line. Route name
  is dropped.
- `settings.html`: lazy-loads routes through the proxy when the cache is empty.
- Runtime files that must not be committed: `stops_db.json`, `routes_cache.json`,
  `src/static/images/current_image.png`, `devbox.lock`, and the `refresh_info` churn in
  `src/config/device_dev.json` (keep only the `cta_bus_departures` plugin-list addition).
- No tests for the plugin and no `scripts/check.sh` (upstream fork). `pytest` is set up
  (`pytest.ini`, `tests/`).

## Phases (one commit each, stop for review after each)

### Phase 0: Bank the current work ✅ (done 2026-12-06)
- Commit the WIP plugin/template/settings changes as-is: "Tolerate no-service stops; restyle rows".
- Commit the `plugin.py` single-instance redirect **separately** so it can be dropped or
  upstreamed on its own. Flag it in TODO because it changes behaviour for all plugins.
- Add a `.gitignore` entry for `src/plugins/cta_bus_departures/data/` and move
  `stops_db.json`/`routes_cache.json` there (update `STOPS_DB_FILE`, `ROUTES_CACHE_FILE`).
  Ignore `current_image.png` and `devbox.lock`, and revert the `refresh_info` churn.
- Create `src/plugins/cta_bus_departures/PLAN.md` (this plan) and `TODO.md`. Keeping them in
  the plugin folder keeps them out of upstream's root.

### Phase 1: Static GTFS index 🧪 (tested 2026-12-06, 23 new tests, 48 total)
As built: `gtfs_static.py` downloads `https://www.transitchicago.com/downloads/sch_data/google_transit.zip`
(~51 MB) at most once every 24 h with `If-Modified-Since`, backs off 1 h after a failure, and
streams it into `data/gtfs.sqlite` (~4 MB). Tables are `routes` (bus only), `stops` (only
stops served by bus), `trips` (trip → route, direction, headsign) and `route_dir_stops`. The
build writes `.tmp` and then renames, so a failed build or download keeps the old index, and
the zip is deleted afterwards. The plugin triggers `ensure_index_async()` from both the
settings page and `generate_image`. It's a daemon thread with an in-process lock, never
blocking a render (single process, so no file lock is needed). Query helpers `get_routes`,
`get_directions` and `get_stops` return Bus Tracker's JSON shapes for Phase 2, and
`get_trip` is there for Phase 3.
Real-feed findings: directions are "North/South/East/West" (normalised to "…bound"). There's no
trip_headsign: the destination is the first non-blank `stop_headsign`. `stop_times` isn't
grouped by trip. **IDs match Bus Tracker**: all 8 saved stops resolve on their
route/direction. On the dev box the build takes 6.6 s at 62 MB peak RSS. Pi Zero numbers
are still to be measured (Phase 4).

### Phase 2: Settings picker on static GTFS 🧪 (tested 2026-12-06, 10 new tests, 58 total)
As built: `/plugin/cta_bus_departures/{routes,directions,stops}` in `src/blueprints/plugin.py`
read the SQLite index through a shared `_cta_gtfs_lookup()` and keep Bus Tracker's JSON
shapes, so the picker needs **no API key**. While the first index build is running they
return `503 {"error": "Building CTA schedule data…", "building": true}` and kick the build.
`settings.html` polls `/routes` every 5 s (up to 5 min) and shows that message. The old
`_cta_api_key()`, the `requests` import in `plugin.py`, `routes_cache.json` and
`_fetch_routes`/`_get_routes` are gone. Display badges take names and **GTFS colours**
(Ben's call) from the index via `_routes_or_empty()`. Before the first build they fall
back to `#CC0000`. Fixed along the way: `routeMap` was only filled from the page-load
cache, so stops saved after a lazy route load got a blank `route_name`. CTA stop names and
user display names are now HTML-escaped in the picker lists.

### Phase 3: GTFS-Realtime predictions 🧪 against fakes only (2026-12-06, 27 new tests, 85 total)
As built: `gtfs_rt.py` has three parts:
- `RtConfig.from_env` reads `CTA_GTFS_RT_TRIPUPDATES_URL`, `CTA_GTFS_RT_KEY` and
  `CTA_GTFS_RT_KEY_MODE` (`query:key` by default, or `header:<Name>`).
- `fetch_feed` makes one request per refresh. Its error messages never contain the URL
  or key. It's capped at 32 MB.
- `extract_stop_times` drops cancelled/deleted trips, SKIPPED/NO_DATA stops, delay-only
  updates, buses that left more than 30 s ago, and feeds more than 10 min old.
  `build_arrivals` then labels the rest via the new batch lookups
  `gtfs_static.get_trips`/`get_stop_names`: under 60 s is DUE, and 5 min or more behind
  schedule is "delayed".

`generate_image` now collects arrivals through `_collect_arrivals`, with a new
`data_source` setting:
- `auto`: GTFS-RT, falling back to Bus Tracker. The display shows "· BT" after the time
  when that happens with RT configured.
- `gtfs`: raises instead of falling back.
- `bustracker`.

After collecting, one shared path applies the route, direction and min-minutes filters.
Bus Tracker parsing moved to `_bustracker_arrival`. Deps are pinned:
`gtfs-realtime-bindings==3.0.0` and `protobuf==7.36.2` (upb backend). On a synthetic
2.1 MB, CTA-scale feed (1,800 trips × 40 stops), extraction takes 73 ms on the dev box.
**Not yet run against CTA's real feed** (key pending).

### Phase 4: Tests, docs, deploy
- `tests/plugins/test_cta_gtfs_static.py`: a tiny synthetic GTFS zip fixture (2 routes, a
  few stops and trips, including a rail route that must be filtered out). Assert index
  contents, the conditional-GET skip (mock `requests`), and atomic rebuild.
- `tests/plugins/test_cta_gtfs_rt.py`: build a `FeedMessage` with the bindings in the test
  (canceled trip, skipped stop, past arrival, unknown trip_id) and assert the normalized
  arrivals. Also assert that `auto` falls back to Bus Tracker on RT error (both mocked, so
  no real API calls).
- `docs/api_keys.md`: a CTA section covering both keys and the env var names.
- Update `install/requirements.txt` and `install/requirements-dev.txt` with
  `gtfs-realtime-bindings`. Check that a protobuf wheel exists for the Pi's Python/arch
  (aarch64 or armv7) so the Zero doesn't compile from source.
- Deploy to the Pi Zero 2 W. Measure the first index build's time and peak RSS
  (`/usr/bin/time -v`) and one RT refresh. Ben confirms the display (**verified**).

## Critical files
- `src/plugins/cta_bus_departures/cta_bus_departures.py`: provider switch; keep
  `_fetch_predictions` and the stops-DB helpers.
- `src/plugins/cta_bus_departures/gtfs_static.py`, `gtfs_rt.py`: new.
- `src/blueprints/plugin.py`: CTA proxy endpoints (lines ~272–390) re-pointed at SQLite.
- `src/plugins/cta_bus_departures/settings.html`: data-source select, building-index notice.
- `install/requirements*.txt`, `docs/api_keys.md`, `.gitignore`.

## Verification (per phase)
- `cd ~/Documents/InkyPi && python -m pytest tests -q` must pass.
- Dev display: `cd ~/Documents/InkyPi && bash scripts/venv.sh`, then run the dev server per
  `docs/development.md` with `--dev`. Add stops in the settings UI, press "Update Now", and
  check `mock_display_output/`.
- Phase 1: run the index build against the real CTA zip locally and record time, peak
  RSS and DB size. Spot-check `SELECT * FROM route_dir_stops WHERE route_id='22'` against
  the picker today.
- Phase 3: compare GTFS-RT minutes against Bus Tracker for the same stop over a few
  refreshes (read-only calls, no account changes).

## Open items for TODO.md
- RT feed URL and key transport: waiting on CTA's key email.
- Bus Tracker v2 → v3 base URL bump for the fallback path.
- Whether the single-instance redirect in core `plugin.py` stays, gets upstreamed, or is dropped.
- Possible later addition: ServiceAlerts for watched routes on the display.
