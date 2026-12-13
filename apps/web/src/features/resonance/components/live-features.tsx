"use client";

import { useEffect, useState } from "react";
import type { FeaturesResult } from "../schema";

const POLL_MS = 2000;

function Stat({ label, value }: { label: string; value: number }) {
  return (
    <div>
      <dt className="font-label-caps text-label-caps text-on-surface-variant">{label}</dt>
      <dd className="mt-1 font-headline-md text-headline-md text-primary">{value}</dd>
    </div>
  );
}

/** The online features as the recommender will see them, read back every 2 seconds. */
export function LiveFeatures({ initial }: { initial: FeaturesResult }) {
  const [result, setResult] = useState(initial);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;

    // The next poll starts after the previous one ended, so a slow server gets no pile-up.
    async function poll() {
      if (!document.hidden) {
        try {
          const response = await fetch("/api/resonance/features", {
            cache: "no-store",
            signal: controller.signal,
          });
          setResult(
            response.ok ? ((await response.json()) as FeaturesResult) : { status: "unavailable" },
          );
        } catch {
          if (controller.signal.aborted) return;
          setResult({ status: "unavailable" });
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, POLL_MS);
    }

    timer = setTimeout(poll, POLL_MS);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, []);

  if (result.status === "unavailable") {
    return <p className="text-on-surface-variant">The feature service is not reachable.</p>;
  }
  if (result.status === "empty") {
    return <p className="text-on-surface-variant">Nothing yet. Play a track to start a session.</p>;
  }

  const { features } = result;
  return (
    <div className="space-y-6">
      <dl className="grid grid-cols-2 gap-6">
        <Stat label="Plays" value={features.session_plays} />
        <Stat label="Skips" value={features.session_skips} />
        <Stat label="Likes" value={features.session_likes} />
        <Stat label="Plays, last hour" value={features.plays_1h} />
      </dl>
      <p className="text-on-surface-variant">
        {features.session_active ? "Session in progress." : "Session ended after 30 minutes."} The
        last event took {(features.last_latency_ms / 1000).toFixed(1)} s to become a feature.
      </p>
    </div>
  );
}
