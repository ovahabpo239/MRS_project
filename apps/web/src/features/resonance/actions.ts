"use server";

import { getCurrentUser } from "@/server/auth/session";
import { trackEventSchema, type TrackEvent } from "./schema";
import { recordEvent } from "./service";

export type RecordState = { ok: true } | { ok: false; message: string };

const MESSAGES = {
  rate_limited: "That was a lot of clicks. Please wait a minute.",
  unavailable: "The event could not be stored. Please try again.",
} as const;

/** One click on Play, Skip or Like. The user comes from the session, never from the browser. */
export async function recordEventAction(input: TrackEvent): Promise<RecordState> {
  const user = await getCurrentUser();
  if (!user) return { ok: false, message: "Your session has ended. Please sign in again." };

  // A server action is a public endpoint: its argument can be anything.
  const parsed = trackEventSchema.safeParse(input);
  if (!parsed.success) return { ok: false, message: "This event is not valid." };

  const result = await recordEvent(user.id, parsed.data);
  return result.ok ? { ok: true } : { ok: false, message: MESSAGES[result.error] };
}
