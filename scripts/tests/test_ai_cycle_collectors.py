"""Regression fixtures for source identity, exact counts and fail-closed schemas."""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ai_cycle.collect import SOURCE_HISTORY_STARTS, environment, source_windows, windows
from scripts.ai_cycle.collectors import (
    SourceError,
    Transport,
    archive_raw,
    collect_gpu_history,
    collect_source,
    parse_aa,
    parse_disclosures,
    parse_eia,
    parse_gpu,
    parse_noaa,
    parse_openrouter,
    parse_ramp_curated,
    parse_sec,
    parse_vercel,
    public_url,
)

HASH = "a" * 64
FETCHED = "2026-09-07T12:00:00+00:00"


def test_archive_raw_repairs_corrupt_content_addressed_file(tmp_path):
    raw = b'{"rows": ["complete"]}'
    digest = hashlib.sha256(raw).hexdigest()
    path = tmp_path / f"{digest}.json"
    path.write_bytes(raw[:8])

    assert archive_raw(tmp_path, raw) == digest
    assert path.read_bytes() == raw


def test_archive_raw_never_publishes_partial_file_when_replace_interrupts(tmp_path, monkeypatch):
    raw = b'{"rows": ["complete"]}'
    digest = hashlib.sha256(raw).hexdigest()

    def interrupted_replace(source, destination):
        raise OSError("interrupted before replacement")

    monkeypatch.setattr(os, "replace", interrupted_replace)
    with pytest.raises(OSError, match="interrupted"):
        archive_raw(tmp_path, raw)

    assert not (tmp_path / f"{digest}.json").exists()
    assert list(tmp_path.glob("*.tmp")) == []


def test_archive_raw_leaves_valid_content_addressed_file_untouched(tmp_path, monkeypatch):
    raw = b'{"rows": ["complete"]}'
    digest = hashlib.sha256(raw).hexdigest()
    path = tmp_path / f"{digest}.json"
    path.write_bytes(raw)

    monkeypatch.setattr(os, "replace", lambda *_: pytest.fail("valid artifact was replaced"))
    assert archive_raw(tmp_path, raw) == digest
    assert path.read_bytes() == raw


def test_openrouter_exact_int_and_unknown_paid_other():
    rows = parse_openrouter(
        {
            "data": [
                {"date": "2026-09-06", "model_permaslug": "other", "total_tokens": "9007199254740993"},
                {"date": "2026-09-07", "model_permaslug": "x", "total_tokens": "22"},
            ]
        },
        HASH,
        FETCHED,
        "2026-09-01",
        "2026-09-07",
    )
    assert len(rows) == 1
    assert rows[0]["value"] == 9007199254740993
    assert rows[0]["metadata"]["paid_classification"] == "unknown"
    assert rows[0]["published_at"] is None


@pytest.mark.parametrize("value", ["1.5", "-1", True, "NaN"])
def test_openrouter_rejects_invalid_tokens(value):
    with pytest.raises(SourceError):
        parse_openrouter(
            {"data": [{"date": "2026-09-06", "model_permaslug": "x", "total_tokens": value}]},
            HASH,
            FETCHED,
            "2026-09-01",
            "2026-09-06",
        )


def test_vercel_shares_must_reconcile():
    payload = {
        "dataset": "models",
        "modality": "text",
        "rows": [{"date": "2026-09-06", "metric": "tokens", "name": "Other", "share_percent": 90}],
    }
    with pytest.raises(SourceError):
        parse_vercel(payload, HASH, FETCHED, "2026-09-06", "2026-09-06")
    payload["rows"][0]["share_percent"] = 100
    row = parse_vercel(payload, HASH, FETCHED, "2026-09-06", "2026-09-06")[0]
    assert row["unit"] == "%"
    assert "not market volume" in row["metadata"]["definition"]


def test_gpu_missing_bundle_is_ineligible_not_assumed_single_gpu():
    row = parse_gpu(
        {
            "date": "2026-09-06",
            "offers": [
                {
                    "provider": "lambda",
                    "gpu": "h100-sxm",
                    "vram_gb": 80,
                    "kind": "on-demand",
                    "usd_hr": 3.99,
                    "source_url": "https://lambda.ai/pricing",
                }
            ],
        },
        HASH,
        FETCHED,
    )[0]
    assert row["metadata"]["gpu_count"] is None
    assert row["metadata"]["cohort_eligible"] is False


def test_gpu_history_uses_dated_snapshots_and_deduplicates_latest():
    payload = {
        "date": "2026-07-05",
        "offers": [
            {
                "provider": "lambda",
                "gpu": "h100-sxm",
                "vram_gb": 80,
                "kind": "on-demand",
                "region": "us",
                "gpu_count": 8,
                "interconnect": "NVLink",
                "tenancy": "dedicated",
                "term": "on-demand",
                "usd_hr": 3.99,
                "source_url": "https://lambda.ai/pricing",
            }
        ],
    }

    class FakeTransport:
        def fetch(self, url):
            if "contents/data" in url:
                return (
                    [{"name": "2026-07-05.json", "download_url": "https://raw.example/2026-07-05.json"}],
                    HASH,
                    FETCHED,
                )
            return payload, HASH, FETCHED

    rows = collect_gpu_history(FakeTransport(), "2026-07-05", "2026-07-05")
    assert len(rows) == 1
    assert rows[0]["period_end"] == "2026-07-05"


def test_aa_collection_follows_paginated_free_catalog_after_data_endpoint_410(tmp_path):
    """The 2026-11-06 frontier refresh and ai-cycle oneshots both died on
    HTTP 410 from the retired data catalog. The basket member on page 2
    must be collected from the free language-model list."""
    free = "https://artificialanalysis.ai/api/v2/language/models/free"
    calls = []

    class RecordingTransport:
        archive = tmp_path

        def fetch(self, url, params=None, headers=None, body=None):
            calls.append((url, params, headers))
            if "/api/v2/data/" in url:
                raise SourceError("Publisher returned HTTP 410")
            page = (params or {}).get("page")
            if page == 1:
                payload = {
                    "pagination": {"page": 1, "has_more": True, "page_size": 200, "total_pages": 2},
                    "data": [
                        {
                            "id": "stable-cheap-id",
                            "slug": "cheap",
                            "name": "Cheap frontier",
                            "model_creator": {"id": "creator-id"},
                            "pricing": {"price_1m_input_tokens": 1, "price_1m_output_tokens": 2},
                        }
                    ],
                }
            else:
                payload = {
                    "pagination": {"page": 2, "has_more": False, "page_size": 200, "total_pages": 2},
                    "data": [
                        {
                            "id": "stable-expensive-id",
                            "slug": "expensive",
                            "name": "Expensive frontier",
                            "model_creator": {"id": "creator-id"},
                            "pricing": {"price_1m_input_tokens": 3, "price_1m_output_tokens": 4},
                        }
                    ],
                }
            return payload, HASH, FETCHED

    rows = collect_source(
        "artificial-analysis",
        RecordingTransport(),
        "2026-11-06",
        "2026-11-06",
        env={"ARTIFICIAL_ANALYSIS_API_KEY": "secret"},
        basket=["cheap", "expensive"],
    )

    assert [call[0] for call in calls] == [free, free]
    assert [call[1] for call in calls] == [{"page": 1}, {"page": 2}]
    assert [call[2]["x-api-key"] for call in calls] == ["secret", "secret"]
    assert [row["series_id"] for row in rows] == ["stable-cheap-id", "stable-expensive-id"]


def test_aa_missing_expensive_member_suppresses_entire_basket():
    payload = {
        "data": [
            {
                "id": "stable-cheap-id",
                "slug": "cheap",
                "name": "Cheap frontier",
                "model_creator": {"id": "creator-id"},
                "pricing": {"price_1m_input_tokens": 1, "price_1m_output_tokens": 2},
            }
        ]
    }
    with pytest.raises(SourceError):
        parse_aa(payload, HASH, FETCHED, ["cheap", "expensive"])
    row = parse_aa(payload, HASH, FETCHED, ["cheap"])[0]
    assert row["value"] == 3
    assert row["series_id"] == "stable-cheap-id"
    assert row["metadata"]["required_members"] == ["stable-cheap-id"]
    assert row["metadata"]["model_slug"] == "cheap"
    assert row["methodology_version"] == "aa-frontier-id-v1"


def test_aa_slug_rename_preserves_series_and_cohort_identity():
    def payload(slug):
        return {
            "data": [
                {
                    "id": "stable-model-id",
                    "slug": slug,
                    "name": "Frontier model",
                    "model_creator": {"id": "creator-id"},
                    "pricing": {"price_1m_input_tokens": 2, "price_1m_output_tokens": 8},
                }
            ]
        }

    before = parse_aa(payload("old-slug"), HASH, FETCHED, ["old-slug"])[0]
    after = parse_aa(payload("new-slug"), HASH, FETCHED, ["new-slug"])[0]

    assert before["series_id"] == after["series_id"] == "stable-model-id"
    assert before["cohort_version"] == after["cohort_version"]


def test_sec_keeps_ytd_period_and_reviewed_tag_mapping():
    payload = {
        "facts": {
            "us-gaap": {
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            {
                                "start": "2026-01-01",
                                "end": "2026-06-30",
                                "val": 100,
                                "filed": "2026-08-01",
                                "form": "10-Q",
                                "accn": "123",
                                "fy": 2026,
                            }
                        ]
                    }
                }
            }
        }
    }
    row = parse_sec(payload, HASH, FETCHED, "MSFT", "2026-01-01", "2026-09-06")[0]
    assert row["period_start"] == "2026-01-01"
    assert row["metadata"]["duration"] == "ytd"
    assert row["metadata"]["verified_statement"] is True
    assert "not individually audited" in row["metadata"]["statement_check"]
    assert row["published_at"] == "2026-08-01T23:59:59Z"


def test_sec_maps_full_hardware_basket_and_ifrs_annual_facts():
    payload = {
        "facts": {
            "ifrs-full": {
                "Inventories": {
                    "label": "Inventories",
                    "units": {
                        "USD": [
                            {
                                "end": "2025-12-31",
                                "val": 42,
                                "filed": "2026-04-10",
                                "form": "20-F",
                                "accn": "456",
                                "fy": 2025,
                            }
                        ]
                    },
                }
            }
        }
    }
    row = parse_sec(payload, HASH, FETCHED, "TSM", "2009-01-01", "2026-09-06")[0]
    assert row["indicator_id"] == "H2"
    assert row["metadata"]["taxonomy"] == "ifrs-full"
    assert row["cohort_version"] == "sec-ifrs-full-v1"


