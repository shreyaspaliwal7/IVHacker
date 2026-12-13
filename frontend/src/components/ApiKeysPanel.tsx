import { useEffect, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  KeyRound,
  Plus,
  RefreshCw,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import { api } from "../api";
import type { ApiKeyRecord, KeyTestResult, Provider } from "../types";

interface ApiKeysPanelProps {
  keys: ApiKeyRecord[];
  onKeysChanged: () => Promise<void>;
}

const PROVIDER_META: Record<
  Provider,
  { name: string; link: string; linkLabel: string; tip: string; badgeClass: string }
> = {
  gemini: {
    name: "Google Gemini",
    link: "https://aistudio.google.com/apikey",
    linkLabel: "Get Free Gemini API Key",
    tip: "Create keys in separate Google Cloud projects for separate daily quotas",
    badgeClass: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  },
  groq: {
    name: "Groq (Llama 3.3 70B & Whisper)",
    link: "https://console.groq.com/keys",
    linkLabel: "Get Free Groq API Key",
    tip: "Create keys in separate accounts for separate quotas",
    badgeClass: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  },
};

export function ApiKeysPanel({ keys, onKeysChanged }: ApiKeysPanelProps) {
  const [provider, setProvider] = useState<Provider>("gemini");
  const [label, setLabel] = useState("");
  const [rawKey, setRawKey] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [testingDraft, setTestingDraft] = useState(false);
  const [busyKeyId, setBusyKeyId] = useState<number | null>(null);
  const [banner, setBanner] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [tickNowMs, setTickNowMs] = useState<number>(() => Date.now());

  const hasCooldown = keys.some((k) => k.cooldown_remaining_seconds > 0);
  useEffect(() => {
    if (!hasCooldown) return;
    const id = window.setInterval(() => setTickNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [hasCooldown]);

  async function handleAddKey(e: FormEvent) {
    e.preventDefault();
    if (!rawKey.trim()) return;
    setSubmitting(true);
    setBanner(null);
    try {
      await api.createKey({
        provider,
        api_key: rawKey.trim(),
        label: label.trim() || undefined,
      });
      setRawKey("");
      setLabel("");
      setBanner({
        kind: "ok",
        text: `Saved ${PROVIDER_META[provider].name} key to local SQLite.`,
      });
      await onKeysChanged();
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Failed to save key" });
    } finally {
      setSubmitting(false);
    }
  }

  async function handleTestDraft() {
    if (!rawKey.trim()) return;
    setTestingDraft(true);
    setBanner(null);
    try {
      const res: KeyTestResult = await api.testRawKey({
        provider,
        api_key: rawKey.trim(),
      });
      setBanner({ kind: res.ok ? "ok" : "error", text: res.message });
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Key test failed" });
    } finally {
      setTestingDraft(false);
    }
  }

  async function handleTestSaved(keyId: number) {
    setBusyKeyId(keyId);
    setBanner(null);
    try {
      const res = await api.testKey(keyId);
      setBanner({ kind: res.ok ? "ok" : "error", text: res.message });
      await onKeysChanged();
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Test failed" });
    } finally {
      setBusyKeyId(null);
    }
  }

  async function handleToggleActive(item: ApiKeyRecord) {
    setBusyKeyId(item.id);
    setBanner(null);
    try {
      await api.updateKey(item.id, { is_active: !item.is_active });
      await onKeysChanged();
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Update failed" });
    } finally {
      setBusyKeyId(null);
    }
  }

  async function handleDelete(keyId: number) {
    setBusyKeyId(keyId);
    setBanner(null);
    try {
      await api.deleteKey(keyId);
      await onKeysChanged();
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Delete failed" });
    } finally {
      setBusyKeyId(null);
    }
  }

  function getLiveCooldownSeconds(item: ApiKeyRecord): number {
    if (item.cooldown_until) {
      return Math.max(0, Math.round(item.cooldown_until - tickNowMs / 1000));
    }
    return item.cooldown_remaining_seconds;
  }

  function renderStatusBadge(item: ApiKeyRecord) {
    const cooldownSec = getLiveCooldownSeconds(item);
    if (!item.is_active) {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] font-medium text-slate-400">
          Disabled
        </span>
      );
    }
    if (cooldownSec > 0) {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-amber-500/40 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-300">
          <Clock className="h-3 w-3" />
          Cooling Down {cooldownSec}s
        </span>
      );
    }
    if (item.last_test_status === "error" || (item.last_error && !item.last_test_status)) {
      return (
        <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 text-[11px] font-medium text-rose-300">
          <AlertTriangle className="h-3 w-3" />
          Invalid
        </span>
      );
    }
    return (
      <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-300">
        <CheckCircle2 className="h-3 w-3" />
        Active
      </span>
    );
  }

  return (
    <div className="space-y-6">
      {/* Add Key + Prominent Free Key Links */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <div className="mb-4 flex items-center gap-2.5">
          <KeyRound className="h-5 w-5 text-emerald-400" />
          <div>
            <h2 className="text-base font-semibold text-slate-100">
              In-App Multi-Key Manager
            </h2>
            <p className="text-xs text-slate-400">
              Paste multiple free-tier Gemini and Groq keys for round-robin load balancing and
              instant 429 failover.
            </p>
          </div>
        </div>

        <div className="grid gap-5 lg:grid-cols-12">
          <form onSubmit={handleAddKey} className="grid gap-3 md:grid-cols-12 lg:col-span-7">
            <div className="md:col-span-4">
              <label className="mb-1 block text-xs font-medium text-slate-400">Provider</label>
              <select
                value={provider}
                onChange={(e) => setProvider(e.target.value as Provider)}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-emerald-500 focus:outline-none"
              >
                <option value="gemini">Google Gemini</option>
                <option value="groq">Groq</option>
              </select>
            </div>

            <div className="md:col-span-8">
              <label className="mb-1 block text-xs font-medium text-slate-400">
                Label (optional)
              </label>
              <input
                type="text"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder={provider === "gemini" ? "GCP Project A" : "Groq Account 1"}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-emerald-500 focus:outline-none"
              />
            </div>

            <div className="md:col-span-12">
              <label className="mb-1 block text-xs font-medium text-slate-400">API Key</label>
              <input
                type="password"
                value={rawKey}
                onChange={(e) => setRawKey(e.target.value)}
                placeholder={provider === "gemini" ? "AIza..." : "gsk_..."}
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-sm text-slate-100 placeholder:text-slate-600 focus:border-emerald-500 focus:outline-none"
                required
              />
            </div>

            <div className="flex flex-wrap items-center gap-2.5 md:col-span-12">
              <button
                type="submit"
                disabled={submitting || !rawKey.trim()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Plus className="h-4 w-4" />
                {submitting ? "Saving..." : "Save Key"}
              </button>
              <button
                type="button"
                onClick={handleTestDraft}
                disabled={testingDraft || !rawKey.trim()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-4 py-2 text-sm font-medium text-slate-200 transition hover:border-slate-600 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <ShieldCheck className="h-4 w-4 text-sky-400" />
                {testingDraft ? "Testing..." : "Test Before Saving"}
              </button>
            </div>
          </form>

          {/* Prominent Free Quota Links right beside the inputs */}
          <div className="space-y-3 lg:col-span-5">
            {(["gemini", "groq"] as const).map((p) => {
              const info = PROVIDER_META[p];
              return (
                <div
                  key={p}
                  className="rounded-lg border border-slate-800 bg-slate-950/75 p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-slate-200">{info.name}</span>
                    <a
                      href={info.link}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1.5 rounded-md border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-1 text-xs font-semibold text-emerald-300 transition hover:bg-emerald-500/25"
                    >
                      {info.linkLabel}
                      <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                  </div>
                  <p className="mt-1.5 text-xs text-slate-400">Tip: {info.tip}.</p>
                </div>
              );
            })}
          </div>
        </div>

        {banner && (
          <div
            className={`mt-4 flex items-center gap-2 rounded-lg border px-3.5 py-2.5 text-xs ${
              banner.kind === "ok"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-rose-500/30 bg-rose-500/10 text-rose-300"
            }`}
          >
            {banner.kind === "ok" ? (
              <CheckCircle2 className="h-4 w-4 shrink-0" />
            ) : (
              <XCircle className="h-4 w-4 shrink-0" />
            )}
            <span>{banner.text}</span>
          </div>
        )}
      </section>

      {/* Registered Keys List */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h3 className="text-base font-semibold text-slate-100">
              Configured Key Pool ({keys.length})
            </h3>
            <p className="text-xs text-slate-400">
              Round-robin request counts and live cooldown states across Gemini Flash, Flash-Lite,
              and Groq.
            </p>
          </div>
          <button
            type="button"
            onClick={() => void onKeysChanged()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-300 transition hover:bg-slate-700"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Refresh
          </button>
        </div>

        {keys.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-700 bg-slate-950/50 p-6 text-center text-sm text-slate-400">
            No Gemini or Groq keys registered yet. Paste a key above or add them in{" "}
            <code className="rounded bg-slate-800 px-1.5 py-0.5 text-xs text-slate-200">
              backend/.env
            </code>
            . Local Ollama remains available as fallback.
          </div>
        ) : (
          <div className="space-y-2.5">
            {keys.map((item) => {
              const busy = busyKeyId === item.id;
              const pMeta = PROVIDER_META[item.provider];
              return (
                <div
                  key={item.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-950/70 px-4 py-3"
                >
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded-md border px-2 py-0.5 text-[11px] font-semibold uppercase ${pMeta.badgeClass}`}
                      >
                        {item.provider}
                      </span>
                      <span className="font-medium text-slate-100">{item.label}</span>
                      <code className="rounded bg-slate-900 px-2 py-0.5 font-mono text-xs text-slate-400">
                        {item.masked_key}
                      </code>
                      <span className="rounded bg-slate-800/80 px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-slate-400">
                        {item.source}
                      </span>
                      {renderStatusBadge(item)}
                    </div>

                    <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
                      <span className="font-medium text-slate-300">
                        Round-Robin Requests: {item.request_count}
                      </span>
                      {item.last_test_message && (
                        <span
                          className={
                            item.last_test_status === "ok" ? "text-emerald-400" : "text-rose-400"
                          }
                        >
                          {item.last_test_message}
                        </span>
                      )}
                      {!item.last_test_message && item.last_error && (
                        <span className="text-rose-400">{item.last_error}</span>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleTestSaved(item.id)}
                      className="rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-sky-300 transition hover:bg-slate-700 disabled:opacity-50"
                    >
                      Test
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleToggleActive(item)}
                      className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition disabled:opacity-50 ${
                        item.is_active
                          ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300 hover:bg-emerald-500/25"
                          : "border-slate-700 bg-slate-900 text-slate-400 hover:bg-slate-800"
                      }`}
                    >
                      {item.is_active ? "Enabled" : "Disabled"}
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleDelete(item.id)}
                      aria-label={`Delete ${item.label}`}
                      className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-300 transition hover:bg-rose-500/20 disabled:opacity-50"
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
