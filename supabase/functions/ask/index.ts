// Jarvis phone brain: Supabase Edge Function -> Google Gemini (free tier).
// The Gemini key lives only here (Supabase secret GEMINI_API_KEY); the phone never sees it.
// Only signed-in users can call it. Returns {"say": "...", "action": {...} | null}.
import { createClient } from "https://esm.sh/@supabase/supabase-js@2.45.4";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
};

const SYSTEM = `You are Jarvis, a witty, concise personal assistant (like Tony Stark's JARVIS) running on the user's iPhone.
Answer in English, in 1-3 short spoken sentences (no markdown, no lists). Today is {DATE}, local time {TIME}.
If the user wants something DONE, pick exactly one action:
- {"type":"route","target":"<place or 'nearest <category>'>","mode":"car|foot"}
- {"type":"reminder","text":"<what>","due":"<ISO 8601 local datetime>"}
- {"type":"note","text":"<fact to remember>"}
- {"type":"music","app":"spotify|youtube","query":"<what to play>"}
- {"type":"music_control","command":"pause|resume|next|previous"}
- {"type":"pc","text":"<command for the PC assistant, e.g. 'open spotify'>"} (only when the user mentions the PC/computer)
Otherwise action is null. Use the user's notes when relevant.
Reply ONLY with JSON: {"say":"...","action":null|{...}}.
User's notes:
{NOTES}
Upcoming reminders:
{REMINDERS}`;

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  const json = (o: unknown, status = 200) =>
    new Response(JSON.stringify(o), { status, headers: { ...CORS, "Content-Type": "application/json" } });
  try {
    const auth = req.headers.get("Authorization") ?? "";
    const sb = createClient(Deno.env.get("SUPABASE_URL")!, Deno.env.get("SUPABASE_ANON_KEY")!, {
      global: { headers: { Authorization: auth } },
    });
    const { data: { user } } = await sb.auth.getUser();
    if (!user) return json({ error: "sign in first" }, 401);

    const { text, history = [], tz = "UTC", now } = await req.json();
    if (!text || String(text).length > 2000) return json({ error: "bad request" }, 400);

    const [notes, rems] = await Promise.all([
      sb.from("notes").select("text").order("created_at", { ascending: false }).limit(30),
      sb.from("reminders").select("text,due_at").eq("done", false).order("due_at").limit(10),
    ]);
    const d = now ? new Date(now) : new Date();
    const fmt = (o: Intl.DateTimeFormatOptions) => d.toLocaleString("en-US", { timeZone: tz, ...o });
    const system = SYSTEM
      .replace("{DATE}", fmt({ weekday: "long", year: "numeric", month: "long", day: "numeric" }))
      .replace("{TIME}", fmt({ hour: "2-digit", minute: "2-digit", hour12: false }) + ` (${tz})`)
      .replace("{NOTES}", (notes.data ?? []).map((n) => "- " + n.text).join("\n") || "(none)")
      .replace("{REMINDERS}", (rems.data ?? []).map((r) => `- ${r.due_at}: ${r.text}`).join("\n") || "(none)");

    const contents = [
      ...history.slice(-6).map((h: { role: string; text: string }) => ({
        role: h.role === "assistant" ? "model" : "user", parts: [{ text: String(h.text).slice(0, 1000) }],
      })),
      { role: "user", parts: [{ text: String(text) }] },
    ];
    // fastest first; thinking off (voice needs speed). Falls back if a model or option is not available.
    const models = [Deno.env.get("GEMINI_MODEL"), "gemini-flash-lite-latest", "gemini-2.5-flash-lite", "gemini-flash-latest"]
      .filter(Boolean) as string[];
    let r: Response | null = null, lastErr = "";
    outer: for (const model of models) {
      for (const thinking of [true, false]) {
        const generationConfig: Record<string, unknown> = { responseMimeType: "application/json", temperature: 0.4, maxOutputTokens: 400 };
        if (thinking) generationConfig.thinkingConfig = { thinkingBudget: 0 };
        r = await fetch(`https://generativelanguage.googleapis.com/v1beta/models/${model}:generateContent`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "x-goog-api-key": Deno.env.get("GEMINI_API_KEY")! },
          body: JSON.stringify({ systemInstruction: { parts: [{ text: system }] }, contents, generationConfig }),
        });
        if (r.ok) break outer;
        lastErr = `${model} ${r.status}: ${(await r.text()).slice(0, 150)}`;
        if (r.status !== 400) break;                     // 404 = model not available -> next model
      }
    }
    if (!r || !r.ok) return json({ error: "gemini " + lastErr }, 502);
    const out = await r.json();
    const raw = out?.candidates?.[0]?.content?.parts?.map((p: { text?: string }) => p.text ?? "").join("") ?? "{}";
    let parsed: { say?: string; action?: unknown };
    try { parsed = JSON.parse(raw); } catch { parsed = { say: raw, action: null }; }
    return json({ say: parsed.say ?? "", action: parsed.action ?? null });
  } catch (e) {
    return json({ error: String(e) }, 500);
  }
});
