# IVHacker

Zero-cost, local-first AI meeting & interview copilot built with **Python (FastAPI + SQLite + `sqlite-vec`)**, **React 19 + TypeScript + Vite + Tailwind CSS v4**, and **Tauri v2**.

## Key Capabilities
- **100% Zero-Cost Architecture**: Rotates free-tier **Google Gemini** (`gemini-2.5-flash` → `gemini-2.5-flash-lite`) and **Groq** (`llama-3.3-70b-versatile`) keys in round-robin order with automatic 65-second `HTTP 429` cooldowns, falling back to local **Ollama**.
- **Stateless 10-Turn SQLite Memory**: Stores every `[You]`, `[Other]`, and `[AI]` turn in SQLite and reconstructs every LLM request statelessly using the last 10 turns so mid-meeting key failover never loses context.
- **Simultaneous Audio Capture (`PyAudioWPatch`)**: Captures Windows WASAPI speaker loopback (`[Other]`) and microphone (`[You]`) without paid virtual cables, streaming 3-second chunks to Groq `whisper-large-v3-turbo` with automatic fallback to local `faster-whisper` (`base.en`).
- **On-Demand Visual Context (`mss` + `RapidOCR`)**: Captures `1280x720` JPEG frames for multimodal Gemini, and automatically runs local `RapidOCR` when failing over to text-only Groq/Ollama.
- **Local Knowledge-Base RAG (`fastembed` + `sqlite-vec`)**: Upload PDF, DOCX, TXT, or MD files, embed locally with `BAAI/bge-small-en-v1.5`, and retrieve top-3 chunks in under 50ms with per-meeting toggle switches.
- **Switchable Response Styles**: `Short Bullets`, `STAR Behavioral`, `Technical Deep-Dive`, and `Code Walkthrough`, streamed over WebSocket (`/ws/session/{session_id}`).
- **Stealth Desktop Overlay (Tauri v2 + Win32)**: Excludes the overlay from screen sharing (`SetWindowDisplayAffinity(..., WDA_EXCLUDEFROMCAPTURE)`), supports always-on-top transparent HUD (`20%`–`100%` opacity, `Default Glass` / `Dark` / `Light` themes), and click-through mode.
- **Real-Time Collaboration & Team Workspaces**: Share `/live/{session_id}?token=...` for live viewing & silent helper hints, and organize teams with `Admin` / `Member` RBAC, shared key pools, and shared knowledge bases.

---

## Quick Start (Windows)

### One-Click Launcher
```powershell
.\start-ivhacker.ps1
```
Pass `-WebOnly` to launch the browser dashboard without Tauri:
```powershell
.\start-ivhacker.ps1 -WebOnly
```

### Manual Setup

1. **Backend (`/backend`)**
   ```powershell
   cd backend
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   uvicorn main:app --host 127.0.0.1 --port 8000 --reload
   ```

2. **Frontend Web Dashboard (`/frontend`)**
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://localhost:5173/settings` (or `/data`, `/sessions`, `/workspaces`, `/overlay`).

3. **Tauri v2 Desktop Overlay (`/frontend`)**
   *(Requires [Rust / Cargo](https://rustup.rs/) and Microsoft Edge WebView2 on Windows)*
   ```powershell
   cd frontend
   npm run tauri dev
   ```
   Or build a one-click `.exe` (which automatically starts the Python backend silently in the background when opened and closes it on exit):
   ```powershell
   cd frontend
   npm run tauri build
   ```

---

## Environment Variables (`/backend/.env` & `/backend/.env.example`)

Never hardcode API keys. Configure keys in `/backend/.env` or directly inside the UI at `/settings`:

| Variable | Required | Default | Description & Where to Obtain |
| --- | --- | --- | --- |
| `GEMINI_API_KEYS` | Optional | *(empty)* | Comma-separated Google Gemini keys. Obtain free keys at [Google AI Studio](https://aistudio.google.com/apikey). Create each key under a **separate Google Cloud project** for independent daily/RPM quotas. |
| `GROQ_API_KEYS` | Optional | *(empty)* | Comma-separated Groq keys. Obtain free keys at [Groq Console](https://console.groq.com/keys). Use **separate Groq accounts** for independent rate-limit quotas. |
| `OLLAMA_BASE_URL` | Optional | `http://localhost:11434` | Local [Ollama](https://ollama.com) server base URL for zero-cost offline LLM fallback. |
| `OLLAMA_MODEL` | Optional | `llama3.2` | Local Ollama model tag used when cloud providers are unavailable or rate-limited. |
| `WHISPER_MODE` | Optional | `auto` | Commented out by default. `auto` (Groq `whisper-large-v3-turbo` → local `faster-whisper` fallback), `groq`, or `local`. |
| `AUDIO_CHUNK_SECONDS` | Optional | `3.0` | Commented out by default. Rolling audio chunk length in seconds before transcription dispatch. |
| `LOCAL_WHISPER_MODEL` | Optional | `base.en` | Commented out by default. `faster-whisper` local model size. |
| `SCREEN_QUALITY` | Optional | `75` | Commented out by default. JPEG compression quality (`10`–`100`) for `1280x720` screen captures. |
| `SUPABASE_URL` | Optional | *(commented)* | Free-tier [Supabase](https://supabase.com/dashboard) Project URL (`Project Settings → API`) for optional cloud sync & Realtime. |
| `SUPABASE_ANON_KEY` | Optional | *(commented)* | Free-tier Supabase `anon` public key (`Project Settings → API`). Leave commented out for 100% local SQLite mode. |
| `IVHACKER_DB_PATH` | Optional | `./data/ivhacker.db` | Path to the local SQLite + `sqlite-vec` database file. |
| `IVHACKER_CORS_ORIGINS` | Optional | `http://localhost:5173,http://127.0.0.1:5173,http://tauri.localhost,https://tauri.localhost,tauri://localhost` | Comma-separated allowed CORS origins for Vite/Tauri frontends. |

---

## Global Keyboard Shortcuts (Stealth Overlay HUD)

| Shortcut | Action |
| --- | --- |
| `Ctrl+Space` | Trigger AI answer using live audio + screen context + RAG docs + last 10 turns |
| `Ctrl+1` | Switch style to **Short Bullets** |
| `Ctrl+2` | Switch style to **STAR Behavioral** |
| `Ctrl+3` | Switch style to **Technical Deep-Dive** |
| `Ctrl+4` | Switch style to **Code Walkthrough** |
| `Ctrl+P` | Pin or unpin the latest AI response |
| `Ctrl+Up` / `Ctrl+Down` | Scroll through AI answers (works even in click-through mode) |
| `Ctrl+Shift+M` | Toggle click-through mode (`set_ignore_cursor_events`) without stealing meeting focus |
| `Ctrl+Shift+Q` | Quit the IVHacker overlay app and stop its background backend |

---

## Verification Commands

```powershell
# Backend tests & FastAPI import check
cd backend
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -c "import main; print(main.app.title)"

# Frontend TypeScript + Vite build
cd ..\frontend
npm run build

# Tauri Rust check (requires Rust/Cargo installed)
cd src-tauri
cargo check
```
