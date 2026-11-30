import { scrubSecrets } from "@/lib/apiContracts";
import { assertHumanizedCopy, assertLocalHumanizer, HumanizerReviewError } from "./humanizer";
import { chat, type LlmContentBlock } from "@/lib/llm/provider";
import { RadonApiError } from "@/lib/radonApi";
import {
  EXPLAIN_THIN_MESSAGE,
  ExplainFailure,
  NEWSFEED_EXPLAIN_SYSTEM,
  explainContentHash,
  isThinExplainInput,
  publishableExplain,
  type NewsfeedExplainInput,
} from "@/lib/newsfeedExplain";
import { readExplainCache, writeExplainCache } from "@/lib/newsfeedExplainCache";
import { loadExplainImageSet, type ExplainImageBlock } from "@/lib/newsfeedExplainImages";
import {
  EXPLAIN_BUDGET_MS,
  EXPLAIN_COPY,
  EXPLAIN_DRAFT_BUDGET_MS,
  EXPLAIN_IMAGE_BUDGET_MS,
  EXPLAIN_REVIEW_BUDGET_MS,
  EXPLAIN_TEXT_BUDGET_MS,
  type ExplainStage,
} from "@/lib/newsfeedExplainProgress";

export type ExplainResult = {
  explanation: string;
  cached: boolean;
  thin: boolean;
  model: string;
  provider: string;
  hasImage: boolean;
};

type ExplainOptions = {
  signal: AbortSignal;
  onStage: (stage: ExplainStage) => void;
  token?: string;
};

const flights = new Map<string, Promise<ExplainResult>>();

export function resetExplainSingleFlight(): void {
  flights.clear();
}

function thinResult(): ExplainResult {
  return {
    explanation: EXPLAIN_THIN_MESSAGE,
    cached: false,
    thin: true,
    model: "",
    provider: "",
    hasImage: false,
  };
}

function callerAbortError(signal: AbortSignal): DOMException {
  const reason = signal.reason;
  if (reason instanceof DOMException) return reason;
  return new DOMException("The operation was aborted", "AbortError");
}

/** A reader who leaves rejects only their wait. The draft keeps its own deadline (REL-327). */
function waitForCaller(flight: Promise<ExplainResult>, signal: AbortSignal): Promise<ExplainResult> {
  if (signal.aborted) return Promise.reject(callerAbortError(signal));
  return new Promise((resolve, reject) => {
    const onAbort = () => reject(callerAbortError(signal));
    signal.addEventListener("abort", onAbort, { once: true });
    flight.then(
      (value) => {
        signal.removeEventListener("abort", onAbort);
        resolve(value);
      },
      (error: unknown) => {
        signal.removeEventListener("abort", onAbort);
        reject(error);
      },
    );
  });
}

function beginFlight(
  key: string,
  work: (signal: AbortSignal, deadline: number) => Promise<ExplainResult>,
): Promise<ExplainResult> {
  const existing = flights.get(key);
  if (existing) return existing;
  const deadline = Date.now() + EXPLAIN_BUDGET_MS;
  const signal = AbortSignal.timeout(EXPLAIN_BUDGET_MS);
  const promise = work(signal, deadline).finally(() => {
    if (flights.get(key) === promise) flights.delete(key);
  });
  flights.set(key, promise);
  return promise;
}

function logExplain(code: string, fields: Record<string, string | number>): void {
  const extra = Object.entries(fields)
    .map(([key, value]) => `${key}=${String(value).replace(/\s+/g, " ").slice(0, 160)}`)
    .join(" ");
  console.error(scrubSecrets(`[newsfeed/explain] code=${code} ${extra}`.slice(0, 500)));
}

function gatewayCode(error: RadonApiError): string {
  if (typeof error.detail !== "object" || !error.detail) return "";
  const code = (error.detail as { code?: unknown }).code;
  return typeof code === "string" ? code : "";
}

function isImageRejection(error: unknown, hadImages: boolean): boolean {
  if (!hadImages || !(error instanceof RadonApiError)) return false;
  if (error.status === 413 || error.status === 422) return true;
  return error.status === 400 && /image|invalid_request|request_too_large/.test(gatewayCode(error));
}

function isTransient(error: unknown): boolean {
  if (error instanceof RadonApiError) return [429, 500, 502, 503].includes(error.status);
  return error instanceof Error && /malformed or incomplete|saturated|ECONNRESET|fetch failed|network/i.test(error.message);
}

function asExplainFailure(error: unknown): ExplainFailure {
  if (error instanceof ExplainFailure) return error;
  if (error instanceof DOMException && error.name === "TimeoutError") {
    return new ExplainFailure("timeout", EXPLAIN_COPY.timeout);
  }
  if (error instanceof RadonApiError && (error.status === 408 || error.status === 504)) {
    return new ExplainFailure("timeout", EXPLAIN_COPY.timeout);
  }
  if (error instanceof RadonApiError && error.status === 429) {
    return new ExplainFailure("rate_limited", EXPLAIN_COPY.busy);
  }
  if (error instanceof Error && /malformed or incomplete/i.test(error.message)) {
    return new ExplainFailure("model_invalid", EXPLAIN_COPY.invalid);
  }
  return new ExplainFailure("model_failed", EXPLAIN_COPY.failed);
}

function pause(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) return Promise.reject(callerAbortError(signal));
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      reject(callerAbortError(signal));
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

