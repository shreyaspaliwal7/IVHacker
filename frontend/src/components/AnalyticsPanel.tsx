import { useCallback, useEffect, useMemo, useState } from "react";
import { BarChart3, Cloud, Pin, PinOff, Search } from "lucide-react";
import { api } from "../api";
import type { SessionDetailsResponse, SessionSummary, SyncStatus, TurnRecord } from "../types";

export function AnalyticsPanel() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [details, setDetails] = useState<SessionDetailsResponse | null>(null);
  const [searchQuery, setSearchQuery] = useState("");
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [syncBanner, setSyncBanner] = useState<string | null>(null);

  const loadSessions = useCallback(async () => {
    try {
      const [list, sync] = await Promise.all([api.listSessions(), api.getSyncStatus()]);
      setSessions(list);
      setSyncStatus(sync);
      if (!selectedId && list.length > 0) {
        setSelectedId(list[0].id);
      }
    } catch {
      // handled gracefully in UI
    }
  }, [selectedId]);

  const loadDetails = useCallback(async (sessionId: string) => {
    try {
      const d = await api.getSessionDetails(sessionId);
      setDetails(d);
    } catch {
      setDetails(null);
    }
  }, []);

  useEffect(() => {
    void loadSessions();
  }, [loadSessions]);

  useEffect(() => {
    if (selectedId) {
      void loadDetails(selectedId);
    }
  }, [loadDetails, selectedId]);

  const filteredTranscript = useMemo(() => {
    if (!details) return [];
    const q = searchQuery.trim().toLowerCase();
    if (!q) return details.transcript;
    return details.transcript.filter(
      (t) =>
        t.content.toLowerCase().includes(q) ||
        t.speaker.toLowerCase().includes(q) ||
        (t.model ?? "").toLowerCase().includes(q),
    );
  }, [details, searchQuery]);

  const aiLatencies = useMemo(() => {
    if (!details) return [];
    return details.transcript.filter((t) => t.speaker === "AI" && t.latency_ms != null);
  }, [details]);

  const maxLatency = useMemo(() => {
    if (aiLatencies.length === 0) return 1000;
    return Math.max(...aiLatencies.map((t) => t.latency_ms ?? 0), 100);
  }, [aiLatencies]);

  async function handleTogglePin(turn: TurnRecord) {
    if (!selectedId) return;
    await api.pinTurn(selectedId, turn.id, !turn.is_pinned);
    await Promise.all([loadDetails(selectedId), loadSessions()]);
  }

  async function handleSyncSession() {
    if (!selectedId) return;
    const res = await api.syncSession(selectedId);
    setSyncBanner(res.message);
  }

  return (
    <div className="grid gap-6 lg:grid-cols-12">
      {/* Past Meetings List */}
      <aside className="space-y-3 lg:col-span-4">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
          <h2 className="mb-3 text-sm font-semibold text-slate-100">
            Past Meetings ({sessions.length})
          </h2>
          {sessions.length === 0 ? (
            <p className="text-xs text-slate-400">
              No meeting sessions logged yet. Start talking or test the playground.
            </p>
          ) : (
            <div className="space-y-2">
              {sessions.map((s) => {
                const active = s.id === selectedId;
                return (
                  <button
                    key={s.id}
                    type="button"
                    onClick={() => setSelectedId(s.id)}
                    className={`w-full rounded-lg border p-3 text-left transition ${
                      active
                        ? "border-emerald-500/40 bg-emerald-500/10"
                        : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium text-slate-100">{s.title}</span>
                      <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                        {s.active_style}
                      </span>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-3 text-[11px] text-slate-400">
                      <span>{s.turn_count} turns</span>
                      <span>{s.pinned_count} pinned</span>
                      <span>
                        {s.avg_latency_ms != null ? `${s.avg_latency_ms}ms avg` : "no AI yet"}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </aside>

      {/* Session Details, Charts, Pinned Answers & Transcript Search */}
      <div className="space-y-5 lg:col-span-8">
        {!details ? (
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-8 text-center text-sm text-slate-400">
            Select a session to inspect analytics, pinned responses, and full transcripts.
          </div>
        ) : (
          <>
            {/* Analytics Cards & Charts */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2">
                  <BarChart3 className="h-5 w-5 text-emerald-400" />
                  <div>
                    <h3 className="text-base font-semibold text-slate-100">
                      {details.session.title}
                    </h3>
                    <p className="text-xs font-mono text-slate-400">{details.session.id}</p>
                  </div>
                </div>

                <button
                  type="button"
                  onClick={() => void handleSyncSession()}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-sky-300 hover:bg-slate-700"
                >
                  <Cloud className="h-3.5 w-3.5" />
                  {syncStatus?.configured ? "Sync to Supabase" : "Local SQLite Mode"}
                </button>
              </div>

              {syncBanner && (
                <p className="mb-3 rounded-lg border border-slate-700 bg-slate-950/70 px-3 py-2 text-xs text-slate-300">
                  {syncBanner}
                </p>
              )}

              <div className="grid gap-4 md:grid-cols-2">
                {/* Talk-to-Listen Ratio Chart */}
                <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                  <div className="mb-2 flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-200">Talk-to-Listen Ratio</span>
                    <span className="text-slate-400">
                      You {details.analytics.talk_percent}% · Other {details.analytics.listen_percent}
                      %
                    </span>
                  </div>
                  <div className="flex h-4 w-full overflow-hidden rounded-full bg-slate-800">
                    <div
                      className="bg-emerald-500 transition-all"
                      style={{ width: `${details.analytics.talk_percent}%` }}
                      title={`You: ${details.analytics.talk_percent}%`}
                    />
                    <div
                      className="bg-sky-500 transition-all"
                      style={{ width: `${details.analytics.listen_percent}%` }}
                      title={`Other: ${details.analytics.listen_percent}%`}
                    />
                  </div>
                  <div className="mt-2 flex justify-between text-[11px] text-slate-400">
                    <span>
                      [You]: {details.analytics.you_words} words ({details.analytics.you_turns} turns)
                    </span>
                    <span>
                      [Other]: {details.analytics.other_words} words ({details.analytics.other_turns}{" "}
                      turns)
                    </span>
                  </div>
                </div>

                {/* Average AI Response Latency Chart */}
                <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4">
                  <div className="mb-2 flex items-center justify-between text-xs">
                    <span className="font-semibold text-slate-200">AI Response Latency</span>
                    <span className="text-emerald-300">
                      {details.analytics.avg_latency_ms != null
                        ? `${details.analytics.avg_latency_ms} ms avg`
                        : "N/A"}
                    </span>
                  </div>
                  {aiLatencies.length === 0 ? (
                    <p className="text-xs text-slate-500">No AI responses recorded yet.</p>
                  ) : (
                    <div className="flex h-12 items-end gap-1.5 pt-2">
                      {aiLatencies.map((t) => {
                        const pct = Math.max(12, Math.round(((t.latency_ms ?? 0) / maxLatency) * 100));
                        return (
                          <div
                            key={t.id}
                            title={`${t.model ?? "AI"}: ${t.latency_ms}ms`}
                            className="flex-1 rounded-t bg-violet-500/75 transition hover:bg-violet-400"
                            style={{ height: `${pct}%` }}
                          />
                        );
                      })}
                    </div>
                  )}
                  {details.analytics.min_latency_ms != null && (
                    <p className="mt-2 text-[11px] text-slate-400">
                      Min {details.analytics.min_latency_ms}ms · Max{" "}
                      {details.analytics.max_latency_ms}ms · {details.analytics.ai_turns} AI replies
                    </p>
                  )}
                </div>
              </div>
            </section>

            {/* Pinned AI Responses */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <h4 className="mb-3 flex items-center gap-2 text-sm font-semibold text-amber-300">
                <Pin className="h-4 w-4" />
                Pinned AI Answers ({details.pinned_responses.length})
              </h4>
              {details.pinned_responses.length === 0 ? (
                <p className="text-xs text-slate-400">
                  No pinned answers yet. Pin responses from the HUD or transcript below.
                </p>
              ) : (
                <div className="space-y-2">
                  {details.pinned_responses.map((pin) => (
                    <div
                      key={`pinned-${pin.id}`}
                      className="flex items-start justify-between gap-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-slate-100"
                    >
                      <p className="whitespace-pre-wrap">{pin.content}</p>
                      <button
                        type="button"
                        onClick={() => void handleTogglePin(pin)}
                        className="shrink-0 text-amber-300 hover:text-amber-200"
                        title="Unpin"
                      >
                        <PinOff className="h-4 w-4" />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </section>

            {/* Full Transcript Search */}
            <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h4 className="text-sm font-semibold text-slate-100">
                  Full Transcript ({filteredTranscript.length})
                </h4>
                <div className="relative w-full sm:w-64">
                  <Search className="pointer-events-none absolute top-2.5 left-2.5 h-3.5 w-3.5 text-slate-500" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search transcript..."
                    className="w-full rounded-lg border border-slate-700 bg-slate-950 py-1.5 pr-3 pl-8 text-xs text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
                  />
                </div>
              </div>

              <div className="max-h-80 space-y-2 overflow-y-auto">
                {filteredTranscript.map((turn) => (
                  <div
                    key={turn.id}
                    className="flex items-start justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
                  >
                    <div className="space-y-0.5">
                      <div className="flex items-center gap-2">
                        <span
                          className={`font-mono font-semibold ${
                            turn.speaker === "You"
                              ? "text-emerald-400"
                              : turn.speaker === "Other"
                                ? "text-sky-400"
                                : "text-violet-400"
                          }`}
                        >
                          [{turn.speaker}]
                        </span>
                        {turn.latency_ms != null && (
                          <span className="text-[10px] text-slate-500">{turn.latency_ms}ms</span>
                        )}
                      </div>
                      <p className="whitespace-pre-wrap text-slate-200">{turn.content}</p>
                    </div>

                    {turn.speaker === "AI" && (
                      <button
                        type="button"
                        onClick={() => void handleTogglePin(turn)}
                        className={`shrink-0 ${
                          turn.is_pinned ? "text-amber-300" : "text-slate-500 hover:text-amber-300"
                        }`}
                        title={turn.is_pinned ? "Unpin" : "Pin response"}
                      >
                        <Pin className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </section>
          </>
        )}
      </div>
    </div>
  );
}
