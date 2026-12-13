import { resolveApiBase } from "./lib/tauriBridge";
import type {
  ApiKeyRecord,
  AssistResponse,
  DocumentChunkRecord,
  DocumentRecord,
  HealthInfo,
  HelperHintRecord,
  KeyTestResult,
  LiveSessionViewResponse,
  Provider,
  RagSearchResponse,
  SessionDetailsResponse,
  SessionSummary,
  SessionTurnsResponse,
  ShareLinkResponse,
  Speaker,
  SyncResult,
  SyncStatus,
  TurnRecord,
  WorkspaceDetailsResponse,
  WorkspaceMember,
  WorkspaceSummary,
} from "./types";

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const base = resolveApiBase();
  const isFormData = typeof FormData !== "undefined" && init?.body instanceof FormData;
  const headers: Record<string, string> = isFormData
    ? {}
    : { "Content-Type": "application/json" };

  const res = await fetch(`${base}${path}`, {
    ...init,
    headers: { ...headers, ...(init?.headers as Record<string, string> | undefined) },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(body.detail ?? `Request failed (${res.status})`);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () => requestJson<HealthInfo>("/api/health"),

  listKeys: () => requestJson<ApiKeyRecord[]>("/api/keys"),

  createKey: (payload: { provider: Provider; api_key: string; label?: string }) =>
    requestJson<ApiKeyRecord>("/api/keys", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  updateKey: (
    keyId: number,
    payload: { is_active?: boolean; label?: string; reset_cooldown?: boolean },
  ) =>
    requestJson<ApiKeyRecord>(`/api/keys/${keyId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  deleteKey: (keyId: number) =>
    requestJson<{ deleted: boolean; id: number }>(`/api/keys/${keyId}`, {
      method: "DELETE",
    }),

  testKey: (keyId: number) =>
    requestJson<KeyTestResult>(`/api/keys/${keyId}/test`, {
      method: "POST",
    }),

  testRawKey: (payload: { provider: Provider; api_key: string }) =>
    requestJson<KeyTestResult>("/api/keys/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listSessions: () => requestJson<SessionSummary[]>("/api/sessions"),

  getSessionDetails: (sessionId: string) =>
    requestJson<SessionDetailsResponse>(`/api/sessions/${encodeURIComponent(sessionId)}`),

  getSessionTurns: (sessionId: string) =>
    requestJson<SessionTurnsResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/turns`),

  addTurn: (sessionId: string, speaker: Speaker, content: string) =>
    requestJson<TurnRecord>(`/api/sessions/${encodeURIComponent(sessionId)}/turns`, {
      method: "POST",
      body: JSON.stringify({ speaker, content }),
    }),

  setSessionStyle: (sessionId: string, style: string) =>
    requestJson<{ id: string; active_style: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/style`,
      {
        method: "PATCH",
        body: JSON.stringify({ style }),
      },
    ),

  pinTurn: (sessionId: string, turnId: number, isPinned: boolean) =>
    requestJson<TurnRecord>(
      `/api/sessions/${encodeURIComponent(sessionId)}/turns/${turnId}/pin`,
      {
        method: "PATCH",
        body: JSON.stringify({ is_pinned: isPinned }),
      },
    ),

  assistSession: (sessionId: string, instruction?: string, style?: string) =>
    requestJson<AssistResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/assist`, {
      method: "POST",
      body: JSON.stringify({ instruction: instruction || null, style: style || null }),
    }),

  captureScreen: (sessionId: string) =>
    requestJson<{ width: number; height: number; captured_at: string; ocr_text: string | null }>(
      "/api/capture/screen",
      {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, run_ocr: false }),
      },
    ),

  startAudio: (sessionId: string) =>
    requestJson<{ running: boolean; session_id: string }>("/api/audio/start", {
      method: "POST",
      body: JSON.stringify({ session_id: sessionId }),
    }),

  stopAudio: () =>
    requestJson<{ running: boolean }>("/api/audio/stop", {
      method: "POST",
    }),

  listDocuments: (sessionId?: string) => {
    const qs = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
    return requestJson<DocumentRecord[]>(`/api/documents${qs}`);
  },

  uploadDocument: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return requestJson<DocumentRecord>("/api/documents/upload", {
      method: "POST",
      body: form,
    });
  },

  getDocumentChunks: (documentId: number) =>
    requestJson<DocumentChunkRecord[]>(`/api/documents/${documentId}/chunks`),

  toggleDocumentGlobal: (documentId: number, isActive: boolean) =>
    requestJson<DocumentRecord>(`/api/documents/${documentId}`, {
      method: "PATCH",
      body: JSON.stringify({ is_active: isActive }),
    }),

  toggleSessionDocument: (sessionId: string, documentId: number, isActive: boolean) =>
    requestJson<DocumentRecord>(
      `/api/sessions/${encodeURIComponent(sessionId)}/documents/${documentId}`,
      {
        method: "PATCH",
        body: JSON.stringify({ is_active: isActive }),
      },
    ),

  deleteDocument: (documentId: number) =>
    requestJson<{ deleted: boolean; id: number }>(`/api/documents/${documentId}`, {
      method: "DELETE",
    }),

  searchDocuments: (query: string, sessionId?: string) =>
    requestJson<RagSearchResponse>("/api/documents/search", {
      method: "POST",
      body: JSON.stringify({ query, top_k: 3, session_id: sessionId || null }),
    }),

  getSyncStatus: () => requestJson<SyncStatus>("/api/sync/status"),

  syncSession: (sessionId: string) =>
    requestJson<SyncResult>(`/api/sessions/${encodeURIComponent(sessionId)}/sync`, {
      method: "POST",
    }),

  createShareLink: (sessionId: string) =>
    requestJson<ShareLinkResponse>(`/api/sessions/${encodeURIComponent(sessionId)}/share`, {
      method: "POST",
    }),

  revokeShareLink: (sessionId: string) =>
    requestJson<{ session_id: string; active: boolean }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/share`,
      { method: "DELETE" },
    ),

  getLiveSession: (sessionId: string, token: string) =>
    requestJson<LiveSessionViewResponse>(
      `/api/live/${encodeURIComponent(sessionId)}?token=${encodeURIComponent(token)}`,
    ),

  sendLiveHint: (sessionId: string, token: string, senderName: string, content: string) =>
    requestJson<HelperHintRecord>(
      `/api/live/${encodeURIComponent(sessionId)}/hint?token=${encodeURIComponent(token)}`,
      {
        method: "POST",
        body: JSON.stringify({ sender_name: senderName, content }),
      },
    ),

  listWorkspaces: () => requestJson<WorkspaceSummary[]>("/api/workspaces"),

  createWorkspace: (payload: { name: string; owner_email: string; owner_name?: string }) =>
    requestJson<WorkspaceDetailsResponse>("/api/workspaces", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getWorkspaceDetails: (workspaceId: string) =>
    requestJson<WorkspaceDetailsResponse>(`/api/workspaces/${encodeURIComponent(workspaceId)}`),

  inviteWorkspaceMember: (
    workspaceId: string,
    actorEmail: string,
    payload: { email: string; display_name?: string; role: "Admin" | "Member" },
  ) =>
    requestJson<WorkspaceMember>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/members`,
      {
        method: "POST",
        headers: { "X-Workspace-Actor": actorEmail },
        body: JSON.stringify(payload),
      },
    ),

  updateWorkspaceMember: (
    workspaceId: string,
    memberId: number,
    actorEmail: string,
    payload: { role?: "Admin" | "Member"; status?: "invited" | "active" },
  ) =>
    requestJson<WorkspaceMember>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/members/${memberId}`,
      {
        method: "PATCH",
        headers: { "X-Workspace-Actor": actorEmail },
        body: JSON.stringify(payload),
      },
    ),

  removeWorkspaceMember: (workspaceId: string, memberId: number, actorEmail: string) =>
    requestJson<{ deleted: boolean; id: number }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/members/${memberId}`,
      {
        method: "DELETE",
        headers: { "X-Workspace-Actor": actorEmail },
      },
    ),

  attachKeyToWorkspace: (workspaceId: string, keyId: number, actorEmail: string) =>
    requestJson<{ attached: boolean }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/keys/${keyId}`,
      {
        method: "POST",
        headers: { "X-Workspace-Actor": actorEmail },
      },
    ),

  detachKeyFromWorkspace: (workspaceId: string, keyId: number, actorEmail: string) =>
    requestJson<{ detached: boolean }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/keys/${keyId}`,
      {
        method: "DELETE",
        headers: { "X-Workspace-Actor": actorEmail },
      },
    ),

  attachDocToWorkspace: (workspaceId: string, docId: number, actorEmail: string) =>
    requestJson<{ attached: boolean }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/documents/${docId}`,
      {
        method: "POST",
        headers: { "X-Workspace-Actor": actorEmail },
      },
    ),

  detachDocFromWorkspace: (workspaceId: string, docId: number, actorEmail: string) =>
    requestJson<{ detached: boolean }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/documents/${docId}`,
      {
        method: "DELETE",
        headers: { "X-Workspace-Actor": actorEmail },
      },
    ),
};
