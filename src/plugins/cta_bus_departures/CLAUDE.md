# CTA Bus Departures plugin

Plugin for this InkyPi fork (upstream on GitHub). It's moving from CTA Bus Tracker to CTA
GTFS + GTFS-Realtime. Plan: `PLAN.md` here. Open items: `TODO.md` here. These live in
the plugin folder to keep them out of upstream's root.

## Layout
- `cta_bus_departures.py`: plugin class, Bus Tracker client (`_fetch_predictions`),
  saved-stops DB helpers.
- `gtfs_static.py`: static GTFS download and SQLite index, plus query helpers.
- `gtfs_rt.py`: GTFS-Realtime TripUpdates config/fetch/parse, producing arrival dicts.
- Data-source choice is in `_collect_arrivals()` in `cta_bus_departures.py`
  (`data_source` setting: auto | gtfs | bustracker).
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

## Deploy to the Pi (run on the Pi)
The repo is wherever `/usr/local/inkypi/src` symlinks to. The service runs as root, under
`MemoryMax=200M` and `CPUQuota=40%`. Keys go in via the web UI's `/api-keys` page.
```bash
REPO="$(dirname "$(readlink -f /usr/local/inkypi/src)")" && cd "$REPO"
git fetch walshbenw feature/plugin-ctabus && git switch -C feature/plugin-ctabus walshbenw/feature/plugin-ctabus
sudo bash install/update.sh      # pip installs requirements and restarts the service
```
Roll back: `git switch main && sudo bash install/update.sh`. `data/` (saved stops, index)
is gitignored, so it survives switching branches but isn't deployed: copy `stops_db.json`
over yourself.

## Gotchas
- Keys live in `.env` and are documented in `docs/api_keys.md` ("CTA Keys"):
  `CTA_GTFS_RT_TRIPUPDATES_URL`, `CTA_GTFS_RT_KEY`, `CTA_GTFS_RT_KEY_MODE`, and
  `CTA_BUS_API_KEY` (fallback).
- Never put the RT URL in an exception or log message: with query auth it contains the
  key. `fetch_feed` strips it on purpose.
- The target device is a Pi Zero 2 W (512 MB): stream files, never load `stop_times.txt`
  or the full RT feed into Python lists.
- The single-instance redirect in core `plugin.py` affects all plugins (see TODO).

## Current status (2026-12-06)
- Branches are stacked: `feature/plugin-ctabus` → `phase-1-gtfs-static` →
  `phase-2-gtfs-picker` → `phase-3-gtfs-rt`. Phases 0 ✅, 1 🧪, 2 🧪 and 3 🧪 (fakes only)
  are done. Nothing is pushed or merged, and nothing is deployed to the Pi.
- Works (tested): the GTFS index, the picker from GTFS, GTFS-RT parsing, and the
  auto/gtfs/bustracker source choice with fallback. 85 pytest tests pass.
- Not verified: the real GTFS-RT feed (key pending), anything on the Pi Zero, and the
  picker clicked through in a browser.
- Next: **Phase 4**, deploy to the Pi Zero (check `uname -m` for the protobuf wheel),
  measure the index build there, and Ben confirms the display. When CTA's key email
  arrives: set the three `CTA_GTFS_RT_*` values and work through the Phase 3 items in
  TODO.md.
