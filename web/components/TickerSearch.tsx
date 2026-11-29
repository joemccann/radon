"use client";

import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from "react";
import { createReconnectStrategy, type ReconnectState } from "@/lib/reconnectStrategy";
import { useDismissablePopover } from "@/lib/useDismissablePopover";
import { useWatchlist } from "@/lib/useWatchlist";
import { useRealtimeAuth } from "@/lib/RealtimeAuthContext";
import { buildAuthenticatedWebSocketUrl, resolveRealtimeWebSocketUrl } from "@/lib/realtimeSocketAuth";
import StarToggle from "@/components/StarToggle";
import { demoSymbolHash } from "@/lib/demo/fixtures/market";
import { isFuturesRoot } from "@/lib/futuresSymbols";
import { isIndexSymbol } from "@/lib/indexSymbols";

type SearchResult = {
  conId: number;
  symbol: string;
  secType: string;
  primaryExchange: string;
  currency: string;
  derivativeSecTypes?: string[];
  /** IB contract description (company name); absent on older gateways. */
  description?: string;
  /** Other venues listing the same symbol, folded into this row. */
  alsoExchanges?: string[];
};

/** One row per symbol + type: selection navigates by symbol, so a second
 *  listing (NVS on TSE and NYSE) is the same destination. The USD listing
 *  leads; the others are named on the row. */
export function foldListings(results: SearchResult[]): SearchResult[] {
  const groups = new Map<string, SearchResult[]>();
  for (const r of results) {
    const key = `${r.symbol}|${r.secType}`;
    const group = groups.get(key);
    if (group) group.push(r);
    else groups.set(key, [r]);
  }
  return Array.from(groups.values()).map((group) => {
    const lead = group.find((r) => r.currency === "USD") ?? group[0];
    const also = group.filter((r) => r !== lead).map((r) => r.primaryExchange).filter(Boolean);
    return also.length > 0 ? { ...lead, alsoExchanges: also } : lead;
  });
}

type TickerSearchProps = {
  onSelect: (symbol: string) => void;
  placeholder?: string;
  className?: string;
  /** Accessible name for the combobox (placeholders are not names). */
  ariaLabel?: string;
  /** Fired when the user attempts a search while IB Gateway is unreachable. */
  onSearchUnavailable?: () => void;
};

const MAX_RESULTS = 10;
const DEBOUNCE_MS = 200;
const ALLOWED_SEC_TYPES = new Set(["STK", "IND", "FUT"]);
const DEMO_SEARCH_SYMBOLS = [
  "AAPL", "AMAT", "AMD", "COIN", "GOOG", "META", "MSFT", "NEM",
  "NVDA", "QQQ", "SNDK", "SPY", "TSLA", "VIX",
];

function demoSearchResults(pattern: string): SearchResult[] {
  const normalized = pattern.trim().toUpperCase();
  if (!/^[A-Z][A-Z.]{0,9}$/.test(normalized)) return [];
  const symbols = [
    normalized,
    ...DEMO_SEARCH_SYMBOLS.filter((symbol) => symbol !== normalized && symbol.startsWith(normalized)),
  ].slice(0, MAX_RESULTS);
  return symbols.map((symbol) => {
    const secType = isFuturesRoot(symbol) ? "FUT" : isIndexSymbol(symbol) ? "IND" : "STK";
    return {
      conId: demoSymbolHash(symbol),
      symbol,
      secType,
      primaryExchange: secType === "FUT" ? "CME" : secType === "IND" ? "CBOE" : "SMART",
      currency: "USD",
      ...(secType === "STK" ? { derivativeSecTypes: ["OPT"] } : {}),
    };
  });
}

