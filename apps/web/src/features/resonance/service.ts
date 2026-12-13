import "server-only";
import { getResonanceEnv } from "@/lib/env";
import { err, ok, type Result } from "@/lib/result";
import { consume } from "@/server/security/rate-limit";
import { findGenres, findTracks } from "./repository";
import { featuresSchema, type FeaturesResult, type Track, type TrackEvent } from "./schema";

const TIMEOUT_MS = 3000;
const PAGE_SIZE = 40;
const EVENT_LIMIT = { limit: 120, windowSeconds: 60 };

function logError(msg: string, error: unknown): void {
  console.error(JSON.stringify({ level: "error", msg, error: String(error) }));
}

export type Catalog = { genres: string[]; genre: string | null; tracks: Track[] };

/** The tracks to show, or null when the catalog is missing, empty or unreachable. */
export async function getCatalog(requestedGenre?: string): Promise<Catalog | null> {
  try {
    const genres = await findGenres();
    if (!genres?.length) return null;
    const genre = genres.find((known) => known === requestedGenre) ?? null;
    return { genres, genre, tracks: (await findTracks(genre, PAGE_SIZE)) ?? [] };
  } catch (error) {
    logError("catalog query failed", error);
    return null;
  }
}

export type RecordError = "rate_limited" | "unavailable";

/**
 * Sends one event to ingest, which answers once Kafka has stored it. `userId` must come from the
 * session: ingest trusts it. The time is the server's, so a wrong browser clock does no harm.
 */
export async function recordEvent(
  userId: string,
  event: TrackEvent,
): Promise<Result<null, RecordError>> {
  const { INGEST_URL, INGEST_TOKEN } = getResonanceEnv();
  if (!INGEST_URL) return err("unavailable");
  if (!(await consume(`events:user:${userId}`, EVENT_LIMIT))) return err("rate_limited");
  try {
    const response = await fetch(new URL("/v1/events", INGEST_URL), {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(INGEST_TOKEN ? { Authorization: `Bearer ${INGEST_TOKEN}` } : {}),
      },
      body: JSON.stringify({
        events: [
          {
            event_id: event.eventId,
            event_type: event.type,
            user_id: userId,
            track_id: event.trackId,
            occurred_at: new Date().toISOString(),
            client: { app: "web", version: "0.1.0" },
          },
        ],
      }),
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (response.ok) return ok(null);
    logError("ingest refused an event", response.status);
  } catch (error) {
    logError("ingest unreachable", error);
  }
  return err("unavailable");
}

/** The user's online features from the feed service; `empty` before their first event. */
export async function getFeatures(userId: string): Promise<FeaturesResult> {
  const { FEED_URL } = getResonanceEnv();
  if (!FEED_URL) return { status: "unavailable" };
  try {
    const path = `/v1/users/${encodeURIComponent(userId)}/features`;
    const response = await fetch(new URL(path, FEED_URL), {
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (response.status === 404) return { status: "empty" };
    if (response.ok) {
      return { status: "ready", features: featuresSchema.parse(await response.json()) };
    }
    logError("feed refused a request", response.status);
  } catch (error) {
    logError("feed unreachable", error);
  }
  return { status: "unavailable" };
}
