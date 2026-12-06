# CTA Bus Departures plugin

Plugin for this InkyPi fork (upstream on GitHub). It's moving from CTA Bus Tracker to CTA
GTFS + GTFS-Realtime. Plan: `PLAN.md` here. Open items: `TODO.md` here. These live in
the plugin folder to keep them out of upstream's root.

## Layout
- `cta_bus_departures.py`: plugin class, Bus Tracker client (`_fetch_predictions`),
  saved-stops DB helpers.
- `gtfs_static.py`: static GTFS download and SQLite index, plus query helpers.
- `settings.html`: route → direction → stop picker. It calls the proxy endpoints in
  `src/blueprints/plugin.py` (`/plugin/cta_bus_departures/*`).
- `data/` (gitignored): `stops_db.json`, `routes_cache.json`, `gtfs.sqlite`.
- Tests: `tests/plugins/test_cta_*.py`. `tests/plugins/conftest.py` puts `src/` on the path.

## Commands (from repo root `~/Documents/InkyPi`)
- Tests: `.venv/bin/python -m pytest tests -q` (there's no `scripts/check.sh` in this fork).
- Rebuild the index now: `cd src && ../.venv/bin/python -c "from plugins.cta_bus_departures import gtfs_static as g, cta_bus_departures as c; print(g.ensure_index(c.DATA_DIR))"`
  (to force it, delete `data/gtfs.sqlite` first).

## Gotchas
- Keys live in `.env`: `CTA_BUS_API_KEY` (Bus Tracker). Phase 3 adds `CTA_GTFS_RT_*`.
- The target device is a Pi Zero 2 W (512 MB): stream files, never load `stop_times.txt`
  or the full RT feed into Python lists.
- The single-instance redirect in core `plugin.py` affects all plugins (see TODO).

## Current status (2026-12-06)
- Branch `phase-1-gtfs-static` (off `feature/plugin-ctabus`). Phase 0 ✅ and Phase 1 🧪
  are done. Nothing is pushed, and nothing is deployed to the Pi.
- Works: the static GTFS index builds from the real CTA feed (tested with fakes, plus one
  real read-only download), and its IDs match Bus Tracker. The display and picker still
  use Bus Tracker.
- Not verified: anything on the Pi Zero (build time/RAM), and the dev web UI since Phase 0.
- Waiting on: the CTA GTFS-RT key email (feed URL and how the key is passed).
- Next: **Phase 2**, pointing the settings picker endpoints at `gtfs_static` (decide route
  colours first, see TODO).
