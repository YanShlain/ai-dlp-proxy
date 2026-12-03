STATUS: READY

# Tests: Mini AI-Traffic DLP Proxy

83 test functions in `tests/` (more cases via parametrize), all typed for `mypy --strict`.
They need `asyncio_mode = "auto"` in `pyproject.toml` (design.md, layout conventions).

| File | What it holds |
|---|---|
| `tests/helpers.py` | Test PKI (CA plus a `localhost` cert with SAN DNS:localhost, IP:127.0.0.1, IP:::1), `MockUpstream` (HTTP or HTTPS. It records method, target, headers and raw body. Modes: `delay`, `never_answer`, `sse`), `RawConn` raw client (keeps the bytes it got even if the peer resets), envelope and log helpers |
| `tests/conftest.py` | `pki` (session), `upstream_ssl`, `mock_http`, `mock_https`, `proxies` (a `ProxyHarness` that writes the scenario YAML config, runs `load_config`, then starts `ProxyServer` and stops it at teardown) |
| `tests/test_detectors.py`, `test_scan.py`, `test_policy.py` | Pure functions |
| `tests/test_config.py` | CLI `main(argv)` and `load_config` |
| `tests/test_shim.py` | ASGI gate shim (A2) |
| `tests/test_integration.py` | End to end through the proxy to the mock |
| `tests/test_risks.py` | FM-1..FM-18 (except FM-12) |
| `tests/test_perf.py` | FR-7 responsiveness (slow file, about 3 s) |

## Scenario map

