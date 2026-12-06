# CTA Bus Departures — TODO

## Blocked / waiting
- [ ] GTFS-RT TripUpdates URL and key transport (header vs query). Waiting on CTA's
      key email (applied 2026-12). Phase 3 keeps them configurable in `.env` until then.

## Decisions for Ben
- [ ] Single-instance redirect in core `src/blueprints/plugin.py` (commit be2971d)
      changes behaviour for **every** plugin. Keep, upstream, or drop?

- [ ] **Route colours (Phase 2).** GTFS `routes.txt` gives most routes a generic grey
      (`#99999C`), where Bus Tracker had distinct per-route colours. Options: use the GTFS
      colours, keep a static map of Bus Tracker colours, or use one colour for every badge.

## Smaller issues found in phase 1
- [ ] Stop order for routes with branches/variants is by min stop_sequence across shapes,
      which can interleave two branches. It's fine for the main routes checked (22, 36).
      Revisit if a picker list looks odd.
- [ ] No linter in the venv (ruff/pyflakes aren't installed, and the upstream fork has none).

## Follow-ups
- [ ] Bus Tracker fallback still uses the v2 base URL; v3 docs are current (2025-04).
      Bump `CTA_BASE_URL` when touching the fallback path.
- [ ] Maybe: show GTFS-RT ServiceAlerts for watched routes on the display.
- [ ] `artifacts/cta_predictions_14791.json` is a sample Bus Tracker response. Reuse it as
      a test fixture in Phase 4 or delete it.
