GATE: PASS
ROUND: 2
SOURCE_SHA: b4a6ecea1be273ed6a098ac559f5d18c08325830cdb3ef5e845756048896624e
TESTS_SHA: 49a348b0d257370e48f24409e95c2ad2f9a2264def67219336a8cec24f7c3fa7

- [x] test lock
- [x] forbidden patterns
- [x] proxy: uv sync
- [x] proxy: ruff
- [x] proxy: mypy --strict
- [x] proxy: pytest - 160 passed in 14.74s (16 s)
- [x] proxy: smoke boot
- [x] proxy: contract fuzz (3 s)

## Slowest tests
```
3.40s call     tests/test_risks.py::test_risk_fm14_graceful_shutdown_with_requests_in_flight
2.35s call     tests/test_perf.py::test_perf_event_loop_responsive_during_large_scan
2.08s call     tests/builder/test_internal_ctrl_c.py::test_internal_cancelled_run_stops_the_server
2.07s call     tests/test_risks.py::test_risk_fm5_upstream_unreachable_gets_502
1.59s call     tests/test_risks.py::test_risk_fm17_streaming_response_not_buffered
```
