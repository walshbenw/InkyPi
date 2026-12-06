# CTA Bus Departures — TODO

## Blocked / waiting
- [ ] GTFS-RT TripUpdates URL and key transport (header vs query). Waiting on CTA's
      key email (applied 2026-12). Phase 3 keeps them configurable in `.env` until then.

## Decisions for Ben
- [ ] Single-instance redirect in core `src/blueprints/plugin.py` (commit be2971d)
      changes behaviour for **every** plugin. Keep, upstream, or drop?

## Smaller issues found in phase 1
- [ ] Stop order for routes with branches/variants is by min stop_sequence across shapes,
      which can interleave two branches. It's fine for the main routes checked (22, 36).
      Revisit if a picker list looks odd.
- [ ] No linter in the venv (ruff/pyflakes aren't installed, and the upstream fork has none).

## Smaller issues found in phase 2
- [ ] One saved stop (5366, route 36 SB) has `route_name: ""` from the old `routeMap` bug.
      It's cosmetic (the settings list shows "Rt 36"). Re-save it, or ignore it.
- [ ] GTFS colours: most routes are grey `#99999C`. If badges look too samey on the
      e-ink panel, revisit after deploy.

## Smaller issues found in phase 3
- [ ] When the key arrives, check the real feed: is `stop_id` set on stop_time_updates, or
      only `stop_sequence`? (We'd need stop_times to map it, see TODO in `gtfs_rt.py`.) Do
      `trip_id`s match static `trips.txt`? Are times absolute (`time`) or `delay` only?
      Also record feed size and decode time.
- [ ] `CTA_GTFS_RT_KEY_MODE` defaults to `query:key` as a guess. Set it from CTA's email.
- [ ] protobuf 7.36.2 has a native wheel only for **64-bit** Pi OS (aarch64). On 32-bit
      (armv7) pip installs the pure-Python fallback, which is much slower. Check the Pi's OS
      in Phase 4 (`uname -m`).
- [ ] "Delayed" means 5 min or more behind schedule (`DELAYED_SECONDS`). Bus Tracker's
      `dly` flag meant something vaguer. Tune it after watching real data.

## Smaller issues found in phase 4
- [ ] The index build runs inside the service (`MemoryMax=200M`, `CPUQuota=40%`), so its
      ~60 MB peak adds to InkyPi's own usage, and it might coincide with a render. Measure
      on the Pi. If it's tight, run the build in a subprocess or at a quiet hour.
- [ ] Pushing failed from Fedora: there are no GitHub credentials (HTTPS rejected, no SSH
      key on GitHub, `gh` not installed).

## Follow-ups
- [ ] Bus Tracker fallback still uses the v2 base URL; v3 docs are current (2025-04).
      Bump `CTA_BASE_URL` when touching the fallback path.
- [ ] Maybe: show GTFS-RT ServiceAlerts for watched routes on the display.
- [ ] `artifacts/cta_predictions_14791.json` is a sample Bus Tracker response. Reuse it as
      a test fixture in Phase 4 or delete it.

## Resolved
- [x] Route colours: use the GTFS `routes.txt` colours (Ben, 2026-12-06).
