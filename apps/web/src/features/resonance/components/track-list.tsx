"use client";

import { Heart, Play, SkipForward } from "lucide-react";
import { useState, useTransition } from "react";
import { Alert } from "@/components/ui/alert";
import { recordEventAction } from "../actions";
import type { Track, TrackEvent } from "../schema";

const BUTTONS = [
  { type: "play", label: "Play", done: "Played", Icon: Play },
  { type: "skip", label: "Skip", done: "Skipped", Icon: SkipForward },
  { type: "like", label: "Like", done: "Liked", Icon: Heart },
] as const;

function details({ artist, genre, durationS }: Track): string {
  const parts = [artist, genre];
  if (durationS !== null) {
    parts.push(`${Math.floor(durationS / 60)}:${String(durationS % 60).padStart(2, "0")}`);
  }
  return parts.join(" · ");
}

/** Names the artist and links the track and its license: the licenses require it (FR-7). */
function TrackRow({
  track,
  onEvent,
}: {
  track: Track;
  onEvent: (type: TrackEvent["type"], track: Track, done: string) => void;
}) {
  return (
    <li className="flex flex-wrap items-center gap-4 border-b border-white/5 py-4 last:border-0">
      <div className="min-w-0 flex-1 basis-60">
        <a
          href={track.url}
          target="_blank"
          rel="noopener noreferrer"
          className="block truncate font-body-lg text-body-lg text-on-surface hover:text-primary"
        >
          {track.title}
        </a>
        <p className="truncate text-on-surface-variant">{details(track)}</p>
        <a
          href={track.licenseUrl}
          target="_blank"
          rel="noopener noreferrer license"
          className="text-sm text-on-surface-variant underline hover:text-primary"
        >
          {track.license}
        </a>
      </div>
      <div className="flex gap-2">
        {BUTTONS.map(({ type, label, done, Icon }) => (
          <button
            key={type}
            type="button"
            aria-label={`${label} ${track.title}`}
            title={label}
            onClick={() => onEvent(type, track, done)}
            className="rounded-full border border-primary/40 p-3 text-primary transition-all hover:bg-primary/10 active:scale-95"
          >
            <Icon className="size-4" aria-hidden="true" />
          </button>
        ))}
      </div>
    </li>
  );
}

export function TrackList({ tracks }: { tracks: Track[] }) {
  const [, startTransition] = useTransition();
  const [notice, setNotice] = useState<{ tone: "info" | "error"; text: string } | null>(null);

  function send(type: TrackEvent["type"], track: Track, done: string) {
    startTransition(async () => {
      try {
        const eventId = crypto.randomUUID();
        const result = await recordEventAction({ eventId, type, trackId: track.id });
        setNotice(
          result.ok
            ? { tone: "info", text: `${done} “${track.title}”. Event stored.` }
            : { tone: "error", text: result.message },
        );
      } catch {
        setNotice({ tone: "error", text: "The server did not answer. Please try again." });
      }
    });
  }

  return (
    <div className="space-y-4">
      {notice && <Alert tone={notice.tone}>{notice.text}</Alert>}
      <ul>
        {tracks.map((track) => (
          <TrackRow key={track.id} track={track} onEvent={send} />
        ))}
      </ul>
    </div>
  );
}
