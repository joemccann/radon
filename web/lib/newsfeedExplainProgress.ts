/**
 * Wire contract and progress model for the streamed newsfeed explanation.
 * Shared by the route (which writes the events) and NewsfeedExplain (which
 * reads them), so the stage vocabulary lives in one place.
 */

export type ExplainStage = "queued" | "loading" | "drafting" | "checking";

/** Route wall clock for one explanation. Headers stream immediately. */
export const EXPLAIN_BUDGET_MS = 90_000;
/** The browser gives the server its full budget plus time for the final frame. */
export const EXPLAIN_CLIENT_TIMEOUT_MS = EXPLAIN_BUDGET_MS + 10_000;
/** Image fetches stop here so a hung chart cannot consume the draft. */
export const EXPLAIN_IMAGE_BUDGET_MS = 6_000;
/** First model attempt. Gives the gateway multi-provider ladder room while leaving space for text fallback + review. */
export const EXPLAIN_DRAFT_BUDGET_MS = 48_000;
/** Text-only attempt after charts are dropped or the vision call fails/is rejected. */
export const EXPLAIN_TEXT_BUDGET_MS = 28_000;
/** Editorial review. A miss here publishes the locally checked draft. */
export const EXPLAIN_REVIEW_BUDGET_MS = 8_000;

/** Safe sentences the browser may show. Anything else becomes `failed`. */
export const EXPLAIN_COPY = {
  failed: "Could not explain this post. Try again.",
  timeout: "Explanation timed out. Try again.",
  busy: "Explain is busy. Try again shortly.",
  unexplainable: "Could not explain this post from the text available.",
  invalid: "The explanation came back unreadable. Try again.",
  auth: "Sign in again to explain this post.",
  tooLong: "News item is too long.",
} as const;

const EXPLAIN_CLIENT_MESSAGES = new Set<string>(Object.values(EXPLAIN_COPY));

export function explainClientMessage(value: unknown): string {
  return typeof value === "string" && EXPLAIN_CLIENT_MESSAGES.has(value) ? value : EXPLAIN_COPY.failed;
}

export function encodeExplainEvent(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}
