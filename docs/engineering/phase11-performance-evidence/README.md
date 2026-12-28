# Phase 11 synthetic performance evidence

All artifacts are synthetic isolated measurements (temporary in-process Viewer
fixture, synthetic controller/gateway, headless Chromium); no production
service/database/config, serial port, gateway or device was accessed.

- `phase11-baseline-old-ui.json` — old two-panel UI baseline before the Phase
  11 frontend merge (`tools/bench_phase10_performance.py --browser`).
- `phase11-unified.json` — unified Control workspace and new controller/proxy
  endpoints (`tools/bench_phase11_performance.py --browser`).
- `backend-controller.json` — real loopback controller API timings for
  `/v1/control`, preview/apply profile actions against in-memory fixtures.

Measurements are host- and fixture-specific and are not production claims.
