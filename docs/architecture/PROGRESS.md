# Architecture entropy progress

Branch: `cursor/architecture-entropy-a8d8`

## Map

Python session time already has one calendar (`scripts/utils/market_calendar.py`)
and a web twin (`web/lib/marketCalendar.ts`), each with a source scan. The
remaining Python copies were name collisions and pass-throughs, not a second
holiday table. Hubs that are real module boundaries, not entropy: `web/lib/types.ts`,
`web/lib/pricesProtocol.ts`, `scripts/db/writer.py`, `scripts/api/auth.py`.
`scripts/api/server.py` and `web/components/WorkspaceSections.tsx` are wide
surfaces; splitting them is recorded as pending, not started.

## Round 1

Deleted the parallel `is_market_open` definitions and `MARKET_HOLIDAYS_2026`.
Regular-session callers use `is_market_open_et`. Streaks TTL uses that
predicate directly instead of `price_cache.is_market_hours`.

Anti-regression: `test_no_parallel_market_open_predicate`.

Evidence: the new check failed on 14 definitions, then
`198 passed` across the calendar, flow, ticker, discover, price-cache,
VCG wiring, and market-hours suites.

## Round 2

Moved the shared Clairic date grammar into `scripts/model_gateway/clairic_rules.py`.
Research still calls the gateway. The native client still calls Cloudflare.
`apply_date` takes the transport as an argument so the research process
cannot inherit the native `fetch_report_date`.

Anti-regression: `test_clairic_date_grammar_has_one_definition`.

Evidence: the check failed while both modules defined the grammar, then
`22 passed` on the grammar and research date tests, `69 passed` on the
model-gateway consumer and specialized suites, `6 passed` on
`cloud/tests/test_model_gateway_package.py`.

## Round 3

Deleted the unused frontier selectors, picker label, and second catalog
store from `scripts/refresh_model_catalog.py`. The app job imports
`load_previous`, `persist_result`, and `_record_cycle_failure` from
`scripts/model_gateway/_catalog_backend.py`. Discovery still goes through
the gateway socket. The app seed now keeps NVIDIA and Cerebras rows, which
the old three-provider filter dropped before carry-forward.

Anti-regression: `test_catalog_frontier_rules_have_one_definition` and
`test_app_previous_seed_keeps_every_catalog_provider`.

Evidence: the definition check failed while both modules defined the four
functions, then `66 passed` on the catalog suites and `6 passed` on
`cloud/tests/test_model_gateway_package.py`.

## Round 4

Moved the knowledge query decision into `scripts/model_gateway/embed_rules.py`:
embedding text, backend choice, dual-write, the v2 coverage cache, and
`resolve_query_vector`. The app module and the native embedding client each
bind their own `embed_query`. HTTP and fastembed stay in the native client.
The app still calls the gateway.

Anti-regression: `test_embed_query_policy_has_one_definition` and
`test_embed_query_policy_markers_have_one_home`.

Evidence: both checks failed while the two modules still defined the policy,
then `95 passed` across the embed-rules, v2, pipeline, ingest-budget, and
write-bounds suites, and `6 passed` on
`cloud/tests/test_model_gateway_package.py`.

## Round 5

`read_json_dict` in `scripts/utils/json_dict.py` is now the miss / corrupt /
non-object rule for the five scanner caches and the off-hours scan gate.
Checksum writes stay on `atomic_save`.

Anti-regression: `test_scanner_cache_reader_is_not_redefined` and
`test_read_json_dict_contract`.

Evidence: the redefinition check failed on the five scanners, then
`164 passed` across the reader, the scan-cache gate, and the five scanner
suites.
## Cboe daily CSV

Branch: `cursor/cboe-csv-a8d8`. Independent of #1675 and the payload-rows PR.

`utils.cboe_csv.parse_daily_prices` is the MM/DD/YYYY walker. Straddle and
VIX term structure pass the value column. COR and VIX correlation pass CLOSE.
The VIX model spread parser stays separate. MSR uses the shared date
and float parse, then drops non-positive closes.

Anti-regression: `test_cboe_daily_csv_loop_has_one_home`.

Evidence: the check failed while `fetch_msr.py` still parsed the date,
then `290 passed` across the CSV reader, straddle, VIX term structure,
COR, VIX correlation, MSR, and credit VIX suites.

## UW payload rows

Branch: `cursor/payload-rows-a8d8`. Independent of #1675.

`rows_from_payload` is the only UW row-list reader. The three scanners
and earnings, catalysts, and informed flow bind that function.

Anti-regression: `test_uw_row_list_has_one_definition` and
`test_rows_from_payload_keeps_dict_rows_only`.

Evidence: the definition check failed on six copies, then `179 passed`
across the row reader, earnings, catalysts, informed flow, and the four
scanner suites.

## Scanner historical vol

Branch: `cursor/scanner-hv-a8d8`. Independent of the other entropy PRs.

Strength and theta call `utils.close_to_close_hv.close_to_close_hv`.
The leap scanner and `utils.realized_vol` stay separate. Their filters differ.

Anti-regression: `test_scanner_hv_formula_has_one_home`.

Evidence: `52 passed` on the HV reader and the strength and theta suites.

## ET calendar day

Branch: `cursor/et-calendar-date-a8d8`. Independent of the other entropy PRs.
It edits the same three jobs as the payload-rows PR, only the date helper.

`market_calendar.et_calendar_date` is the ET calendar day of an instant.
Earnings, catalysts, and informed flow bind it as `_et_today`.

Anti-regression: `test_et_today_helper_is_not_copied`.

Evidence: `89 passed` on the date helper, earnings, catalysts, informed
flow, and the market-open cases that do not import the broker client.
The broker-client cases need `python-dotenv`, which this environment
does not have. CI has it.
