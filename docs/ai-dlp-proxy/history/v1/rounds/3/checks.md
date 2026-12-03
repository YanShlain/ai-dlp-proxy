GATE: PASS
ROUND: 3
SOURCE_SHA: d1b65b0c9298c64af1071fc6881099457291b78863b0b614f6830d17a2eb4e5a
TESTS_SHA: 49a348b0d257370e48f24409e95c2ad2f9a2264def67219336a8cec24f7c3fa7

- [x] test lock
- [x] forbidden patterns
- [x] proxy: uv sync
- [x] proxy: ruff
- [x] proxy: mypy --strict (1 s)
- [x] proxy: pytest - 162 passed in 18.44s (22 s)
- [x] proxy: smoke boot
- [x] proxy: contract fuzz (5 s)

## Slowest tests
```
3.52s call     tests/test_risks.py::test_risk_fm14_graceful_shutdown_with_requests_in_flight
2.73s call     tests/test_perf.py::test_perf_event_loop_responsive_during_large_scan
2.09s call     tests/builder/test_internal_ctrl_c.py::test_internal_cancelled_run_stops_the_server
2.07s call     tests/test_risks.py::test_risk_fm5_upstream_unreachable_gets_502
1.60s call     tests/test_risks.py::test_risk_fm17_streaming_response_not_buffered
```