def test_eia_dom_and_unit_fail_closed():
    payload = {
        "response": {
            "total": 1,
            "data": [
                {
                    "period": "2026-09-06T04",
                    "parent": "PJM",
                    "subba": "DOM",
                    "value": 123,
                    "value-units": "megawatthours",
                }
            ],
        }
    }
    row = parse_eia(payload, HASH, FETCHED)[0]
    assert row["unit"] == "MWh/hour"
    assert row["period_start"] == "2026-09-06"
    assert row["period_end"] == "2026-09-06"
    assert row["methodology_version"] == "eia-daily-hour-ending-v3"
    assert "hour" in row["metadata"]["timestamp_convention"]
    payload["response"]["data"][0]["subba"] = "AEP"
    with pytest.raises(SourceError):
        parse_eia(payload, HASH, FETCHED)


def test_noaa_skips_incomplete_station_days_without_losing_complete_rows():
    rows = parse_noaa(
        [
            {"STATION": "USW00093738", "DATE": "2026-09-06", "TMAX": "30", "TMIN": "-10"},
            {"STATION": "USW00013743", "DATE": "2026-09-06", "TMAX": "", "TMIN": "19"},
        ],
        HASH,
        FETCHED,
        "2026-09-06",
        "2026-09-06",
    )
    assert len(rows) == 1
    assert rows[0]["value"] == 10
    assert rows[0]["metadata"]["tmin_c"] == -10


def test_disclosure_cannot_import_unverified_memo_values():
    with pytest.raises(SourceError):
        parse_disclosures({"observations": [{"verified": False}]}, HASH, FETCHED)


def test_ramp_curated_parses_spend_and_adoption_series():
    payload = {
        "source_url": "https://ramp.com/data/ai-index",
        "methodology_version": "ramp-spend-intensity-v2-jun2026",
        "cohort_version": "ramp-us-business-panel-70k-v2",
        "published_at": "2026-09-07T00:00:00Z",
        "methodology_notes": ["Paid transactions only; free tools excluded."],
        "spend_per_employee": [
            {
                "date_month": "2026-08-01",
                "median_pepm": 12.5,
                "top_10_percent_median_pepm": 675.6,
                "top_1_percent_median_pepm": 7205.13,
            }
        ],
        "adoption_overall": [{"date_month": "2026-08-01", "adoption_rate_pct": 56.13, "mom_change_pp": 0.42}],
    }
    rows = parse_ramp_curated(payload, HASH, FETCHED)
    assert len(rows) == 4
    top1 = next(row for row in rows if row["series_id"] == "spend.top_1_percent_median_pepm")
    assert top1["value"] == pytest.approx(7205.13)
    assert top1["unit"] == "USD/employee-month"
    assert top1["period_start"] == "2026-08-01"
    assert top1["period_end"] == "2026-08-31"
    assert "Undercounts free AI tools" in top1["metadata"]["measurement_limits"][0]
    adoption = next(row for row in rows if row["series_id"] == "adoption.overall_rate_pct")
    assert adoption["value"] == pytest.approx(56.13)


def test_ramp_curated_rejects_digest_mismatch():
    payload = {
        "source_url": "https://ramp.com/data/ai-index",
        "methodology_version": "ramp-spend-intensity-v2-jun2026",
        "cohort_version": "ramp-us-business-panel-70k-v2",
        "raw_hash": "b" * 64,
        "spend_per_employee": [{"date_month": "2026-08-01", "median_pepm": 12.5}],
        "adoption_overall": [{"date_month": "2026-08-01", "adoption_rate_pct": 56.13}],
    }
    with pytest.raises(SourceError, match="raw_hash"):
        parse_ramp_curated(payload, HASH, FETCHED)


RAMP_TOKEN_PAYLOAD = {
    "source_url": "https://ramp.com/data/ai-index",
    "methodology_version": "ramp-spend-intensity-v2-jun2026",
    "cohort_version": "ramp-us-business-panel-70k-v2",
    "spend_per_employee": [],
    "adoption_overall": [],
    "token_prices": [
        {"usage_date": "2026-09-01", "token_type": "all_tokens", "model_maker": "anthropic",
         "token_cost_usd_7d": 3_000_000.0, "token_count_7d": 4_000_000_000_000},
        {"usage_date": "2026-09-01", "token_type": "uncached_input", "model_maker": "anthropic",
         "token_cost_usd_7d": 1_000_000.0, "token_count_7d": 500_000_000_000},
        {"usage_date": "2026-09-01", "token_type": "output", "model_maker": "openai",
         "token_cost_usd_7d": 2_500_000.0, "token_count_7d": 250_000_000_000},
    ],
    "token_volumes": [
        {"period_grain": "weekly", "period_start": "2026-08-24", "period_end": "2026-08-30",
         "metric_key": "token_volume", "dimension_type": "model", "series_key": "model-a",
         "model_maker": "anthropic", "metric_value": 700},
        {"period_grain": "weekly", "period_start": "2026-08-24", "period_end": "2026-08-30",
         "metric_key": "token_volume", "dimension_type": "model", "series_key": "model-b",
         "model_maker": "anthropic", "metric_value": 300},
        {"period_grain": "weekly", "period_start": "2026-08-24", "period_end": "2026-08-30",
         "metric_key": "token_volume", "dimension_type": "model", "series_key": "model-c",
         "model_maker": "openai", "metric_value": 1000},
        {"period_grain": "weekly", "period_start": "2026-08-24", "period_end": "2026-08-30",
         "metric_key": "token_spend", "dimension_type": "model", "series_key": "model-c",
         "model_maker": "openai", "metric_value": 12.5},
    ],
}


def _ramp_token_rows(payload=RAMP_TOKEN_PAYLOAD):
    rows = parse_ramp_curated(payload, HASH, FETCHED)
    return {row["series_id"]: row for row in rows}


def test_ramp_token_price_is_cost_per_million_tokens_by_type_and_maker():
    rows = _ramp_token_rows()
    blended = rows["tokens.price.blended.anthropic"]
    assert blended["indicator_id"] == "D7"
    assert blended["unit"] == "USD/Mtok"
    assert blended["value"] == pytest.approx(0.75)
    assert (blended["period_start"], blended["period_end"]) == ("2026-08-26", "2026-09-01")
    assert rows["tokens.price.input.anthropic"]["value"] == pytest.approx(2.0)
    assert rows["tokens.price.output.openai"]["value"] == pytest.approx(10.0)


def test_ramp_token_volume_and_spend_sum_models_by_maker_and_in_total():
    rows = _ramp_token_rows()
    assert rows["tokens.volume.anthropic"]["value"] == 1000
    assert rows["tokens.volume.openai"]["value"] == 1000
    assert rows["tokens.volume.all"]["value"] == 2000
    assert rows["tokens.volume.all"]["unit"] == "tokens/week"
    assert rows["tokens.spend.openai"]["value"] == pytest.approx(12.5)
    assert rows["tokens.spend.all"]["unit"] == "USD/week"
    assert "tokens.spend.anthropic" not in rows
    assert rows["tokens.volume.all"]["period_end"] == "2026-08-30"


def test_ramp_token_rows_reject_duplicate_and_unknown_shapes():
    duplicate = {**RAMP_TOKEN_PAYLOAD, "token_prices": RAMP_TOKEN_PAYLOAD["token_prices"][:1] * 2}
    with pytest.raises(SourceError, match="Duplicate Ramp token price"):
        parse_ramp_curated(duplicate, HASH, FETCHED)
    unknown = [{**RAMP_TOKEN_PAYLOAD["token_prices"][0], "token_type": "cached_input"}]
    with pytest.raises(SourceError, match="Ramp token type"):
        parse_ramp_curated({**RAMP_TOKEN_PAYLOAD, "token_prices": unknown}, HASH, FETCHED)
    zero_count = [{**RAMP_TOKEN_PAYLOAD["token_prices"][0], "token_count_7d": 0}]
    with pytest.raises(SourceError, match="Ramp token count"):
        parse_ramp_curated({**RAMP_TOKEN_PAYLOAD, "token_prices": zero_count}, HASH, FETCHED)


def test_ramp_token_rows_skip_periods_not_complete_before_fetch():
    today = FETCHED[:10]
    prices = [{**RAMP_TOKEN_PAYLOAD["token_prices"][0], "usage_date": today}]
    volumes = [{**RAMP_TOKEN_PAYLOAD["token_volumes"][0], "period_end": today}]
    adoption = [{"date_month": "2026-08-01", "adoption_rate_pct": 56.13}]
    payload = {**RAMP_TOKEN_PAYLOAD, "adoption_overall": adoption, "token_prices": prices, "token_volumes": volumes}
    rows = parse_ramp_curated(payload, HASH, FETCHED)
    assert {row["indicator_id"] for row in rows} == {"D5"}


def test_live_ramp_html_bounds_token_history_to_recent_window():
    from scripts.ai_cycle.collectors import parse_ramp_html

    old = {**RAMP_TOKEN_PAYLOAD["token_prices"][0], "usage_date": "2025-03-01"}
    props = {
        "adoptionOverall": [{"date_month": "2023-01-01", "adoption_rate_pct": 7.46}],
        "spendPerEmployee": [{"date_month": "2023-09-01", "median_pepm": 2.5,
                               "top_10_percent_median_pepm": 70.04, "top_1_percent_median_pepm": 874.89}],
        "tokenPrices": [old, *RAMP_TOKEN_PAYLOAD["token_prices"]],
        "tokenVolumes": RAMP_TOKEN_PAYLOAD["token_volumes"],
    }
    html = "<script>self.__next_f.push(" + json.dumps([1, "1:" + json.dumps(props)]) + ")</script>"
    rows = parse_ramp_html(html, HASH, "2026-09-07T12:00:00+00:00")
    token_rows = [row for row in rows if row["indicator_id"] == "D7"]
    assert {row["period_end"] for row in token_rows if row["series_id"].startswith("tokens.price")} == {"2026-09-01"}
    assert any(row["series_id"] == "tokens.volume.all" for row in token_rows)
    assert len([row for row in rows if row["indicator_id"] == "D5"]) == 4


