import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import {
  Camera,
  ChevronDown,
  ChevronUp,
  EyeOff,
  KeyRound,
  Mic,
  MicOff,
  MousePointer,
  MousePointerClick,
  Pin,
  PinOff,
  Send,
  Share2,
  Sparkles,
  SunMoon,
  Wifi,
  WifiOff,
  X,
} from "lucide-react";
import { api } from "../api";
import {
  getOverlayState,
  isTauriRuntime,
  quitAppCommand,
  resolveWsUrl,
  setClickThroughCommand,
  subscribeTauriOverlayEvents,
  toggleClickThroughCommand,
  type ShortcutActionPayload,
} from "../lib/tauriBridge";
import type {
  ApiKeyRecord,
  HelperHintRecord,
  OverlayTheme,
  PromptStyle,
  TurnRecord,
} from "../types";

interface OverlayProps {
  sessionId?: string;
  onExitOverlay?: () => void;
}

const STYLE_PILLS: Array<{ label: string; style: PromptStyle; shortcut: string }> = [
  { label: "Short", style: "Short Bullets", shortcut: "Ctrl+1" },
  { label: "STAR", style: "STAR Behavioral", shortcut: "Ctrl+2" },
  { label: "Technical", style: "Technical Deep-Dive", shortcut: "Ctrl+3" },
  { label: "Code", style: "Code Walkthrough", shortcut: "Ctrl+4" },
];

const THEMES: OverlayTheme[] = ["Default Glass", "Dark", "Light"];

