/**
 * Prior-close rollover epochs.
 *
 * IB reports the previous session's close (tick type 9) when a market-data
 * line opens and does not reliably re-send it when the trading day rolls. A
 * line opened overnight (a 01:00 ET deploy) therefore kept the close from two
 * sessions back all day: ANTQ 2026-12-16 read -6.79% against 8.54 while IB
 * answered a new request with 7.67.
 *
 * A line opened in an earlier epoch is re-requested. The first boundary sits
 * just after the 04:00 ET pre-market open. The second, just before the regular
 * open, covers a close IB had not rolled by then.
 */
const PRE_MARKET_MIN = 4 * 60 + 5; // 04:05 ET
const PRE_OPEN_MIN = 9 * 60 + 25; // 09:25 ET

const etClock = new Intl.DateTimeFormat("en-CA", {
  timeZone: "America/New_York",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

/** Opaque key that changes at 04:05 and 09:25 ET each day.
 *  @param {number} now epoch ms */
export function closeEpoch(now) {
  const parts = Object.fromEntries(etClock.formatToParts(now).map((p) => [p.type, p.value]));
  const minutes = Number(parts.hour) * 60 + Number(parts.minute);
  const day = Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day)) / 86_400_000;
  // Before the first boundary the previous day's session epoch is still current.
  if (minutes < PRE_MARKET_MIN) return `${day - 1}:session`;
  return minutes < PRE_OPEN_MIN ? `${day}:pre` : `${day}:session`;
}