def _ramp_html_with_old_token_history():
    old_price = {**RAMP_TOKEN_PAYLOAD["token_prices"][0], "usage_date": "2025-03-01"}
    old_volume = {**RAMP_TOKEN_PAYLOAD["token_volumes"][0], "period_start": "2025-02-24", "period_end": "2025-03-02"}
    props = {
        "adoptionOverall": [{"date_month": "2023-01-01", "adoption_rate_pct": 7.46}],
        "spendPerEmployee": [{"date_month": "2023-09-01", "median_pepm": 2.5,
                               "top_10_percent_median_pepm": 70.04, "top_1_percent_median_pepm": 874.89}],
        "tokenPrices": [old_price, *RAMP_TOKEN_PAYLOAD["token_prices"]],
        "tokenVolumes": [old_volume, *RAMP_TOKEN_PAYLOAD["token_volumes"]],
    }
    return "<script>self.__next_f.push(" + json.dumps([1, "1:" + json.dumps(props)]) + ")</script>"


def test_live_ramp_html_full_history_keeps_every_published_token_period():
    from scripts.ai_cycle.collectors import parse_ramp_html

    rows = parse_ramp_html(_ramp_html_with_old_token_history(), HASH, "2026-09-07T12:00:00+00:00", full_history=True)
    token_rows = [row for row in rows if row["indicator_id"] == "D7"]
    assert {"2025-03-01", "2026-09-01"} <= {row["period_end"] for row in token_rows if "price" in row["series_id"]}
    assert {"2025-03-02", "2026-08-30"} <= {row["period_end"] for row in token_rows if "volume" in row["series_id"]}


def test_ramp_backfill_window_spans_published_history_and_reaches_the_parser(tmp_path, monkeypatch):
    from scripts.ai_cycle import collect

    assert SOURCE_HISTORY_STARTS["ramp"] == "2025-01-01"
    assert source_windows("ramp", "2009-01-01", "2026-10-01", backfill=True) == [("2025-01-01", "2026-10-01")]
    seen = []

    def fake_collect_source(source, transport, start, end, **kwargs):
        seen.append((source, kwargs.get("full_history")))
        return []

    monkeypatch.setattr(collect, "collect_source", fake_collect_source)
    common = ["--sources", "ramp", "--end", "2026-10-01", "--archive", str(tmp_path / "raw")]
    collect.main([*common, "--start", "2025-01-01", "--backfill"])
    collect.main([*common, "--start", "2026-09-25"])
    assert seen == [("ramp", True), ("ramp", False)]


def test_ramp_token_series_form_their_own_snapshot_panel(tmp_path):
    from scripts.ai_cycle.snapshot import build_snapshot
    from scripts.ai_cycle.store import ObservationStore

    store = ObservationStore(tmp_path / "ramp-tokens.sqlite")
    store.initialize()
    store.append_observations(parse_ramp_curated(RAMP_TOKEN_PAYLOAD, HASH, FETCHED))
    snapshot = build_snapshot(store, "2026-09-08T00:00:00Z")
    panel = next(item for item in snapshot["indicators"] if item["id"] == "D7")
    assert panel["pane"] == "demand"
    assert panel["status"] == "available"
    ids = {metric["id"] for metric in panel["metrics"]}
    assert {"tokens.price.blended.anthropic", "tokens.volume.all", "tokens.spend.all"} <= ids
    assert panel["source_ids"] == ["ramp"]


def test_ramp_token_panel_leads_with_prices_then_totals_before_minor_makers(tmp_path):
    from scripts.ai_cycle.snapshot import build_snapshot, compact_snapshot
    from scripts.ai_cycle.store import ObservationStore

    prices = [
        {"usage_date": "2026-09-01", "token_type": kind, "model_maker": maker,
         "token_cost_usd_7d": 1000.0, "token_count_7d": 1_000_000_000}
        for kind in ("all_tokens", "uncached_input", "output") for maker in ("anthropic", "openai")
    ]
    makers = ("alibaba", "amazon", "anthropic", "cursor", "deepseek", "google", "meta", "openai", "xai")
    volumes = [
        {"period_grain": "weekly", "period_start": "2026-08-24", "period_end": "2026-08-30", "metric_key": key,
         "dimension_type": "model", "series_key": f"{maker}-model", "model_maker": maker, "metric_value": 10.0}
        for key in ("token_volume", "token_spend") for maker in makers
    ]
    store = ObservationStore(tmp_path / "ramp-order.sqlite")
    store.initialize()
    store.append_observations(
        parse_ramp_curated({**RAMP_TOKEN_PAYLOAD, "token_prices": prices, "token_volumes": volumes}, HASH, FETCHED)
    )
    panel = next(i for i in compact_snapshot(build_snapshot(store, "2026-09-08T00:00:00Z"))["indicators"] if i["id"] == "D7")
    ids = [metric["id"] for metric in panel["metrics"]]
    assert ids[:2] == ["tokens.price.blended.anthropic", "tokens.price.blended.openai"]
    assert set(ids[:6]) == {f"tokens.price.{k}.{m}" for k in ("blended", "input", "output") for m in ("anthropic", "openai")}
    assert ids[6:8] == ["tokens.volume.all", "tokens.spend.all"]
    charted = {point["series_id"].split(":")[0] for point in panel["history"]}
    assert {"tokens.volume.all", "tokens.spend.all"} <= charted


def test_ramp_token_series_carry_their_own_cadence(tmp_path):
    """D7 prices are daily and volume/spend weekly; the Ramp source stays monthly for D5."""
    from scripts.ai_cycle.snapshot import build_snapshot, compact_snapshot
    from scripts.ai_cycle.store import ObservationStore

    store = ObservationStore(tmp_path / "ramp-cadence.sqlite")
    store.initialize()
    store.append_observations(parse_ramp_curated(RAMP_TOKEN_PAYLOAD, HASH, FETCHED))
    snapshot = compact_snapshot(build_snapshot(store, "2026-09-08T00:00:00Z"))
    panel = next(item for item in snapshot["indicators"] if item["id"] == "D7")
    metrics = {metric["id"]: metric for metric in panel["metrics"]}
    assert metrics["tokens.price.blended.anthropic"]["cadence"] == "daily"
    assert metrics["tokens.volume.all"]["cadence"] == "weekly"
    assert metrics["tokens.spend.all"]["cadence"] == "weekly"
    coverage = {item["series_id"].split(":")[0]: item for item in panel["history_coverage"]}
    assert coverage["tokens.price.blended.anthropic"]["cadence"] == "daily"
    assert coverage["tokens.volume.all"]["cadence"] == "weekly"
    assert coverage["tokens.spend.all"]["cadence"] == "weekly"
    assert next(item for item in snapshot["sources"] if item["id"] == "ramp")["cadence"] == "monthly"


def test_ramp_spend_series_keep_source_cadence_and_monthly_staleness(tmp_path):
    from scripts.ai_cycle.snapshot import build_snapshot, compact_snapshot
    from scripts.ai_cycle.store import ObservationStore

    store = ObservationStore(tmp_path / "ramp-d5.sqlite")
    store.initialize()
    payload = {
        **RAMP_TOKEN_PAYLOAD,
        "spend_per_employee": [{"date_month": "2026-08-01", "median_pepm": 12.5}],
        "token_prices": [],
        "token_volumes": [],
    }
    store.append_observations(parse_ramp_curated(payload, HASH, FETCHED))

    def d5(as_of):
        return next(i for i in compact_snapshot(build_snapshot(store, as_of))["indicators"] if i["id"] == "D5")

    fresh = d5("2026-09-08T00:00:00Z")
    assert fresh["status"] == "available"
    assert all("cadence" not in metric for metric in fresh["metrics"])
    assert all("cadence" not in item for item in fresh["history_coverage"])
    # 62-day monthly window: Aug 31 + 61 days is fresh, + 63 days is stale.
    assert d5("2026-10-31T00:00:00Z")["status"] == "available"
    assert d5("2026-11-02T00:00:00Z")["status"] == "stale"


def test_ramp_bundled_fixture_loads_into_snapshot(tmp_path):
    from scripts.ai_cycle.collect import main
    from scripts.ai_cycle.snapshot import build_snapshot
    from scripts.ai_cycle.store import ObservationStore

    db = tmp_path / "ramp.sqlite"
    assert (
        main(
            [
                "--record",
                "--database",
                str(db),
                "--sources",
                "ramp",
                "--import-ramp",
                str(Path(__file__).resolve().parents[1] / "ai_cycle" / "fixtures" / "ramp_ai_index_curated.json"),
                "--end",
                "2026-08-31",
                "--archive",
                str(tmp_path / "raw"),
            ]
        )
        == 0
    )
    # Collection stamps rows with the wall clock, so a fixed as_of hides them once that date passes.
    snapshot = build_snapshot(ObservationStore(db))
    panel = next(item for item in snapshot["indicators"] if item["id"] == "D5")
    assert panel["pane"] == "demand"
    assert panel["status"] == "stale"
    assert any(metric["id"] == "spend.top_1_percent_median_pepm" for metric in panel["metrics"])
    assert len(panel["history"]) >= 32


FIXTURE_HTML = Path(__file__).resolve().parents[1] / "ai_cycle" / "fixtures" / "opendesi_arena.html"


def test_opendesi_fixture_parses_overall_and_task_families():
    from scripts.ai_cycle.collectors import parse_opendesi

    html = FIXTURE_HTML.read_text()
    rows = parse_opendesi(html, HASH, FETCHED, published="2026-09-10T15:19:31Z")
    by_id = {row["series_id"]: row for row in rows}
    flash = by_id["overall.deepseek-v4-1-flash.avg_score"]
    assert flash["indicator_id"] == "D6"
    assert flash["source_id"] == "open-design-arena"
    assert flash["value"] == pytest.approx(81.2)
    assert flash["unit"] == "score"
    assert flash["metadata"]["model"] == "DeepSeek V4.1 Flash"
    assert flash["metadata"]["task_family"] == "overall"
    assert flash["metadata"]["asof"] == "2026-09-10T15:19:31Z"
    assert flash["metadata"]["lane"] == "llm-model-quality"
    assert "not GPU scarcity" in flash["metadata"]["definition"]
    assert by_id["overall.deepseek-v4-1-flash.usd_per_artifact"]["value"] == pytest.approx(0.023)
    assert by_id["overall.deepseek-v4-1-flash.avg_minutes"]["value"] == pytest.approx(5.3)
    assert by_id["overall.gpt-6-astra.avg_score"]["value"] == pytest.approx(82.7)
    assert by_id["web.gpt-5-6-sol.avg_score"]["value"] == pytest.approx(83.1)
    assert by_id["web.gpt-5-6-sol.usd_per_artifact"]["value"] == pytest.approx(0.53749)
    assert by_id["desktop.deepseek-v4-flash.avg_score"]["value"] == pytest.approx(90.3)
    families = {row["metadata"]["task_family"] for row in rows}
    assert families == {"overall", "web", "mobile", "desktop", "dashboard", "landing"}
    assert not any(row["series_id"].endswith(".avg_minutes") and row["metadata"]["task_family"] != "overall" for row in rows)
    assert {row["indicator_id"] for row in rows} == {"D6"}
    assert all(row["lineage_group"] == "open-design-arena" for row in rows)


