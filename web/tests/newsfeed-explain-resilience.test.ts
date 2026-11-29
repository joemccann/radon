import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RadonApiError } from "@/lib/radonApi";

const { editorialReview } = vi.hoisted(() => ({ editorialReview: vi.fn() }));
vi.mock("@/lib/humanizer", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/humanizer")>(),
  assertHumanizedCopy: editorialReview,
}));

const { chat } = vi.hoisted(() => ({ chat: vi.fn() }));
vi.mock("@/lib/llm/provider", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/llm/provider")>();
  return { ...actual, chat };
});

const { readExplainCache, writeExplainCache } = vi.hoisted(() => ({
  readExplainCache: vi.fn(async () => null),
  writeExplainCache: vi.fn(async () => {}),
}));
vi.mock("@/lib/newsfeedExplainCache", () => ({ readExplainCache, writeExplainCache }));

const PNG = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

function widePng(): Uint8Array {
  const bytes = new Uint8Array(24);
  bytes.set(PNG, 0);
  bytes.set([0x00, 0x00, 0x00, 0x0d, 0x49, 0x48, 0x44, 0x52], 8);
  const side = 10_000;
  bytes[16] = (side >>> 24) & 255;
  bytes[17] = (side >>> 16) & 255;
  bytes[18] = (side >>> 8) & 255;
  bytes[19] = side & 255;
  bytes[20] = (side >>> 24) & 255;
  bytes[21] = (side >>> 16) & 255;
  bytes[22] = (side >>> 8) & 255;
  bytes[23] = side & 255;
  return bytes;
}

const chartPost = {
  postId: "research-msi-2026-11-29",
  title: "Morgan Stanley on MSI",
  content: "Morgan Stanley rates MSI Overweight. The series since early 2025 is shaded positive and negative around dashed threshold bands. Equal-weight, Not-Rated and Underweight appear in the note.",
  imageUrls: [] as string[],
};

const chartUrls = Array.from({ length: 6 }, (_, index) => `https://media.radon.run/msi-${index}.png`);

const clean = "Morgan Stanley kept MSI Overweight. The series since early 2025 stays inside the dashed bands.";

beforeEach(() => {
  vi.clearAllMocks();
  readExplainCache.mockResolvedValue(null);
  writeExplainCache.mockResolvedValue(undefined);
  editorialReview.mockResolvedValue({ score: 100, findings: [], qualitative: [] });
  chat.mockResolvedValue({ text: clean, provider: "anthropic", model: "claude-opus-5" });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

async function explain(imageUrls = chartPost.imageUrls) {
  const { explainNewsfeedPost, resetExplainSingleFlight } = await import("@/lib/newsfeedExplainGenerate");
  resetExplainSingleFlight();
  return explainNewsfeedPost({ ...chartPost, imageUrls }, { signal: new AbortController().signal, onStage: () => {} });
}

describe("newsfeed explain resilience", () => {
  it("explains a multi-chart post from text when every chart is too large", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(widePng(), { headers: { "content-type": "image/png" } })));
    const result = await explain(chartUrls);
    expect(result.explanation).toBe(clean);
    expect(result.hasImage).toBe(false);
    const blocks = chat.mock.calls[0][0].messages[0].content as Array<{ type: string }>;
    expect(blocks.some((block) => block.type === "image")).toBe(false);
    expect(writeExplainCache).toHaveBeenCalledOnce();
  });

  it("drops a gateway image rejection and explains from the written post", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(PNG, { headers: { "content-type": "image/png" } })));
    const seen: boolean[] = [];
    chat.mockImplementation(async (request: { messages: Array<{ content: Array<{ type: string }> }> }) => {
      const hasImage = request.messages[0].content.some((block) => block.type === "image");
      seen.push(hasImage);
      if (hasImage) throw new RadonApiError(413, { code: "request_too_large" });
      return { text: clean, provider: "anthropic", model: "claude-opus-5" };
    });
    const result = await explain(chartUrls.slice(0, 2));
    expect(seen).toEqual([true, false]);
    expect(result.explanation).toBe(clean);
    expect(result.hasImage).toBe(false);
    expect(chat.mock.calls.length).toBeGreaterThan(1);
    expect(writeExplainCache).toHaveBeenCalledWith(expect.objectContaining({ hasImage: false, explanation: clean }));
  });

  it("retries a malformed gateway body and still explains", async () => {
    const result = await explainWith(() => {
      chat
        .mockRejectedValueOnce(new Error("Model gateway response is malformed or incomplete"))
        .mockResolvedValueOnce({ text: clean, provider: "xai", model: "grok-latest" });
    });
    expect(result.explanation).toBe(clean);
    expect(chat).toHaveBeenCalledTimes(2);
    expect(writeExplainCache).toHaveBeenCalledOnce();
  });

  it("retries one timeout and does not cache a timeout that never returns text", async () => {
    const timed = await explainWith(() => {
      chat
        .mockRejectedValueOnce(new DOMException("The operation timed out", "TimeoutError"))
        .mockResolvedValueOnce({ text: clean, provider: "anthropic", model: "claude-opus-5" });
    });
    expect(timed.explanation).toBe(clean);
    writeExplainCache.mockClear();
    chat.mockReset();
    chat.mockRejectedValue(new DOMException("The operation timed out", "TimeoutError"));
    const { ExplainFailure } = await import("@/lib/newsfeedExplain");
    await expect(explain()).rejects.toMatchObject({ code: "timeout" });
    expect(writeExplainCache).not.toHaveBeenCalled();
    expect(ExplainFailure).toBeTruthy();
  });

  it("publishes cleaned copy when the model returns fenced JSON, an em dash, a disclaimer, and a buy line", async () => {
    chat.mockResolvedValue({
      text: "```json\n{\"explanation\":\"Morgan Stanley kept MSI Overweight. The series since early 2025 stays inside the dashed bands \\u2014 a range. This is not investment advice. Buy the shares.\"}\n```",
      provider: "anthropic",
      model: "claude-opus-5",
    });
    const result = await explain();
    expect(result.explanation).toMatch(/dashed bands/);
    expect(result.explanation).not.toMatch(/investment advice|Buy the shares|\u2014/);
    expect(writeExplainCache).toHaveBeenCalledWith(expect.objectContaining({ explanation: result.explanation }));
  });

  it("keeps a locally clean draft when the reviewer returns malformed JSON", async () => {
    editorialReview.mockRejectedValue(new Error("Humanizer review is malformed"));
    const result = await explain();
    expect(result.explanation).toBe(clean);
    expect(writeExplainCache).toHaveBeenCalledOnce();
  });

  it("does not cache a draft that only tells the reader to buy", async () => {
    chat.mockResolvedValue({ text: "Buy the shares.", provider: "anthropic", model: "claude-opus-5" });
    const { ExplainFailure } = await import("@/lib/newsfeedExplain");
    await expect(explain()).rejects.toBeInstanceOf(ExplainFailure);
    expect(writeExplainCache).not.toHaveBeenCalled();
  });
});

async function explainWith(arrange: () => void) {
  arrange();
  return explain();
}
