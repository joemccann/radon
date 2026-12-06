/**
 * PERF-078: a newsfeed cycle must not rewrite stored posts that did not change.
 *
 * radon-newsfeed scrapes every 2 minutes. One new item set `changed` and
 * `upsertPosts` received the whole merged feed (one INSERT per post, chunks
 * of 50). Tagging that new item wrote the feed again. A 60-post file plus
 * one fresh item was 61 statements, then 61 more.
 */
import { describe, expect, it } from "vitest";

const STORED_POSTS = 60;

function storedPost(index: number) {
  return {
    id: `stored-${index}`,
    title: `Stored ${index}`,
    content: "already on the dashboard",
    timestamp: "2026-12-01T12:00:00.000Z",
    timestampMs: Date.parse("2026-12-01T12:00:00.000Z"),
    rawImages: [] as string[],
    images: [] as string[],
    tags: ["MACRO", "RATES", "CREDIT"],
    tags_text: ["MACRO", "RATES", "CREDIT"],
    tags_vision: [] as string[],
    createdAt: "2026-12-01T12:00:00.000Z",
    updatedAt: "2026-12-01T12:00:00.000Z",
  };
}

describe("PERF-078 newsfeed upsert statement budget", () => {
  it("upserts only the new post when 60 stored posts are unchanged", async () => {
    const { runScrapeCycle } = await import("../../scripts/newsfeed/cycle.js");
    const { mergePosts } = await import("../../scripts/newsfeed/store.js");

    const stored = Array.from({ length: STORED_POSTS }, (_, index) => storedPost(index));
    const fresh = {
      id: "fresh-1",
      title: "Fresh post",
      content: "new body",
      timestamp: "2026-12-02T15:00:00.000Z",
      images: [] as string[],
    };
    const upserts: Array<{ n: number; ids: string[] }> = [];

    const result = await runScrapeCycle({
      cycleStartIso: "2026-12-02T15:00:00.000Z",
      loadExistingPosts: async () => stored.map((post) => ({ ...post })),
      scrapePosts: async () => ({ items: [fresh] }),
      mergePosts,
      hydrateLocalImages: async () => false,
      persistPosts: async () => ({ archived: false }),
      pushMedia: async () => ({ ok: true, transferred: 0 }),
      upsertPosts: async (posts: Array<{ id: string }>) => {
        upserts.push({ n: posts.length, ids: posts.map((post) => post.id) });
      },
      hydrateTagsDual: async (posts: Array<{ id: string; tags?: string[] }>) => {
        const row = posts.find((post) => post.id === "fresh-1");
        if (row) row.tags = ["MACRO", "RATES", "FRESH"];
        return true;
      },
      recordServiceHealth: async () => {},
      buildTextTagger: () => ({ tagPost: async () => null }),
      buildVisionTagger: () => null,
      onNewTags: async () => [],
      paths: {
        dataDir: "/tmp/newsfeed-upsert-budget",
        archiveDir: "/tmp/newsfeed-upsert-budget/archive",
        mediaDir: "/tmp/newsfeed-upsert-budget/media",
        postsFile: "/tmp/newsfeed-upsert-budget/posts.json",
        projectRoot: "/tmp/newsfeed-upsert-budget",
        publicRoot: "/tmp/newsfeed-upsert-budget/public",
      },
    });

    expect(result.changed).toBe(true);
    const statements = upserts.reduce((sum, call) => sum + call.n, 0);
    // One INSERT per post per pass. Before: 61 + 61. The fresh post is
    // written once before tags and once after tags. Stored rows stay put.
    expect(statements).toBe(2);
    expect(upserts.map((call) => call.n)).toEqual([1, 1]);
    expect(upserts.every((call) => call.ids.length === 1 && call.ids[0] === "fresh-1")).toBe(true);
  });

  it("upserts a rewritten stored post and leaves the other rows alone", async () => {
    const { runScrapeCycle } = await import("../../scripts/newsfeed/cycle.js");
    const { mergePosts } = await import("../../scripts/newsfeed/store.js");

    const stored = [storedPost(0), storedPost(1), storedPost(2)];
    const edited = {
      ...stored[1],
      title: "Stored 1 revised",
      images: [] as string[],
    };
    const upserts: string[][] = [];

    await runScrapeCycle({
      cycleStartIso: "2026-12-02T15:00:00.000Z",
      loadExistingPosts: async () => stored.map((post) => ({ ...post })),
      scrapePosts: async () => ({ items: [edited] }),
      mergePosts,
      hydrateLocalImages: async () => false,
      persistPosts: async () => ({ archived: false }),
      pushMedia: async () => ({ ok: true, transferred: 0 }),
      upsertPosts: async (posts: Array<{ id: string }>) => {
        upserts.push(posts.map((post) => post.id));
      },
      hydrateTagsDual: async () => false,
      recordServiceHealth: async () => {},
      buildTextTagger: () => null,
      buildVisionTagger: () => null,
      onNewTags: async () => [],
      paths: {
        dataDir: "/tmp/newsfeed-upsert-budget",
        archiveDir: "/tmp/newsfeed-upsert-budget/archive",
        mediaDir: "/tmp/newsfeed-upsert-budget/media",
        postsFile: "/tmp/newsfeed-upsert-budget/posts.json",
        projectRoot: "/tmp/newsfeed-upsert-budget",
        publicRoot: "/tmp/newsfeed-upsert-budget/public",
      },
    });

    expect(upserts).toEqual([["stored-1"]]);
  });

  it("retries every stored post when a dirty write coincides with one new post", async () => {
    // T-622: the unchanged-dirty test only counts calls. Narrowing the
    // recovery to "full feed only when nothing else changed" keeps that
    // count and the clean-cycle budget green, and drops the rows the
    // failed write may not have landed.
    const { runScrapeCycle } = await import("../../scripts/newsfeed/cycle.js");
    const { mergePosts } = await import("../../scripts/newsfeed/store.js");

    const stored = [storedPost(0), storedPost(1), storedPost(2)];
    const fresh = {
      id: "fresh-1",
      title: "Fresh post",
      content: "new body",
      timestamp: "2026-12-02T15:00:00.000Z",
      images: [] as string[],
    };
    const upserts: string[][] = [];
    const state = { dbDirty: true, mediaDirty: false };

    await runScrapeCycle({
      cycleStartIso: "2026-12-02T15:00:00.000Z",
      loadExistingPosts: async () => stored.map((post) => ({ ...post })),
      scrapePosts: async () => ({ items: [fresh] }),
      mergePosts,
      hydrateLocalImages: async () => false,
      persistPosts: async () => ({ archived: false }),
      pushMedia: async () => ({ ok: true, transferred: 0 }),
      upsertPosts: async (posts: Array<{ id: string }>) => {
        upserts.push(posts.map((post) => post.id));
      },
      hydrateTagsDual: async () => false,
      recordServiceHealth: async () => {},
      buildTextTagger: () => null,
      buildVisionTagger: () => null,
      onNewTags: async () => [],
      loadDeliveryState: async () => ({ ...state }),
      saveDeliveryState: async (next: typeof state) => {
        Object.assign(state, next);
      },
      paths: {
        dataDir: "/tmp/newsfeed-upsert-budget",
        archiveDir: "/tmp/newsfeed-upsert-budget/archive",
        mediaDir: "/tmp/newsfeed-upsert-budget/media",
        postsFile: "/tmp/newsfeed-upsert-budget/posts.json",
        projectRoot: "/tmp/newsfeed-upsert-budget",
        publicRoot: "/tmp/newsfeed-upsert-budget/public",
      },
    });

    expect(upserts).toHaveLength(1);
    expect(upserts[0].slice().sort()).toEqual(["fresh-1", "stored-0", "stored-1", "stored-2"]);
    expect(state.dbDirty).toBe(false);
  });

  it("upserts only the post whose images changed", async () => {
    // T-623: dropping imageTouched still satisfies the clean-cycle budget
    // (hydrate returns false there) and the fallback then writes every row,
    // or nothing if the fallback is removed with it.
    const { runScrapeCycle } = await import("../../scripts/newsfeed/cycle.js");
    const { mergePosts } = await import("../../scripts/newsfeed/store.js");

    const stored = [storedPost(0), storedPost(1)];
    const upserts: string[][] = [];

    await runScrapeCycle({
      cycleStartIso: "2026-12-02T15:00:00.000Z",
      loadExistingPosts: async () => stored.map((post) => ({ ...post })),
      scrapePosts: async () => ({
        items: stored.map((post) => ({
          id: post.id,
          title: post.title,
          content: post.content,
          timestamp: post.timestamp,
          images: [] as string[],
        })),
      }),
      mergePosts,
      hydrateLocalImages: async (posts: Array<{ id: string; images?: string[] }>) => {
        const row = posts.find((post) => post.id === "stored-1");
        if (row) row.images = ["https://media.radon.run/stored-1.png"];
        return true;
      },
      persistPosts: async () => ({ archived: false }),
      pushMedia: async () => ({ ok: true, transferred: 0 }),
      upsertPosts: async (posts: Array<{ id: string }>) => {
        upserts.push(posts.map((post) => post.id));
      },
      hydrateTagsDual: async () => false,
      recordServiceHealth: async () => {},
      buildTextTagger: () => null,
      buildVisionTagger: () => null,
      onNewTags: async () => [],
      paths: {
        dataDir: "/tmp/newsfeed-upsert-budget",
        archiveDir: "/tmp/newsfeed-upsert-budget/archive",
        mediaDir: "/tmp/newsfeed-upsert-budget/media",
        postsFile: "/tmp/newsfeed-upsert-budget/posts.json",
        projectRoot: "/tmp/newsfeed-upsert-budget",
        publicRoot: "/tmp/newsfeed-upsert-budget/public",
      },
    });

    expect(upserts).toEqual([["stored-1"]]);
  });

  it("still upserts the feed when hydration reports a change the image stamp cannot see", async () => {
    // T-623: imagesUpdated && touched.length === 0 is the safety valve.
    // Removing it keeps the stamp-visible case green.
    const { runScrapeCycle } = await import("../../scripts/newsfeed/cycle.js");
    const { mergePosts } = await import("../../scripts/newsfeed/store.js");

    const stored = [storedPost(0), storedPost(1)];
    const upserts: string[][] = [];

    await runScrapeCycle({
      cycleStartIso: "2026-12-02T15:00:00.000Z",
      loadExistingPosts: async () => stored.map((post) => ({ ...post })),
      scrapePosts: async () => ({
        items: stored.map((post) => ({
          id: post.id,
          title: post.title,
          content: post.content,
          timestamp: post.timestamp,
          images: [] as string[],
        })),
      }),
      mergePosts,
      hydrateLocalImages: async (posts: Array<{ id: string; caption?: string }>) => {
        const row = posts.find((post) => post.id === "stored-0");
        if (row) row.caption = "chart credit the stamp does not watch";
        return true;
      },
      persistPosts: async () => ({ archived: false }),
      pushMedia: async () => ({ ok: true, transferred: 0 }),
      upsertPosts: async (posts: Array<{ id: string }>) => {
        upserts.push(posts.map((post) => post.id));
      },
      hydrateTagsDual: async () => false,
      recordServiceHealth: async () => {},
      buildTextTagger: () => null,
      buildVisionTagger: () => null,
      onNewTags: async () => [],
      paths: {
        dataDir: "/tmp/newsfeed-upsert-budget",
        archiveDir: "/tmp/newsfeed-upsert-budget/archive",
        mediaDir: "/tmp/newsfeed-upsert-budget/media",
        postsFile: "/tmp/newsfeed-upsert-budget/posts.json",
        projectRoot: "/tmp/newsfeed-upsert-budget",
        publicRoot: "/tmp/newsfeed-upsert-budget/public",
      },
    });

    expect(upserts).toHaveLength(1);
    expect(upserts[0].slice().sort()).toEqual(["stored-0", "stored-1"]);
  });

  it("still upserts the feed when the tagger reports a change the tag stamp cannot see", async () => {
    // T-623: tagWrite falls back to the merged feed when the stamp is blind.
    // The budget case mutates tags, which the stamp sees, so deleting the
    // fallback stays green there.
    const { runScrapeCycle } = await import("../../scripts/newsfeed/cycle.js");
    const { mergePosts } = await import("../../scripts/newsfeed/store.js");

    const stored = [storedPost(0), storedPost(1)];
    const upserts: string[][] = [];

    await runScrapeCycle({
      cycleStartIso: "2026-12-02T15:00:00.000Z",
      loadExistingPosts: async () => stored.map((post) => ({ ...post })),
      scrapePosts: async () => ({
        items: stored.map((post) => ({
          id: post.id,
          title: post.title,
          content: post.content,
          timestamp: post.timestamp,
          images: [] as string[],
        })),
      }),
      mergePosts,
      hydrateLocalImages: async () => false,
      persistPosts: async () => ({ archived: false }),
      pushMedia: async () => ({ ok: true, transferred: 0 }),
      upsertPosts: async (posts: Array<{ id: string }>) => {
        upserts.push(posts.map((post) => post.id));
      },
      hydrateTagsDual: async (posts: Array<{ id: string; source?: string }>) => {
        const row = posts.find((post) => post.id === "stored-0");
        if (row) row.source = "stamp-blind";
        return true;
      },
      recordServiceHealth: async () => {},
      buildTextTagger: () => ({ tagPost: async () => null }),
      buildVisionTagger: () => null,
      onNewTags: async () => [],
      paths: {
        dataDir: "/tmp/newsfeed-upsert-budget",
        archiveDir: "/tmp/newsfeed-upsert-budget/archive",
        mediaDir: "/tmp/newsfeed-upsert-budget/media",
        postsFile: "/tmp/newsfeed-upsert-budget/posts.json",
        projectRoot: "/tmp/newsfeed-upsert-budget",
        publicRoot: "/tmp/newsfeed-upsert-budget/public",
      },
    });

    expect(upserts).toHaveLength(1);
    expect(upserts[0].slice().sort()).toEqual(["stored-0", "stored-1"]);
  });
});