const TickerSearch = forwardRef<HTMLInputElement, TickerSearchProps>(
  function TickerSearch(
    { onSelect, placeholder = "Search ticker...", className, ariaLabel = "Search ticker", onSearchUnavailable },
    ref,
  ) {
    const demoMode = process.env.NEXT_PUBLIC_RADON_DEMO === "1";
    const inputRef = useRef<HTMLInputElement>(null);
    const wsRef = useRef<WebSocket | null>(null);
    const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const dropdownRef = useRef<HTMLDivElement>(null);
    const containerRef = useRef<HTMLDivElement>(null);
    const reconnectStrategyRef = useRef<ReconnectState>(
      createReconnectStrategy({ maxMs: 16000, maxAttempts: 0 }),
    );
    const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(
      null,
    );
    const mountedRef = useRef(true);
    const connectingRef = useRef(false);
    const pendingPatternRef = useRef<string | null>(null);
    const activePatternRef = useRef("");
    const getRealtimeToken = useRealtimeAuth();
    const getRealtimeTokenRef = useRef(getRealtimeToken);
    getRealtimeTokenRef.current = getRealtimeToken;

    const [query, setQuery] = useState("");
    const [results, setResults] = useState<SearchResult[]>([]);
    const mixedTypes = new Set(results.map((r) => r.secType)).size > 1;
    const [activeIndex, setActiveIndex] = useState(-1);
    const [isOpen, setIsOpen] = useState(false);
    const [loading, setLoading] = useState(false);
    const [watchBusy, setWatchBusy] = useState<Set<string>>(new Set());

    const { isWatched, toggleWatch } = useWatchlist();

    const handleToggleWatch = useCallback(
      async (symbol: string) => {
        const key = symbol.toUpperCase();
        setWatchBusy((prev) => new Set(prev).add(key));
        try {
          await toggleWatch(symbol);
        } catch {
          // hook already rolled back the optimistic state
        } finally {
          setWatchBusy((prev) => {
            const next = new Set(prev);
            next.delete(key);
            return next;
          });
        }
      },
      [toggleWatch],
    );

    useImperativeHandle(ref, () => inputRef.current!, []);

    const openTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const searchTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
    const connectGenRef = useRef(0);

    const armSearchTimeout = useCallback(() => {
      if (searchTimeoutRef.current) clearTimeout(searchTimeoutRef.current);
      // 8s: a dropped or silent WS search response must exit the loading state.
      searchTimeoutRef.current = setTimeout(() => {
        searchTimeoutRef.current = null;
        if (!mountedRef.current) return;
        setLoading(false);
      }, 8_000);
    }, []);

    const connectWs = useCallback(() => {
      if (demoMode) return;
      if (!mountedRef.current) return;
      if (connectingRef.current) return;
      if (
        wsRef.current &&
        (wsRef.current.readyState === WebSocket.OPEN ||
          wsRef.current.readyState === WebSocket.CONNECTING)
      ) {
        return;
      }

      try {
        connectingRef.current = true;
        const gen = ++connectGenRef.current;
        if (openTimerRef.current) clearTimeout(openTimerRef.current);
        openTimerRef.current = setTimeout(() => {
          openTimerRef.current = null;
          if (!connectingRef.current || connectGenRef.current !== gen) return;
          connectGenRef.current += 1;
          connectingRef.current = false;
          const stalled = wsRef.current;
          wsRef.current = null;
          if (stalled) {
            stalled.onclose = null;
            stalled.onerror = null;
            try { stalled.close(); } catch { /* ignore */ }
          }
          if (!mountedRef.current) return;
          if (pendingPatternRef.current) {
            setResults([]);
            setLoading(false);
            onSearchUnavailable?.();
          }
          const strategy = reconnectStrategyRef.current;
          if (strategy.canRetry()) {
            reconnectTimerRef.current = setTimeout(connectWs, strategy.nextDelay());
          }
        }, 10_000);
        void buildAuthenticatedWebSocketUrl(resolveRealtimeWebSocketUrl(), getRealtimeTokenRef.current)
          .then((url) => {
            if (!mountedRef.current || connectGenRef.current !== gen) return;
            const ws = new WebSocket(url);
            wsRef.current = ws;

            ws.onopen = () => {
              if (openTimerRef.current) { clearTimeout(openTimerRef.current); openTimerRef.current = null; }
              connectingRef.current = false;
              if (!mountedRef.current) {
                ws.close();
                return;
              }
              reconnectStrategyRef.current.reset();

              // If a search was attempted while WS was down, fire it now
              if (pendingPatternRef.current) {
                const pattern = pendingPatternRef.current;
                pendingPatternRef.current = null;
                ws.send(JSON.stringify({ action: "search", pattern }));
                armSearchTimeout();
              }
            };

            ws.onmessage = (event) => {
              if (!mountedRef.current) return;
              try {
                const data = JSON.parse(event.data);
                if (data.type === "ping") {
                  if (ws.readyState === WebSocket.OPEN) {
                    ws.send(JSON.stringify({ action: "pong" }));
                  }
                  return;
                }
                if (data.type === "searchResults") {
                  const responsePattern = typeof data.pattern === "string" ? data.pattern.trim().toUpperCase() : "";
                  if (!responsePattern || responsePattern !== activePatternRef.current) return;
                  if (searchTimeoutRef.current) { clearTimeout(searchTimeoutRef.current); searchTimeoutRef.current = null; }
                  const filtered: SearchResult[] = foldListings(
                    (data.results ?? []).filter((r: SearchResult) => ALLOWED_SEC_TYPES.has(r.secType)),
                  ).slice(0, MAX_RESULTS);
                  setResults(filtered);
                  setActiveIndex(-1);
                  setLoading(false);
                  if (data.disconnected === true) {
                    onSearchUnavailable?.();
                  }
                }
              } catch {
                // ignore non-JSON or irrelevant messages
              }
            };

            ws.onclose = () => {
              if (openTimerRef.current) { clearTimeout(openTimerRef.current); openTimerRef.current = null; }
              if (searchTimeoutRef.current) { clearTimeout(searchTimeoutRef.current); searchTimeoutRef.current = null; }
              connectingRef.current = false;
              if (!mountedRef.current) return;
              wsRef.current = null;
              // A search queued behind this (now failed) connection attempt
              // will not resolve promptly — tell the operator instead of
              // spinning silently. The pattern stays queued for the retry.
              if (pendingPatternRef.current) {
                setResults([]);
                setLoading(false);
                onSearchUnavailable?.();
              }
              // Reconnect with exponential backoff
              const strategy = reconnectStrategyRef.current;
              if (strategy.canRetry()) {
                const delay = strategy.nextDelay();
                reconnectTimerRef.current = setTimeout(connectWs, delay);
              }
            };

            ws.onerror = () => {
              connectingRef.current = false;
              // onclose will fire after onerror — reconnect handled there
              ws.close();
            };
          })
          .catch(() => {
            connectingRef.current = false;
            if (!mountedRef.current) return;
            setLoading(false);
            onSearchUnavailable?.();
            const strategy = reconnectStrategyRef.current;
            if (strategy.canRetry()) {
              const delay = strategy.nextDelay();
              reconnectTimerRef.current = setTimeout(connectWs, delay);
            }
          });
      } catch {
        connectingRef.current = false;
        // setTimeout fallback if constructor throws
        const strategy = reconnectStrategyRef.current;
        if (strategy.canRetry()) {
          const delay = strategy.nextDelay();
          reconnectTimerRef.current = setTimeout(connectWs, delay);
        }
      }
    }, [armSearchTimeout, demoMode, onSearchUnavailable]);

    // Deliberately no eager connect on mount: this component remounts on every
    // App Router navigation (Header lives in the per-page WorkspaceShell, and
    // stays mounted-but-hidden on the mobile shell), so a mount-time connect
    // fetched a fresh ws-ticket and opened a fresh relay socket on every page
    // change. The socket now opens on first focus; a search dispatched before
    // it opens is queued in pendingPatternRef and fires on open.
    // Pin: web/tests/ticker-search-lazy-connect.test.tsx.
    useEffect(() => {
      mountedRef.current = true;
      return () => {
        mountedRef.current = false;
        if (reconnectTimerRef.current) clearTimeout(reconnectTimerRef.current);
        if (debounceRef.current) clearTimeout(debounceRef.current);
        if (openTimerRef.current) clearTimeout(openTimerRef.current);
        if (searchTimeoutRef.current) clearTimeout(searchTimeoutRef.current);
        connectingRef.current = false;
        if (wsRef.current) {
          wsRef.current.onclose = null; // prevent reconnect on unmount
          if (wsRef.current.readyState === WebSocket.OPEN) {
            wsRef.current.close();
          }
          wsRef.current = null;
        }
      };
    }, [connectWs]);

    /*  Search dispatch (debounced)                                        */
    const dispatchSearch = useCallback(
      (pattern: string) => {
        if (debounceRef.current) clearTimeout(debounceRef.current);

        if (!pattern.trim()) {
          if (searchTimeoutRef.current) { clearTimeout(searchTimeoutRef.current); searchTimeoutRef.current = null; }
          activePatternRef.current = "";
          setResults([]);
          setLoading(false);
          setIsOpen(false);
          pendingPatternRef.current = null;
          return;
        }

        setLoading(true);
        setIsOpen(true);
        activePatternRef.current = pattern.trim().toUpperCase();

        debounceRef.current = setTimeout(() => {
          if (demoMode) {
            setResults(demoSearchResults(pattern));
            setLoading(false);
            pendingPatternRef.current = null;
            return;
          }
          const ws = wsRef.current;
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ action: "search", pattern: pattern.trim() }));
            pendingPatternRef.current = null;
            armSearchTimeout();
          } else if (connectingRef.current) {
            // First-focus connect still in flight (lazy connect) — keep the
            // spinner; the queued pattern fires on open, and onclose surfaces
            // the failure if the attempt dies.
            pendingPatternRef.current = pattern.trim();
          } else {
            // WS not ready — relay (or upstream IB) is unreachable. Surface that.
            pendingPatternRef.current = pattern.trim();
            setResults([]);
            setLoading(false);
            onSearchUnavailable?.();
            connectWs();
          }
        }, DEBOUNCE_MS);
      },
      [armSearchTimeout, connectWs, demoMode, onSearchUnavailable],
    );

    const handleSelect = useCallback(
      (symbol: string) => {
        setQuery(symbol);
        setIsOpen(false);
        setResults([]);
        setActiveIndex(-1);
        onSelect(symbol);
      },
      [onSelect],
    );

    const handleKeyDown = useCallback(
      (e: React.KeyboardEvent<HTMLInputElement>) => {
        if (!isOpen || results.length === 0) {
          if (e.key === "Escape") {
            setIsOpen(false);
          }
          return;
        }

        switch (e.key) {
          case "ArrowDown":
            e.preventDefault();
            setActiveIndex((prev) =>
              prev < results.length - 1 ? prev + 1 : 0,
            );
            break;
          case "ArrowUp":
            e.preventDefault();
            setActiveIndex((prev) =>
              prev > 0 ? prev - 1 : results.length - 1,
            );
            break;
          case "Enter":
            e.preventDefault();
            if (activeIndex >= 0 && activeIndex < results.length) {
              handleSelect(results[activeIndex].symbol);
            }
            break;
          case "Escape":
            e.preventDefault();
            setIsOpen(false);
            setActiveIndex(-1);
            break;
        }
      },
      [isOpen, results, activeIndex, handleSelect],
    );

    /*  Click outside / Escape                                             */
    const dismissDropdown = useCallback(() => {
      setIsOpen(false);
      setActiveIndex(-1);
    }, []);
    useDismissablePopover(containerRef, dismissDropdown);

    /*  Scroll active item into view                                       */
    useEffect(() => {
      if (activeIndex < 0 || !dropdownRef.current) return;
      const items = dropdownRef.current.querySelectorAll("[data-ticker-item]");
      items[activeIndex]?.scrollIntoView({ block: "nearest" });
    }, [activeIndex]);

    const showDropdown = isOpen && query.trim().length > 0;

    return (
      <div ref={containerRef} style={{ position: "relative" }} className={className}>
        {/* Input */}
        <input
          ref={inputRef}
          type="text"
          value={query}
          placeholder={placeholder}
          autoComplete="off"
          spellCheck={false}
          onChange={(e) => {
            const val = e.target.value.toUpperCase();
            setQuery(val);
            dispatchSearch(val);
          }}
          onFocus={() => {
            // Lazy connect: the relay socket opens on first focus, not on
            // mount (mount happens on every route change).
            connectWs();
            if (query.trim() && results.length > 0) setIsOpen(true);
          }}
          onKeyDown={handleKeyDown}
          style={{
            width: "100%",
            padding: "8px 12px",
            minHeight: "44px",
            fontFamily: "var(--font-sans)",
            fontSize: "14px",
            color: "var(--text-primary)",
            backgroundColor: "var(--bg-panel)",
            border: "1px solid var(--border-dim)",
            borderRadius: "var(--radius-sm)",
            transition: "border-color 150ms",
          }}
          onFocusCapture={(e) => {
            (e.target as HTMLInputElement).style.borderColor =
              "var(--border-focus)";
          }}
          onBlurCapture={(e) => {
            (e.target as HTMLInputElement).style.borderColor =
              "var(--border-dim)";
          }}
          aria-label={ariaLabel}
          aria-expanded={showDropdown}
          aria-haspopup="listbox"
          aria-autocomplete="list"
          aria-controls="ticker-search-listbox"
          role="combobox"
          name="ticker-search"
        />

        {/* Dropdown */}
        {showDropdown && (
          <div
            ref={dropdownRef}
            id="ticker-search-listbox"
            role="listbox"
            style={{
              position: "absolute",
              top: "calc(100% + 4px)",
              left: 0,
              right: 0,
              maxHeight: "320px",
              overflowY: "auto",
              backgroundColor: "var(--bg-panel)",
              border: "1px solid var(--border-dim)",
              borderRadius: "4px",
              zIndex: 100,
            }}
          >
            {loading && results.length === 0 && (
              <div
                className="tm"
                style={{
                  padding: "12px 16px",
                  fontFamily: "Inter, sans-serif",
                  fontSize: "12px",
                }}
              >
                Searching...
              </div>
            )}

            {!loading && results.length === 0 && (
              <div
                className="tm"
                style={{
                  padding: "12px 16px",
                  fontFamily: "Inter, sans-serif",
                  fontSize: "12px",
                }}
              >
                No results
              </div>
            )}

            {results.map((r, i) => (
              <div
                key={r.conId}
                data-ticker-item
                role="option"
                aria-selected={i === activeIndex}
                onPointerDown={(e) => {
                  if (e.pointerType !== "touch" && e.pointerType !== "pen") return;
                  e.preventDefault(); // retain focus and suppress compatibility mouse events
                }}
                onPointerUp={(e) => {
                  if (e.pointerType !== "touch" && e.pointerType !== "pen") return;
                  // A pan produces pointercancel instead of pointerup, so a
                  // scroll gesture must not select the result it started on.
                  e.preventDefault();
                  handleSelect(r.symbol);
                }}
                onMouseDown={(e) => {
                  e.preventDefault(); // prevent input blur
                  handleSelect(r.symbol);
                }}
                onMouseEnter={() => setActiveIndex(i)}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "10px",
                  padding: "8px 16px",
                  cursor: "pointer",
                  backgroundColor:
                    i === activeIndex ? "var(--bg-hover)" : "transparent",
                  transition: "background-color 100ms",
                  borderBottom: "1px solid var(--line-grid)",
                }}
              >
                {/* Symbol — prominent */}
                <span
                  style={{
                    fontFamily: "'IBM Plex Mono', monospace",
                    fontSize: "14px",
                    fontWeight: 600,
                    color:
                      i === activeIndex
                        ? "var(--signal-core)"
                        : "var(--text-primary)",
                    minWidth: "72px",
                    letterSpacing: "0.3px",
                  }}
                  data-search-symbol
                >
                  {r.symbol}
                </span>

                {r.description ? (
                  <span
                    style={{
                      fontFamily: "Inter, sans-serif",
                      fontSize: "12px",
                      color: "var(--text-secondary)",
                      minWidth: 0,
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {r.description}
                  </span>
                ) : null}

                {/* secType capsule badge: only when types differ across rows */}
                {mixedTypes ? <span
                  style={{
                    fontFamily: "'IBM Plex Mono', monospace",
                    fontSize: "9px",
                    fontWeight: 500,
                    textTransform: "uppercase",
                    letterSpacing: "0.5px",
                    color: "var(--text-dim, var(--text-secondary))",
                    backgroundColor: "var(--bg-panel-raised)",
                    border: "1px solid var(--line-grid)",
                    borderRadius: "999px",
                    padding: "1px 7px",
                    whiteSpace: "nowrap",
                  }}
                >
                  {r.secType}
                </span> : null}

                {/* Exchange — right-aligned, dimmer */}
                <span
                  style={{
                    fontFamily: "Inter, sans-serif",
                    fontSize: "11px",
                    color: "var(--text-dim, var(--text-secondary))",
                    marginLeft: "auto",
                    opacity: 0.6,
                  }}
                >
                  {r.primaryExchange}
                  {r.alsoExchanges?.length ? ` · also ${r.alsoExchanges.join(", ")}` : ""}
                </span>

                {/* Watchlist star — stop propagation so starring doesn't
                    select the row / navigate to the ticker. */}
                <span
                  onPointerDown={(e) => e.stopPropagation()}
                  onPointerUp={(e) => e.stopPropagation()}
                  onMouseDown={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                  }}
                  onClick={(e) => e.stopPropagation()}
                  style={{ display: "inline-flex" }}
                >
                  <StarToggle
                    active={isWatched(r.symbol)}
                    busy={watchBusy.has(r.symbol.toUpperCase())}
                    onToggle={() => handleToggleWatch(r.symbol)}
                    size="sm"
                  />
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  },
);

TickerSearch.displayName = "TickerSearch";

export default TickerSearch;
