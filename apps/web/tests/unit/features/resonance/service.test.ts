import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("server-only", () => ({}));
const { consume, getCurrentUser } = vi.hoisted(() => ({
  consume: vi.fn<() => Promise<boolean>>(),
  getCurrentUser: vi.fn<() => Promise<{ id: string } | null>>(),
}));
vi.mock("@/server/security/rate-limit", () => ({ consume }));
vi.mock("@/server/auth/session", () => ({ getCurrentUser }));

const { getFeatures, recordEvent } = await import("@/features/resonance/service");
const { recordEventAction } = await import("@/features/resonance/actions");

const fetchMock = vi.fn<typeof fetch>();
const event = {
  eventId: "0b0c3c1e-6f6a-4f0e-9d57-0d8f3f6b2a11",
  type: "play",
  trackId: "fma:2",
} as const;
const features = {
  session_active: true,
  session_plays: 1,
  session_skips: 0,
  session_likes: 0,
  plays_1h: 1,
  last_latency_ms: 1400,
};

function sentEvent(): Record<string, unknown> {
  const body = JSON.parse(String(fetchMock.mock.calls[0]?.[1]?.body)) as {
    events: Record<string, unknown>[];
  };
  return body.events[0]!;
}

beforeEach(() => {
  fetchMock.mockReset();
  consume.mockReset().mockResolvedValue(true);
  getCurrentUser.mockReset().mockResolvedValue({ id: "user-1" });
  vi.stubGlobal("fetch", fetchMock);
  vi.stubEnv("INGEST_URL", "http://ingest:8000");
  vi.stubEnv("INGEST_TOKEN", "");
  vi.stubEnv("FEED_URL", "http://feed:8000");
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("recordEvent", () => {
  it("sends the event for the given user, without a token when none is set", async () => {
    fetchMock.mockResolvedValue(new Response("{}", { status: 202 }));
    expect(await recordEvent("user-1", event)).toEqual({ ok: true, value: null });
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("http://ingest:8000/v1/events");
    expect(sentEvent()).toMatchObject({
      event_id: event.eventId,
      event_type: "play",
      user_id: "user-1",
      track_id: "fma:2",
    });
    expect(fetchMock.mock.calls[0]?.[1]?.headers).not.toHaveProperty("Authorization");
  });

  it("sends the bearer token when one is set", async () => {
    vi.stubEnv("INGEST_TOKEN", "t0ken");
    fetchMock.mockResolvedValue(new Response("{}", { status: 202 }));
    await recordEvent("user-1", event);
    expect(fetchMock.mock.calls[0]?.[1]?.headers).toMatchObject({ Authorization: "Bearer t0ken" });
  });

  it("stops at the rate limit before calling ingest", async () => {
    consume.mockResolvedValue(false);
    expect(await recordEvent("user-1", event)).toEqual({ ok: false, error: "rate_limited" });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("reports a refusal, an outage and a missing configuration as unavailable", async () => {
    const unavailable = { ok: false, error: "unavailable" };
    fetchMock.mockResolvedValueOnce(new Response("", { status: 503 }));
    expect(await recordEvent("user-1", event)).toEqual(unavailable);
    fetchMock.mockRejectedValueOnce(new TypeError("fetch failed"));
    expect(await recordEvent("user-1", event)).toEqual(unavailable);
    vi.stubEnv("INGEST_URL", "");
    expect(await recordEvent("user-1", event)).toEqual(unavailable);
  });
});

describe("recordEventAction", () => {
  it("takes the user from the session, whatever the browser sends", async () => {
    fetchMock.mockResolvedValue(new Response("{}", { status: 202 }));
    const forged = { ...event, userId: "someone-else", user_id: "someone-else" };
    expect(await recordEventAction(forged)).toEqual({ ok: true });
    expect(sentEvent().user_id).toBe("user-1");
  });

  it("refuses visitors and malformed events", async () => {
    expect((await recordEventAction({ ...event, trackId: "../x" })).ok).toBe(false);
    getCurrentUser.mockResolvedValue(null);
    expect((await recordEventAction(event)).ok).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("getFeatures", () => {
  it("returns the features, or empty before the first event", async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ ...features, user_id: "user-1" }));
    expect(await getFeatures("user-1")).toEqual({ status: "ready", features });
    fetchMock.mockResolvedValueOnce(new Response("", { status: 404 }));
    expect(await getFeatures("user-1")).toEqual({ status: "empty" });
  });

  it("is unavailable when feed is down, answers nonsense or is not configured", async () => {
    fetchMock.mockRejectedValueOnce(new TypeError("fetch failed"));
    expect(await getFeatures("user-1")).toEqual({ status: "unavailable" });
    fetchMock.mockResolvedValueOnce(Response.json({ hello: 1 }));
    expect(await getFeatures("user-1")).toEqual({ status: "unavailable" });
    vi.stubEnv("FEED_URL", "");
    expect(await getFeatures("user-1")).toEqual({ status: "unavailable" });
  });
});
