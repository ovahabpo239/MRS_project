import { z } from "zod";

/** A row of catalog.tracks (seeded by `make catalog-seed`). */
export type Track = {
  id: string;
  title: string;
  artist: string;
  genre: string;
  durationS: number | null;
  url: string;
  license: string;
  licenseUrl: string;
};

/** What a click sends. The user is never part of it: the server takes it from the session. */
export const trackEventSchema = z.object({
  eventId: z.uuid(),
  type: z.enum(["play", "skip", "like"]),
  trackId: z.string().regex(/^fma:\d{1,10}$/),
});
export type TrackEvent = z.infer<typeof trackEventSchema>;

/** GET /v1/users/{id}/features of the feed service (apps/feed/openapi.json), the parts shown. */
export const featuresSchema = z.object({
  session_active: z.boolean(),
  session_plays: z.number(),
  session_skips: z.number(),
  session_likes: z.number(),
  plays_1h: z.number(),
  last_latency_ms: z.number(),
});
export type Features = z.infer<typeof featuresSchema>;

export type FeaturesResult =
  { status: "ready"; features: Features } | { status: "empty" } | { status: "unavailable" };