def test_opendesi_broken_html_is_unavailable_not_invented():
    from scripts.ai_cycle.collectors import parse_opendesi

    with pytest.raises(SourceError, match="HTML structure"):
        parse_opendesi("<html><body>leaderboard unavailable</body></html>", HASH, FETCHED)


def test_opendesi_explicit_dated_import_loads_into_demand_snapshot(tmp_path, monkeypatch):
    from scripts.ai_cycle.collect import main
    from scripts.ai_cycle.snapshot import build_snapshot
    from scripts.ai_cycle.store import ObservationStore

    monkeypatch.setattr("scripts.ai_cycle.collect.now_iso", lambda: "2026-09-10T15:30:00Z")
    db = tmp_path / "opendesi.sqlite"
    assert (
        main(
            [
                "--record",
                "--database",
                str(db),
                "--sources",
                "open-design-arena",
                "--end",
                "2026-09-09",
                "--archive",
                str(tmp_path / "raw"),
                "--import-opendesi",
                str(FIXTURE_HTML),
                "--opendesi-captured-at",
                "2026-09-01T12:00:00Z",
            ]
        )
        == 0
    )
    stored = ObservationStore(db).read_observations()
    assert stored
    assert all(row["period_end"].startswith("2026-09-01") for row in stored)
    assert all(row["fetched_at"].startswith("2026-09-10T15:30:00") for row in stored)
    assert all(row["published_at"] is None for row in stored)
    assert all(row["metadata"]["asof"] == "2026-09-01T12:00:00+00:00" for row in stored)
    assert all(row["metadata"]["capture_mode"] == "offline-import" for row in stored)
    snapshot = build_snapshot(ObservationStore(db), "2026-09-10T16:00:00Z")
    panel = next(item for item in snapshot["indicators"] if item["id"] == "D6")
    assert panel["pane"] == "demand"
    assert panel["status"] == "stale"
    assert panel["title"] == "OpenDesign Arena model quality"
    assert "never GPU scarcity" in panel["methodology"]
    assert panel["source_ids"] == ["open-design-arena"]
    assert any(metric["id"] == "overall.deepseek-v4-1-flash.avg_score" for metric in panel["metrics"])
    source = next(item for item in snapshot["sources"] if item["id"] == "open-design-arena")
    assert source["status"] == "available"
    assert source["lineage_group"] == "open-design-arena"


def test_opendesi_live_collect_uses_html_transport(tmp_path):
    from scripts.ai_cycle.collectors import Transport, collect_source

    html = FIXTURE_HTML.read_bytes()

    class Response:
        status_code = 200
        headers = {"Last-Modified": "Thu, 10 Sep 2026 15:19:31 GMT", "Content-Type": "text/html"}

        def iter_content(self, _size):
            yield html

        def close(self):
            pass

    class Session:
        def request(self, method, url, **kwargs):
            assert method == "GET"
            assert url == "https://open-design.ai/llm-arena-for-design/"
            assert "Mozilla" not in (kwargs.get("headers") or {}).get("User-Agent", "")
            return Response()

    rows = collect_source(
        "open-design-arena", Transport(tmp_path, session=Session()), "2026-09-01", "2026-09-09", env={}
    )
    assert any(row["series_id"] == "overall.gpt-6-astra.avg_score" and row["value"] == pytest.approx(82.7) for row in rows)
    assert (tmp_path / f"{hashlib.sha256(html).hexdigest()}.json").read_bytes() == html


def test_public_url_removes_secrets_and_rejects_userinfo():
    assert public_url("https://api.eia.gov/path?api_key=secret#secret") == "https://api.eia.gov/path"
    with pytest.raises(SourceError):
        public_url("https://secret@example.com/path")


def test_windows_bound_and_no_overlap():
    assert list(windows("2026-01-01", "2026-02-01")) == [("2026-01-01", "2026-01-28"), ("2026-01-29", "2026-02-01")]


def test_backfill_windows_clamp_to_authoritative_source_floors():
    assert SOURCE_HISTORY_STARTS["openrouter"] == "2025-01-01"
    assert SOURCE_HISTORY_STARTS["vercel"] == "2025-10-01"
    assert SOURCE_HISTORY_STARTS["eia"] == "2019-01-01"
    assert list(source_windows("vercel", "2009-01-01", "2026-01-01", backfill=True))[0] == (
        "2025-10-01",
        "2025-12-29",
    )
    assert list(source_windows("openrouter", "2009-01-01", "2025-01-09", backfill=True)) == [
        ("2025-01-01", "2025-01-07"),
        ("2025-01-08", "2025-01-09"),
    ]
    assert list(source_windows("artificial-analysis", "2009-01-01", "2026-01-01", backfill=True)) == []


def test_environment_loads_only_provider_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("EIA_API_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_text("EIA_API_KEY=selected\nPUSHOVER_TOKEN=never\n")
    env = environment(path)
    assert env["EIA_API_KEY"] == "selected"
    assert "PUSHOVER_TOKEN" not in env


def test_environment_prefers_profile_credential_store(tmp_path, monkeypatch):
    from scripts.secret_store import SecretStore

    monkeypatch.setenv("RADON_SECRET_STORE_PATH", str(tmp_path / "secrets.db"))
    monkeypatch.setenv("RADON_SECRET_STORE_KEY_FILE", str(tmp_path / "secret.key"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "stale-env-key")
    store = SecretStore()
    store.set_secrets(
        {
            "OPENROUTER_API_KEY": "profile-key",
            "RADON_AI_CYCLE_AA_BASKET": "openai/gpt-a,anthropic/model-b",
        },
        actor="test",
    )

    env = environment()

    assert env["OPENROUTER_API_KEY"] == "profile-key"
    assert env["RADON_AI_CYCLE_AA_BASKET"] == "openai/gpt-a,anthropic/model-b"


def test_environment_resolves_secret_store_from_package_invocation(tmp_path):
    repo = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from scripts.ai_cycle.collect import environment; environment()",
        ],
        cwd=repo,
        env={
            **os.environ,
            "PYTHONPATH": str(repo),
            "RADON_SECRET_STORE_PATH": str(tmp_path / "secrets.db"),
            "RADON_SECRET_STORE_KEY_FILE": str(tmp_path / "secret.key"),
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_transport_hashes_raw_and_sanitizes_errors(tmp_path):
    class Response:
        status_code = 200

        def iter_content(self, size):
            yield b'{"rows": []}'

        def close(self):
            pass

    class Session:
        def request(self, *args, **kwargs):
            return Response()

    t = Transport(tmp_path, session=Session(), max_requests=1)
    _, digest, _ = t.fetch("https://example.com")
    assert (tmp_path / (digest + ".json")).read_bytes() == b'{"rows": []}'
    with pytest.raises(SourceError, match="budget"):
        t.fetch("https://example.com")


def test_sec_preserves_negative_operating_cash_flow():
    payload = {
        "facts": {
            "us-gaap": {
                "NetCashProvidedByUsedInOperatingActivities": {
                    "units": {
                        "USD": [
                            {
                                "start": "2026-01-01",
                                "end": "2026-06-30",
                                "val": -100.5,
                                "filed": "2026-08-01",
                                "form": "10-Q",
                                "accn": "123",
                            }
                        ]
                    }
                }
            }
        }
    }
    assert parse_sec(payload, HASH, FETCHED, "MSFT", "2026-01-01", "2026-09-06")[0]["value"] == -100.5


def test_apps_same_host_and_daily_window():
    from scripts.ai_cycle.collectors import parse_apps

    rows = parse_apps(
        {
            "data": [
                {"app_id": 1, "app_name": "A", "rank": 1, "total_tokens": "90", "total_requests": 10},
                {"app_id": 2, "app_name": "B", "rank": 2, "total_tokens": "10", "total_requests": 2},
            ],
            "meta": {"as_of": FETCHED},
        },
        HASH,
        FETCHED,
        "2026-09-06",
    )
    assert {row["series_id"] for row in rows} == {
        "returned_requests",
        "tokens_per_request",
        "top10_token_concentration",
    }
    assert rows[0]["lineage_group"] == "openrouter"
    assert next(row for row in rows if row["series_id"] == "returned_requests")["value"] == 12
    assert next(row for row in rows if row["series_id"] == "tokens_per_request")["value"] == pytest.approx(100 / 12)
    assert all(row["metadata"]["truncated"] is True for row in rows)


def test_eia_compacts_hourly_observations_into_daily_average_and_peak():
    payload = {
        "response": {
            "total": 3,
            "data": [
                {
                    "period": "2026-09-02T01",
                    "parent": "PJM",
                    "subba": "DOM",
                    "value": 100,
                    "value-units": "megawatthours",
                },
                {
                    "period": "2026-09-02T02",
                    "parent": "PJM",
                    "subba": "DOM",
                    "value": 120,
                    "value-units": "megawatthours",
                },
                {
                    "period": "2026-09-02T03",
                    "parent": "PJM",
                    "subba": "DOM",
                    "value": 80,
                    "value-units": "megawatthours",
                },
            ],
        }
    }
    rows = parse_eia(payload, HASH, FETCHED)
    assert [(row["series_id"], row["value"]) for row in rows] == [
        ("PJM.DOM.daily-average-load", pytest.approx(100)),
        ("PJM.DOM.daily-peak-load", 120),
    ]
    assert rows[0]["metadata"]["source_observations"] == 3
    assert rows[0]["methodology_version"] == "eia-daily-hour-ending-v3"


def test_noaa_fixed_dom_weather_cohort_is_daily_and_requires_temperature_coverage():
    payload = [
        {"STATION": "USW00093738", "NAME": "Dulles", "DATE": "2025-09-01", "TMAX": "27.2", "TMIN": "10.0"},
        {"STATION": "USW00013743", "NAME": "Washington National", "DATE": "2025-09-01", "TMAX": "28.0", "TMIN": "12.0"},
    ]
    rows = parse_noaa(payload, HASH, FETCHED)
    assert len(rows) == 2
    assert rows[0]["source_id"] == "noaa"
    assert rows[0]["unit"] == "degC"
    assert rows[0]["value"] == pytest.approx(18.6)
    assert rows[0]["cohort_version"] == "pjm-dom-weather-control-v1"
    with pytest.raises(SourceError, match="temperature"):
        parse_noaa([{"STATION": "USW00093738", "DATE": "2025-09-01"}], HASH, FETCHED)


def test_vast_alternative_machine_offers_are_deduplicated():
    from scripts.ai_cycle.collectors import parse_vast

    offers = [
        {
            "id": i,
            "machine_id": 10,
            "verification": "verified",
            "geolocation": "Virginia, US",
            "is_bid": False,
            "rentable": True,
            "rented": False,
            "reliability": 0.999,
            "gpu_name": "H100_SXM",
            "num_gpus": 2,
            "dph_total": 8,
        }
        for i in (1, 2)
    ]
    rows = parse_vast({"offers": offers}, HASH, FETCHED)
    assert [r["value"] for r in rows] == [2, 1, 2, 4]


def test_verify_never_writes_service_health(monkeypatch):
    from scripts.ai_cycle import collect

    monkeypatch.setattr(collect, "_main", lambda flags: 0)
    import scripts.db.hrana_http as db

    monkeypatch.setattr(db, "write_service_health_http", lambda *a, **k: pytest.fail("No production write allowed"))
    assert collect.main(["--verify"]) == 0
    assert collect.main(["--record", "--database", "/tmp/isolated.db"]) == 0


def test_production_heartbeat_on_failure(monkeypatch):
    from scripts.ai_cycle import collect

    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)
    monkeypatch.setattr(collect, "_main", lambda flags: 1)
    calls = []
    import scripts.db.hrana_http as db

    monkeypatch.setattr(db, "write_service_health_http", lambda *a, **k: calls.append((a, k)))
    assert collect.main(["--record"]) == 1
    assert calls[0][0] == ("ai-cycle", "error")
    assert calls[0][1]["timeout"] == 8


def test_production_health_write_timeout_does_not_mask_collection_failure(monkeypatch):
    """Telemetry must not replace the collection exception (trin pattern).

    2026-09-17 07:22Z: archive import timed out, then _write_health also
    timed out and became the oneshot's raised error via 'During handling'.
    """
    from scripts.ai_cycle import collect
    from scripts.db.hrana_http import HranaHttpError

    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)

    def boom(_flags):
        raise RuntimeError("archive import failed")

    monkeypatch.setattr(collect, "_main", boom)
    import scripts.db.hrana_http as db

    def health_boom(*_a, **_k):
        raise HranaHttpError("TimeoutError: The read operation timed out")

    monkeypatch.setattr(db, "write_service_health_http", health_boom)
    with pytest.raises(RuntimeError, match="archive import failed"):
        collect.main(["--record"])


