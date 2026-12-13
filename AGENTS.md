# IVHacker Project Rules
- Project Name: IVHacker
- Architecture: Monorepo with `/backend` (Python 3.11 + FastAPI + SQLite) and `/frontend` (React 19 + TypeScript + Vite + Tailwind CSS v4 + Tauri v2).
- Zero-Cost Rule: Never introduce paid APIs or paid infrastructure. All cloud dependencies must run on free tiers or local open-source fallbacks.
- Secrets Rule: Never hardcode API keys. Always document every environment variable in `/backend/.env.example` and `/backend/.env` with clear comments explaining where to obtain the key.
- Stateless Context Rule: Never rely on provider-side chat sessions. Always store conversation turns in SQLite and inject the last 10 turns (`[You]`, `[Other]`, `[AI]`) into every prompt so API key rotation never loses context.
- Verification: Run backend pytest / import checks and frontend `npm run build` after every milestone.
