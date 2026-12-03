GATE: PASS
ROUND: 1
SOURCE_SHA: 2769fb91a222f908afa9e6c967be7f962f3b65aadd3575f6dc3186e1d8c44f56
TESTS_SHA: d419d0569af917e702c2585052b14bafd67e987529670ee8b8348d01f8a29d14

- [x] test lock
- [x] forbidden patterns
- [x] proxy: uv sync
- [x] proxy: ruff
- [x] proxy: mypy --strict
- [x] proxy: pytest - 158 passed in 12.86s (14 s)
- [x] proxy: smoke boot
- [x] proxy: contract fuzz (3 s)

## Slowest tests
```
3.39s call     tests/test_risks.py::test_risk_fm14_graceful_shutdown_with_requests_in_flight
2.34s call     tests/test_perf.py::test_perf_event_loop_responsive_during_large_scan
2.08s call     tests/test_risks.py::test_risk_fm5_upstream_unreachable_gets_502
1.57s call     tests/test_risks.py::test_risk_fm17_streaming_response_not_buffered
0.32s call     tests/test_risks.py::test_risk_fm4_gzip_bomb_gets_413
```