def test_production_backfill_uses_separate_health_identity(monkeypatch):
    from scripts.ai_cycle import collect

    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)
    monkeypatch.setattr(collect, "_main", lambda flags: 0)
    calls = []
    import scripts.db.hrana_http as db

    monkeypatch.setattr(db, "write_service_health_http", lambda *a, **k: calls.append((a, k)))
    assert collect.main(["--record", "--backfill", "--start", "2009-01-01"]) == 0
    assert calls[0][0] == ("ai-cycle-backfill", "ok")


@pytest.mark.parametrize(
    "source",
    ["openrouter", "artificial-analysis", "eia", "vast", "sec", "portkey", "lambda", "issuer-disclosures"],
)
def test_missing_entitlements_never_calls_provider(source, tmp_path):
    from scripts.ai_cycle.collectors import collect_source

    transport = Transport(tmp_path)
    with pytest.raises(SourceError):
        collect_source(source, transport, "2026-09-01", "2026-09-06", env={})
    assert transport.requests == 0


def test_cli_record_checkpoint_and_cache_only_store(tmp_path, monkeypatch, capsys):
    from scripts.ai_cycle import collect
    from scripts.ai_cycle.store import ObservationStore

    calls = []

    def collector(source, transport, start, end, **kwargs):
        calls.append((source, start, end))
        return parse_openrouter(
            {"data": [{"date": end, "model_permaslug": "other", "total_tokens": "42"}]}, HASH, FETCHED, start, end
        )

    monkeypatch.setattr(collect, "collect_source", collector)
    db = tmp_path / "local.db"
    checkpoint = tmp_path / "checkpoint.json"
    archive = tmp_path / "raw"
    archive.mkdir()
    raw = b'{"data":[{"date":"2026-09-06","model_permaslug":"other","total_tokens":"42"}]}'
    (archive / f"{hashlib.sha256(raw).hexdigest()}.json").write_bytes(raw)
    args = [
        "--record",
        "--database",
        str(db),
        "--sources",
        "openrouter",
        "--start",
        "2026-09-01",
        "--end",
        "2026-09-06",
        "--checkpoint",
        str(checkpoint),
        "--archive",
        str(archive),
    ]
    assert collect.main(args) == 0
    stored = ObservationStore(db)
    assert len(stored.read_observations()) == 1
    snapshot = stored.read_api_snapshot()
    assert snapshot["version"] == 1
    assert snapshot["indicators"][0]["metrics"] or any(source["status"] == "available" for source in snapshot["sources"])
    assert stored._query("SELECT COUNT(*) FROM ai_cycle_raw")[0][0] >= 1
    assert json.loads(capsys.readouterr().out)["observations"] == 1
    assert collect.main(args) == 0
    assert len(calls) == 1


def test_cli_checkpoints_successful_empty_windows(tmp_path, monkeypatch, capsys):
    from scripts.ai_cycle import collect

    calls = []
    monkeypatch.setattr(collect, "collect_source", lambda *args, **kwargs: calls.append(args) or [])
    checkpoint = tmp_path / "checkpoint.json"
    args = [
        "--record",
        "--database",
        str(tmp_path / "local.db"),
        "--sources",
        "openrouter",
        "--start",
        "2026-09-01",
        "--end",
        "2026-09-06",
        "--checkpoint",
        str(checkpoint),
    ]
    assert collect.main(args) == 0
    assert json.loads(checkpoint.read_text()) == ["openrouter:2026-09-01:2026-09-06"]
    capsys.readouterr()
    assert collect.main(args) == 0
    assert len(calls) == 1


def test_cli_stops_cleanly_when_run_budget_is_exhausted(tmp_path, monkeypatch, capsys):
    from scripts.ai_cycle import collect

    calls = []

    def exhausted(source, *args, **kwargs):
        calls.append(source)
        raise SourceError("Per-run time budget exhausted")

    monkeypatch.setattr(collect, "collect_source", exhausted)
    assert (
        collect.main(
            [
                "--record",
                "--database",
                str(tmp_path / "local.db"),
                "--sources",
                "openrouter,eia",
                "--backfill",
                "--start",
                "2025-01-01",
                "--end",
                "2025-02-01",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert calls == ["openrouter"]
    assert report["sources"] == [
        {
            "source_id": "openrouter",
            "status": "unavailable",
            "reason": "Per-run time budget exhausted",
            "checked_at": report["sources"][0]["checked_at"],
            "start": "2025-01-01",
            "end": "2025-01-07",
        }
    ]


def test_cli_transport_error_sanitized_and_failure_exit(tmp_path, monkeypatch, capsys):
    from scripts.ai_cycle import collect

    def fail(*args, **kwargs):
        raise SourceError("Publisher transport failed")

    monkeypatch.setattr(collect, "collect_source", fail)
    assert (
        collect.main(
            [
                "--verify",
                "--sources",
                "vercel",
                "--start",
                "2026-09-01",
                "--end",
                "2026-09-06",
                "--archive",
                str(tmp_path),
            ]
        )
        == 1
    )
    result = json.loads(capsys.readouterr().out)
    assert result["sources"][0]["status"] == "error"


def test_cli_schema_exception_hides_provider_detail(tmp_path, monkeypatch, capsys):
    from scripts.ai_cycle import collect

    def fail(*args, **kwargs):
        raise KeyError("api_key=private")

    monkeypatch.setattr(collect, "collect_source", fail)
    assert collect.main(["--verify", "--sources", "vercel", "--end", "2026-09-06", "--archive", str(tmp_path)]) == 1
    assert "private" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra",
    [
        ["--max-requests", "401"],
        ["--backfill"],
        ["--sources", "unknown"],
        ["--start", "2026-09-07"],
        ["--start", "2020-01-01"],
    ],
)
def test_cli_rejects_unbounded_or_invalid_windows(extra):
    from scripts.ai_cycle.collect import main

    with pytest.raises(SystemExit):
        main(["--verify", "--end", "2026-09-06", *extra])


def _freeze_collect_today(monkeypatch, today):
    """Pin ``--end``'s default (yesterday) and the completed-date check."""
    from datetime import datetime, timezone

    from scripts.ai_cycle import collect

    year, month, day = (int(part) for part in today.split("-"))

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(year, month, day, 5, 32, 3, tzinfo=timezone.utc)

    monkeypatch.setattr(collect, "datetime", FrozenDateTime)


@pytest.mark.parametrize("today", ["2027-01-02", "2028-01-02"])
def test_scheduled_backfill_accepts_the_sec_floor_after_the_twenty_year_day_count(
    tmp_path, monkeypatch, capsys, today
):
    """2027-01-02 radon-ai-cycle-backfill: the unit always names --start
    2006-12-31 and omits --end, so end is yesterday. On 2027-01-02 that span
    is 7306 days. The 7305-day cap exited 2 before any publisher ran.

    A later today is the same command. Raising the day cap by one, or by a
    year, still rejects that later span. A start that is not the SEC floor
    keeps the original cap (see the companion test).
    """
    from datetime import date, timedelta

    from scripts.ai_cycle.collect import SOURCE_HISTORY_STARTS, main

    yesterday = date.fromisoformat(today) - timedelta(days=1)
    floor = date.fromisoformat(SOURCE_HISTORY_STARTS["sec"])
    assert (yesterday - floor).days > 7305
    _freeze_collect_today(monkeypatch, today)
    monkeypatch.delenv("RADON_SECRET_STORE_PATH", raising=False)
    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)
    calls = []

    def collect_source(*args, **kwargs):
        calls.append(kwargs.get("start") or args[2])
        return []

    monkeypatch.setattr("scripts.ai_cycle.collect.collect_source", collect_source)
    code = main(
        [
            "--record",
            "--backfill",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "vercel,gpu-rental,sec,eia,noaa,openrouter",
            "--start",
            SOURCE_HISTORY_STARTS["sec"],
            "--checkpoint",
            str(tmp_path / "backfill-checkpoint.json"),
            "--archive",
            str(tmp_path / "raw"),
            "--max-requests",
            "400",
        ]
    )
    captured = capsys.readouterr()
    assert "Backfill is bounded to twenty years per invocation" not in captured.err
    assert calls, "scheduled backfill exited before a publisher ran"
    assert code == 0


def test_backfill_before_the_sec_floor_still_rejects_a_span_over_twenty_years(monkeypatch, capsys):
    """The floor exemption is not a deleted cap. One day before the SEC floor,
    the original 7305-day bound still exits 2.
    """
    from datetime import date, timedelta

    from scripts.ai_cycle.collect import SOURCE_HISTORY_STARTS, main

    floor = date.fromisoformat(SOURCE_HISTORY_STARTS["sec"])
    end = floor + timedelta(days=7306)
    assert (end - (floor - timedelta(days=1))).days > 7305
    _freeze_collect_today(monkeypatch, (end + timedelta(days=1)).isoformat())
    with pytest.raises(SystemExit) as caught:
        main(
            [
                "--verify",
                "--backfill",
                "--sources",
                "sec",
                "--start",
                (floor - timedelta(days=1)).isoformat(),
                "--end",
                end.isoformat(),
            ]
        )
    assert caught.value.code == 2
    assert "Backfill is bounded to twenty years per invocation" in capsys.readouterr().err


def test_transport_http_rejection_never_archives_body(tmp_path):
    class Response:
        status_code = 401

        def close(self):
            pass

    class Session:
        def request(self, *a, **kw):
            return Response()

    with pytest.raises(SourceError, match="HTTP 401"):
        Transport(tmp_path, session=Session()).fetch("https://example.com")
    assert not list(tmp_path.iterdir())


def _eia_hour_body():
    # One completed hour. parse_eia drops hours that end after fetched_at.
    return {
        "response": {
            "total": 1,
            "data": [
                {
                    "period": "2026-10-14T12",
                    "parent": "PJM",
                    "subba": "DOM",
                    "value": 100,
                    "value-units": "megawatthours",
                }
            ],
        }
    }


def _install_eia_session(monkeypatch, *, timeouts):
    """First `timeouts` GETs stall the way requests does on a 25s read timeout."""
    import requests
    from scripts.ai_cycle import collectors

    body = json.dumps(_eia_hour_body()).encode()

    class Response:
        status_code = 200
        headers = {}

        def iter_content(self, _size):
            yield body

        def close(self):
            pass

    class Session:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kwargs):
            self.calls.append(url)
            if len(self.calls) <= timeouts:
                raise requests.Timeout("The read operation timed out")
            return Response()

    holder = {}

    def factory():
        holder["session"] = Session()
        return holder["session"]

    monkeypatch.setattr(collectors.requests, "Session", factory)
    return holder


