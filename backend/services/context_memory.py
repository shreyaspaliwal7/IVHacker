from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from db import Database, utc_now_iso

Speaker = Literal["You", "Other", "AI"]
VALID_SPEAKERS: tuple[str, ...] = ("You", "Other", "AI")

DEFAULT_SYSTEM_PROMPT = (
    "You are IVHacker, a concise real-time meeting and interview copilot. "
    "Follow the active style instructions, ground answers in uploaded documents when relevant, "
    "and use the rolling conversation transcript ([You], [Other], [AI]) to assist [You]."
)


@dataclass(frozen=True)
class TurnRecord:
    id: int
    session_id: str
    speaker: Speaker
    content: str
    provider: str | None
    model: str | None
    key_id: int | None
    is_pinned: bool
    latency_ms: int | None
    created_at: str


class ContextMemory:
    """Stateless rolling 10-turn meeting memory & post-session analytics backed by SQLite."""

    def __init__(self, db: Database, window_size: int = 10) -> None:
        if window_size < 1:
            raise ValueError("window_size must be at least 1")
        self.db = db
        self.window_size = window_size

    def ensure_session(
        self,
        session_id: str,
        title: str = "Live Meeting",
        active_style: str = "Short Bullets",
    ) -> dict[str, str]:
        cleaned_id = session_id.strip()
        if not cleaned_id:
            raise ValueError("session_id cannot be empty")
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO sessions (id, title, active_style, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cleaned_id, title.strip() or "Live Meeting", active_style, now, now),
            )
            row = conn.execute(
                "SELECT id, title, active_style, created_at, updated_at FROM sessions WHERE id = ?",
                (cleaned_id,),
            ).fetchone()
        return dict(row)

    def set_session_style(self, session_id: str, style_name: str) -> dict[str, str]:
        cleaned_id = session_id.strip()
        self.ensure_session(cleaned_id)
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE sessions SET active_style = ?, updated_at = ? WHERE id = ?",
                (style_name, now, cleaned_id),
            )
            row = conn.execute(
                "SELECT id, title, active_style, created_at, updated_at FROM sessions WHERE id = ?",
                (cleaned_id,),
            ).fetchone()
        return dict(row)

    def update_session_title(self, session_id: str, title: str) -> dict[str, str]:
        cleaned_id = session_id.strip()
        self.ensure_session(cleaned_id)
        now = utc_now_iso()
        with self.db.connection() as conn:
            conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title.strip() or "Live Meeting", now, cleaned_id),
            )
            row = conn.execute(
                "SELECT id, title, active_style, created_at, updated_at FROM sessions WHERE id = ?",
                (cleaned_id,),
            ).fetchone()
        return dict(row)

    @staticmethod
    def _compute_analytics(turns: list[TurnRecord]) -> dict[str, object]:
        you_turns = [t for t in turns if t.speaker == "You"]
        other_turns = [t for t in turns if t.speaker == "Other"]
        ai_turns = [t for t in turns if t.speaker == "AI"]

        you_words = sum(len(t.content.split()) for t in you_turns)
        other_words = sum(len(t.content.split()) for t in other_turns)
        total_human_words = you_words + other_words

        if total_human_words > 0:
            talk_percent = round((you_words / total_human_words) * 100.0, 1)
            listen_percent = round(100.0 - talk_percent, 1)
        elif len(you_turns) + len(other_turns) > 0:
            talk_percent = round((len(you_turns) / (len(you_turns) + len(other_turns))) * 100.0, 1)
            listen_percent = round(100.0 - talk_percent, 1)
        else:
            talk_percent = 0.0
            listen_percent = 0.0

        latencies = [t.latency_ms for t in ai_turns if t.latency_ms is not None]
        avg_latency = round(sum(latencies) / len(latencies), 1) if latencies else None
        pinned_count = sum(1 for t in turns if t.is_pinned)

        return {
            "total_turns": len(turns),
            "you_turns": len(you_turns),
            "other_turns": len(other_turns),
            "ai_turns": len(ai_turns),
            "you_words": you_words,
            "other_words": other_words,
            "talk_percent": talk_percent,
            "listen_percent": listen_percent,
            "avg_latency_ms": avg_latency,
            "min_latency_ms": min(latencies) if latencies else None,
            "max_latency_ms": max(latencies) if latencies else None,
            "pinned_count": pinned_count,
        }

    def list_sessions(self) -> list[dict[str, object]]:
        with self.db.connection() as conn:
            sessions_rows = conn.execute(
                "SELECT id, title, active_style, created_at, updated_at FROM sessions ORDER BY updated_at DESC"
            ).fetchall()

        results: list[dict[str, object]] = []
        for s_row in sessions_rows:
            s_dict = dict(s_row)
            turns = self.get_all_turns(str(s_dict["id"]))
            analytics = self._compute_analytics(turns)
            results.append(
                {
                    **s_dict,
                    "turn_count": analytics["total_turns"],
                    "pinned_count": analytics["pinned_count"],
                    "avg_latency_ms": analytics["avg_latency_ms"],
                    "talk_percent": analytics["talk_percent"],
                    "listen_percent": analytics["listen_percent"],
                }
            )
        return results

    def get_session_details(self, session_id: str) -> dict[str, object] | None:
        cleaned_id = session_id.strip()
        with self.db.connection() as conn:
            row = conn.execute(
                "SELECT id, title, active_style, created_at, updated_at FROM sessions WHERE id = ?",
                (cleaned_id,),
            ).fetchone()
        if not row:
            return None

        all_turns = self.get_all_turns(cleaned_id)
        recent_turns = all_turns[-self.window_size :] if all_turns else []
        pinned = [asdict(t) for t in all_turns if t.is_pinned]
        analytics = self._compute_analytics(all_turns)
        return {
            "session": dict(row),
            "analytics": analytics,
            "pinned_responses": pinned,
            "transcript": [asdict(t) for t in all_turns],
            "recent_turns": [asdict(t) for t in recent_turns],
        }

    def add_turn(
        self,
        session_id: str,
        speaker: Speaker,
        content: str,
        provider: str | None = None,
        model: str | None = None,
        key_id: int | None = None,
        is_pinned: bool = False,
        latency_ms: int | None = None,
    ) -> TurnRecord:
        if speaker not in VALID_SPEAKERS:
            raise ValueError(f"speaker must be one of {VALID_SPEAKERS}, got {speaker!r}")
        cleaned_content = content.strip()
        if not cleaned_content:
            raise ValueError("turn content cannot be empty")

        self.ensure_session(session_id)
        now = utc_now_iso()
        with self.db.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO session_turns (
                    session_id, speaker, content, provider, model, key_id, is_pinned, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id.strip(),
                    speaker,
                    cleaned_content,
                    provider,
                    model,
                    key_id,
                    int(is_pinned),
                    latency_ms,
                    now,
                ),
            )
            conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE id = ?",
                (now, session_id.strip()),
            )
            row = conn.execute(
                "SELECT * FROM session_turns WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
        return self._row_to_record(row)

    def set_turn_pinned(self, session_id: str, turn_id: int, is_pinned: bool) -> TurnRecord | None:
        cleaned_id = session_id.strip()
        now = utc_now_iso()
        with self.db.connection() as conn:
            cur = conn.execute(
                "UPDATE session_turns SET is_pinned = ? WHERE id = ? AND session_id = ?",
                (int(is_pinned), turn_id, cleaned_id),
            )
            if cur.rowcount == 0:
                return None
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, cleaned_id))
            row = conn.execute("SELECT * FROM session_turns WHERE id = ?", (turn_id,)).fetchone()
        return self._row_to_record(row)

    def get_recent_turns(self, session_id: str, limit: int | None = None) -> list[TurnRecord]:
        effective_limit = limit if limit is not None else self.window_size
        if effective_limit < 1:
            return []
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM session_turns
                WHERE session_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (session_id.strip(), effective_limit),
            ).fetchall()
        return [self._row_to_record(row) for row in reversed(rows)]

    def get_all_turns(self, session_id: str) -> list[TurnRecord]:
        with self.db.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM session_turns
                WHERE session_id = ?
                ORDER BY id ASC
                """,
                (session_id.strip(),),
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    @staticmethod
    def format_turns(turns: list[TurnRecord]) -> str:
        return "\n".join(f"[{turn.speaker}] {turn.content}" for turn in turns)

    def build_stateless_messages(
        self,
        session_id: str,
        system_prompt: str | None = None,
        current_instruction: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, str]]:
        """Builds a fresh stateless prompt using the last N (default 10) turns from SQLite."""
        turns = self.get_recent_turns(session_id=session_id, limit=limit)
        transcript = self.format_turns(turns)

        sections: list[str] = ["Recent Meeting Transcript (last 10 turns):"]
        if transcript:
            sections.append(transcript)
        else:
            sections.append("(no prior turns yet)")

        if current_instruction and current_instruction.strip():
            sections.append(f"\nTask:\n{current_instruction.strip()}")
        else:
            sections.append(
                "\nTask:\nProvide the best concise next response or insight for [You] based on the transcript above."
            )

        return [
            {"role": "system", "content": (system_prompt or DEFAULT_SYSTEM_PROMPT).strip()},
            {"role": "user", "content": "\n".join(sections)},
        ]

    @staticmethod
    def _row_to_record(row: object) -> TurnRecord:
        return TurnRecord(
            id=int(row["id"]),
            session_id=str(row["session_id"]),
            speaker=row["speaker"],
            content=str(row["content"]),
            provider=row["provider"],
            model=row["model"],
            key_id=int(row["key_id"]) if row["key_id"] is not None else None,
            is_pinned=bool(row["is_pinned"]),
            latency_ms=int(row["latency_ms"]) if row["latency_ms"] is not None else None,
            created_at=str(row["created_at"]),
        )
