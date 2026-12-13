export type Provider = "gemini" | "groq";
export type Speaker = "You" | "Other" | "AI";
export type PromptStyle =
  | "Short Bullets"
  | "STAR Behavioral"
  | "Technical Deep-Dive"
  | "Code Walkthrough";

export type OverlayTheme = "Default Glass" | "Dark" | "Light";

export interface ApiKeyRecord {
  id: number;
  provider: Provider;
  label: string;
  masked_key: string;
  is_active: boolean;
  source: "ui" | "env";
  cooldown_until: number | null;
  cooldown_remaining_seconds: number;
  last_error: string | null;
  last_test_status: string | null;
  last_test_message: string | null;
  last_tested_at: string | null;
  request_count: number;
  created_at: string;
  updated_at: string;
}

export interface KeyTestResult {
  ok: boolean;
  status: string;
  message: string;
  key: ApiKeyRecord | null;
}

export interface HealthInfo {
  status: string;
  ollama_base_url: string;
  ollama_model: string;
  whisper_mode?: string;
  screen_quality?: number;
  audio_running?: boolean;
  supabase_configured: boolean;
}

export interface TurnRecord {
  id: number;
  session_id: string;
  speaker: Speaker;
  content: string;
  provider: string | null;
  model: string | null;
  key_id: number | null;
  is_pinned?: boolean;
  latency_ms?: number | null;
  created_at: string;
}

export interface SessionTurnsResponse {
  session: {
    id: string;
    title: string;
    active_style?: string;
    created_at: string;
    updated_at: string;
  };
  total_turns: number;
  window_size: number;
  recent_turns: TurnRecord[];
  all_turns: TurnRecord[];
}

export interface SessionAnalytics {
  total_turns: number;
  you_turns: number;
  other_turns: number;
  ai_turns: number;
  you_words: number;
  other_words: number;
  talk_percent: number;
  listen_percent: number;
  avg_latency_ms: number | null;
  min_latency_ms: number | null;
  max_latency_ms: number | null;
  pinned_count: number;
}

export interface SessionDetailsResponse {
  session: {
    id: string;
    title: string;
    active_style: string;
    created_at: string;
    updated_at: string;
  };
  analytics: SessionAnalytics;
  pinned_responses: TurnRecord[];
  transcript: TurnRecord[];
  recent_turns: TurnRecord[];
}

export interface AssistResponse {
  turn: TurnRecord;
  style?: string;
  latency_ms?: number;
  routing: {
    tier_id: string;
    tier_display_name: string;
    provider: string;
    model: string;
    key_id: number | null;
    key_label: string | null;
    used_screen_frame?: boolean;
    attempts: Array<{
      tier_id: string;
      tier_display_name: string;
      provider: string;
      model: string;
      key_id: number | null;
      key_label: string | null;
      outcome: string;
      error: string | null;
    }>;
  };
  context_turns_used: number;
}

export interface DocumentRecord {
  id: number;
  filename: string;
  file_type: "pdf" | "docx" | "txt" | "md";
  chunk_count: number;
  char_count: number;
  is_active: boolean;
  session_active: boolean;
  created_at: string;
}

export interface DocumentChunkRecord {
  id: number;
  document_id: number;
  chunk_index: number;
  content: string;
  created_at: string;
}

export interface RagSearchResponse {
  query: string;
  retrieval_ms: number;
  chunks: Array<{
    chunk_id: number;
    document_id: number;
    filename: string;
    chunk_index: number;
    content: string;
    distance: number;
  }>;
}

export interface SessionSummary {
  id: string;
  title: string;
  active_style: string;
  created_at: string;
  updated_at: string;
  turn_count: number;
  pinned_count: number;
  avg_latency_ms: number | null;
  talk_percent: number;
  listen_percent: number;
}

export interface SyncStatus {
  configured: boolean;
  mode: string;
  supabase_url: string | null;
}

export interface SyncResult {
  synced: boolean;
  mode: string;
  message: string;
  session_id?: string;
}

export interface HelperHintRecord {
  id: number;
  session_id: string;
  sender_name: string;
  content: string;
  created_at: string;
}

export interface ShareLinkResponse {
  session_id: string;
  token: string;
  share_path: string;
  active: boolean;
}

export interface LiveSessionViewResponse {
  session: {
    id: string;
    title: string;
    active_style: string;
    created_at: string;
    updated_at: string;
  };
  transcript: TurnRecord[];
  pinned_responses: TurnRecord[];
  hints: HelperHintRecord[];
  supabase_realtime: {
    configured: boolean;
    channel: string;
  };
}

export interface WorkspaceSummary {
  id: string;
  name: string;
  created_by: string;
  created_at: string;
  updated_at: string;
  member_count: number;
  shared_key_count: number;
  shared_doc_count: number;
}

export interface WorkspaceMember {
  id: number;
  workspace_id: string;
  member_email: string;
  display_name: string;
  role: "Admin" | "Member";
  status: "invited" | "active";
  invited_by: string | null;
  created_at: string;
}

export interface WorkspaceDetailsResponse {
  workspace: {
    id: string;
    name: string;
    created_by: string;
    created_at: string;
    updated_at: string;
  };
  members: WorkspaceMember[];
  shared_keys: Array<{
    id: number;
    provider: Provider;
    label: string;
    masked_key: string;
    is_active: boolean;
    request_count: number;
  }>;
  shared_documents: Array<{
    id: number;
    filename: string;
    file_type: string;
    chunk_count: number;
    char_count: number;
    is_active: boolean;
    created_at: string;
  }>;
}
