"""Canonical Turso readers for standalone Python scripts.

These helpers keep source-of-truth reads out of flat files. They intentionally
return plain Python payloads because the surrounding scripts still operate on
the legacy JSON-shaped dictionaries.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional, Sequence

try:
    from .client import get_db
except ImportError:  # pragma: no cover
    from db.client import get_db  # type: ignore[no-redef]


def _db(db: Optional[Any] = None) -> Any:
    return db if db is not None else get_db()


# Effective-time ordering for journal reads. Must stay textually identical to
# the idx_journal_effective_at expression (migration 0025) or the reads regress
# to a full scan + filesort that grows with trade history.
JOURNAL_EFFECTIVE_ORDER_SQL = "COALESCE(filled_at, written_at) ASC, trade_id ASC"

# Entry-date maps need ticker, date, structure, and the contract key. The
# payload also carries notes, costs, and IB identity. json_extract keeps those
# off the Hrana response. ORDER BY stays the expression index.
JOURNAL_ENTRY_DATE_SQL = (
    "SELECT "
    "json_extract(payload, '$.ticker'), "
    "json_extract(payload, '$.symbol'), "
    "json_extract(payload, '$.date'), "
    "json_extract(payload, '$.filled_at'), "
    "json_extract(payload, '$.time'), "
    "json_extract(payload, '$.structure'), "
    "json_extract(payload, '$.right'), "
    "json_extract(payload, '$.expiry'), "
    "json_extract(payload, '$.expiration'), "
    "json_extract(payload, '$.strike'), "
    "json_extract(payload, '$.contract'), "
    "filled_at "
    f"FROM journal ORDER BY {JOURNAL_EFFECTIVE_ORDER_SQL}"
)


def _cell(row: Any, idx: int, name: str | None = None) -> Any:
    if isinstance(row, dict):
        if name and name in row:
            return row[name]
        values = list(row.values())
        return values[idx] if idx < len(values) else None
    return row[idx]


def _json_payload(raw: Any) -> Optional[dict[str, Any]]:
    if isinstance(raw, dict):
        return raw
    if raw is None:
        return None
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _date_part(value: Any) -> Optional[str]:
    if not value:
        return None
    text = str(value)
    return text[:10] if len(text) >= 10 else None


def _normalize_expiry(value: Any) -> Optional[str]:
    if value in (None, ""):
        return None
    text = str(value)
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text


def _float_key(value: Any) -> Optional[str]:
    try:
        return str(float(value))
    except (TypeError, ValueError):
        return None


# Flex rehydrate stores the OCC symbol as ticker ("SPY   260918P00740000");
# the live daemon stores the root. Same contract must share one map key.
_OCC_TICKER_RE = re.compile(r"^([A-Z.]{1,6})\s+\d{6}[CP]\d{8}$")


def _underlying_ticker(raw: str) -> str:
    text = str(raw or "").strip().upper()
    match = _OCC_TICKER_RE.match(text)
    return match.group(1) if match else text


def read_latest_portfolio_snapshot(db: Optional[Any] = None) -> Optional[dict[str, Any]]:
    rows = _db(db).execute(
        "SELECT payload FROM portfolio_snapshots ORDER BY taken_at DESC LIMIT 1"
    ).fetchall()
    if not rows:
        return None
    return _json_payload(_cell(rows[0], 0, "payload"))


# Basis carry on the portfolio-sync minute. The stored payload also carries
# marks, notes, account summary, and the risk report. Project the keys the
# flat-gap check and the newest-row carry actually read so Hrana does not
# ship the rest. One statement, primary-key order, same LIMIT as before.
PORTFOLIO_CARRY_HISTORY_SQL = """
SELECT CASE
  WHEN json_valid(payload) THEN json_object(
    'last_sync', json_extract(payload, '$.last_sync'),
    'positions', json((
      SELECT json_group_array(json(json_object(
        'ticker', json_extract(pos.value, '$.ticker'),
        'structure', json_extract(pos.value, '$.structure'),
        'expiry', json_extract(pos.value, '$.expiry'),
        'entry_date', json_extract(pos.value, '$.entry_date'),
        'contracts', json_extract(pos.value, '$.contracts'),
        'entry_cost', json_extract(pos.value, '$.entry_cost'),
        'direction', json_extract(pos.value, '$.direction'),
        'legs', json((
          SELECT json_group_array(json(json_object(
            'type', json_extract(leg.value, '$.type'),
            'strike', json_extract(leg.value, '$.strike')
          )))
          FROM json_each(json_extract(pos.value, '$.legs')) AS leg
        ))
      )))
      FROM json_each(payload, '$.positions') AS pos
    ))
  )
  ELSE NULL
