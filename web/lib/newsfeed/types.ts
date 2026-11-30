import type { MarketEarPost } from "@/lib/useNewsfeedPosts";

export type NewsfeedLightboxFocus = {
  post: MarketEarPost & { href: string; isoTimestamp: string };
  imageUrl: string;
};
