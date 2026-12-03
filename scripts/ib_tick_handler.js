/**
 * IB tick handler — pure functions for processing tickPrice/tickSize/tickString events.
 * Extracted from ib_realtime_server.js so they can be unit-tested independently.
 */

// @stoqey/ib does not re-export the tick-type enum from its package root, so
// import the numeric enum directly. Field names + integer values match the
// IB TWS API (and the old `ib` lib's TICK_TYPE), so every case below is intact.
import { TickType as TICK_TYPE } from "@stoqey/ib/dist/api/market/tickType.js";

export function normalizeNumber(value) {
  if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
    return null;
  }
  return value;
}

/**
 * Price fields only. IB signals "no quote" with 0 as well as -1: a dead option
 * book after hours ticks bid=0/ask=0, and a one-sided book ticks bid=0 against
 * a real ask. Zero is not a tradeable price for anything this relay carries
 * (stocks, options, cash indexes, index futures), so it must not survive into
 * PriceData — updateDerivedLast would average 0 and 0 into a midpoint and
 * publish last=0 with lastIsCalculated=true, i.e. a fabricated $0.00 mark on a
 * live position.
 *
 * Counts keep normalizeNumber: 0 bid size (nothing resting) and 0 volume
 * (nothing traded today) are both legitimate values, not sentinels.
 */
export function normalizePrice(value) {
  const price = normalizeNumber(value);
  return price === 0 ? null : price;
}

function isOptionSymbol(symbol) {
  return typeof symbol === "string" && symbol.includes("_");
}

function rememberOptionSessionMark(data) {
  if (!isOptionSymbol(data.symbol)) return;
  if (data.last != null && data.last > 0 && data.lastIsCalculated === false) {
    data.sessionLast = data.last;
  }
  if (data.bid != null && data.ask != null && data.bid > 0 && data.ask > 0) {
    data.sessionBid = data.bid;
    data.sessionAsk = data.ask;
  }
}

function sessionMarkCandidate(data) {
  if (data.sessionLast != null && data.sessionLast > 0) {
    return { price: data.sessionLast, isCalculated: false };
  }
  if (data.sessionBid != null && data.sessionAsk != null && data.sessionBid > 0 && data.sessionAsk > 0) {
    return { price: Number(((data.sessionBid + data.sessionAsk) / 2).toFixed(4)), isCalculated: true };
  }
  if (data.sessionMid != null && data.sessionMid > 0) {
    return { price: data.sessionMid, isCalculated: true };
  }
  return null;
}

// A one-sided book still bounds value: nobody pays above a live ask or sells
// below a live bid. A remembered mark that crosses the surviving side is stale
// (IWO 380C 2026-12-03: old wide-book mid 2.50 against a live 0.75 ask).
function crossesLiveSide(data, price) {
  return (data.ask != null && price > data.ask) || (data.bid != null && price < data.bid);
}

function restoreOptionSessionMark(data) {
  if (!isOptionSymbol(data.symbol)) return;
  const bookLive = data.bid != null && data.ask != null;
  if (data.last != null || bookLive) return;
  const mark = sessionMarkCandidate(data);
  if (mark == null || crossesLiveSide(data, mark.price)) return;
  data.last = mark.price;
  data.lastIsCalculated = mark.isCalculated;
}

export function seedOptionSessionMark(data, cached) {
  if (!data || !cached || !isOptionSymbol(data.symbol)) return;
  const last = typeof cached.last === "number" && cached.last > 0 ? cached.last : null;
  const bid = typeof cached.bid === "number" && cached.bid > 0 ? cached.bid : null;
  const ask = typeof cached.ask === "number" && cached.ask > 0 ? cached.ask : null;
  const mid = typeof cached.mid === "number" && cached.mid > 0 ? cached.mid : null;
  if (data.sessionLast == null && last != null) data.sessionLast = last;
  if (data.sessionBid == null && bid != null) data.sessionBid = bid;
  if (data.sessionAsk == null && ask != null) data.sessionAsk = ask;
  if (data.sessionMid == null && mid != null) data.sessionMid = mid;
  restoreOptionSessionMark(data);
}

function applyLastTrade(data, value) {
  const price = normalizePrice(value);
  if (price == null) return;
  data.last = price;
  data.lastIsCalculated = false;
}