END
FROM portfolio_snapshots
ORDER BY taken_at DESC
LIMIT ?
"""

_CARRY_POSITION_KEYS = (
    "ticker",
    "structure",
    "expiry",
    "entry_date",
    "contracts",
    "entry_cost",
    "direction",
)


def _slim_carry_snapshot(raw: Any) -> Optional[dict[str, Any]]:
    """Drop null projection keys so a sparse stored row keeps its old shape."""
    payload = _json_payload(raw)
    if not isinstance(payload, dict):
        return None
    positions: list[dict[str, Any]] = []
    for pos in payload.get("positions") or []:
        if not isinstance(pos, dict):
            continue
        slim = {
            key: pos[key]
            for key in _CARRY_POSITION_KEYS
            if pos.get(key) is not None
        }
        legs = []
        for leg in pos.get("legs") or []:
            if not isinstance(leg, dict):
                continue
            slim_leg = {
                key: leg[key]
                for key in ("type", "strike")
                if leg.get(key) is not None
            }
            if slim_leg:
                legs.append(slim_leg)
        if legs:
            slim["legs"] = legs
        if slim:
            positions.append(slim)
    out: dict[str, Any] = {"positions": positions}
    last_sync = payload.get("last_sync")
    if last_sync:
        out["last_sync"] = last_sync
    return out


def read_recent_portfolio_snapshots(
    limit: int = 32,
    db: Optional[Any] = None,
) -> list[dict[str, Any]]:
    """Newest-first carry view of portfolio snapshots, up to ``limit`` rows.

    Basis carry reads these to see a flat gap the single latest row hides.
    """
    rows = _db(db).execute(
        PORTFOLIO_CARRY_HISTORY_SQL,
        (int(limit),),
    ).fetchall()
    snapshots: list[dict[str, Any]] = []
    for row in rows:
        slim = _slim_carry_snapshot(_cell(row, 0))
        if slim is not None:
            snapshots.append(slim)
    return snapshots


PRICE_HISTORY_SYMBOL_CHUNK = 60


def read_price_history_closes(
    symbols: Sequence[str],
    since: Optional[str] = None,
    db: Optional[Any] = None,
) -> dict[str, dict[str, float]]:
    """Daily closes per symbol from ``price_history_daily`` (migration 0029).

    Chunked on the symbol list and bounded by ``since`` (YYYY-MM-DD) so one
    call never streams an unbounded row set over Hrana — see scripts/CLAUDE.md
    §Turso Hrana I/O Bounding.
    """
    wanted = [s for s in dict.fromkeys(symbols) if s]
    if not wanted:
        return {}

    target = _db(db)
    closes: dict[str, dict[str, float]] = {}
    for start in range(0, len(wanted), PRICE_HISTORY_SYMBOL_CHUNK):
        chunk = wanted[start:start + PRICE_HISTORY_SYMBOL_CHUNK]
        placeholders = ", ".join("?" for _ in chunk)
        sql = (
            "SELECT symbol, date, close FROM price_history_daily "
            f"WHERE symbol IN ({placeholders})"
        )
        params: tuple = tuple(chunk)
        if since:
            sql += " AND date >= ?"
            params += (since,)
        for row in target.execute(sql + " ORDER BY symbol, date", params).fetchall():
            close = _cell(row, 2, "close")
            if close is None:
                continue
            symbol = str(_cell(row, 0, "symbol"))
            closes.setdefault(symbol, {})[str(_cell(row, 1, "date"))] = float(close)
    return closes


def read_portfolio_positions(db: Optional[Any] = None) -> list[dict[str, Any]]:
    portfolio = read_latest_portfolio_snapshot(db)
    positions = portfolio.get("positions") if portfolio else None
    return [p for p in positions if isinstance(p, dict)] if isinstance(positions, list) else []


# One row per instance, via idx_position_instance_events_latest. A full
# history read ships every fill on the every-minute portfolio sync.
LATEST_POSITION_EVENT_SQL = """
SELECT e.event_id AS event_id,
       e.instance_id AS instance_id,
       e.effective_at AS effective_at,
       e.after_legs AS after_legs,
       i.account_id AS account_id
