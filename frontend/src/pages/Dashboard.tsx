import { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Building2,
  Cloud,
  Cpu,
  Database,
  FileUp,
  KeyRound,
  Layers,
  MessageSquare,
} from "lucide-react";
import { api } from "../api";
import { AnalyticsPanel } from "../components/AnalyticsPanel";
import { ApiKeysPanel } from "../components/ApiKeysPanel";
import { ContextMemoryPanel } from "../components/ContextMemoryPanel";
import { DocumentsPanel } from "../components/DocumentsPanel";
import { WorkspacesPanel } from "../components/WorkspacesPanel";
import { isTauriRuntime, resolveApiBase } from "../lib/tauriBridge";
import type { ApiKeyRecord, HealthInfo, SyncStatus } from "../types";

export type DashboardSection = "settings" | "data" | "sessions" | "workspaces" | "memory";

interface DashboardProps {
  initialSection?: DashboardSection;
  onOpenOverlay: () => void;
}

function sectionToPath(section: DashboardSection): string {
  if (section === "settings") return "/settings";
  if (section === "data") return "/data";
  if (section === "sessions") return "/sessions";
  if (section === "workspaces") return "/workspaces";
  return "/memory";
}

export function Dashboard({ initialSection = "settings", onOpenOverlay }: DashboardProps) {
  const [section, setSection] = useState<DashboardSection>(initialSection);
  const [keys, setKeys] = useState<ApiKeyRecord[]>([]);
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [backendOffline, setBackendOffline] = useState(false);

  const loadState = useCallback(async () => {
    try {
      const [h, k, s] = await Promise.all([api.health(), api.listKeys(), api.getSyncStatus()]);
      setHealth(h);
      setKeys(k);
      setSyncStatus(s);
      setBackendOffline(false);
    } catch {
      setBackendOffline(true);
    }
  }, []);

  useEffect(() => {
    void loadState();
  }, [loadState]);

  useEffect(() => {
    setSection(initialSection);
  }, [initialSection]);

  function navigateSection(next: DashboardSection) {
    setSection(next);
    if (!isTauriRuntime() && typeof window !== "undefined") {
      window.history.pushState({}, "", sectionToPath(next));
    }
  }

  const activeCount = keys.filter((k) => k.is_active).length;
  const apiBaseLabel = resolveApiBase() || "Vite Proxy -> http://127.0.0.1:8000";

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/70 backdrop-blur">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-5 py-4">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-emerald-500/15 text-emerald-400 ring-1 ring-emerald-500/30">
              <Cpu className="h-5 w-5" />
            </div>
            <div>
              <h1 className="text-lg font-bold tracking-tight text-white">IVHacker Dashboard</h1>
              <p className="text-xs text-slate-400">
                Desktop + Web Sync ({apiBaseLabel})
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 ${
                backendOffline
                  ? "border-rose-500/30 bg-rose-500/10 text-rose-300"
                  : "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
              }`}
            >
              <Activity className="h-3.5 w-3.5" />
              {backendOffline ? "Backend Offline" : "FastAPI Online"}
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-800/80 px-3 py-1 text-slate-300">
              <Database className="h-3.5 w-3.5 text-sky-400" />
              {activeCount} Active Keys
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-700 bg-slate-800/80 px-3 py-1 text-slate-300">
              <Cloud className="h-3.5 w-3.5 text-violet-400" />
              {syncStatus?.configured ? "Supabase Sync ON" : "Local SQLite"}
            </span>
            {health && (
              <span className="rounded-full border border-slate-700 bg-slate-800/80 px-3 py-1 text-slate-300">
                Ollama: {health.ollama_model}
              </span>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-5 py-6">
        <nav className="mb-6 flex flex-wrap items-center gap-2 border-b border-slate-800 pb-3">
          <button
            type="button"
            onClick={() => navigateSection("settings")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition ${
              section === "settings"
                ? "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <KeyRound className="h-4 w-4" />
            API Keys (/settings)
          </button>

          <button
            type="button"
            onClick={() => navigateSection("data")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition ${
              section === "data"
                ? "bg-sky-500/15 text-sky-300 ring-1 ring-sky-500/30"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <FileUp className="h-4 w-4" />
            Upload Your Data
          </button>

          <button
            type="button"
            onClick={() => navigateSection("sessions")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition ${
              section === "sessions"
                ? "bg-violet-500/15 text-violet-300 ring-1 ring-violet-500/30"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <BarChart3 className="h-4 w-4" />
            Sessions &amp; Analytics
          </button>

          <button
            type="button"
            onClick={() => navigateSection("workspaces")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition ${
              section === "workspaces"
                ? "bg-cyan-500/15 text-cyan-300 ring-1 ring-cyan-500/30"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <Building2 className="h-4 w-4" />
            Team Workspaces
          </button>

          <button
            type="button"
            onClick={() => navigateSection("memory")}
            className={`inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-sm font-medium transition ${
              section === "memory"
                ? "bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30"
                : "text-slate-400 hover:bg-slate-900 hover:text-slate-200"
            }`}
          >
            <MessageSquare className="h-4 w-4" />
            Live Playground
          </button>

          <button
            type="button"
            onClick={onOpenOverlay}
            className="ml-auto inline-flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-4 py-2 text-sm font-medium text-emerald-300 transition hover:bg-emerald-500/20"
          >
            <Layers className="h-4 w-4" />
            {isTauriRuntime() ? "Back to Stealth HUD" : "Launch Stealth HUD"}
          </button>
        </nav>

        {section === "settings" && <ApiKeysPanel keys={keys} onKeysChanged={loadState} />}
        {section === "data" && <DocumentsPanel />}
        {section === "sessions" && <AnalyticsPanel />}
        {section === "workspaces" && <WorkspacesPanel />}
        {section === "memory" && <ContextMemoryPanel />}
      </main>
    </div>
  );
}