export function createPriceData(symbol) {
  return {
    symbol,
    last: null,
    lastIsCalculated: false,
    sessionLast: null,
    sessionBid: null,
    sessionAsk: null,
    sessionMid: null,
    bid: null,
    ask: null,
    bidSize: null,
    askSize: null,
    volume: null,
    high: null,
    low: null,
    open: null,
    close: null,
    // Misc Stats (generic tick 165)
    week52High: null,
    week52Low: null,
    avgVolume: null,
    delta: null,
    gamma: null,
    theta: null,
    vega: null,
    impliedVol: null,
    undPrice: null,
    // tickOptionComputation extras: IV implied by the bid (10/80) and ask
    // (11/81), and IB's model theoretical price + PV of dividends (13/83).
    bidIv: null,
    askIv: null,
    optPrice: null,
    pvDividend: null,
    // Forward price for forward-priced indices (VIX): the relay copies the
    // front-month future last/mid here so option pricing uses the tradeable
    // forward, not the after-hours-frozen cash index. Null for everything else.
    fwd: null,
    // Per-expiry forward curve keyed by OPTION expiry (YYYYMMDD): the relay
    // matches each held VIX option expiry to a VIX future and publishes that
    // future's price here so each leg prices off its own expiry's forward.
    fwdCurve: null,
    timestamp: new Date().toISOString(),
  };
}

// Cash indexes report value via CLOSE tick, not LAST. Stocks should NOT
// fall back to CLOSE — IB's close is the PREVIOUS session's close and can
// be days stale on weekends, giving wildly inaccurate "underlying" prices.
const CASH_INDEX_SYMBOLS = new Set(["VIX", "VXN", "VVIX", "COR1M", "SPX", "NDX", "RUT", "DJX", "OVX", "MOVE"]);

export function updateDerivedLast(data) {
  if (data.last == null && data.bid != null && data.ask != null) {
    const midpoint = (data.bid + data.ask) / 2;
    data.last = Number.isFinite(midpoint) ? Number(midpoint.toFixed(4)) : null;
    data.lastIsCalculated = true;
  }
  // Only fall back to close for cash indexes — their value IS the close tick.
  // For stocks/options, leave last as null so the UI shows "---" rather than
  // a stale previous-session close masquerading as a current price.
  if (data.last == null && data.close != null) {
    const baseSymbol = data.symbol.split("_")[0];
    if (CASH_INDEX_SYMBOLS.has(baseSymbol)) {
      data.last = data.close;
      data.lastIsCalculated = true;
    }
  }
}

export function updatePriceFromTickPrice(data, tickType, value) {
  switch (tickType) {
    case TICK_TYPE.BID:
      if (data.lastIsCalculated) data.last = null;
      data.bid = normalizePrice(value);
      data.lastIsCalculated = false;
      break;
    case TICK_TYPE.ASK:
      if (data.lastIsCalculated) data.last = null;
      data.ask = normalizePrice(value);
      data.lastIsCalculated = false;
      break;
    case TICK_TYPE.LAST:
      applyLastTrade(data, value);
      break;
    case TICK_TYPE.HIGH:
      data.high = normalizePrice(value);
      break;
    case TICK_TYPE.LOW:
      data.low = normalizePrice(value);
      break;
    case TICK_TYPE.OPEN:
      data.open = normalizePrice(value);
      break;
    case TICK_TYPE.CLOSE:
      data.close = normalizePrice(value);
      break;
    case TICK_TYPE.VOLUME:
      data.volume = normalizeNumber(value);
      break;

    // ── Misc Stats (generic tick 165) ─────────────────────────────────────
    case TICK_TYPE.LOW_52_WEEK:    // 19
      data.week52Low = normalizePrice(value);
      break;
    case TICK_TYPE.HIGH_52_WEEK:   // 20
      data.week52High = normalizePrice(value);
      break;
    case TICK_TYPE.AVG_VOLUME:     // 21
      data.avgVolume = normalizeNumber(value);
      break;

    // ── Delayed tick types (reqMarketDataType(4) fallback for indexes) ────
    // IB sends these instead of live types when a real-time subscription is
    // absent. VIX/VVIX always receive delayed ticks because they require a
    // separate CBOE index subscription.
    case TICK_TYPE.DELAYED_BID:         // 66
      if (data.lastIsCalculated) data.last = null;
      data.bid = normalizePrice(value);
      data.lastIsCalculated = false;
      break;
    case TICK_TYPE.DELAYED_ASK:         // 67
      if (data.lastIsCalculated) data.last = null;
      data.ask = normalizePrice(value);
      data.lastIsCalculated = false;
      break;
    case TICK_TYPE.DELAYED_LAST:        // 68
      applyLastTrade(data, value);
      break;
    case TICK_TYPE.DELAYED_HIGH:        // 72
      data.high = normalizePrice(value);
      break;
    case TICK_TYPE.DELAYED_LOW:         // 73
      data.low = normalizePrice(value);
      break;
    case TICK_TYPE.DELAYED_VOLUME:      // 74
      data.volume = normalizeNumber(value);
      break;
    case TICK_TYPE.DELAYED_CLOSE:       // 75
      data.close = normalizePrice(value);
      break;
    case TICK_TYPE.DELAYED_OPEN:        // 76
      data.open = normalizePrice(value);
      break;

    default:
      break;
  }

  rememberOptionSessionMark(data);

  if (data.last == null) {
    updateDerivedLast(data);
  }

  // ── Stale frozen LAST detection for options ──
  // IB with reqMarketDataType(4) sends frozen LAST = yesterday's close before
  // live ticks arrive. For options (symbol contains "_"), if LAST equals CLOSE
  // and bid/ask indicate a very different price (>20% divergence), replace LAST
  // with bid/ask midpoint. Stocks are excluded — last=close is normal after hours.
  if (
    data.last != null &&
    data.close != null &&
    data.last === data.close &&
    data.bid != null &&
    data.ask != null &&
    isOptionSymbol(data.symbol)
  ) {
    const mid = (data.bid + data.ask) / 2;
    const divergence = Math.abs(mid - data.last) / data.last;
    if (divergence > 0.20) {
      if (data.sessionLast === data.close) data.sessionLast = null;
      data.last = Number(mid.toFixed(4));
      data.lastIsCalculated = true;
    }
  }

  restoreOptionSessionMark(data);
  data.timestamp = new Date().toISOString();
}