| Scenario | Test(s) |
|---|---|
| 1 email example | `test_detectors::test_example_find_emails_returns_type_offsets_and_value` |
| 2 SSN example | `test_detectors::test_example_find_ssns_returns_type_offsets_and_value` |
| 3 plain HTTP redact | `test_integration::test_example_plain_http_redacts_json_body`, `test_scan::test_example_nested_json_values_redacted_with_counts_and_hints` |
| 4 block 403 | `test_integration::test_example_block_returns_403_envelope_and_sends_nothing` |
| 5 log | `test_integration::test_example_log_forwards_unchanged_and_logs_counts` |
| 6 MITM HTTPS | `test_integration::test_example_mitm_https_redacts_for_ai_host`, `test_api_mitm_leaf_certificate_is_issued_by_proxy_ca` (issuer, SAN, EKU, AKI, BasicConstraints, ALPN http/1.1) |
| 7 tunnel untouched | `test_integration::test_example_non_ai_host_is_tunneled_untouched` |
| 8 unchanged JSON byte for byte | `test_integration::test_example_unchanged_json_forwarded_byte_for_byte`, `test_scan::test_example_unchanged_json_is_returned_as_the_same_object` |
| 9 JSON key | `test_integration::test_example_json_key_redacted_through_proxy`, `test_scan::test_example_json_key_is_redacted` |
| 10 chunked request | `test_integration::test_example_chunked_request_forwarded_with_content_length` |
| 11 gzip (and deflate) | `test_integration::test_example_compressed_request_forwarded_decoded` |
| 12 20 parallel | `test_integration::test_example_twenty_parallel_requests_all_succeed` |
| 13 keep-alive | `test_integration::test_example_keep_alive_connection_carries_two_requests` |
| 14 Expect 100-continue | `test_integration::test_example_expect_100_continue` |
| 15 --print-ca-path | `test_config::test_example_print_ca_path_creates_and_prints_the_ca`, `test_api_config_print_ca_path_reuses_existing_ca`, `test_api_config_ca_dir_defaults_to_data_dir` |
| 16 mixed actions | `test_integration::test_example_mixed_actions_redact_ssn_keep_email`, `test_scan::test_example_only_redact_types_are_replaced`, `test_policy::test_example_decide_mixed_actions_redact_beats_log` |
| 17 SSN invalid / valid | `test_detectors::test_edge_ssn_impossible_numbers_not_found`, `test_edge_ssn_valid_numbers_near_the_rules_found` |
| 18 SSN neighbours | `test_detectors::test_edge_ssn_digit_neighbours_not_found`, `test_edge_ssn_non_digit_neighbours_found` |
| 19 non-ASCII digits | `test_detectors::test_edge_ssn_non_ascii_digits_not_found` |
| 20 email boundaries | `test_detectors::test_edge_email_trailing_punctuation_excluded`, `test_edge_email_invalid_forms_not_found`, `test_edge_email_valid_forms_found` |
| 21 email in non-ASCII text | `test_detectors::test_edge_email_offsets_are_str_indices_in_non_ascii_text` |
| 22 body size limit (CL and chunked) | `test_integration::test_edge_body_exactly_at_limit_is_forwarded`, `test_edge_body_one_over_limit_gets_413` |
| 23 empty bodies | `test_integration::test_edge_empty_bodies_forwarded` |
| 24 head size | `test_integration::test_edge_8kb_of_headers_is_forwarded`, `test_risks::test_risk_fm11_oversized_head_gets_431` |
| 25 config errors | `test_config::test_api_config_errors_exit_2_with_one_line` (7 cases), `test_api_config_rejects_malformed_ai_host`, `test_api_config_incomplete_ca_files_are_a_startup_error`, `test_api_config_defaults_and_lower_cased_hosts` |
| 26 JSON escape | `test_scan::test_edge_json_escaped_value_scanned_on_decoded_string` (`application/json`, with charset, `+json`) |
| 27 key collision | `test_scan::test_edge_key_collision_later_key_wins` |
| 28 overlap | `test_scan::test_edge_overlap_earliest_longest_match_wins`, `test_detectors::test_edge_overlapping_ssn_and_email_both_detected` |
| 29 several matches | `test_scan::test_edge_several_matches_keep_offsets_right`, `test_detectors::test_edge_several_emails_sorted_with_right_offsets` |
| 30 invalid UTF-8 | `test_scan::test_edge_invalid_utf8_bytes_outside_matches_preserved` |
| 31 declared JSON not parsing | `test_scan::test_edge_declared_json_that_does_not_parse_is_scanned_as_text` |
| 32 hop-by-hop | `test_integration::test_edge_hop_by_hop_headers_removed` |
| 33 Upgrade 501 | `test_integration::test_edge_upgrade_websocket_gets_501` |
| 34 origin-form 400 | `test_integration::test_edge_origin_form_to_the_proxy_gets_400` |
| Smuggling: TE not exactly chunked | `test_integration::test_api_transfer_encoding_other_than_chunked_gets_400` |
| mask, hints cap, A7 compact JSON, text default | `test_scan::test_example_mask_formats`, `test_edge_hints_capped_at_three_per_type`, `test_edge_redacted_json_keeps_non_ascii_and_is_compact`, `test_edge_missing_content_type_is_scanned_as_text`, `test_example_nothing_to_redact_returns_input_object_but_counts` |
| decide precedence | `test_policy::test_edge_decide_every_action_combination` (9 policies x 4 found sets), `test_example_decide_nothing_found_allows` |
| Gate shim (A2) | `test_shim::test_api_shim_healthz`, `test_api_shim_openapi_lists_only_healthz`, `test_api_shim_unknown_path_is_404_envelope` |

Invariants 35-40 are covered by the tests above: 35 by scenario 4 and FM-9, 36 by FM-2/3/4/16, 37 by FM-1/8/9, 38 by `assert_single_content_length` and FM-15, 39 by scenario 8 and FM-1, and 40 by FM-6.

## Failure modes

