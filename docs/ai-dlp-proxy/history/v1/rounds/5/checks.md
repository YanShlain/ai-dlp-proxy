GATE: PASS
ROUND: 5
SOURCE_SHA: f246df2e9d86cf50796a931a784a26641369948fef3e847a066c5f55429203bc
TESTS_SHA: 49a348b0d257370e48f24409e95c2ad2f9a2264def67219336a8cec24f7c3fa7

- [x] test lock
- [x] forbidden patterns
- [x] proxy: uv sync
- [x] proxy: ruff
- [x] proxy: mypy --strict
- [x] proxy: pytest - 163 passed in 15.75s (17 s)
- [x] proxy: smoke boot
- [x] proxy: contract fuzz (3 s)

## Slowest tests
```
3.38s call     tests/test_risks.py::test_risk_fm14_graceful_shutdown_with_requests_in_flight
2.43s call     tests/test_perf.py::test_perf_event_loop_responsive_during_large_scan
2.08s call     tests/builder/test_internal_ctrl_c.py::test_internal_cancelled_run_stops_the_server
2.06s call     tests/test_risks.py::test_risk_fm5_upstream_unreachable_gets_502
1.56s call     tests/test_risks.py::test_risk_fm17_streaming_response_not_buffered
```
