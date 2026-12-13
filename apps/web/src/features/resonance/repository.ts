import "server-only";
import { Pool } from "pg";
import { getResonanceEnv } from "@/lib/env";
import type { Track } from "./schema";

// A separate database from the web app's own: the catalog belongs to Resonance, and the catalog
// service will replace this query later. Reuse one pool across hot reloads in development.
const globalForCatalog = globalThis as unknown as { __catalogPool?: Pool };

function pool(): Pool | null {
  const url = getResonanceEnv().CATALOG_DATABASE_URL;
  if (!url) return null;
  if (!globalForCatalog.__catalogPool) {
    const created = new Pool({ connectionString: url, max: 5, connectionTimeoutMillis: 3000 });
    // An idle connection that drops emits "error" on the pool; unhandled, it ends the process.
    created.on("error", (error) =>
      console.error(JSON.stringify({ level: "error", msg: "catalog pool", error: String(error) })),
    );
    globalForCatalog.__catalogPool = created;
  }
  return globalForCatalog.__catalogPool;
}

/** Null when no catalog is configured. */
export async function findGenres(): Promise<string[] | null> {
  const result = await pool()?.query<{ genre: string }>(
    "SELECT DISTINCT genre FROM catalog.tracks ORDER BY genre",
  );
  return result?.rows.map((row) => row.genre) ?? null;
}

/** The most listened tracks, of one genre or of all. Null when no catalog is configured. */
export async function findTracks(genre: string | null, limit: number): Promise<Track[] | null> {
  const result = await pool()?.query<Track>(
    `SELECT track_id AS id, title, artist, genre, duration_s AS "durationS", track_url AS url,
            license, license_url AS "licenseUrl"
       FROM catalog.tracks
      WHERE $1::text IS NULL OR genre = $1
      ORDER BY listens DESC, track_id
      LIMIT $2`,
    [genre, limit],
  );
  return result?.rows ?? null;
}
