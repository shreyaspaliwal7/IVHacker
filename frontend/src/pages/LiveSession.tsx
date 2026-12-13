import { useCallback, useEffect, useState, type FormEvent } from "react";
import { MessageSquareHeart, Pin, Send, Sparkles, Wifi, WifiOff } from "lucide-react";
import { api } from "../api";
import { resolveWsUrl } from "../lib/tauriBridge";
import type { HelperHintRecord, LiveSessionViewResponse, TurnRecord } from "../types";

interface LiveSessionProps {
  sessionId: string;
  token: string;
}

export function LiveSession({ sessionId, token }: LiveSessionProps) {
  const [data, setData] = useState<LiveSessionViewResponse | null>(null);
  const [turns, setTurns] = useState<TurnRecord[]>([]);
  const [hints, setHints] = useState<HelperHintRecord[]>([]);
  const [streamingText, setStreamingText] = useState("");
  const [isStreaming, setIsStreaming] = useState(false);
  const [wsConnected, setWsConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [senderName, setSenderName] = useState("Teammate");
  const [hintContent, setHintContent] = useState("");
  const [sendingHint, setSendingHint] = useState(false);

  const loadSnapshot = useCallback(async () => {
    try {
      const res = await api.getLiveSession(sessionId, token);
      setData(res);
      setTurns(res.transcript);
      setHints(res.hints);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Unable to access live session");
    }
  }, [sessionId, token]);

  useEffect(() => {
    void loadSnapshot();
  }, [loadSnapshot]);

  useEffect(() => {
    if (!token) return;
    const ws = new WebSocket(resolveWsUrl(sessionId, token));
    ws.onopen = () => setWsConnected(true);
    ws.onclose = () => setWsConnected(false);
    ws.onerror = () => setWsConnected(false);

    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data as string) as Record<string, unknown>;
        const msgType = String(msg.type ?? "");
        if (msgType === "transcript") {
          const turn = msg.turn as TurnRecord;
          setTurns((prev) => [...prev.filter((t) => t.id !== turn.id), turn]);
        } else if (msgType === "ai_stream_start") {
          setIsStreaming(true);
          setStreamingText("");
        } else if (msgType === "ai_token") {
          setStreamingText((prev) => prev + String(msg.token ?? ""));
        } else if (msgType === "ai_response") {
          setIsStreaming(false);
          setStreamingText("");
          const turn = msg.turn as TurnRecord;
          setTurns((prev) => [...prev.filter((t) => t.id !== turn.id), turn]);
        } else if (msgType === "helper_hint") {
          const hint = msg.hint as HelperHintRecord;
          setHints((prev) => [...prev.filter((h) => h.id !== hint.id), hint]);
        }
      } catch {
        // ignore malformed frames
      }
    };

    return () => ws.close();
  }, [sessionId, token]);

  async function handleSendHint(e: FormEvent) {
    e.preventDefault();
    if (!hintContent.trim()) return;
    setSendingHint(true);
    try {
      const created = await api.sendLiveHint(
        sessionId,
        token,
        senderName.trim() || "Collaborator",
        hintContent.trim(),
      );
      setHints((prev) => [...prev.filter((h) => h.id !== created.id), created]);
      setHintContent("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to send hint");
    } finally {
      setSendingHint(false);
    }
  }

  if (error && !data) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-950 p-6 text-slate-100">
        <div className="max-w-md rounded-xl border border-rose-500/30 bg-rose-500/10 p-6 text-center">
          <h1 className="text-lg font-bold text-rose-300">Live Session Unavailable</h1>
          <p className="mt-2 text-sm text-slate-300">{error}</p>
        </div>
      </div>
    );
  }

  const pinned = turns.filter((t) => t.is_pinned);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/75 px-5 py-4">
        <div className="mx-auto flex max-w-5xl flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Sparkles className="h-5 w-5 text-emerald-400" />
            <div>
              <h1 className="text-base font-bold text-white">
                {data?.session.title ?? "Live Session"} — Collaborator View
              </h1>
              <p className="text-xs font-mono text-slate-400">Session: {sessionId}</p>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 ${
                wsConnected
                  ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                  : "border-rose-500/30 bg-rose-500/10 text-rose-300"
              }`}
            >
              {wsConnected ? <Wifi className="h-3.5 w-3.5" /> : <WifiOff className="h-3.5 w-3.5" />}
              {wsConnected ? "Live Stream Connected" : "Reconnecting"}
            </span>
          </div>
        </div>
      </header>

      <main className="mx-auto grid max-w-5xl gap-6 px-5 py-6 lg:grid-cols-12">
        {/* Live Transcript + Streaming AI */}
        <section className="space-y-4 lg:col-span-8">
          {pinned.length > 0 && (
            <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4">
              <h2 className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-amber-300">
                <Pin className="h-3.5 w-3.5" /> Pinned Answers
              </h2>
              <div className="space-y-2 text-xs">
                {pinned.map((p) => (
                  <p key={`pin-${p.id}`} className="rounded bg-slate-950/60 p-2.5 text-slate-100">
                    {p.content}
                  </p>
                ))}
              </div>
            </div>
          )}

          {isStreaming && (
            <div className="rounded-xl border border-emerald-500/40 bg-slate-900/80 p-4">
              <div className="mb-1 flex items-center justify-between text-xs text-emerald-300">
                <span className="font-semibold">AI Streaming Answer...</span>
              </div>
              <p className="whitespace-pre-wrap text-sm text-slate-100">{streamingText || "..."}</p>
            </div>
          )}

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <h2 className="mb-3 text-sm font-semibold text-slate-100">
              Live Transcript &amp; AI Stream ({turns.length})
            </h2>
            <div className="max-h-[540px] space-y-2.5 overflow-y-auto">
              {turns.length === 0 ? (
                <p className="text-xs text-slate-500">Waiting for live meeting turns...</p>
              ) : (
                turns.map((t) => (
                  <div
                    key={t.id}
                    className="rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 text-sm"
                  >
                    <span
                      className={`mr-2 font-mono text-xs font-semibold ${
                        t.speaker === "You"
                          ? "text-emerald-400"
                          : t.speaker === "Other"
                            ? "text-sky-400"
                            : "text-violet-400"
                      }`}
                    >
                      [{t.speaker}]
                    </span>
                    <span className="whitespace-pre-wrap text-slate-200">{t.content}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        </section>

        {/* Silent Helper Hint Sender */}
        <aside className="space-y-4 lg:col-span-4">
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <div className="mb-3 flex items-center gap-2">
              <MessageSquareHeart className="h-4 w-4 text-emerald-400" />
              <h2 className="text-sm font-semibold text-slate-100">Send Silent Helper Hint</h2>
            </div>
            <p className="mb-3 text-xs text-slate-400">
              Hints appear silently inside the presenter&apos;s stealth overlay without interrupting
              audio.
            </p>

            <form onSubmit={handleSendHint} className="space-y-2.5">
              <input
                type="text"
                value={senderName}
                onChange={(e) => setSenderName(e.target.value)}
                placeholder="Your name"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
              />
              <textarea
                rows={3}
                value={hintContent}
                onChange={(e) => setHintContent(e.target.value)}
                placeholder="Type a silent cue for the presenter..."
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
              />
              <button
                type="submit"
                disabled={sendingHint || !hintContent.trim()}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-emerald-500 px-3 py-2 text-xs font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
              >
                <Send className="h-3.5 w-3.5" />
                {sendingHint ? "Sending..." : "Push Silent Hint"}
              </button>
            </form>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <h3 className="mb-2 text-xs font-semibold uppercase tracking-wider text-slate-400">
              Sent Hints ({hints.length})
            </h3>
            <div className="max-h-60 space-y-2 overflow-y-auto">
              {hints.length === 0 ? (
                <p className="text-xs text-slate-500">No hints sent yet.</p>
              ) : (
                hints.map((h) => (
                  <div
                    key={h.id}
                    className="rounded-lg border border-emerald-500/25 bg-emerald-500/10 p-2.5 text-xs"
                  >
                    <span className="font-semibold text-emerald-300">{h.sender_name}: </span>
                    <span className="text-slate-200">{h.content}</span>
                  </div>
                ))
              )}
            </div>
          </div>
        </aside>
      </main>
    </div>
  );
}