/* ─── Option computation (tickOptionComputation) ───────────── */

const BID_COMPUTATION = new Set([10, 80]);
const ASK_COMPUTATION = new Set([11, 81]);
const LAST_COMPUTATION = new Set([12, 82]);
const MODEL_COMPUTATION = new Set([13, 83]);

// IB "not computed" sentinels: -2 for the greeks (delta can legitimately be
// -1 on a deep ITM put), -1 for IV / prices / dividends, DBL_MAX for either.
function greekValue(v) {
  return typeof v === "number" && !isSentinel(v) && v !== -2 ? v : null;
}

function nonNegativeValue(v) {
  return typeof v === "number" && !isSentinel(v) && v >= 0 ? v : null;
}

/**
 * Apply one tickOptionComputation to an option's PriceData. Returns true when
 * the payload changed (caller rebroadcasts).
 *
 * Bid/ask computations carry only the IV implied by that side. The last-trade
 * computation fills greeks until IB's model tick arrives; the model tick owns
 * every greek plus the theoretical price and PV dividend.
 */
export function applyOptionComputation(data, tickType, values) {
  const { impliedVol, delta, optPrice, pvDividend, gamma, vega, theta, undPrice } = values;
  if (BID_COMPUTATION.has(tickType) || ASK_COMPUTATION.has(tickType)) {
    const iv = nonNegativeValue(impliedVol);
    if (iv == null) return false;
    if (BID_COMPUTATION.has(tickType)) data.bidIv = iv;
    else data.askIv = iv;
    return true;
  }

  const isModel = MODEL_COMPUTATION.has(tickType);
  if (!isModel && !LAST_COMPUTATION.has(tickType)) return false;
  if (!isModel && data.delta !== null) return false;

  let wrote = false;
  const assign = (field, value) => {
    if (value != null) {
      data[field] = value;
      wrote = true;
    }
  };
  assign("delta", greekValue(delta));
  assign("gamma", greekValue(gamma));
  assign("theta", greekValue(theta));
  assign("vega", greekValue(vega));
  assign("impliedVol", nonNegativeValue(impliedVol));
  assign("undPrice", nonNegativeValue(undPrice));
  if (isModel) {
    assign("optPrice", nonNegativeValue(optPrice));
    assign("pvDividend", nonNegativeValue(pvDividend));
  }
  return wrote;
}

/* ─── Fundamentals (tickString type 47) ─────────────────────── */

