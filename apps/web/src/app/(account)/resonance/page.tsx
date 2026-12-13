import type { Metadata } from "next";
import Link from "next/link";
import { Alert } from "@/components/ui/alert";
import { requireUser } from "@/features/auth";
import { getCatalog, getFeatures, LiveFeatures, TrackList } from "@/features/resonance";
import { cn } from "@/lib/cn";

export const metadata: Metadata = {
  title: "Resonance",
  robots: { index: false },
};

type SearchParams = Promise<{ genre?: string | string[] }>;

function GenreLink({ genre, current }: { genre: string | null; current: string | null }) {
  const active = genre === current;
  return (
    <Link
      href={genre ? `/resonance?genre=${encodeURIComponent(genre)}` : "/resonance"}
      aria-current={active ? "page" : undefined}
      className={cn(
        "rounded-full border px-4 py-1 font-label-caps text-label-caps transition-colors",
        active
          ? "border-primary text-primary"
          : "border-white/10 text-on-surface-variant hover:text-primary",
      )}
    >
      {genre ?? "All"}
    </Link>
  );
}

export default async function ResonancePage({ searchParams }: { searchParams: SearchParams }) {
  const user = await requireUser("/resonance");
  const { genre } = await searchParams;
  const [catalog, features] = await Promise.all([
    getCatalog(typeof genre === "string" ? genre : undefined),
    getFeatures(user.id),
  ]);

  return (
    <div className="mx-auto max-w-container-max px-margin-mobile pb-section-gap pt-40 md:px-margin-desktop">
      <h1 className="mb-4 font-headline-xl-mobile text-headline-xl-mobile text-on-surface md:font-headline-lg md:text-headline-lg">
        Resonance
      </h1>
      <p className="mb-10 max-w-2xl font-body-lg text-body-lg text-on-surface-variant">
        Every click becomes an event, and seconds later a feature the recommender can use. Play
        records a listen but does not play audio yet; a title opens the track&apos;s page.
      </p>
      <div className="grid items-start gap-gutter lg:grid-cols-[2fr_1fr]">
        <section
          aria-labelledby="features-heading"
          className="glass-card space-y-6 rounded-xl p-8 lg:sticky lg:top-28 lg:order-last"
        >
          <h2 id="features-heading" className="font-headline-md text-headline-md text-on-surface">
            Live features
          </h2>
          <LiveFeatures initial={features} />
        </section>
        <section
          aria-labelledby="tracks-heading"
          className="glass-card min-w-0 space-y-6 rounded-xl p-8"
        >
          <h2 id="tracks-heading" className="font-headline-md text-headline-md text-on-surface">
            Tracks
          </h2>
          {catalog ? (
            <>
              <nav aria-label="Genres" className="flex flex-wrap gap-2">
                {[null, ...catalog.genres].map((name) => (
                  <GenreLink key={name ?? "all"} genre={name} current={catalog.genre} />
                ))}
              </nav>
              <TrackList tracks={catalog.tracks} />
            </>
          ) : (
            <Alert tone="info">The catalog is not available right now.</Alert>
          )}
        </section>
      </div>
    </div>
  );
}
