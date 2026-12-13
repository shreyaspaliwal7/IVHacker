import { useCallback, useEffect, useState, type DragEvent, type FormEvent } from "react";
import {
  ChevronDown,
  ChevronRight,
  FileText,
  Search,
  Trash2,
  UploadCloud,
} from "lucide-react";
import { api } from "../api";
import type {
  DocumentChunkRecord,
  DocumentRecord,
  RagSearchResponse,
  SessionSummary,
} from "../types";

export function DocumentsPanel() {
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selectedSessionId, setSelectedSessionId] = useState<string>("default-meeting");
  const [docs, setDocs] = useState<DocumentRecord[]>([]);
  const [dragging, setDragging] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [message, setMessage] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const [expandedDocId, setExpandedDocId] = useState<number | null>(null);
  const [chunksByDoc, setChunksByDoc] = useState<Record<number, DocumentChunkRecord[]>>({});
  const [searchQuery, setSearchQuery] = useState("");
  const [searchResult, setSearchResult] = useState<RagSearchResponse | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [sessList, docList] = await Promise.all([
        api.listSessions(),
        api.listDocuments(selectedSessionId),
      ]);
      setSessions(sessList);
      setDocs(docList);
    } catch (err) {
      setMessage({
        kind: "error",
        text: err instanceof Error ? err.message : "Failed to load documents",
      });
    }
  }, [selectedSessionId]);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  async function handleFiles(fileList: FileList | null) {
    if (!fileList || fileList.length === 0) return;
    setUploading(true);
    setMessage(null);
    try {
      for (const file of Array.from(fileList)) {
        await api.uploadDocument(file);
      }
      setMessage({
        kind: "ok",
        text: `Indexed ${fileList.length} file(s) into local sqlite-vec store.`,
      });
      await loadData();
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof Error ? err.message : "Upload failed" });
    } finally {
      setUploading(false);
    }
  }

  function handleDrop(e: DragEvent<HTMLLabelElement>) {
    e.preventDefault();
    setDragging(false);
    void handleFiles(e.dataTransfer.files);
  }

  async function handleToggleForMeeting(doc: DocumentRecord) {
    try {
      await api.toggleSessionDocument(selectedSessionId, doc.id, !doc.session_active);
      await loadData();
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof Error ? err.message : "Toggle failed" });
    }
  }

  async function handleTogglePreview(docId: number) {
    if (expandedDocId === docId) {
      setExpandedDocId(null);
      return;
    }
    setExpandedDocId(docId);
    if (!chunksByDoc[docId]) {
      try {
        const chunks = await api.getDocumentChunks(docId);
        setChunksByDoc((prev) => ({ ...prev, [docId]: chunks }));
      } catch (err) {
        setMessage({
          kind: "error",
          text: err instanceof Error ? err.message : "Failed to load chunks",
        });
      }
    }
  }

  async function handleDelete(docId: number) {
    try {
      await api.deleteDocument(docId);
      if (expandedDocId === docId) setExpandedDocId(null);
      await loadData();
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof Error ? err.message : "Delete failed" });
    }
  }

  async function handleSearch(e: FormEvent) {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    try {
      const res = await api.searchDocuments(searchQuery.trim(), selectedSessionId);
      setSearchResult(res);
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof Error ? err.message : "Search failed" });
    }
  }

  return (
    <div className="space-y-6">
      {/* Drag-and-Drop Uploader */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-base font-semibold text-slate-100">Upload Your Data</h2>
            <p className="text-xs text-slate-400">
              Upload resumes, project specs, or notes (PDF, DOCX, TXT, MD). Embedded locally on
              CPU with <code className="text-slate-300">BAAI/bge-small-en-v1.5</code> +{" "}
              <code className="text-slate-300">sqlite-vec</code>.
            </p>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <label className="text-slate-400">Active Meeting Scope:</label>
            <input
              list="ivhacker-sessions-list"
              value={selectedSessionId}
              onChange={(e) => setSelectedSessionId(e.target.value || "default-meeting")}
              className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-200 focus:border-emerald-500 focus:outline-none"
            />
            <datalist id="ivhacker-sessions-list">
              <option value="default-meeting" />
              {sessions.map((s) => (
                <option key={s.id} value={s.id} />
              ))}
            </datalist>
          </div>
        </div>

        <label
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={handleDrop}
          className={`flex cursor-pointer flex-col items-center justify-center rounded-xl border-2 border-dashed p-8 text-center transition ${
            dragging
              ? "border-emerald-400 bg-emerald-500/10"
              : "border-slate-700 bg-slate-950/60 hover:border-slate-500"
          }`}
        >
          <UploadCloud className="mb-2 h-8 w-8 text-emerald-400" />
          <p className="text-sm font-medium text-slate-200">
            {uploading
              ? "Parsing and indexing chunks..."
              : "Drag & drop PDF, DOCX, TXT, or MD files here, or click to browse"}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            100% local processing · zero cloud upload costs
          </p>
          <input
            type="file"
            accept=".pdf,.docx,.txt,.md"
            multiple
            onChange={(e) => void handleFiles(e.target.files)}
            className="hidden"
          />
        </label>

        {message && (
          <p
            className={`mt-3 rounded-lg border px-3 py-2 text-xs ${
              message.kind === "ok"
                ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
                : "border-rose-500/30 bg-rose-500/10 text-rose-300"
            }`}
          >
            {message.text}
          </p>
        )}
      </section>

      {/* Top-3 Vector Search Tester */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <form onSubmit={handleSearch} className="flex flex-wrap gap-2">
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Test top-3 RAG retrieval (e.g. distributed Kafka latency)..."
            className="min-w-[240px] flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-sky-500 focus:outline-none"
          />
          <button
            type="submit"
            className="inline-flex items-center gap-1.5 rounded-lg bg-sky-500 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-sky-400"
          >
            <Search className="h-4 w-4" /> Test Retrieval
          </button>
        </form>

        {searchResult && (
          <div className="mt-3 space-y-2">
            <p className="text-xs text-slate-400">
              Retrieved {searchResult.chunks.length} chunk(s) in{" "}
              <strong className="text-emerald-300">{searchResult.retrieval_ms} ms</strong> for
              meeting <code className="text-slate-200">{selectedSessionId}</code>:
            </p>
            {searchResult.chunks.map((c) => (
              <div
                key={c.chunk_id}
                className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
              >
                <div className="mb-1 flex items-center justify-between text-slate-400">
                  <span className="font-semibold text-sky-300">
                    {c.filename} · chunk #{c.chunk_index}
                  </span>
                  <span>distance: {c.distance.toFixed(4)}</span>
                </div>
                <p className="text-slate-200">{c.content}</p>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Uploaded Documents + Per-Meeting Toggle + Chunk Preview */}
      <section className="rounded-xl border border-slate-800 bg-slate-900/70 p-5">
        <h3 className="mb-3 text-base font-semibold text-slate-100">
          Knowledge Base Documents ({docs.length})
        </h3>
        {docs.length === 0 ? (
          <p className="text-xs text-slate-400">No documents uploaded yet.</p>
        ) : (
          <div className="space-y-2.5">
            {docs.map((doc) => {
              const expanded = expandedDocId === doc.id;
              const chunks = chunksByDoc[doc.id] ?? [];
              return (
                <div
                  key={doc.id}
                  className="rounded-lg border border-slate-800 bg-slate-950/70 p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex items-center gap-2.5">
                      <FileText className="h-4 w-4 text-sky-400" />
                      <div>
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-medium text-slate-100">
                            {doc.filename}
                          </span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] uppercase text-slate-300">
                            {doc.file_type}
                          </span>
                        </div>
                        <p className="text-xs text-slate-400">
                          {doc.chunk_count} chunks · {doc.char_count.toLocaleString()} chars
                        </p>
                      </div>
                    </div>

                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={() => void handleTogglePreview(doc.id)}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
                      >
                        {expanded ? (
                          <ChevronDown className="h-3.5 w-3.5" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" />
                        )}
                        Preview Chunks
                      </button>

                      <button
                        type="button"
                        onClick={() => void handleToggleForMeeting(doc)}
                        className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                          doc.session_active
                            ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : "border-slate-700 bg-slate-900 text-slate-400"
                        }`}
                      >
                        {doc.session_active ? "Active in Meeting" : "Inactive in Meeting"}
                      </button>

                      <button
                        type="button"
                        onClick={() => void handleDelete(doc.id)}
                        aria-label={`Delete ${doc.filename}`}
                        className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-1.5 text-rose-300 hover:bg-rose-500/20"
                      >
                        <Trash2 className="h-4 w-4" />
                      </button>
                    </div>
                  </div>

                  {expanded && (
                    <div className="mt-3 max-h-56 space-y-2 overflow-y-auto border-t border-slate-800 pt-3">
                      {chunks.length === 0 ? (
                        <p className="text-xs text-slate-500">Loading chunks...</p>
                      ) : (
                        chunks.map((chunk) => (
                          <div
                            key={chunk.id}
                            className="rounded border border-slate-800 bg-slate-900/70 p-2.5 text-xs text-slate-300"
                          >
                            <span className="mb-1 block font-mono text-[10px] text-slate-500">
                              Chunk #{chunk.chunk_index}
                            </span>
                            {chunk.content}
                          </div>
                        ))
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </section>
    </div>
  );
}
