"""Dry-run re-resolution of held publisher-unknown MarketDesk rows. No database."""
import json

from research import backfill_publisher_unknown as backfill


def row(article_id, title, folders=None, **extra):
    body = {"article_id": article_id, "title": title, "publisher": "unknown",
            "folders": folders or ["2026", "November", "Nov 28", "Nuclear"],
            "reason_code": "PUBLISHER_UNKNOWN"}
    body.update(extra)
    return body


HELD = [
    row("hsbc1", "HSBC Assessing AI bottlenecks Gas power needs remain undimmed"),
    row("citi1", "Citi Uranium Outlook Can producers fill in the supply gap with rising costs"),
    row("week1", "weekly commentary for 112426"),
    row("same1", "Desk note", publisher="Jefferies", folders=["2026", "November", "Nov 28", "Jefferies"]),
]


def test_plan_counts_resolvable_titles_and_leaves_the_date_code_unknown():
    result = backfill.plan(HELD)
    assert result["held"] == 4
    assert result["would_resolve"] == 2
    assert result["still_unknown"] == 1
    assert result["unchanged"] == 1
    by_id = {item["article_id"]: item for item in result["changes"]}
    assert by_id["hsbc1"]["new"] == "HSBC" and by_id["hsbc1"]["layer"] == "title"
    assert by_id["citi1"]["new"] == "Citi Research" and by_id["citi1"]["action"] == "resolve"
    assert by_id["week1"]["action"] == "still_unknown" and by_id["week1"]["new"] == "unknown"
    assert by_id["same1"]["action"] == "unchanged"


def test_excerpt_disclaimer_resolves_a_generic_title():
    item = backfill.classify(row(
        "stifel1", "Backlog update",
        excerpt="Equity research\nStifel, Nicolaus & Company, Incorporated."))
    assert item["new"] == "Stifel" and item["layer"] == "page"


def test_dry_run_prints_counts_and_does_not_write(tmp_path, capsys):
    path = tmp_path / "held.json"
    path.write_text(json.dumps(HELD))
    calls = []
    backfill.main(["--input", str(path)], write=lambda rows: calls.append(rows))
    out = capsys.readouterr().out
    assert "mode=dry-run" in out
    assert "would_resolve=2" in out
    assert "still_unknown=1" in out
    assert "RESOLVE\thsbc1\tunknown\tHSBC\ttitle\t" in out
    assert calls == []


def test_apply_writes_only_rows_that_resolve(tmp_path, capsys):
    path = tmp_path / "held.json"
    path.write_text(json.dumps(HELD[:3]))
    seen = []
    backfill.main(["--input", str(path), "--apply"], write=lambda rows: seen.extend(rows))
    assert "mode=apply" in capsys.readouterr().out
    wrote = [item for item in seen if item["action"] == "resolve"]
    assert [item["article_id"] for item in wrote] == ["hsbc1", "citi1"]
    assert all(item["new"] != "unknown" for item in wrote)


def test_apply_sql_requeues_held_unknowns_and_fetch_is_a_read():
    statement = []

    def execute(sql, params):
        statement.append((sql, params))
        return []

    assert "DELETE" not in backfill.FETCH_SQL.upper()
    assert "PUBLISHER_UNKNOWN" in backfill.FETCH_SQL
    assert "status = 'held'" in backfill.FETCH_SQL
    assert backfill.fetch_held(execute=execute) == []
    wrote = backfill.apply_updates(
        [{"action": "resolve", "article_id": "hsbc1", "new": "HSBC"},
         {"action": "still_unknown", "article_id": "week1", "new": "unknown"},
         {"action": "resolve", "article_id": "", "new": "Citi Research"}],
        execute=execute, now="2026-11-29T00:00:00+00:00")
    assert wrote == 1
    update = statement[-1]
    assert update[0] == backfill.UPDATE_SQL
    assert "status='pending'" in update[0]
    assert "DELETE" not in update[0].upper()
    assert update[1] == ("HSBC", "2026-11-29T00:00:00+00:00", "hsbc1")


def test_sql_row_shape():
    row = backfill.row_from_sql(("id1", "Citi Uranium Outlook", "unknown", "[\"Nuclear\"]",
                                 "Citi Uranium Outlook.pdf", "PUBLISHER_UNKNOWN", None))
    assert backfill.classify(row)["new"] == "Citi Research"
