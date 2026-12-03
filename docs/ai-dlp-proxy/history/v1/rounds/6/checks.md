GATE: PASS
ROUND: 6
SOURCE_SHA: 1ba101e6e240a62df057499692cd7ebf4615019b7152712b468071cd9f5b529c
TESTS_SHA: 49a348b0d257370e48f24409e95c2ad2f9a2264def67219336a8cec24f7c3fa7

- [x] test lock
- [x] forbidden patterns
- [x] proxy: uv sync
- [x] proxy: ruff
- [x] proxy: mypy --strict (1 s)
- [x] proxy: pytest - 164 passed in 19.38s (23 s)
- [x] proxy: smoke boot
- [x] proxy: contract fuzz (6 s)

## Slowest tests
```
3.53s call     tests/test_risks.py::test_risk_fm14_graceful_shutdown_with_requests_in_flight
2.77s call     tests/test_perf.py::test_perf_event_loop_responsive_during_large_scan
2.13s call     tests/builder/test_internal_ctrl_c.py::test_internal_cancelled_run_stops_the_server
2.10s call     tests/test_risks.py::test_risk_fm5_upstream_unreachable_gets_502
1.62s call     tests/test_risks.py::test_risk_fm17_streaming_response_not_buffered
```
