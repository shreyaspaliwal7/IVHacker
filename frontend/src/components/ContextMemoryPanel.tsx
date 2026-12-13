import { useEffect, useState, type FormEvent } from "react";
import { MessageSquare, Send, Sparkles } from "lucide-react";
import { api } from "../api";
import type { AssistResponse, SessionTurnsResponse, Speaker } from "../types";

const DEFAULT_SESSION_ID = "default-meeting";

const SPEAKER_STYLES: Record<Speaker, string> = {
  You: "border-emerald-500/30 bg-emerald-500/10 text-emerald-300",
  Other: "border-sky-500/30 bg-sky-500/10 text-sky-300",
  AI: "border-violet-500/30 bg-violet-500/10 text-violet-300",
};

export function ContextMemoryPanel() {
  const [sessionId, setSessionId] = useState(DEFAULT_SESSION_ID);
  const [data, setData] = useState<SessionTurnsResponse | null>(null);
  const [speaker, setSpeaker] = useState<Speaker>("Other");
  const [content, setContent] = useState("");
  const [lastRouting, setLastRouting] = useState<AssistResponse["routing"] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function refreshSession(targetId = sessionId) {
    try {
      const res = await api.getSessionTurns(targetId);
      setData(res);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load session");
    }
  }

  useEffect(() => {
    void refreshSession(sessionId);
  }, [sessionId]);

  async function handleAddTurn(e: FormEvent) {
    e.preventDefault();
    if (!content.trim()) return;
    setLoading(true);
    setError(null);
    try {
      await api.addTurn(sessionId, speaker, content.trim());
      setContent("");
      await refreshSession(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save turn");
    } finally {
      setLoading(false);
    }
  }

  async function handleAssist() {
    setLoading(true);
    setError(null);
    try {
      const res = await api.assistSession(sessionId);
      setLastRouting(res.routing);
      await refreshSession(sessionId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Assist failed");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="space-y-5">
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <MessageSquare className="h-5 w-5 text-sky-400" />
            <div>
              <h2 className="text-base font-semibold text-slate-100">
                Stateless 10-Turn SQLite Memory
              </h2>
              <p className="text-xs text-slate-400">
                Every LLM request injects the latest 10 turns ([You], [Other], [AI]) from SQLite.
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <label className="text-xs text-slate-400">Session ID:</label>
            <input
              type="text"
              value={sessionId}
              onChange={(e) => setSessionId(e.target.value || DEFAULT_SESSION_ID)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs font-mono text-slate-200 focus:border-sky-500 focus:outline-none"
            />
          </div>
        </div>

        <form onSubmit={handleAddTurn} className="mb-4 flex flex-wrap gap-2">
          <select
            value={speaker}
            onChange={(e) => setSpeaker(e.target.value as Speaker)}
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-sky-500 focus:outline-none"
          >
            <option value="Other">[Other]</option>
            <option value="You">[You]</option>
            <option value="AI">[AI]</option>
          </select>
          <input
            type="text"
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder="Add a spoken transcript turn..."
            className="min-w-[240px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={loading || !content.trim()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-800 px-3.5 py-2 text-sm font-medium text-slate-100 transition hover:bg-slate-700 disabled:opacity-50"
          >
            <Send className="h-4 w-4" /> Log Turn
          </button>
          <button
            type="button"
            disabled={loading}
            onClick={() => void handleAssist()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-3.5 py-2 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
          >
            <Sparkles className="h-4 w-4" /> Generate AI Reply
          </button>
        </form>

        {error && (
          <div className="mb-4 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3.5 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}

        {lastRouting && (
          <div className="mb-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
            Routed via <strong>{lastRouting.tier_display_name}</strong> ({lastRouting.model})
            {lastRouting.key_label ? ` using ${lastRouting.key_label}` : ""}. Attempts:{" "}
            {lastRouting.attempts.length}
          </div>
        )}

        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>
              Active Context Window: {data?.recent_turns.length ?? 0} / {data?.window_size ?? 10}{" "}
              turns
            </span>
            <span>Total Stored Turns: {data?.total_turns ?? 0}</span>
          </div>

          <div className="max-h-72 space-y-2 overflow-y-auto rounded-lg border border-slate-800 bg-slate-950/70 p-3">
            {!data || data.recent_turns.length === 0 ? (
              <p className="text-center text-xs text-slate-500">
                No turns recorded yet for this session.
              </p>
            ) : (
              data.recent_turns.map((turn) => (
                <div key={turn.id} className="flex items-start gap-2.5 text-sm">
                  <span
                    className={`mt-0.5 shrink-0 rounded border px-1.5 py-0.5 font-mono text-[11px] font-semibold ${
                      SPEAKER_STYLES[turn.speaker]
                    }`}
                  >
                    [{turn.speaker}]
                  </span>
                  <p className="text-slate-200">{turn.content}</p>
                </div>
              ))
            )}
          </div>
        </div>
      </section>
    </div>
  );
}
