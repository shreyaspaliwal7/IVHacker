import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Building2, FileText, KeyRound, Plus, Shield, Trash2, UserPlus } from "lucide-react";
import { api } from "../api";
import type {
  ApiKeyRecord,
  DocumentRecord,
  WorkspaceDetailsResponse,
  WorkspaceMember,
  WorkspaceSummary,
} from "../types";

export function WorkspacesPanel() {
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [details, setDetails] = useState<WorkspaceDetailsResponse | null>(null);
  const [allKeys, setAllKeys] = useState<ApiKeyRecord[]>([]);
  const [allDocs, setAllDocs] = useState<DocumentRecord[]>([]);

  const [actorEmail, setActorEmail] = useState("admin@ivhacker.local");
  const [wsName, setWsName] = useState("");
  const [inviteEmail, setInviteEmail] = useState("");
  const [inviteRole, setInviteRole] = useState<"Admin" | "Member">("Member");
  const [banner, setBanner] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const loadList = useCallback(async () => {
    try {
      const [wsList, keys, docs] = await Promise.all([
        api.listWorkspaces(),
        api.listKeys(),
        api.listDocuments(),
      ]);
      setWorkspaces(wsList);
      setAllKeys(keys);
      setAllDocs(docs);
      if (!selectedId && wsList.length > 0) {
        setSelectedId(wsList[0].id);
      }
    } catch {
      // handled cleanly
    }
  }, [selectedId]);

  const loadDetails = useCallback(async (id: string) => {
    try {
      const res = await api.getWorkspaceDetails(id);
      setDetails(res);
    } catch {
      setDetails(null);
    }
  }, []);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  useEffect(() => {
    if (selectedId) void loadDetails(selectedId);
  }, [loadDetails, selectedId]);

  async function handleCreateWorkspace(e: FormEvent) {
    e.preventDefault();
    if (!wsName.trim() || !actorEmail.trim()) return;
    setBanner(null);
    try {
      const created = await api.createWorkspace({
        name: wsName.trim(),
        owner_email: actorEmail.trim(),
        owner_name: actorEmail.trim().split("@")[0],
      });
      setWsName("");
      setSelectedId(created.workspace.id);
      setBanner({ kind: "ok", text: `Created workspace "${created.workspace.name}".` });
      await loadList();
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Create failed" });
    }
  }

  async function handleInvite(e: FormEvent) {
    e.preventDefault();
    if (!selectedId || !inviteEmail.trim()) return;
    setBanner(null);
    try {
      await api.inviteWorkspaceMember(selectedId, actorEmail, {
        email: inviteEmail.trim(),
        role: inviteRole,
      });
      setInviteEmail("");
      setBanner({ kind: "ok", text: `Invited ${inviteEmail.trim()} as ${inviteRole}.` });
      await Promise.all([loadDetails(selectedId), loadList()]);
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Invite failed" });
    }
  }

  async function handleToggleRole(member: WorkspaceMember) {
    if (!selectedId) return;
    setBanner(null);
    try {
      await api.updateWorkspaceMember(selectedId, member.id, actorEmail, {
        role: member.role === "Admin" ? "Member" : "Admin",
      });
      await loadDetails(selectedId);
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Update failed" });
    }
  }

  async function handleRemoveMember(memberId: number) {
    if (!selectedId) return;
    setBanner(null);
    try {
      await api.removeWorkspaceMember(selectedId, memberId, actorEmail);
      await Promise.all([loadDetails(selectedId), loadList()]);
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Remove failed" });
    }
  }

  async function handleToggleSharedKey(keyId: number, isAttached: boolean) {
    if (!selectedId) return;
    setBanner(null);
    try {
      if (isAttached) {
        await api.detachKeyFromWorkspace(selectedId, keyId, actorEmail);
      } else {
        await api.attachKeyToWorkspace(selectedId, keyId, actorEmail);
      }
      await Promise.all([loadDetails(selectedId), loadList()]);
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Key update failed" });
    }
  }

  async function handleToggleSharedDoc(docId: number, isAttached: boolean) {
    if (!selectedId) return;
    setBanner(null);
    try {
      if (isAttached) {
        await api.detachDocFromWorkspace(selectedId, docId, actorEmail);
      } else {
        await api.attachDocToWorkspace(selectedId, docId, actorEmail);
      }
      await Promise.all([loadDetails(selectedId), loadList()]);
    } catch (err) {
      setBanner({ kind: "error", text: err instanceof Error ? err.message : "Doc update failed" });
    }
  }

  const sharedKeyIds = new Set(details?.shared_keys.map((k) => k.id) ?? []);
  const sharedDocIds = new Set(details?.shared_documents.map((d) => d.id) ?? []);

  return (
    <div className="space-y-6">
      {/* Create Workspace & Active Actor Context */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <Building2 className="h-5 w-5 text-emerald-400" />
            <div>
              <h2 className="text-base font-semibold text-slate-100">
                Enterprise / Team Workspaces
              </h2>
              <p className="text-xs text-slate-400">
                Share pooled Gemini/Groq API keys, company knowledge bases, and manage Admin/Member
                access controls.
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <label className="text-slate-400">Acting As:</label>
            <input
              type="email"
              value={actorEmail}
              onChange={(e) => setActorEmail(e.target.value)}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            />
          </div>
        </div>

        <form onSubmit={handleCreateWorkspace} className="flex flex-wrap gap-2">
          <input
            type="text"
            value={wsName}
            onChange={(e) => setWsName(e.target.value)}
            placeholder="New Workspace Name (e.g. Solutions Engineering)"
            className="min-w-[240px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-emerald-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!wsName.trim()}
            className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-emerald-400 disabled:opacity-50"
          >
            <Plus className="h-4 w-4" /> Create Workspace
          </button>
        </form>

        {banner && (
          <p
            className={`mt-3 rounded-lg border px-3 py-2 text-xs ${
              banner.kind === "ok"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-rose-500/30 bg-rose-500/10 text-rose-300"
            }`}
          >
            {banner.text}
          </p>
        )}
      </section>

      <div className="grid gap-6 lg:grid-cols-12">
        {/* Workspaces Sidebar */}
        <aside className="space-y-2 lg:col-span-4">
          <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
            <h3 className="mb-3 text-sm font-semibold text-slate-100">
              Workspaces ({workspaces.length})
            </h3>
            {workspaces.length === 0 ? (
              <p className="text-xs text-slate-400">No workspaces created yet.</p>
            ) : (
              <div className="space-y-2">
                {workspaces.map((ws) => (
                  <button
                    key={ws.id}
                    type="button"
                    onClick={() => setSelectedId(ws.id)}
                    className={`w-full rounded-lg border p-3 text-left transition ${
                      ws.id === selectedId
                        ? "border-emerald-500/40 bg-emerald-500/10"
                        : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                    }`}
                  >
                    <p className="text-sm font-medium text-slate-100">{ws.name}</p>
                    <p className="mt-1 text-[11px] text-slate-400">
                      {ws.member_count} members · {ws.shared_key_count} keys · {ws.shared_doc_count}{" "}
                      docs
                    </p>
                  </button>
                ))}
              </div>
            )}
          </div>
        </aside>

        {/* Workspace Details */}
        <div className="space-y-5 lg:col-span-8">
          {!details ? (
            <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-8 text-center text-sm text-slate-400">
              Create or select a workspace to manage members, pooled API keys, and shared docs.
            </div>
          ) : (
            <>
              {/* Members & RBAC */}
              <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
                <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-100">
                  <Shield className="h-4 w-4 text-sky-400" />
                  Members &amp; Access Control ({details.members.length})
                </h3>

                <form onSubmit={handleInvite} className="mb-4 flex flex-wrap gap-2">
                  <input
                    type="email"
                    value={inviteEmail}
                    onChange={(e) => setInviteEmail(e.target.value)}
                    placeholder="teammate@company.com"
                    className="min-w-[200px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 focus:border-sky-500 focus:outline-none"
                  />
                  <select
                    value={inviteRole}
                    onChange={(e) => setInviteRole(e.target.value as "Admin" | "Member")}
                    className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                  >
                    <option value="Member">Member</option>
                    <option value="Admin">Admin</option>
                  </select>
                  <button
                    type="submit"
                    disabled={!inviteEmail.trim()}
                    className="inline-flex items-center gap-1.5 rounded-lg bg-sky-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:opacity-50"
                  >
                    <UserPlus className="h-3.5 w-3.5" /> Invite
                  </button>
                </form>

                <div className="space-y-2">
                  {details.members.map((m) => (
                    <div
                      key={m.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3.5 py-2.5 text-xs"
                    >
                      <div>
                        <span className="font-medium text-slate-100">{m.member_email}</span>
                        <span className="ml-2 rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-400">
                          {m.status}
                        </span>
                      </div>
                      <div className="flex items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void handleToggleRole(m)}
                          className={`rounded border px-2 py-0.5 font-medium ${
                            m.role === "Admin"
                              ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                              : "border-slate-700 bg-slate-900 text-slate-300"
                          }`}
                        >
                          {m.role}
                        </button>
                        <button
                          type="button"
                          onClick={() => void handleRemoveMember(m.id)}
                          className="rounded border border-rose-500/30 bg-rose-500/10 p-1 text-rose-300 hover:bg-rose-500/20"
                          title="Remove member"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              </section>

              {/* Shared Pooled Keys & Company Knowledge Base */}
              <div className="grid gap-4 md:grid-cols-2">
                <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                  <h4 className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold text-slate-200">
                    <KeyRound className="h-4 w-4 text-amber-400" />
                    Pooled Gemini/Groq Keys
                  </h4>
                  <div className="space-y-1.5 text-xs">
                    {allKeys.length === 0 ? (
                      <p className="text-slate-500">No API keys configured yet.</p>
                    ) : (
                      allKeys.map((k) => {
                        const attached = sharedKeyIds.has(k.id);
                        return (
                          <div
                            key={k.id}
                            className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950/70 px-2.5 py-1.5"
                          >
                            <span className="truncate text-slate-200">
                              {k.label} ({k.masked_key})
                            </span>
                            <button
                              type="button"
                              onClick={() => void handleToggleSharedKey(k.id, attached)}
                              className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                                attached
                                  ? "bg-emerald-500/20 text-emerald-300"
                                  : "bg-slate-800 text-slate-400"
                              }`}
                            >
                              {attached ? "Shared" : "Share"}
                            </button>
                          </div>
                        );
                      })
                    )}
                  </div>
                </section>

                <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                  <h4 className="mb-2.5 flex items-center gap-1.5 text-xs font-semibold text-slate-200">
                    <FileText className="h-4 w-4 text-sky-400" />
                    Shared Knowledge Base Docs
                  </h4>
                  <div className="space-y-1.5 text-xs">
                    {allDocs.length === 0 ? (
                      <p className="text-slate-500">No documents uploaded yet.</p>
                    ) : (
                      allDocs.map((d) => {
                        const attached = sharedDocIds.has(d.id);
                        return (
                          <div
                            key={d.id}
                            className="flex items-center justify-between gap-2 rounded border border-slate-800 bg-slate-950/70 px-2.5 py-1.5"
                          >
                            <span className="truncate text-slate-200">{d.filename}</span>
                            <button
                              type="button"
                              onClick={() => void handleToggleSharedDoc(d.id, attached)}
                              className={`rounded px-2 py-0.5 text-[11px] font-medium ${
                                attached
                                  ? "bg-sky-500/20 text-sky-300"
                                  : "bg-slate-800 text-slate-400"
                              }`}
                            >
                              {attached ? "Shared" : "Share"}
                            </button>
                          </div>
                        );
                      })
                    )}
                  </div>
                </section>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