async function draftWithRetry(
  input: NewsfeedExplainInput,
  images: ExplainImageBlock[],
  signal: AbortSignal,
  deadline: number,
  budgetMs: number,
): Promise<{ text: string; model: string; provider: string }> {
  const budgets = [budgetMs, budgetMs];
  let last: unknown;
  for (let attempt = 0; attempt < budgets.length; attempt += 1) {
    if (signal.aborted) throw callerAbortError(signal);
    const timeoutMs = Math.min(budgets[attempt], deadline - Date.now() - 1_000);
    if (timeoutMs < 3_000) break;
    try {
      const result = await chat({
        system: NEWSFEED_EXPLAIN_SYSTEM,
        messages: [{
          role: "user",
          content: [
            ...images,
            { type: "text", text: JSON.stringify({ title: input.title, content: input.content }) },
          ] as LlmContentBlock[],
        }],
        reasoningEffort: "low",
        maxTokens: 700,
        timeoutMs,
        signal,
      });
      return { text: result.text, model: result.model, provider: result.provider };
    } catch (error) {
      last = error;
      if (signal.aborted || isImageRejection(error, images.length > 0) || !isTransient(error)) break;
      if (attempt === budgets.length - 1) break;
      await pause(attempt === 0 ? 80 : 240, signal);
    }
  }
  throw last ?? new ExplainFailure("timeout", EXPLAIN_COPY.timeout);
}

async function draftExplanation(
  input: NewsfeedExplainInput,
  contentHash: string,
  { signal, onStage, token }: ExplainOptions,
  deadline: number,
): Promise<ExplainResult> {
  onStage("loading");
  if (input.truncated) logExplain("content_truncated", { postId: input.postId });
  let images: ExplainImageBlock[] = [];
  if (input.imageUrls.length > 0) {
    try {
      const imageSignal = AbortSignal.any([signal, AbortSignal.timeout(EXPLAIN_IMAGE_BUDGET_MS)]);
      const loaded = await loadExplainImageSet(input.imageUrls, { token, signal: imageSignal });
      images = loaded.images;
      if (loaded.skipped > 0) {
        logExplain("image_degraded", { postId: input.postId, skipped: loaded.skipped, admitted: images.length });
      }
    } catch (error) {
      if (signal.aborted) throw error;
      images = [];
      logExplain("image_degraded", { postId: input.postId, skipped: input.imageUrls.length, admitted: 0 });
    }
  }
  if (signal.aborted) throw callerAbortError(signal);
  if (input.title.length + input.content.length < 40 && images.length === 0) {
    return thinResult();
  }
  onStage("drafting");
  let drafted: { text: string; model: string; provider: string };
  let hasImage = images.length > 0;
  try {
    drafted = await draftWithRetry(input, images, signal, deadline, EXPLAIN_DRAFT_BUDGET_MS);
  } catch (error) {
    if (!hasImage || signal.aborted) throw asExplainFailure(error);
    logExplain("image_degraded", { postId: input.postId, admitted: images.length, reason: "model" });
    hasImage = false;
    drafted = await draftWithRetry(input, [], signal, deadline, EXPLAIN_TEXT_BUDGET_MS);
  }
  onStage("checking");
  let explanation = publishableExplain(drafted.text);
  if (!explanation) throw new ExplainFailure("unexplainable", EXPLAIN_COPY.unexplainable);
  const reviewBudget = Math.min(EXPLAIN_REVIEW_BUDGET_MS, deadline - Date.now() - 1_000);
  if (reviewBudget >= 3_000) {
    try {
      await assertHumanizedCopy({ content: explanation }, { signal, timeoutMs: reviewBudget });
    } catch (error) {
      if (error instanceof HumanizerReviewError) {
        let stripped = explanation;
        for (const finding of [...error.audit.findings, ...error.audit.qualitative]) {
          if (finding.text) stripped = stripped.split(finding.text).join(" ");
        }
        explanation = publishableExplain(stripped);
      }
      if (!explanation) throw new ExplainFailure("unexplainable", EXPLAIN_COPY.unexplainable);
      try { assertLocalHumanizer({ content: explanation }); } catch {
        throw new ExplainFailure("unexplainable", EXPLAIN_COPY.unexplainable);
      }
      logExplain("review_degraded", {
        postId: input.postId,
        reason: error instanceof HumanizerReviewError ? "rejected" : error instanceof Error ? error.name : "error",
      });
    }
  }
  try {
    await writeExplainCache({
      postId: input.postId,
      contentHash,
      explanation,
      model: drafted.model,
      provider: drafted.provider,
      hasImage,
    });
  } catch (error) {
    logExplain("cache_write", { postId: input.postId, reason: error instanceof Error ? error.name : "error" });
  }
  return {
    explanation,
    cached: false,
    thin: false,
    model: drafted.model,
    provider: drafted.provider,
    hasImage,
  };
}

export async function explainNewsfeedPost(
  input: NewsfeedExplainInput,
  options: ExplainOptions,
): Promise<ExplainResult> {
  const contentHash = explainContentHash(input);
  const cached = await readExplainCache(input.postId, contentHash);
  let cachePassed = false;
  if (cached) {
    try { assertLocalHumanizer({ content: cached.explanation }); cachePassed = true; } catch { /* Regenerate rejected cache entries. */ }
  }
  if (cached && cachePassed) {
    options.onStage("loading");
    return { ...cached, cached: true, thin: false };
  }
  if (isThinExplainInput(input)) return thinResult();
  options.signal.throwIfAborted();
  const flight = beginFlight(`${input.postId}:${contentHash}`, (signal, deadline) =>
    draftExplanation(input, contentHash, { ...options, signal }, deadline),
  );
  return waitForCaller(flight, options.signal);
}
