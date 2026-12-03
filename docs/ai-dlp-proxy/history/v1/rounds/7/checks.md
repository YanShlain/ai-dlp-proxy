GATE: PASS
ROUND: 7
SOURCE_SHA: fdb09cdceeb6035bb7afe98220a1e490df876a752a51e66fe0d23aac25b32731
TESTS_SHA: 49a348b0d257370e48f24409e95c2ad2f9a2264def67219336a8cec24f7c3fa7

- [x] test lock
- [x] forbidden patterns
- [x] proxy: uv sync
- [x] proxy: ruff
- [x] proxy: mypy --strict
- [x] proxy: pytest - 169 passed in 19.14s (26 s)
- [x] proxy: smoke boot
- [x] proxy: contract fuzz (5 s)

## Slowest tests
```
3.56s call     tests/test_risks.py::test_risk_fm14_graceful_shutdown_with_requests_in_flight
2.76s call     tests/test_perf.py::test_perf_event_loop_responsive_during_large_scan
2.14s call     tests/builder/test_internal_ctrl_c.py::test_internal_cancelled_run_stops_the_server
2.12s call     tests/test_risks.py::test_risk_fm5_upstream_unreachable_gets_502
1.64s call     tests/test_risks.py::test_risk_fm17_streaming_response_not_buffered
```