export function Overlay({ sessionId = "default-meeting", onExitOverlay }: OverlayProps) {
  const [theme, setTheme] = useState<OverlayTheme>("Default Glass");
  const [transparency, setTransparency] = useState<number>(88);
  const [activeStyle, setActiveStyle] = useState<PromptStyle>("Short Bullets");
  const [clickThrough, setClickThrough] = useState<boolean>(false);
  const [captureExcluded, setCaptureExcluded] = useState<boolean>(false);
  const [wsConnected, setWsConnected] = useState<boolean>(false);
  const [audioRunning, setAudioRunning] = useState<boolean>(false);

  const [keys, setKeys] = useState<ApiKeyRecord[]>([]);
  const [activeKeyLabel, setActiveKeyLabel] = useState<string>("Auto Pool");
  const [turns, setTurns] = useState<TurnRecord[]>([]);
  const [hints, setHints] = useState<HelperHintRecord[]>([]);
  const [streamingText, setStreamingText] = useState<string>("");
  const [isStreaming, setIsStreaming] = useState<boolean>(false);
  const [promptInput, setPromptInput] = useState<string>("");
  const [statusNotice, setStatusNotice] = useState<string | null>(null);
  const [screenAttached, setScreenAttached] = useState<boolean>(false);

  const wsRef = useRef<WebSocket | null>(null);
  const answersScrollRef = useRef<HTMLDivElement | null>(null);
  const inTauri = isTauriRuntime();

  const loadMetadata = useCallback(async () => {
    try {
      const [keyList, turnsData, health] = await Promise.all([
        api.listKeys(),
        api.getSessionTurns(sessionId),
        api.health(),
      ]);
      setKeys(keyList);
      setTurns(turnsData.all_turns);
      if (turnsData.session.active_style) {
        setActiveStyle(turnsData.session.active_style as PromptStyle);
      }
      setAudioRunning(Boolean(health.audio_running));

      const firstReady = keyList.find((k) => k.is_active && k.cooldown_remaining_seconds === 0);
      if (firstReady) {
        setActiveKeyLabel(`${firstReady.label} (${firstReady.provider})`);
      } else if (keyList.some((k) => k.is_active)) {
        setActiveKeyLabel("Cooldown / Failover");
      } else {
        setActiveKeyLabel("Ollama Local Fallback");
      }
    } catch {
      setStatusNotice("Backend offline — start FastAPI on :8000");
    }
  }, [sessionId]);

  useEffect(() => {
    void loadMetadata();
  }, [loadMetadata]);

  useEffect(() => {
    if (!inTauri) return;
    void getOverlayState().then((st) => {
      setClickThrough(st.click_through);
      setCaptureExcluded(st.capture_excluded);
    });
  }, [inTauri]);

  // WebSocket live connection with automatic reconnect while backend warms up
  useEffect(() => {
    let closedByCleanup = false;
    let reconnectTimer: number | undefined;

    function connect() {
      if (closedByCleanup) return;
      const ws = new WebSocket(resolveWsUrl(sessionId));
      wsRef.current = ws;

      ws.onopen = () => {
        setWsConnected(true);
        setStatusNotice(null);
        void loadMetadata();
      };
      ws.onclose = () => {
        setWsConnected(false);
        wsRef.current = null;
        if (!closedByCleanup) {
          reconnectTimer = window.setTimeout(connect, 2000);
        }
      };
      ws.onerror = () => {
        setWsConnected(false);
      };

      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data as string) as Record<string, unknown>;
          const msgType = String(msg.type ?? "");

          if (msgType === "connected") {
            const sess = msg.session as { active_style?: PromptStyle } | undefined;
            if (sess?.active_style) {
              setActiveStyle(sess.active_style);
            }
            if (Array.isArray(msg.recent_turns)) {
              setTurns(msg.recent_turns as TurnRecord[]);
            }
            if (Array.isArray(msg.hints)) {
              setHints(msg.hints as HelperHintRecord[]);
            }
          } else if (msgType === "helper_hint") {
            const hint = msg.hint as HelperHintRecord;
            setHints((prev) => [...prev.filter((h) => h.id !== hint.id), hint]);
          } else if (msgType === "transcript") {
            const turn = msg.turn as TurnRecord;
            setTurns((prev) => [...prev.filter((t) => t.id !== turn.id), turn]);
          } else if (msgType === "style_updated") {
            if (typeof msg.active_style === "string") {
              setActiveStyle(msg.active_style as PromptStyle);
            }
          } else if (msgType === "screen_captured") {
            setScreenAttached(true);
            setStatusNotice(`Screen captured (${String(msg.width)}x${String(msg.height)})`);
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
            const routing = msg.routing as
              | { tier_display_name?: string; key_label?: string | null }
              | undefined;
            if (routing?.key_label) {
              setActiveKeyLabel(`${routing.key_label} · ${routing.tier_display_name ?? ""}`);
            } else if (routing?.tier_display_name) {
              setActiveKeyLabel(routing.tier_display_name);
            }
          } else if (msgType === "audio_status") {
            setAudioRunning(Boolean(msg.running));
          } else if (msgType === "error") {
            setIsStreaming(false);
            setStatusNotice(String(msg.detail ?? "WebSocket error"));
          }
        } catch {
          // ignore malformed frames
        }
      };
    }

    connect();
    return () => {
      closedByCleanup = true;
      if (reconnectTimer !== undefined) {
        window.clearTimeout(reconnectTimer);
      }
      wsRef.current?.close();
      wsRef.current = null;
    };
  }, [loadMetadata, sessionId]);

  const triggerAiAssist = useCallback(
    async (instruction?: string) => {
      setStatusNotice(null);
      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(
          JSON.stringify({
            type: "assist",
            instruction: instruction?.trim() || null,
            style: activeStyle,
            include_screen: true,
          }),
        );
        return;
      }
      try {
        setIsStreaming(true);
        const res = await api.assistSession(sessionId, instruction?.trim(), activeStyle);
        setTurns((prev) => [...prev.filter((t) => t.id !== res.turn.id), res.turn]);
        setActiveKeyLabel(res.routing.key_label ?? res.routing.tier_display_name);
      } catch (err) {
        setStatusNotice(err instanceof Error ? err.message : "Assist failed");
      } finally {
        setIsStreaming(false);
      }
    },
    [activeStyle, sessionId],
  );

  const handleSelectStyle = useCallback(
    async (nextStyle: PromptStyle) => {
      setActiveStyle(nextStyle);
      const ws = wsRef.current;
      if (ws && ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "set_style", style: nextStyle }));
      } else {
        try {
          await api.setSessionStyle(sessionId, nextStyle);
        } catch {
          // ignore if offline
        }
      }
    },
    [sessionId],
  );

  const aiTurns = useMemo(() => turns.filter((t) => t.speaker === "AI"), [turns]);
  const pinnedTurns = useMemo(() => turns.filter((t) => t.is_pinned), [turns]);
  const transcriptTurns = useMemo(
    () => turns.filter((t) => t.speaker === "Other" || t.speaker === "You").slice(-4),
    [turns],
  );

  const togglePinTurn = useCallback(
    async (turn: TurnRecord) => {
      const nextPinned = !turn.is_pinned;
      try {
        const updated = await api.pinTurn(sessionId, turn.id, nextPinned);
        setTurns((prev) => prev.map((t) => (t.id === updated.id ? updated : t)));
      } catch (err) {
        setStatusNotice(err instanceof Error ? err.message : "Pin update failed");
      }
    },
    [sessionId],
  );

  const scrollAnswers = useCallback((direction: "up" | "down") => {
    const el = answersScrollRef.current;
    if (!el) return;
    el.scrollBy({ top: direction === "up" ? -140 : 140, behavior: "smooth" });
  }, []);

  const handleShortcutAction = useCallback(
    (payload: ShortcutActionPayload) => {
      if (payload.action === "trigger_ai") {
        void triggerAiAssist();
      } else if (payload.action === "set_style" && payload.style) {
        void handleSelectStyle(payload.style as PromptStyle);
      } else if (payload.action === "toggle_pin") {
        const latestAi = aiTurns[aiTurns.length - 1];
        if (latestAi) {
          void togglePinTurn(latestAi);
        }
      } else if (payload.action === "scroll_up") {
        scrollAnswers("up");
      } else if (payload.action === "scroll_down") {
        scrollAnswers("down");
      }
    },
    [aiTurns, handleSelectStyle, scrollAnswers, togglePinTurn, triggerAiAssist],
  );

  // Tauri global shortcuts
  useEffect(() => {
    if (!inTauri) return;
    let cleanup = () => {};
    void subscribeTauriOverlayEvents({
      onShortcut: handleShortcutAction,
      onClickThroughChanged: (enabled) => setClickThrough(enabled),
    }).then((fn) => {
      cleanup = fn;
    });
    return () => cleanup();
  }, [handleShortcutAction, inTauri]);

  // Browser-mode keyboard shortcut fallback
  useEffect(() => {
    if (inTauri) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.ctrlKey) return;
      if (e.shiftKey && e.code === "KeyM") {
        e.preventDefault();
        setClickThrough((prev) => !prev);
      } else if (e.shiftKey && e.code === "KeyQ") {
        e.preventDefault();
        if (onExitOverlay) onExitOverlay();
      } else if (e.code === "Space") {
        e.preventDefault();
        void triggerAiAssist();
      } else if (e.code === "Digit1") {
        e.preventDefault();
        void handleSelectStyle("Short Bullets");
      } else if (e.code === "Digit2") {
        e.preventDefault();
        void handleSelectStyle("STAR Behavioral");
      } else if (e.code === "Digit3") {
        e.preventDefault();
        void handleSelectStyle("Technical Deep-Dive");
      } else if (e.code === "Digit4") {
        e.preventDefault();
        void handleSelectStyle("Code Walkthrough");
      } else if (e.code === "KeyP") {
        e.preventDefault();
        const latestAi = aiTurns[aiTurns.length - 1];
        if (latestAi) void togglePinTurn(latestAi);
      } else if (e.code === "ArrowUp") {
        e.preventDefault();
        scrollAnswers("up");
      } else if (e.code === "ArrowDown") {
        e.preventDefault();
        scrollAnswers("down");
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    aiTurns,
    handleSelectStyle,
    inTauri,
    onExitOverlay,
    scrollAnswers,
    togglePinTurn,
    triggerAiAssist,
  ]);

  async function handleToggleClickThrough() {
    if (inTauri) {
      try {
        const next = await toggleClickThroughCommand();
        setClickThrough(next);
      } catch (err) {
        setStatusNotice(err instanceof Error ? err.message : "Toggle failed");
      }
    } else {
      setClickThrough((prev) => !prev);
    }
  }

  async function handleToggleAudio() {
    try {
      if (audioRunning) {
        await api.stopAudio();
        setAudioRunning(false);
      } else {
        await api.startAudio(sessionId);
        setAudioRunning(true);
      }
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : "Audio device unavailable");
    }
  }

  async function handleCaptureScreen() {
    try {
      const cap = await api.captureScreen(sessionId);
      setScreenAttached(true);
      setStatusNotice(`Attached ${cap.width}x${cap.height} frame`);
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : "Screen capture failed");
    }
  }

  async function handleShareSession() {
    try {
      const share = await api.createShareLink(sessionId);
      const webOrigin = inTauri ? "http://localhost:5173" : window.location.origin;
      const fullUrl = `${webOrigin}${share.share_path}`;
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(fullUrl);
        setStatusNotice(`Copied live link: ${share.share_path}`);
      } else {
        setStatusNotice(`Live URL: ${fullUrl}`);
      }
    } catch (err) {
      setStatusNotice(err instanceof Error ? err.message : "Share failed");
    }
  }

  function handleFormSubmit(e: FormEvent) {
    e.preventDefault();
    void triggerAiAssist(promptInput);
    setPromptInput("");
  }

  const alpha = Math.max(0.2, Math.min(1, transparency / 100));
  const surfaceStyle =
    theme === "Light"
      ? { backgroundColor: `rgba(248, 250, 252, ${alpha})` }
      : theme === "Dark"
        ? { backgroundColor: `rgba(9, 13, 22, ${alpha})` }
        : { backgroundColor: `rgba(15, 23, 42, ${Math.min(0.92, alpha * 0.86)})` };

  const isLight = theme === "Light";
  const textPrimary = isLight ? "text-slate-900" : "text-slate-100";
  const textMuted = isLight ? "text-slate-600" : "text-slate-400";
  const borderColor = isLight ? "border-slate-300/80" : "border-white/15";
  const cardBg = isLight ? "bg-white/75" : "bg-slate-950/55";
  const activeKeyCount = keys.filter((k) => k.is_active).length;

  return (
    <div
      className={`flex h-screen w-full flex-col overflow-hidden rounded-2xl border ${borderColor} ${textPrimary} shadow-2xl ${
        theme === "Default Glass" ? "backdrop-blur-xl" : "backdrop-blur-md"
      }`}
      style={surfaceStyle}
    >
      {/* Top Drag & Status Header */}
      <header
        data-tauri-drag-region
        className={`flex flex-wrap items-center justify-between gap-2 border-b ${borderColor} px-3.5 py-2.5 select-none`}
      >
        <div className="flex items-center gap-2" data-tauri-drag-region>
          <Sparkles className="h-4 w-4 text-emerald-400" />
          <span className="text-xs font-bold tracking-wide uppercase">IVHacker HUD</span>
          {captureExcluded && (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-500/15 px-2 py-0.5 text-[10px] font-medium text-emerald-400">
              <EyeOff className="h-3 w-3" /> Stealth
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
          <span
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
              wsConnected
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
                : "border-rose-500/30 bg-rose-500/10 text-rose-400"
            }`}
          >
            {wsConnected ? <Wifi className="h-3 w-3" /> : <WifiOff className="h-3 w-3" />}
            {wsConnected ? "Live" : "Offline"}
          </span>

          <span
            title={`Active keys: ${activeKeyCount}`}
            className={`inline-flex items-center gap-1 rounded-full border ${borderColor} ${cardBg} px-2 py-0.5 ${textMuted}`}
          >
            <KeyRound className="h-3 w-3 text-sky-400" />
            <span className="max-w-[115px] truncate">{activeKeyLabel}</span>
          </span>

          <button
            type="button"
            onClick={() => void handleToggleClickThrough()}
            title="Toggle Click-Through Mode (Ctrl+Shift+M)"
            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-medium transition ${
              clickThrough
                ? "border-amber-500/40 bg-amber-500/20 text-amber-300"
                : `${borderColor} ${cardBg} ${textMuted}`
            }`}
          >
            {clickThrough ? (
              <MousePointerClick className="h-3 w-3" />
            ) : (
              <MousePointer className="h-3 w-3" />
            )}
            {clickThrough ? "Click-Through ON" : "Interactive"}
          </button>

          <button
            type="button"
            onClick={() => void handleShareSession()}
            title="Copy Shareable Live Session URL"
            className={`inline-flex items-center gap-1 rounded-full border ${borderColor} ${cardBg} px-2 py-0.5 ${textMuted} hover:opacity-90`}
          >
            <Share2 className="h-3 w-3 text-emerald-400" />
            Share
          </button>

          {onExitOverlay && (
            <button
              type="button"
              onClick={() => {
                if (inTauri) {
                  void setClickThroughCommand(false).finally(onExitOverlay);
                } else {
                  onExitOverlay();
                }
              }}
              className={`rounded-md border ${borderColor} px-2 py-0.5 text-[10px] ${textMuted} hover:opacity-80`}
            >
              Dashboard
            </button>
          )}

          {inTauri && (
            <button
              type="button"
              onClick={() => void quitAppCommand()}
              title="Close IVHacker (Ctrl+Shift+Q)"
              aria-label="Close IVHacker"
              className="inline-flex items-center rounded-md border border-rose-500/35 bg-rose-500/15 p-1 text-rose-300 transition hover:bg-rose-500/25"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </div>
      </header>

      {/* Theme & Transparency Controls + Quick Style Pills */}
      <div className={`space-y-2 border-b ${borderColor} px-3.5 py-2`}>
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
          <div className="flex items-center gap-1.5">
            <SunMoon className="h-3.5 w-3.5 text-sky-400" />
            {THEMES.map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => setTheme(t)}
                className={`rounded-md px-2 py-0.5 font-medium transition ${
                  theme === t
                    ? "bg-sky-500/20 text-sky-400 ring-1 ring-sky-500/40"
                    : `${textMuted} hover:opacity-80`
                }`}
              >
                {t}
              </button>
            ))}
          </div>

          <label className={`flex items-center gap-2 ${textMuted}`}>
            <span>Opacity {transparency}%</span>
            <input
              type="range"
              min={20}
              max={100}
              value={transparency}
              onChange={(e) => setTransparency(Number(e.target.value))}
              className="h-1.5 w-20 cursor-pointer accent-emerald-400"
            />
          </label>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {STYLE_PILLS.map((pill) => {
            const active = activeStyle === pill.style;
            return (
              <button
                key={pill.style}
                type="button"
                onClick={() => void handleSelectStyle(pill.style)}
                title={`${pill.style} (${pill.shortcut})`}
                className={`rounded-lg border px-2.5 py-1 text-xs font-medium transition ${
                  active
                    ? "border-emerald-500/40 bg-emerald-500/20 text-emerald-300"
                    : `${borderColor} ${cardBg} ${textMuted} hover:opacity-90`
                }`}
              >
                {pill.label}{" "}
                <span className="ml-1 text-[10px] opacity-60">{pill.shortcut}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Live Rolling Transcript Bar */}
      <div className={`border-b ${borderColor} px-3.5 py-2`}>
        <div className="mb-1 flex items-center justify-between text-[11px]">
          <span className={`font-semibold uppercase tracking-wider ${textMuted}`}>
            Live Transcript
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => void handleToggleAudio()}
              className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium ${
                audioRunning
                  ? "border-rose-500/40 bg-rose-500/15 text-rose-300"
                  : `${borderColor} ${cardBg} ${textMuted}`
              }`}
            >
              {audioRunning ? <Mic className="h-3 w-3" /> : <MicOff className="h-3 w-3" />}
              {audioRunning ? "Listening" : "Mic/Loopback"}
            </button>
            <button
              type="button"
              onClick={() => void handleCaptureScreen()}
              className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-medium ${
                screenAttached
                  ? "border-sky-500/40 bg-sky-500/15 text-sky-300"
                  : `${borderColor} ${cardBg} ${textMuted}`
              }`}
            >
              <Camera className="h-3 w-3" />
              {screenAttached ? "Screen Ready" : "Grab Screen"}
            </button>
          </div>
        </div>

        {hints.length > 0 && (
          <div className="mb-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1.5 text-[11px]">
            <span className="font-semibold text-emerald-300">
              Hint ({hints[hints.length - 1].sender_name}):{" "}
            </span>
            <span className={textPrimary}>{hints[hints.length - 1].content}</span>
          </div>
        )}

        <div className={`max-h-16 space-y-0.5 overflow-y-auto text-xs ${textMuted}`}>
          {transcriptTurns.length === 0 ? (
            <p className="italic opacity-70">Waiting for [Other] or [You] audio segments...</p>
          ) : (
            transcriptTurns.map((t) => (
              <div key={t.id} className="truncate">
                <span
                  className={
                    t.speaker === "You"
                      ? "font-semibold text-emerald-400"
                      : "font-semibold text-sky-400"
                  }
                >
                  [{t.speaker}]
                </span>{" "}
                <span className={textPrimary}>{t.content}</span>
              </div>
            ))
          )}
        </div>
      </div>

      {/* Pinned Responses Locked at Top */}
      {pinnedTurns.length > 0 && (
        <div className={`border-b ${borderColor} bg-amber-500/10 px-3.5 py-2`}>
          <div className="mb-1 flex items-center gap-1.5 text-[11px] font-semibold text-amber-300">
            <Pin className="h-3.5 w-3.5" />
            Pinned Responses ({pinnedTurns.length})
          </div>
          <div className="max-h-24 space-y-1.5 overflow-y-auto">
            {pinnedTurns.map((pin) => (
              <div
                key={`pin-${pin.id}`}
                className={`flex items-start justify-between gap-2 rounded-lg border border-amber-500/30 ${cardBg} px-2.5 py-1.5 text-xs`}
              >
                <p className="whitespace-pre-wrap">{pin.content}</p>
                <button
                  type="button"
                  onClick={() => void togglePinTurn(pin)}
                  title="Unpin"
                  className="shrink-0 text-amber-300 hover:text-amber-200"
                >
                  <PinOff className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Streaming & Historical AI Answer Feed */}
      <div ref={answersScrollRef} className="flex-1 space-y-2.5 overflow-y-auto px-3.5 py-3">
        {isStreaming && (
          <div className={`rounded-xl border border-emerald-500/40 ${cardBg} p-3`}>
            <div className="mb-1 flex items-center justify-between text-[11px] text-emerald-400">
              <span className="font-semibold">Streaming · {activeStyle}</span>
              <span className="animate-pulse">Generating...</span>
            </div>
            <p className="whitespace-pre-wrap text-sm leading-relaxed">
              {streamingText || "..."}
            </p>
          </div>
        )}

        {aiTurns.length === 0 && !isStreaming ? (
          <div className={`rounded-xl border border-dashed ${borderColor} p-5 text-center text-xs ${textMuted}`}>
            Press <kbd className="rounded border px-1.5 py-0.5 font-mono">Ctrl+Space</kbd> to
            generate an AI answer using live audio, screen context, RAG docs, and your last 10
            turns.
          </div>
        ) : (
          [...aiTurns].reverse().map((ans) => (
            <article key={ans.id} className={`rounded-xl border ${borderColor} ${cardBg} p-3`}>
              <div className={`mb-1.5 flex items-center justify-between text-[11px] ${textMuted}`}>
                <span>
                  {ans.model ?? "AI"}
                  {ans.latency_ms ? ` · ${ans.latency_ms}ms` : ""}
                </span>
                <button
                  type="button"
                  onClick={() => void togglePinTurn(ans)}
                  title="Pin/Unpin (Ctrl+P)"
                  className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition ${
                    ans.is_pinned ? "text-amber-300" : `${textMuted} hover:text-amber-300`
                  }`}
                >
                  <Pin className="h-3 w-3" />
                  {ans.is_pinned ? "Pinned" : "Pin"}
                </button>
              </div>
              <p className="whitespace-pre-wrap text-sm leading-relaxed">{ans.content}</p>
            </article>
          ))
        )}
      </div>

      {/* Footer Trigger Bar & Shortcut Hints */}
      <footer className={`border-t ${borderColor} px-3.5 py-2.5`}>
        {statusNotice && (
          <p className="mb-1.5 truncate text-[11px] text-amber-400">{statusNotice}</p>
        )}

        <form onSubmit={handleFormSubmit} className="flex items-center gap-1.5">
          <input
            type="text"
            value={promptInput}
            onChange={(e) => setPromptInput(e.target.value)}
            placeholder="Ask or press Ctrl+Space..."
            className={`min-w-0 flex-1 rounded-lg border ${borderColor} ${cardBg} px-2.5 py-1.5 text-xs ${textPrimary} placeholder:opacity-50 focus:border-emerald-500 focus:outline-none`}
          />
          <button
            type="submit"
            disabled={isStreaming}
            className="inline-flex items-center gap-1 rounded-lg bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
          >
            <Send className="h-3.5 w-3.5" />
            Ask
          </button>
          <button
            type="button"
            onClick={() => scrollAnswers("up")}
            title="Scroll Up (Ctrl+Up)"
            className={`rounded-lg border ${borderColor} ${cardBg} p-1.5 ${textMuted}`}
          >
            <ChevronUp className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={() => scrollAnswers("down")}
            title="Scroll Down (Ctrl+Down)"
            className={`rounded-lg border ${borderColor} ${cardBg} p-1.5 ${textMuted}`}
          >
            <ChevronDown className="h-3.5 w-3.5" />
          </button>
        </form>

        <div className={`mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[10px] ${textMuted}`}>
          <span>Ctrl+Space: Ask</span>
          <span>Ctrl+1-4: Style</span>
          <span>Ctrl+P: Pin</span>
          <span>Ctrl+↑/↓: Scroll</span>
          <span>Ctrl+Shift+M: Click-Through</span>
          <span>Ctrl+Shift+Q: Quit</span>
        </div>
      </footer>
    </div>
  );
}