| FM | Test |
|---|---|
| FM-1 inspection crash fails open | `test_risks::test_risk_fm1_inspection_crash_fails_open` |
| FM-2 declared CL over limit | `test_risks::test_risk_fm2_declared_length_over_limit_rejected_before_body` |
| FM-3 chunked over limit | `test_risks::test_risk_fm3_chunked_body_grows_past_limit` |
| FM-4 gzip bomb | `test_risks::test_risk_fm4_gzip_bomb_gets_413` |
| FM-5 upstream unreachable | `test_risks::test_risk_fm5_upstream_unreachable_gets_502` |
| FM-6 upstream TLS failure | `test_risks::test_risk_fm6_upstream_tls_failure_gets_502` |
| FM-7 client distrusts proxy CA | `test_risks::test_risk_fm7_client_distrusts_proxy_ca` |
| FM-8 values in logs | `test_risks::test_risk_fm8_no_sensitive_values_in_logs` |
| FM-9 block response leaks | `test_risks::test_risk_fm9_block_response_has_no_values` |
| FM-10 smuggling | `test_risks::test_risk_fm10_conflicting_framing_rejected` |
| FM-11 oversized head | `test_risks::test_risk_fm11_oversized_head_gets_431` |
| FM-12 regex backtracking | `test_detectors::test_risk_fm12_detector_backtracking` |
| FM-13 concurrent leaf cert | `test_risks::test_risk_fm13_concurrent_first_use_of_leaf_cert` |
| FM-14 graceful shutdown | `test_risks::test_risk_fm14_graceful_shutdown_with_requests_in_flight` |
| FM-15 stale Content-Length | `test_risks::test_risk_fm15_content_length_updated_after_redaction` |
| FM-16 unsupported encoding | `test_risks::test_risk_fm16_unsupported_content_encoding_gets_415` |
| FM-17 streaming buffered | `test_risks::test_risk_fm17_streaming_response_not_buffered` |
| FM-18 escaped value bypass | `test_risks::test_risk_fm18_escaped_values_are_detected` |

## Performance

`test_perf::test_perf_event_loop_responsive_during_large_scan`
- Input: a 5 MiB `text/plain` body with one email (`max_body_bytes: 10485760`). `app.scan.inspect_body`
  is monkeypatched to `time.sleep(2)` first for bodies of 1 MiB or more.
- The clients are sync httpx clients in worker threads, so a blocked proxy loop cannot pause the
  timer. They are created once, with one warm-up request. The small request is sent as soon as
  the large scan has started (a `threading.Event`). That is a stronger trigger than a fixed
  0.2 s.
- Budget: the small request's response arrives in under 1.0 s. The large request then gets 200, and
  the mock receives it redacted.

## Notes for the builder

- Plain-HTTP requests are inspected for any host. `ai_hosts` decides only between MITM and
  tunnel for CONNECT (scenario 3 uses `127.0.0.1`, which is not in `ai_hosts`).
- Where the design says the proxy decides before reading the body (a declared Content-Length over
  the limit, a chunk-size sum checked at each chunk header, smuggling heads), the raw tests send
  only the bytes up to that point and wait for the answer. A proxy that reads further would hang
  until the test's 5 s timeout.
- Log lines are read with `caplog` from logger `dlp_proxy`, so records must propagate to the root
  logger. The request log `host` for plain HTTP to `127.0.0.1:<port>` is `"127.0.0.1"`.
- On Windows a refused TCP connect takes about 2 s. FM-5 and FM-14 allow for it.

## Dispute resolution

- Round 1, `build-proxy.md`, `test_risks::test_risk_fm14_graceful_shutdown_with_requests_in_flight`:
  **the test changed, because the builder was right.** design.md FM-14 says to call `stop()` 0.2 s
  after the request starts, with the mock answering after 1 s and a 1 s grace period. The test
  called `stop()` as soon as the mock recorded the request. The mock's 1 s delay and the 1 s grace
  period then ended in the same event-loop tick, so the test failed on a timing race rather than
  on a design rule. Case 1 now waits `asyncio.sleep(0.2)` after the mock records the request and
  only then calls `stop()`, which leaves the in-flight request 0.8 s inside the grace period. The
  assertions did not change: the request gets 200, a new connection is refused, and `stop()`
  returns in under 2 s. Case 2 did not change.