FROM position_instances AS i
JOIN position_instance_events AS e
  ON e.event_id = (
    SELECT event_id
    FROM position_instance_events
    WHERE instance_id = i.instance_id
    ORDER BY effective_at DESC, event_id DESC
    LIMIT 1
  )
"""

# Latest qualifying observation per instance. Filters match the previous
# full-table scan so a newer void or zero-amount row cannot hide an older basis.
LATEST_POSITION_OBSERVATION_SQL = """
SELECT o.observation_id AS observation_id,
       o.instance_id AS instance_id,
       o.through_event_id AS through_event_id,
       o.amount AS amount,
       o.currency AS currency,
       o.evidence AS evidence
FROM position_instances AS i
JOIN position_capital_observations AS o
  ON o.observation_id = (
    SELECT observation_id
    FROM position_capital_observations
    WHERE instance_id = i.instance_id
      AND status = 'VALID'
      AND quality = 'observed'
      AND amount > 0
      AND json_type(evidence) = 'object'
    ORDER BY recorded_at DESC, observation_id DESC
    LIMIT 1
  )
"""

# Three params per root. Stays under SQLite's variable limit and Hrana's
# statement budget when many open positions share one sync.
_CORRECTION_ROOT_CHUNK = 80


def _exec_correction_root(exec_id: str) -> str:
    root, separator, _suffix = exec_id.rpartition(".")
    return root if separator else exec_id


def _correction_counts_for_roots(
    target: Any,
    pairs: Sequence[tuple[str, str]],
) -> dict[tuple[str, str], int]:
    """Count facts whose correction root is one of ``pairs``.

    The range is ``exec_id = root`` or ``root || '.' <= exec_id < root || '/'``
    so the primary key ``(account_id, exec_id)`` can seek. ``/`` is the byte
    after ``.``. Rows with a longer dotted id are grouped by their own root
    and do not inflate the requested count. A row that also matches another
    chunk's range is counted once: the statement split is an I/O bound, not
    a second fact. Two revisions of one id stay two facts.
    """
    unique = list(dict.fromkeys(pair for pair in pairs if pair[0] and pair[1]))
    counts: dict[tuple[str, str], int] = {}
    seen: set[tuple[str, str, str]] = set()
    for start in range(0, len(unique), _CORRECTION_ROOT_CHUNK):
        chunk = unique[start:start + _CORRECTION_ROOT_CHUNK]
        clauses: list[str] = []
        params: list[str] = []
        for account_id, root in chunk:
            clauses.append(
                "(account_id = ? AND ("
                "exec_id = ? OR (exec_id >= ? AND exec_id < ?)"
                "))"
            )
            params.extend((account_id, root, root + ".", root + "/"))
        sql = (
            "SELECT account_id, exec_id, revision FROM position_execution_facts WHERE "
            + " OR ".join(clauses)
        )
        for row in target.execute(sql, tuple(params)).fetchall():
            account_id = str(_cell(row, 0, "account_id") or "")
            exec_id = str(_cell(row, 1, "exec_id") or "")
            revision = str(_cell(row, 2, "revision") or "")
            identity = (account_id, exec_id, revision)
            if identity in seen:
                continue
            seen.add(identity)
            key = (account_id, _exec_correction_root(exec_id))
            counts[key] = counts.get(key, 0) + 1
    return counts


def read_active_position_return_capital(db: Optional[Any] = None) -> list[dict[str, Any]]:
    """Read active v2 bases whose observation covers the latest event.

    Missing migrations, closed episodes, stale observations, and malformed
    evidence all fail closed by returning no basis for that instance. History
    stays in Turso: one latest event and one latest observation per instance,
    and execution facts only for those observations' correction roots.
    """
    try:
        target = _db(db)
        event_rows = target.execute(LATEST_POSITION_EVENT_SQL).fetchall()
        observation_rows = target.execute(LATEST_POSITION_OBSERVATION_SQL).fetchall()
    except Exception:  # noqa: BLE001 — table may not exist pre-migration
        return []

    latest_events: dict[str, dict[str, Any]] = {}
    for row in event_rows or []:
        instance_id = str(_cell(row, 1, "instance_id") or "")
        try:
            legs = json.loads(_cell(row, 3, "after_legs") or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        latest_events[instance_id] = {
            "event_id": str(_cell(row, 0, "event_id") or ""),
            "effective_at": str(_cell(row, 2, "effective_at") or ""),
            "legs": legs if isinstance(legs, dict) else {},
            "account_id": str(_cell(row, 4, "account_id") or ""),
        }

    latest_observations: dict[str, dict[str, Any]] = {}
    for row in observation_rows or []:
        instance_id = str(_cell(row, 1, "instance_id") or "")
        try:
            evidence = json.loads(_cell(row, 5, "evidence") or "{}")
            amount = float(_cell(row, 3, "amount"))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(evidence, dict) or amount <= 0:
            continue
        latest_observations[instance_id] = {
            "observation_id": str(_cell(row, 0, "observation_id") or ""),
            "through_event_id": str(_cell(row, 2, "through_event_id") or ""),
            "amount": amount,
            "currency": str(_cell(row, 4, "currency") or ""),
            "evidence": evidence,
        }

    roots: list[tuple[str, str]] = []
    for instance_id, event in latest_events.items():
        if not event["legs"]:
            continue
        observation = latest_observations.get(instance_id)
        if not observation or observation["through_event_id"] != event["event_id"]:
            continue
        account_id = event["account_id"]
        for exec_id in observation["evidence"].get("exec_ids", []):
            if isinstance(exec_id, str) and exec_id:
                roots.append((account_id, _exec_correction_root(exec_id)))
    try:
        correction_counts = _correction_counts_for_roots(target, roots)
    except Exception:  # noqa: BLE001 — facts table may not exist pre-migration
        return []

    try:
        from ..position_return_capital import build_return_capital_payload
    except ImportError:  # pragma: no cover - flat scripts import mode
        from position_return_capital import build_return_capital_payload  # type: ignore[no-redef]

    result: list[dict[str, Any]] = []
    for instance_id, event in latest_events.items():
        if not event["legs"]:
            continue
        observation = latest_observations.get(instance_id)
        if not observation or observation["through_event_id"] != event["event_id"]:
            continue
        evidence = observation["evidence"]
        account_id = event["account_id"]
        if any(
            correction_counts.get((account_id, _exec_correction_root(exec_id)), 0) > 1
            for exec_id in evidence.get("exec_ids", [])
            if isinstance(exec_id, str) and exec_id
        ):
            continue
        payload = build_return_capital_payload(
            amount=observation["amount"],
            instance={
                "instance_id": instance_id,
                "account_id": account_id,
                "legs": event["legs"],
            },
            observation={
                **evidence,
                "observation_id": observation["observation_id"],
                "currency": observation["currency"],
            },
        )
        if payload is None:
            continue
        result.append({
            "instance_id": instance_id,
            "account_id": account_id,
            "legs": event["legs"],
            "payload": payload,
        })
    return result



def read_open_orders(db: Optional[Any] = None) -> list[dict[str, Any]]:
    rows = _db(db).execute(
        "SELECT payload, updated_at FROM open_orders ORDER BY updated_at DESC"
    ).fetchall()
    try:
        from utils.working_orders import is_prior_session_day_order
    except ImportError:  # pragma: no cover — flat vs package import
        from scripts.utils.working_orders import is_prior_session_day_order  # type: ignore[no-redef]
    orders: list[dict[str, Any]] = []
    for row in rows:
        payload = _json_payload(_cell(row, 0, "payload"))
        if payload is None:
            continue
        updated_at = str(_cell(row, 1, "updated_at") or "")
        if is_prior_session_day_order(payload, updated_at):
            continue
        orders.append(payload)
    return orders


def read_executed_orders(db: Optional[Any] = None) -> list[dict[str, Any]]:
    rows = _db(db).execute(
        """
        SELECT exec_id, payload, fill_time
        FROM executed_orders
        ORDER BY fill_time ASC, exec_id ASC
        """
    ).fetchall()
    orders: list[dict[str, Any]] = []
    for row in rows:
        payload = _json_payload(_cell(row, 1, "payload"))
        if payload is None:
            continue
        orders.append(
            {
                "exec_id": _cell(row, 0, "exec_id"),
                "payload": payload,
                "fill_time": _cell(row, 2, "fill_time"),
            }
        )
    return orders


def read_journal_trades(db: Optional[Any] = None) -> list[dict[str, Any]]:
    rows = _db(db).execute(
        f"SELECT payload FROM journal ORDER BY {JOURNAL_EFFECTIVE_ORDER_SQL}"
    ).fetchall()
    trades: list[dict[str, Any]] = []
    for row in rows:
        payload = _json_payload(_cell(row, 0, "payload"))
        if payload is not None:
            trades.append(payload)
    return trades


def read_next_journal_numeric_id(db: Optional[Any] = None) -> int:
    """Next numeric journal id as a SQL aggregate — never a full payload read.

    CAST mirrors the legacy Python semantics: non-numeric ids collapse to 0
    and are ignored by MAX; an empty journal yields 1.
    """
    rows = _db(db).execute(
        "SELECT MAX(CAST(json_extract(payload, '$.id') AS INTEGER)) FROM journal"
    ).fetchall()
    max_id = _cell(rows[0], 0) if rows else None
    try:
        return max(1, int(max_id) + 1) if max_id is not None else 1
    except (TypeError, ValueError):
        return 1


def _contract_object(raw: Any) -> dict[str, Any]:
    """json_extract returns a nested object as text. Callers expect a dict."""
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def read_journal_entry_date_maps(
    db: Optional[Any] = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return `(structure_dates, contract_dates)` derived from journal rows.

    `structure_dates` is keyed by `TICKER` and `TICKER|structure`, with later
    rows overwriting earlier rows to match the legacy trade-log behavior.
    `contract_dates` is keyed by `TICKER|YYYY-MM-DD|R|strike` and keeps the
    earliest matching fill date, preserving the existing per-contract entry-date
    invariant for multi-leg options.

    The SELECT extracts those fields on the server. Portfolio sync calls this
    every minute of the extended session, and the unused payload (notes, costs,
    IB identity) must not cross Hrana.
    """
    rows = _db(db).execute(JOURNAL_ENTRY_DATE_SQL).fetchall()
    structure_dates: dict[str, str] = {}
    contract_dates: dict[str, str] = {}

    for row in rows:
        payload = {
            "ticker": _cell(row, 0),
            "symbol": _cell(row, 1),
            "date": _cell(row, 2),
            "filled_at": _cell(row, 3),
            "time": _cell(row, 4),
            "structure": _cell(row, 5),
            "right": _cell(row, 6),
            "expiry": _cell(row, 7),
            "expiration": _cell(row, 8),
            "strike": _cell(row, 9),
            "contract": _contract_object(_cell(row, 10)),
        }
        filled_at = _cell(row, 11, "filled_at")
        raw_ticker = str(payload.get("ticker") or payload.get("symbol") or "").strip().upper()
        ticker = _underlying_ticker(raw_ticker)
        date = (
            _date_part(payload.get("date"))
            or _date_part(payload.get("filled_at"))
            or _date_part(payload.get("time"))
            or _date_part(filled_at)
        )
        if not ticker or not date:
            continue

        structure = str(payload.get("structure") or "").strip()
        structure_dates[ticker] = date
        if structure:
            structure_dates[f"{ticker}|{structure}"] = date

        contract = payload.get("contract")
        contract = contract if isinstance(contract, dict) else {}
        right = str(payload.get("right") or contract.get("right") or "").strip().upper()[:1]
        expiry = _normalize_expiry(
            payload.get("expiry")
            or payload.get("expiration")
            or contract.get("expiry")
            or contract.get("lastTradeDateOrContractMonth")
        )
        strike = _float_key(payload.get("strike") or contract.get("strike"))
        if right and expiry and strike:
            key = f"{ticker}|{expiry}|{right}|{strike}"
            if key not in contract_dates or date < contract_dates[key]:
                contract_dates[key] = date

    return structure_dates, contract_dates