def test_eia_read_timeout_retries_once_and_the_daily_record_exits_zero(tmp_path, monkeypatch, capsys):
    """2026-10-15 radon-ai-cycle: EIA read stalled once, sibling sources had
    already validated, and the oneshot exited 1 after the snapshot write."""
    from scripts.ai_cycle.collect import main

    holder = _install_eia_session(monkeypatch, timeouts=1)
    monkeypatch.setenv("EIA_API_KEY", "test")
    code = main(
        [
            "--record",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "eia",
            "--start",
            "2026-10-14",
            "--end",
            "2026-10-14",
            "--archive",
            str(tmp_path / "raw"),
        ]
    )
    assert code == 0
    assert len(holder["session"].calls) == 2
    assert all("api.eia.gov" in url for url in holder["session"].calls)
    report = json.loads(capsys.readouterr().out)
    assert report["observations"] == 2
    assert report["sources"][0]["status"] == "available"
    assert list((tmp_path / "raw").iterdir())


def test_locked_observation_insert_does_not_skip_later_publishers(tmp_path, monkeypatch, capsys):
    """2026-10-17 07:20Z radon-ai-cycle: OpenRouter was archived, the Turso
    insert never committed, and vercel onward never ran. HranaHttpError is
    outside the source handler, so one locked batch aborts the oneshot
    before source status and before the API snapshot.
    """
    from scripts.ai_cycle.collect import main
    from scripts.ai_cycle.store import ObservationStore
    from scripts.db.hrana_http import HranaHttpError

    monkeypatch.delenv("RADON_SECRET_STORE_PATH", raising=False)
    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)
    collected = []
    appended = []

    def fake_collect(source, *_args, **_kwargs):
        collected.append(source)
        return [{"source_id": source}]

    def append(self, rows):
        source = rows[0]["source_id"]
        appended.append(source)
        if source == "openrouter":
            raise HranaHttpError("SQLITE_BUSY: database is locked")
        return len(rows)

    monkeypatch.setattr("scripts.ai_cycle.collect.collect_source", fake_collect)
    monkeypatch.setattr(ObservationStore, "append_observations", append)
    code = main(
        [
            "--record",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "openrouter,vercel",
            "--start",
            "2026-10-14",
            "--end",
            "2026-10-14",
            "--archive",
            str(tmp_path / "raw"),
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert collected == ["openrouter", "vercel"]
    assert appended == ["openrouter", "vercel"]
    assert code == 1
    by_source = {item["source_id"]: item for item in report["sources"]}
    assert by_source["openrouter"]["status"] == "error"
    assert by_source["openrouter"]["reason"] == "Observation persistence failed"
    assert "SQLITE_BUSY" not in report["sources"][0]["reason"]
    assert by_source["vercel"]["status"] == "available"
    snapshot = ObservationStore(tmp_path / "cycle.sqlite").read_api_snapshot()
    assert snapshot is not None
    assert snapshot["generated_at"]


def test_eia_read_timeout_still_fails_the_oneshot_when_the_retry_stalls(tmp_path, monkeypatch, capsys):
    from scripts.ai_cycle.collect import main

    holder = _install_eia_session(monkeypatch, timeouts=2)
    monkeypatch.setenv("EIA_API_KEY", "test")
    code = main(
        [
            "--record",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "eia",
            "--start",
            "2026-10-14",
            "--end",
            "2026-10-14",
            "--archive",
            str(tmp_path / "raw"),
        ]
    )
    assert code == 1
    assert len(holder["session"].calls) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["observations"] == 0
    assert report["sources"][0]["status"] == "error"
    assert report["sources"][0]["reason"] == "Publisher transport failed"
    assert not (tmp_path / "raw").exists() or not list((tmp_path / "raw").iterdir())


def _eia_request_span_days(params):
    """Inclusive days implied by the EIA start/end query, which uses an exclusive end hour."""
    from datetime import date

    start = date.fromisoformat(str(params["start"])[:10])
    end_exclusive = date.fromisoformat(str(params["end"])[:10])
    return (end_exclusive - start).days


def test_backfill_eia_trailing_window_does_not_time_out_the_oneshot(tmp_path, monkeypatch, capsys):
    """2026-12-30 radon-ai-cycle-backfill: the trailing 90-day EIA window was
    2026-11-20 through 2026-12-29. Both 25s attempts timed out, the status
    was Publisher transport failed, and the oneshot exited 1. A completed
    week already uses most of that budget, so a span longer than seven days
    cannot finish. Prior 90-day checkpoint keys must stay covered.
    """
    from datetime import date

    from scripts.ai_cycle.collect import main

    # The daily record already completes a seven-day window inside the attempt
    # budget. Longer hourly GETs are the page: time them out on every attempt.
    attempt_budget_days = 7
    prior = list(windows("2019-01-01", "2026-12-29", 90))
    assert prior[-1] == ("2026-11-20", "2026-12-29")
    covered = [f"eia:{start}:{end}" for start, end in prior[:-1]]
    checkpoint = tmp_path / "backfill-checkpoint.json"
    checkpoint.write_text(json.dumps(covered))
    expected = list(windows(prior[-1][0], prior[-1][1], attempt_budget_days))

    import requests
    from scripts.ai_cycle import collectors

    body = json.dumps(_eia_hour_body()).encode()

    class Response:
        status_code = 200
        headers = {}

        def iter_content(self, _size):
            yield body

        def close(self):
            pass

    class Session:
        def __init__(self):
            self.spans = []

        def request(self, method, url, **kwargs):
            span = _eia_request_span_days(kwargs.get("params") or {})
            self.spans.append(span)
            if span > attempt_budget_days:
                raise requests.Timeout("The read operation timed out")
            return Response()

    holder = {}

    def factory():
        holder["session"] = Session()
        return holder["session"]

    monkeypatch.setattr(collectors.requests, "Session", factory)
    monkeypatch.delenv("RADON_SECRET_STORE_PATH", raising=False)
    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)
    monkeypatch.setenv("EIA_API_KEY", "test")
    code = main(
        [
            "--record",
            "--backfill",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "eia",
            "--start",
            "2006-12-31",
            "--end",
            "2026-12-29",
            "--checkpoint",
            str(checkpoint),
            "--archive",
            str(tmp_path / "raw"),
            "--max-requests",
            "400",
        ]
    )
    spans = holder["session"].spans
    assert spans, "EIA backfill issued no GET"
    assert max(spans) <= attempt_budget_days
    from datetime import timedelta

    expected_spans = [
        (date.fromisoformat(end) + timedelta(days=1) - date.fromisoformat(start)).days
        for start, end in expected
    ]
    assert spans == expected_spans
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["observations"] > 0
    assert {item["status"] for item in report["sources"]} == {"available"}
    assert all(item["reason"] != "Publisher transport failed" for item in report["sources"])
    saved = set(json.loads(checkpoint.read_text()))
    assert set(covered) <= saved
    assert {f"eia:{start}:{end}" for start, end in expected} <= saved


def test_eia_backfill_keeps_a_checkpointed_hole_and_does_not_resize_noaa():
    """A later committed window must not hide an earlier EIA miss. NOAA stays
    on its 90-day windows; only EIA uses the seven-day attempt budget.
    """
    covered = ["eia:2019-01-01:2026-08-21", "eia:2026-11-20:2026-12-29", "not-a-key"]
    got = source_windows("eia", "2006-12-31", "2026-12-29", backfill=True, completed=covered)
    assert got == list(windows("2026-08-22", "2026-11-19", 7))
    assert source_windows("noaa", "2018-07-01", "2026-12-29", backfill=True, completed=covered) == list(
        windows("2018-07-01", "2026-12-29", 90)
    )


def test_backfill_eia_seven_day_window_still_fails_when_both_attempts_stall(tmp_path, monkeypatch, capsys):
    """Splitting the trailing window must not turn a real publisher stall into exit 0."""
    from scripts.ai_cycle.collect import main

    prior = list(windows("2019-01-01", "2026-12-29", 90))
    covered = [f"eia:{start}:{end}" for start, end in prior[:-1]]
    covered.append("eia:2026-11-20:2026-12-22")
    checkpoint = tmp_path / "backfill-checkpoint.json"
    checkpoint.write_text(json.dumps(covered))
    before = checkpoint.read_text()
    holder = _install_eia_session(monkeypatch, timeouts=2)
    monkeypatch.delenv("RADON_SECRET_STORE_PATH", raising=False)
    monkeypatch.delenv("RADON_AI_CYCLE_DB_PATH", raising=False)
    monkeypatch.setenv("EIA_API_KEY", "test")
    code = main(
        [
            "--record",
            "--backfill",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "eia",
            "--start",
            "2006-12-31",
            "--end",
            "2026-12-29",
            "--checkpoint",
            str(checkpoint),
            "--archive",
            str(tmp_path / "raw"),
            "--max-requests",
            "400",
        ]
    )
    assert code == 1
    assert len(holder["session"].calls) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["sources"][0]["status"] == "error"
    assert report["sources"][0]["reason"] == "Publisher transport failed"
    assert report["sources"][0]["start"] == "2026-12-23"
    assert report["sources"][0]["end"] == "2026-12-29"
    assert checkpoint.read_text() == before


def test_publisher_http_error_is_not_retried(tmp_path):
    """401/404 stay one-shot. A GET 500 is the OpenRouter retry case."""

    class Response:
        status_code = 404

        def close(self):
            pass

    class Session:
        def __init__(self):
            self.calls = 0

        def request(self, *a, **kw):
            self.calls += 1
            return Response()

    session = Session()
    with pytest.raises(SourceError, match="HTTP 404"):
        Transport(tmp_path, session=session).fetch("https://api.eia.gov/v2/example")
    assert session.calls == 1
    assert not list(tmp_path.iterdir())


def _openrouter_record_bodies():
    rankings = json.dumps(
        {
            "data": [{"date": "2026-12-01", "model_permaslug": "demo-model", "total_tokens": "10"}],
            "meta": {"as_of": "2026-12-02T00:00:00Z"},
        }
    ).encode()
    apps = json.dumps(
        {
            "data": [{"rank": 1, "app_id": "demo-app", "total_tokens": "10", "total_requests": "2"}],
            "meta": {"as_of": "2026-12-02T00:00:00Z"},
        }
    ).encode()
    return rankings, apps


def _install_openrouter_status_session(monkeypatch, tmp_path, *, rankings_statuses):
    """First rankings-daily responses use rankings_statuses; later bodies are valid."""
    from scripts.ai_cycle import collectors
    from scripts.ai_cycle.collectors import Transport

    rankings, apps = _openrouter_record_bodies()

    class Response:
        def __init__(self, status_code, body=b""):
            self.status_code = status_code
            self.headers = {}
            self._body = body

        def iter_content(self, _size):
            if self._body:
                yield self._body

        def close(self):
            pass

    class Session:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kwargs):
            assert method == "GET"
            self.calls.append(url)
            if "rankings-daily" in url:
                index = sum("rankings-daily" in item for item in self.calls) - 1
                status = rankings_statuses[min(index, len(rankings_statuses) - 1)]
                if status != 200:
                    return Response(status)
                return Response(200, rankings)
            if "app-rankings" in url:
                return Response(200, apps)
            raise AssertionError(url)

    holder = {}

    def factory():
        holder["session"] = Session()
        return holder["session"]

    real_init = Transport.__init__

    def init(self, archive, *args, **kwargs):
        kwargs.setdefault("budget_path", tmp_path / "quota.json")
        real_init(self, archive, *args, **kwargs)

    monkeypatch.setattr(collectors.requests, "Session", factory)
    monkeypatch.setattr(collectors.time, "sleep", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(Transport, "__init__", init)
    return holder


def _record_openrouter_day(tmp_path, monkeypatch):
    from scripts.ai_cycle.collect import main

    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    return main(
        [
            "--record",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "openrouter",
            "--start",
            "2026-12-01",
            "--end",
            "2026-12-01",
            "--archive",
            str(tmp_path / "raw"),
        ]
    )


def test_openrouter_http_500_retries_once_and_the_daily_record_exits_zero(tmp_path, monkeypatch, capsys):
    """2026-12-02 radon-ai-cycle: the first rankings-daily GET returned HTTP 500
    in the same second the container started. Sibling publishers validated,
    the snapshot was written, and the oneshot exited 1 because a GET 5xx is
    not retried.
    """
    holder = _install_openrouter_status_session(monkeypatch, tmp_path, rankings_statuses=(500, 200))
    code = _record_openrouter_day(tmp_path, monkeypatch)
    rankings = [url for url in holder["session"].calls if "rankings-daily" in url]
    assert len(rankings) == 2
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["sources"][0]["status"] == "available"
    assert report["sources"][0]["reason"] != "Publisher returned HTTP 500"
    assert report["observations"] == 4
    assert list((tmp_path / "raw").iterdir())


def test_openrouter_http_500_still_fails_the_oneshot_when_the_retry_is_500(tmp_path, monkeypatch, capsys):
    holder = _install_openrouter_status_session(monkeypatch, tmp_path, rankings_statuses=(500, 500))
    code = _record_openrouter_day(tmp_path, monkeypatch)
    rankings = [url for url in holder["session"].calls if "rankings-daily" in url]
    assert len(rankings) == 2
    assert all("app-rankings" not in url for url in holder["session"].calls)
    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["observations"] == 0
    assert report["sources"][0]["status"] == "error"
    assert report["sources"][0]["reason"] == "Publisher returned HTTP 500"


def test_blackholed_noaa_address_walk_does_not_consume_the_daily_deadline(tmp_path, monkeypatch):
    """2026-11-04 07:17Z radon-ai-cycle: www.ncei.noaa.gov resolved to 12
    stream addresses. urllib3 applies the 25s connect timeout to each one,
    so one GET burned 300s. The retry started a second walk because the
    500s deadline is checked only between attempts. NOAA ended at 600s with
    Publisher transport failed, then ramp and the later publishers saw
    Per-run time budget exhausted and the oneshot exited 1.

    Connect time is collectors.time.monotonic, not a host sleep. A 0.4s
    leftover-deadline assert against real sleeps was red on a correct wall
    (T-584): two 0.15s sleeps plus collect.main overhead exhausted the
    fixture before vercel was recorded.
    """
    import socket

    from scripts.ai_cycle import collect as collect_mod
    from scripts.ai_cycle import collectors as col
    from scripts.ai_cycle.collectors import Transport

    addresses = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{i}", 443))
        for i in range(1, 9)
    ]
    original_connect = socket.socket.connect
    now = [1_000.0]
    monkeypatch.setattr(col.time, "monotonic", lambda: now[0])

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "www.ncei.noaa.gov":
            return list(addresses)
        raise AssertionError(f"unexpected DNS lookup for {host}")

    def connect(self, address):
        if isinstance(address, tuple) and str(address[0]).startswith("192.0.2."):
            timeout = self.gettimeout()
            now[0] += float(timeout or 0)
            raise TimeoutError("timed out")
        return original_connect(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)

    real_init = Transport.__init__

    def init(self, archive, **kwargs):
        kwargs.setdefault("timeout", 0.15)
        real_init(self, archive, **kwargs)
        self.deadline = col.time.monotonic() + 0.4

    monkeypatch.setattr(Transport, "__init__", init)

    called = []
    real_collect = collect_mod.collect_source

    def wrapped(source, transport, *args, **kwargs):
        called.append((source, col.time.monotonic() < transport.deadline))
        if source == "noaa":
            return real_collect(source, transport, *args, **kwargs)
        return []

    monkeypatch.setattr(collect_mod, "collect_source", wrapped)
    started = now[0]
    code = collect_mod.main(
        [
            "--verify",
            "--sources",
            "noaa,vercel",
            "--start",
            "2026-10-28",
            "--end",
            "2026-11-03",
            "--archive",
            str(tmp_path / "raw"),
        ]
    )
    elapsed = now[0] - started
    assert code == 1
    assert [item[0] for item in called] == ["noaa", "vercel"]
    # Eight blackholed addresses at 0.15s is 1.2s for one walk, 2.4s for two.
    # The attempt wall spends one connect timeout per attempt (0.30s) so the
    # next publisher still sees the 0.4s run deadline. An uncapped walk is 1.2s
    # on the first GET and leaves vercel with no budget.
    assert elapsed == pytest.approx(0.15 * 2), elapsed
    assert called[1][1] is True