/**
 * IB sentinel for "no value" — DBL_MAX or values > 1e300.
 */
function isSentinel(v) {
  return !Number.isFinite(v) || Math.abs(v) > 1e300;
}

export function createFundamentalsData(symbol) {
  return {
    symbol,
    peRatio: null,
    eps: null,
    dividendYield: null,
    week52High: null,
    week52Low: null,
    priceBookRatio: null,
    roe: null,
    revenue: null,
    timestamp: new Date().toISOString(),
  };
}

/**
 * IB fundamental ratios arrive as semicolon-delimited key=value pairs:
 *   "PEEXCLXOR=25.3;YIELD=1.5;NHIG=185.0;NLOW=120.5;..."
 *
 * Known keys:
 *   PEEXCLXOR  — P/E excluding extraordinary items
 *   TTMEPSXCLX — Trailing 12m EPS excl extra
 *   YIELD      — Dividend yield (%)
 *   NHIG       — 52-week high
 *   NLOW       — 52-week low
 *   MKTCAP     — Market cap (millions)
 *   PRICE2BK   — Price/book ratio
 *   TTMROEPCT  — Trailing 12m ROE (%)
 *   TTMREV     — Trailing 12m revenue
 */
const FUNDAMENTAL_FIELD_MAP = {
  PEEXCLXOR: "peRatio",
  TTMEPSXCLX: "eps",
  YIELD: "dividendYield",
  NHIG: "week52High",
  NLOW: "week52Low",
  PRICE2BK: "priceBookRatio",
  TTMROEPCT: "roe",
  TTMREV: "revenue",
};

export function parseFundamentalRatios(data, fundString) {
  if (typeof fundString !== "string" || fundString.length === 0) return false;

  const pairs = fundString.split(";");
  let updated = false;

  for (const pair of pairs) {
    const eqIdx = pair.indexOf("=");
    if (eqIdx < 1) continue;
    const key = pair.substring(0, eqIdx).trim();
    const field = FUNDAMENTAL_FIELD_MAP[key];
    if (!field) continue;

    const val = parseFloat(pair.substring(eqIdx + 1));
    if (isSentinel(val)) continue;

    data[field] = val;
    updated = true;
  }

  if (updated) {
    data.timestamp = new Date().toISOString();
  }
  return updated;
}

/* ─── RT Volume (tickString type 48 / 77, generic tick 233) ───── */

/**
 * IB RTVolume / RT Trade Volume string:
 *   lastPrice;lastSize;lastTime;totalVolume;vwap;singleTrade
 * Only totalVolume is recoverable here. The payload has no session high/low —
 * those stay tickPrice 6/7 (or delayed 72/73). Empty or unparseable volume
 * returns null so a prior tickSize VOLUME is not wiped.
 */
export function parseRtVolume(value) {
  if (typeof value !== "string" || value.length === 0) return null;
  const parts = value.split(";");
  if (parts.length < 4) return null;
  const volumeRaw = parts[3].trim();
  if (volumeRaw === "") return null;
  return normalizeNumber(Number(volumeRaw));
}

export function updatePriceFromTickString(data, tickType, value) {
  switch (tickType) {
    case TICK_TYPE.RT_VOLUME:       // 48 — generic tick 233
    case TICK_TYPE.RT_TRD_VOLUME: { // 77
      const volume = parseRtVolume(value);
      if (volume == null) return false;
      data.volume = volume;
      data.timestamp = new Date().toISOString();
      return true;
    }
    default:
      return false;
  }
}

export function updatePriceFromTickSize(data, sizeType, value) {
  switch (sizeType) {
    case TICK_TYPE.BID_SIZE:
      data.bidSize = normalizeNumber(value);
      break;
    case TICK_TYPE.ASK_SIZE:
      data.askSize = normalizeNumber(value);
      break;
    case TICK_TYPE.VOLUME:
      data.volume = normalizeNumber(value);
      break;
    case TICK_TYPE.DELAYED_BID_SIZE:    // 69
      data.bidSize = normalizeNumber(value);
      break;
    case TICK_TYPE.DELAYED_ASK_SIZE:    // 70
      data.askSize = normalizeNumber(value);
      break;
    case TICK_TYPE.DELAYED_VOLUME:      // 74
      data.volume = normalizeNumber(value);
      break;
    case TICK_TYPE.LAST_SIZE:
      break;
    default:
      break;
  }

  data.timestamp = new Date().toISOString();
}