def read_watchlist_tickers(db: Optional[Any] = None) -> list[str]:
    rows = _db(db).execute("SELECT ticker FROM watchlist ORDER BY ticker ASC").fetchall()
    tickers = []
    for row in rows:
        ticker = str(_cell(row, 0, "ticker") or "").strip().upper()
        if ticker:
            tickers.append(ticker)
    return tickers


def read_watchlist_items(db: Optional[Any] = None) -> list[dict[str, Any]]:
    rows = _db(db).execute(
        "SELECT ticker, sector, source, payload FROM watchlist ORDER BY ticker ASC"
    ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        ticker = str(_cell(row, 0, "ticker") or "").strip().upper()
        if not ticker:
            continue
        sector = _cell(row, 1, "sector")
        source = _cell(row, 2, "source")
        payload = _json_payload(_cell(row, 3, "payload")) or {}
        item = {**payload, "ticker": ticker}
        if "sector" not in item and sector:
            item["sector"] = sector
        if "source" not in item and source:
            item["source"] = source
        items.append(item)
    return items


# ── Quant sleeve (docs/quant-strategies.md) ─────────────────────────────────


def read_latest_quant_targets(strategy: str, db: Optional[Any] = None) -> Optional[dict[str, Any]]:
    """The newest ``quant_targets`` session for a strategy, or None.

    Returns ``{"as_of", "recorded_at", "rebalance_today", "rows": [{symbol,
    weight, notional, close}]}``. One bounded read: the universe is at most a
    dozen symbols.
    """
    target = _db(db)
    rows = target.execute(
        "SELECT symbol, weight, notional, close, rebalance_today, recorded_at FROM quant_targets "
        "WHERE strategy = ? AND as_of = (SELECT MAX(as_of) FROM quant_targets WHERE strategy = ?) "
        "ORDER BY symbol",
        (strategy, strategy),
    ).fetchall()
    if not rows:
        return None
    as_of_row = target.execute(
        "SELECT MAX(as_of) FROM quant_targets WHERE strategy = ?", (strategy,)
    ).fetchone()
    return {
        "as_of": _cell(as_of_row, 0),
        "recorded_at": _cell(rows[0], 5, "recorded_at"),
        "rebalance_today": bool(_cell(rows[0], 4, "rebalance_today")),
        "rows": [
            {
                "symbol": _cell(row, 0, "symbol"),
                "weight": float(_cell(row, 1, "weight")),
                "notional": _cell(row, 2, "notional"),
                "close": _cell(row, 3, "close"),
            }
            for row in rows
        ],
    }


def read_quant_orders(strategy: str, as_of: str, db: Optional[Any] = None) -> list[dict[str, Any]]:
    """Every order row the bridge logged for a strategy's targets session."""
    rows = _db(db).execute(
        "SELECT symbol, action, quantity, limit_price, status, order_id, perm_id, message, placed_at "
        "FROM quant_orders WHERE strategy = ? AND as_of = ? ORDER BY placed_at, symbol",
        (strategy, as_of),
    ).fetchall()
    keys = ("symbol", "action", "quantity", "limit_price", "status", "order_id", "perm_id", "message", "placed_at")
    return [{k: _cell(row, i, k) for i, k in enumerate(keys)} for row in rows]


def read_quant_sleeve_fills(strategy: str, db: Optional[Any] = None) -> list[dict[str, Any]]:
    """Journal fills tagged with the sleeve's order ref (``quant:<strategy>``).

    The filter runs in SQL so one bounded result crosses Hrana, never the
    whole journal.
    """
    rows = _db(db).execute(
        "SELECT payload FROM journal WHERE json_extract(payload, '$.order_ref') LIKE ? "
        f"ORDER BY {JOURNAL_EFFECTIVE_ORDER_SQL}",
        (f"quant:{strategy}%",),
    ).fetchall()
    fills: list[dict[str, Any]] = []
    for row in rows:
        payload = _json_payload(_cell(row, 0, "payload"))
        if payload is not None:
            fills.append(payload)
    return fills
