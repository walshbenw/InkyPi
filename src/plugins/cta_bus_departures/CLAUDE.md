# CTA Bus Departures plugin

Plugin for this InkyPi fork (upstream on GitHub). It's moving from CTA Bus Tracker to CTA
GTFS + GTFS-Realtime. Plan: `PLAN.md` here. Open items: `TODO.md` here. These live in
the plugin folder to keep them out of upstream's root.

## Layout
- `cta_bus_departures.py`: plugin class, Bus Tracker client (`_fetch_predictions`),
  saved-stops DB helpers.
- `gtfs_static.py`: static GTFS download and SQLite index, plus query helpers.
- `settings.html`: route → direction → stop picker. It calls endpoints in
  `src/blueprints/plugin.py` (`/plugin/cta_bus_departures/*`): routes, directions and
  stops come from the GTFS index (no key, 503 while building), and saved_stops is the
  JSON DB.
- `data/` (gitignored): `stops_db.json`, `gtfs.sqlite`.
- Tests: `tests/plugins/test_cta_*.py`. `tests/plugins/conftest.py` puts `src/` on the path.

## Commands (from repo root `~/Documents/InkyPi`)
- Tests: `.venv/bin/python -m pytest tests -q` (there's no `scripts/check.sh` in this fork).
- Rebuild the index now: `cd src && ../.venv/bin/python -c "from plugins.cta_bus_departures import gtfs_static as g, cta_bus_departures as c; print(g.ensure_index(c.DATA_DIR))"`
  (to force it, delete `data/gtfs.sqlite` first).

## Gotchas
- Keys live in `.env`: `CTA_BUS_API_KEY` (Bus Tracker, now only used for predictions).
  Phase 3 adds `CTA_GTFS_RT_*`.
- The target device is a Pi Zero 2 W (512 MB): stream files, never load `stop_times.txt`
  or the full RT feed into Python lists.
- The single-instance redirect in core `plugin.py` affects all plugins (see TODO).

## Current status (2026-12-06)
- Branches: `phase-1-gtfs-static` → `phase-2-gtfs-picker` (stacked on
  `feature/plugin-ctabus`). Phases 0 ✅, 1 🧪 and 2 🧪 are done. Nothing is pushed or merged,
  and nothing is deployed to the Pi.
- Works: the GTFS index builds from the real feed, and the settings picker (routes,
  directions, stops) and badge colours come from it. Arrival predictions still come from
  Bus Tracker (`CTA_BUS_API_KEY`).
- Checked: 58 pytest tests. The dev server rendered the settings page with GTFS routes,
  and the page's JS passes `node --check`. **Not clicked through in a browser.**
- Not verified: anything on the Pi Zero, and the picker flow in a real browser.
- Waiting on: the CTA GTFS-RT key email (feed URL and how the key is passed) before Phase 3
  can be tested against the real feed.
- Next: **Phase 3**, GTFS-RT predictions. The code can be written against the spec with
  config read from `.env`. Ben may prefer to wait for the key.
