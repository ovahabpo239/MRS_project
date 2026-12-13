import { getCurrentUser } from "@/features/auth";
import { getFeatures } from "@/features/resonance";

// Polled by the "Live features" panel. Only ever answers for the signed-in user.
export const dynamic = "force-dynamic";

export async function GET() {
  const user = await getCurrentUser();
  if (!user) return Response.json({ error: "unauthorized" }, { status: 401 });
  return Response.json(await getFeatures(user.id), { headers: { "Cache-Control": "no-store" } });
}
