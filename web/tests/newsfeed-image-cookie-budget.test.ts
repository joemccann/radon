/**
 * PERF-084: a warm newsfeed cycle must not ask Playwright for cookies
 * when every offered image URL is already in the downloader cache.
 *
 * hydrateLocalImages calls download() once per post, every 2-minute cycle.
 * download() used to resolve the cookie jar before the cache check, so a
 * 8-post feed whose images were already stored still paid 8 context.cookies()
 * round-trips. A later pass over those same URLs must add 0 cookie lookups.
 * A cache miss still resolves the jar once and sends it.
 */
import { describe, expect, it } from "vitest";
import { mkdir, mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const PNG_BYTES = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACXBIWXMAAAPoAAAD6AG1e1JrAAAADUlEQVR4nGNgYGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg==",
  "base64",
);

const POSTS = 8;

function imageUrl(index: number): string {
  return `https://themarketear.com/images/cached-${index}.png`;
}

async function withMediaDir(prefix: string, run: (mediaDir: string) => Promise<void>): Promise<void> {
  const root = await mkdtemp(path.join(os.tmpdir(), prefix));
  const mediaDir = path.join(root, "media");
  await mkdir(mediaDir);
  try {
    await run(mediaDir);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
}

describe("PERF-084 newsfeed image cookie budget", () => {
  it("does not resolve cookies when every image URL is already cached", async () => {
    await withMediaDir("newsfeed-cookie-budget-", async (mediaDir) => {
      const { createImageDownloader } = await import("../../scripts/newsfeed/media.js");
      let cookieCalls = 0;
      const fetches: string[] = [];
      const downloader = createImageDownloader({
        mediaDir,
        getCookieHeader: async () => {
          cookieCalls += 1;
          return "P=session-token";
        },
        client: {
          get: async (url: string) => {
            fetches.push(url);
            return { status: 200, headers: { "content-type": "image/png" }, data: PNG_BYTES };
          },
        },
      });

      for (let i = 0; i < POSTS; i += 1) {
        const first = await downloader.download(`post-${i}`, [imageUrl(i)]);
        expect(first).toHaveLength(1);
      }
      expect(cookieCalls).toBe(POSTS);
      expect(fetches).toHaveLength(POSTS);

      const beforeSecondPass = cookieCalls;
      const fetchesBeforeSecondPass = fetches.length;
      for (let i = 0; i < POSTS; i += 1) {
        const again = await downloader.download(`post-${i}`, [imageUrl(i)]);
        expect(again).toHaveLength(1);
      }

      expect(cookieCalls - beforeSecondPass).toBe(0);
      expect(fetches.length - fetchesBeforeSecondPass).toBe(0);
    });
  });

  it("still resolves the jar once when a download has a cache miss", async () => {
    await withMediaDir("newsfeed-cookie-miss-", async (mediaDir) => {
      const { createImageDownloader } = await import("../../scripts/newsfeed/media.js");
      let cookieCalls = 0;
      const cookiesSeen: Array<string | undefined> = [];
      const downloader = createImageDownloader({
        mediaDir,
        getCookieHeader: async () => {
          cookieCalls += 1;
          return "P=fresh-token";
        },
        client: {
          get: async (_url: string, options: { headers?: Record<string, string> } = {}) => {
            cookiesSeen.push(options.headers?.Cookie);
            return { status: 200, headers: { "content-type": "image/png" }, data: PNG_BYTES };
          },
        },
      });

      await downloader.download("warm", [imageUrl(0)]);
      const before = cookieCalls;
      await downloader.download("mixed", [imageUrl(0), imageUrl(1)]);
      expect(cookieCalls - before).toBe(1);
      expect(cookiesSeen.at(-1)).toBe("P=fresh-token");
    });
  });
});