- Round 2, `rounds/1/review.md`, `test_integration::test_api_mitm_leaf_certificate_is_issued_by_proxy_ca`
  and `test_risks::test_risk_fm13_concurrent_first_use_of_leaf_cert`: **the helper changed,
  because the reviewer was right.** design.md says a CONNECT gets exactly
  `HTTP/1.1 200 Connection Established`, and RFC 9110 section 8.6 forbids Content-Length in a 2xx
  answer to CONNECT. `tests/helpers.py` `parse_response` treated such a 200 as close-delimited, so
  the helper forced the proxy to send `Content-Length: 0`. `parse_response` and
  `RawConn.response` now take `connect: bool = False`. With `connect=True`, a 2xx answer ends at
  the blank line. Both tests pass `connect=True` after their raw CONNECT. The MITM leaf test also
  asserts that the CONNECT 200 has no `Content-Length` header, so the builder must remove it from
  `_ESTABLISHED`. No other assertion changed.

## Version 2 (feedback-2.md): `tests/test_content_type.py`

14 new test cases (11 functions, one parametrized twice) for FR-20 and FR-21. No existing locked
test was changed. The escaped `@` is `ESC = bytes([92]) + b"u0040"`.

| Scenario / FM | Test(s) | Red phase on round 7 code |
|---|---|---|
| 41 JSON as text/plain, block 403 | `test_content_type::test_example_json_labelled_text_is_blocked` | red |
| 42 JSON as text/plain, redact to valid JSON | `test_content_type::test_example_json_labelled_text_is_redacted_as_json` | red |
| 43 JSON array, no Content-Type | `test_content_type::test_example_json_array_without_content_type_is_redacted` | red |
| 44 sniff prefix (whitespace, UTF-8 BOM) | `test_content_type::test_edge_sniff_skips_whitespace_and_bom` (2 cases) | red |
| 45 sniffed JSON, no findings, same object | `test_content_type::test_edge_sniffed_json_without_findings_is_the_same_object` | green (guard) |
| 46 comma inside Content-Type parameters | `test_content_type::test_edge_comma_inside_content_type_parameters_is_forwarded` | green (guard) |
| 47 GET with two Content-Type lines | `test_content_type::test_edge_get_with_two_content_types_gets_400` | red |
| 48 looks like JSON, is text (`{not json`, `[1, 2`) | `test_content_type::test_edge_text_that_only_looks_like_json_is_text_scanned` | green (guard) |
| 49 sniffed 100 000-deep JSON raises BadRequest (< 2 s) | `test_content_type::test_edge_sniffed_deep_json_is_rejected_not_text_scanned` | red |
| 50 charset 400 for declared JSON only | `test_content_type::test_edge_charset_rejection_is_for_declared_json_only` | green (guard) |
| FM-19 JSON mislabelled as text (text/plain, octet-stream, none: 403; redact: 200, CL 24) | `test_content_type::test_risk_fm19_json_labelled_text_is_json_scanned` | red |
| FM-20 repeated / comma-joined / duplicate Content-Type (raw sockets, 400 + close, nothing upstream) | `test_content_type::test_risk_fm20_repeated_content_type_rejected` | red |
| FM-21 `{not json` and `[draft]` text stay text-scanned, 200 | `test_content_type::test_risk_fm21_text_starting_with_brace_is_text_scanned` | green (guard) |
| FR-20 | scenarios 41-45, 48-50, FM-19, FM-21 above | |
| FR-21 | scenarios 46, 47, FM-20 above | |

Invariant 51 is covered by 41-44 and FM-19; invariant 52 by 47 and FM-20.

Red phase: `uv run python -B -m pytest tests/test_content_type.py -q -p no:cacheprovider` on the
round 7 code gave 9 failed, 5 passed, the split workplan.md (Task: tests, step 2) expects. The
green ones guard against an over-eager sniff or an over-wide Content-Type check.

Perf: no new `test_perf_*`. Scenario 49 builds its 200 000-byte input outside the timed region and
asserts `inspect_body` raises in under 2.0 s. The FR-7 perf test is unchanged (see Performance).
Every FM-1..FM-21 has exactly one `test_risk_fm<N>_*` across `tests/`.