def test_backfill_deadline_during_publisher_get_exits_zero(tmp_path, monkeypatch, capsys):
    """2026-11-12 05:38Z radon-ai-cycle-backfill: NOAA started with a few
    seconds of the 500s run budget left. The shrunk GET timed out as that
    deadline passed. The handler labeled the timeout Publisher transport
    failed, so the oneshot exited 1. The next source then recorded
    Per-run time budget exhausted. A deadline timeout is the budget stop.
    """
    import requests

    from scripts.ai_cycle import collectors as col
    from scripts.ai_cycle.collect import main

    now = [1_000.0]
    monkeypatch.setattr(col.time, "monotonic", lambda: now[0])

    class Session:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kwargs):
            self.calls.append(url)
            now[0] += float(kwargs.get("timeout") or 0)
            raise requests.Timeout("The read operation timed out")

    holder = {}

    def factory():
        holder["session"] = Session()
        return holder["session"]

    monkeypatch.setattr(col.requests, "Session", factory)
    real_init = col.Transport.__init__

    def init(self, archive, **kwargs):
        real_init(self, archive, **kwargs)
        self.deadline = col.time.monotonic() + 4

    monkeypatch.setattr(col.Transport, "__init__", init)
    code = main(
        [
            "--record",
            "--backfill",
            "--database",
            str(tmp_path / "cycle.sqlite"),
            "--sources",
            "noaa,openrouter",
            "--start",
            "2026-08-18",
            "--end",
            "2026-11-11",
            "--archive",
            str(tmp_path / "raw"),
            "--checkpoint",
            str(tmp_path / "checkpoint.json"),
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [item["source_id"] for item in report["sources"]] == ["noaa"]
    assert report["sources"][0]["status"] == "unavailable"
    assert report["sources"][0]["reason"] == "Per-run time budget exhausted"
    assert holder["session"].calls
    assert "ncei.noaa.gov" in holder["session"].calls[0]


def test_publisher_retry_obeys_remaining_request_budget(tmp_path):
    import requests

    class Session:
        calls = 0

        def request(self, *args, **kwargs):
            self.calls += 1
            raise requests.Timeout("lost response")

    session = Session()
    transport = Transport(tmp_path, session=session, max_requests=1)
    with pytest.raises(SourceError):
        transport.fetch("https://api.eia.gov/example")
    assert session.calls == 1
    assert transport.requests == 1


def test_openrouter_retry_reserves_each_actual_attempt(tmp_path, monkeypatch):
    import requests

    class Session:
        calls = 0

        def request(self, *args, **kwargs):
            self.calls += 1
            raise requests.Timeout("lost response")

    session = Session()
    transport = Transport(tmp_path, session=session)
    reservations = []
    monkeypatch.setattr(transport, "_or_budget", lambda: reservations.append(1))
    with pytest.raises(SourceError):
        transport.fetch("https://openrouter.ai/api/v1/datasets/rankings-daily")
    assert session.calls == 2
    assert len(reservations) == session.calls


def test_publisher_post_http_500_is_not_retried(tmp_path):
    class Response:
        status_code = 500

        def close(self):
            pass

    class Session:
        def __init__(self):
            self.calls = 0

        def request(self, method, *args, **kwargs):
            assert method == "POST"
            self.calls += 1
            return Response()

    session = Session()
    with pytest.raises(SourceError, match="HTTP 500"):
        Transport(tmp_path, session=session).fetch("https://console.vast.ai/api/v0/bundles/", body={"limit": 1})
    assert session.calls == 1
    assert not list(tmp_path.iterdir())


def test_publisher_post_with_unknown_outcome_is_not_retried(tmp_path):
    import requests

    class Session:
        calls = 0

        def request(self, method, *args, **kwargs):
            assert method == "POST"
            self.calls += 1
            raise requests.Timeout("response lost after accepting POST")

    session = Session()
    with pytest.raises(SourceError):
        Transport(tmp_path, session=session).fetch("https://publisher.example/submit", body={"value": 1})
    assert session.calls == 1


def test_openrouter_corrupt_quota_ledger_fails_closed(tmp_path):
    ledger = tmp_path / "quota.json"
    ledger.write_text("broken")
    transport = Transport(tmp_path / "raw", budget_path=ledger)
    with pytest.raises(SourceError, match="quota ledger"):
        transport.fetch("https://openrouter.ai/api/v1/datasets/rankings-daily")
    assert transport.requests == 0


def test_vast_nonus_or_unverified_offer_is_rejected():
    from scripts.ai_cycle.collectors import parse_vast

    with pytest.raises(SourceError, match="fixed cohort"):
        parse_vast({"offers": [{"id": 1, "verification": "unverified"}]}, HASH, FETCHED)


def test_disclosure_guidance_keeps_estimated_class():
    item = dict(
        verified=True,
        verified_by="Reviewed",
        source_excerpt="Revenue guidance",
        definition="Consolidated midpoint, not DC revenue",
        indicator_id="H1",
        series_id="NVDA.total-guide",
        value=108,
        unit="USD",
        period_start="2026-07-27",
        period_end="2026-10-25",
        published_at="2026-08-26T23:59:59Z",
        source_url="https://investor.nvidia.com/news",
        measurement="estimated",
    )
    row = parse_disclosures({"observations": [item]}, HASH, FETCHED)[0]
    assert row["measurement"] == "estimated"
    assert row["period_end"] > FETCHED[:10]


def test_openrouter_quota_ledger_remains_valid_across_calls(tmp_path, monkeypatch):
    import scripts.ai_cycle.collectors as collectors

    monkeypatch.setattr(collectors.time, "sleep", lambda duration: None)
    ledger = tmp_path / "quota.json"
    transport = Transport(tmp_path / "raw", budget_path=ledger)
    transport._or_budget()
    transport._or_budget()
    assert json.loads(ledger.read_text())["used"] == 2


def test_eia_form930_midnight_is_previous_operating_hour():
    # Official Form EIA-930 instructions p.3: report hour-ending UTC timestamps.
    # https://www.eia.gov/survey/form/eia_930/instructions.pdf
    payload = {
        "response": {
            "total": 1,
            "data": [
                {
                    "period": "2026-09-07T00",
                    "parent": "PJM",
                    "subba": "DOM",
                    "value": "123",
                    "value-units": "megawatthours",
                }
            ],
        }
    }
    row = parse_eia(payload, HASH, "2026-09-07T00:00:00+00:00")[0]
    assert row["period_start"] == "2026-09-06"
    assert row["period_end"] == "2026-09-06"
    assert row["metadata"]["source_observations"] == 1
    assert row["value"] == 123
    assert row["metadata"]["methodology_source_url"] == "https://www.eia.gov/survey/form/eia_930/instructions.pdf"


def test_eia_request_covers_completed_operating_days_with_hour_ending_bounds():
    from scripts.ai_cycle.collectors import collect_source

    calls = []

    class FakeTransport:
        def fetch(self, url, **kwargs):
            calls.append(kwargs["params"])
            return {"response": {"total": 0, "data": []}}, HASH, FETCHED

    assert collect_source("eia", FakeTransport(), "2026-09-01", "2026-09-06", env={"EIA_API_KEY": "test"}) == []
    assert calls[0]["frequency"] == "hourly"
    assert calls[0]["start"] == "2026-09-01T01"
    assert calls[0]["end"] == "2026-09-07T00"


def test_daily_collection_preserves_reviewed_disclosure_status_without_import(tmp_path, capsys):
    from scripts.ai_cycle.collect import main
    from scripts.ai_cycle.store import ObservationStore

    path = tmp_path / "reviewed.sqlite"
    store = ObservationStore(path)
    store.initialize()
    store.record_source_status(
        {
            "source_id": "issuer-disclosures",
            "status": "available",
            "reason": "Reviewed issuer release",
            "checked_at": FETCHED,
        }
    )
    before = store.read_source_statuses()
    assert main(["--record", "--database", str(path), "--sources", "issuer-disclosures", "--end", "2026-09-06"]) == 0
    assert store.read_source_statuses() == before
    result = json.loads(capsys.readouterr().out)
    assert result["sources"] == []
    assert result["requests"] == 0


def test_no_disclosure_import_does_not_invent_initial_source_check(tmp_path, capsys):
    from scripts.ai_cycle.collect import main
    from scripts.ai_cycle.store import ObservationStore

    path = tmp_path / "empty.sqlite"
    assert main(["--record", "--database", str(path), "--sources", "issuer-disclosures", "--end", "2026-09-06"]) == 0
    assert ObservationStore(path).read_source_statuses() == []
    assert json.loads(capsys.readouterr().out)["observations"] == 0


def test_explicit_malformed_disclosure_import_records_failure(tmp_path, capsys):
    from scripts.ai_cycle.collect import main
    from scripts.ai_cycle.store import ObservationStore

    path = tmp_path / "reviewed.sqlite"
    store = ObservationStore(path)
    store.initialize()
    store.record_source_status(
        {
            "source_id": "issuer-disclosures",
            "status": "available",
            "reason": "Reviewed issuer release",
            "checked_at": FETCHED,
        }
    )
    artifact = tmp_path / "malformed.json"
    artifact.write_text("invalid json")
    assert (
        main(
            [
                "--record",
                "--database",
                str(path),
                "--sources",
                "issuer-disclosures",
                "--end",
                "2026-09-06",
                "--import-disclosures",
                str(artifact),
                "--archive",
                str(tmp_path / "raw"),
            ]
        )
        == 1
    )
    status = store.read_source_statuses()[0]
    assert status["source_id"] == "issuer-disclosures"
    assert status["status"] == "error"
    assert json.loads(capsys.readouterr().out)["sources"][0]["status"] == "error"


@pytest.mark.parametrize("record", [False, True])
def test_opendesi_default_fetch_failure_never_replays_bundled_fixture(tmp_path, monkeypatch, capsys, record):
    from scripts.ai_cycle import collect
    from scripts.ai_cycle.store import ObservationStore

    calls = []

    def fail(source, *args, **kwargs):
        calls.append(source)
        raise SourceError("Publisher transport failed")

    monkeypatch.setattr(collect, "collect_source", fail)
    db = tmp_path / "live.sqlite"
    flags = ["--record", "--database", str(db)] if record else ["--verify"]
    assert collect.main([*flags, "--sources", "open-design-arena", "--end", "2026-09-09", "--archive", str(tmp_path / "raw")]) == 1
    assert calls == ["open-design-arena"]
    report = json.loads(capsys.readouterr().out)
    assert report["observations"] == 0
    assert report["sources"][0]["status"] == "error"
    if record:
        assert ObservationStore(db).read_observations() == []


def test_opendesi_import_requires_explicit_capture_timestamp(tmp_path):
    from scripts.ai_cycle.collect import main

    with pytest.raises(SystemExit):
        main(["--verify", "--sources", "open-design-arena", "--end", "2026-09-09", "--import-opendesi", str(FIXTURE_HTML), "--archive", str(tmp_path)])


@pytest.mark.parametrize("timestamp", ["invalid", "2026-09-01", "2026-09-01T12:00:00", "2999-01-01T00:00:00Z"])
def test_opendesi_import_rejects_invalid_capture_timestamp(tmp_path, timestamp):
    from scripts.ai_cycle.collect import main

    with pytest.raises(SystemExit):
        main(["--verify", "--sources", "open-design-arena", "--end", "2026-09-09", "--import-opendesi", str(FIXTURE_HTML), "--opendesi-captured-at", timestamp, "--archive", str(tmp_path)])


@pytest.mark.parametrize("extra", [[], ["--live-opendesi"]])
def test_opendesi_cli_fetches_live_html_by_default(tmp_path, monkeypatch, capsys, extra):
    from scripts.ai_cycle import collect

    calls = []

    def fetch_html(self, url, **kwargs):
        calls.append(url)
        return FIXTURE_HTML.read_text(), HASH, FETCHED, {}

    monkeypatch.setattr(Transport, "fetch_html", fetch_html)
    assert collect.main([
        "--verify", "--sources", "open-design-arena", "--end", "2026-09-06",
        "--archive", str(tmp_path), *extra,
    ]) == 0
    assert calls == ["https://open-design.ai/llm-arena-for-design/"]
    report = json.loads(capsys.readouterr().out)
    assert report["observations"] > 0
    assert report["sources"][0]["status"] == "available"
