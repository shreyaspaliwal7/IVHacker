from __future__ import annotations

from dataclasses import dataclass

from services.context_memory import ContextMemory, DEFAULT_SYSTEM_PROMPT, TurnRecord
from services.rag_engine import RagEngine, RetrievedChunk

DEFAULT_STYLE = "Short Bullets"


@dataclass(frozen=True)
class StyleTemplate:
    name: str
    description: str
    instructions: str


STYLE_TEMPLATES: dict[str, StyleTemplate] = {
    "Short Bullets": StyleTemplate(
        name="Short Bullets",
        description="Default quick-scan bullet points for live calls.",
        instructions=(
            "Format your answer as 3 to 5 concise, scannable bullet points (max 15 words each). "
            "Lead with the direct takeaway first and highlight concrete facts or metrics."
        ),
    ),
    "STAR Behavioral": StyleTemplate(
        name="STAR Behavioral",
        description="Situation, Task, Action, Result framework grounded in resume/project context.",
        instructions=(
            "Structure your response strictly using labeled STAR sections: "
            "Situation, Task, Action, and Result. Ground Action and Result in [You]'s uploaded "
            "documents when available and emphasize measurable impact."
        ),
    ),
    "Technical Deep-Dive": StyleTemplate(
        name="Technical Deep-Dive",
        description="Architectural trade-offs, internals, edge cases, and scalability.",
        instructions=(
            "Provide an engineering-grade deep dive covering core architecture, latency/throughput "
            "trade-offs, failure modes, edge cases, and concrete design rationale."
        ),
    ),
    "Code Walkthrough": StyleTemplate(
        name="Code Walkthrough",
        description="Step-by-step algorithm, data structure, complexity, and code review.",
        instructions=(
            "Walk through the solution step by step: state assumptions, optimal data structures, "
            "time/space complexity, edge cases, and clean idiomatic code or pseudocode."
        ),
    ),
}


def resolve_style(style_name: str | None) -> StyleTemplate:
    if style_name and style_name in STYLE_TEMPLATES:
        return STYLE_TEMPLATES[style_name]
    if style_name:
        lowered = style_name.strip().lower()
        for key, template in STYLE_TEMPLATES.items():
            if key.lower() == lowered:
                return template
    return STYLE_TEMPLATES[DEFAULT_STYLE]


def list_styles() -> list[dict[str, str]]:
    return [
        {"name": t.name, "description": t.description, "instructions": t.instructions}
        for t in STYLE_TEMPLATES.values()
    ]


@dataclass(frozen=True)
class AssembledPrompt:
    style_name: str
    system_message: str
    user_message: str
    messages: list[dict[str, str]]
    rag_chunks: list[RetrievedChunk]
    rag_retrieval_ms: float
    recent_turns: list[TurnRecord]
    current_question: str
    has_screen_context: bool


class PromptBuilder:
    """
    Assembles every AI answer prompt in strict order:
    [Active Style Instructions] + [Top 3 RAG Document Chunks] + [Last 10 Conversation Turns] + [Current Question & Screen Context]
    """

    def __init__(self, context_memory: ContextMemory, rag_engine: RagEngine) -> None:
        self.context_memory = context_memory
        self.rag_engine = rag_engine

    def build_prompt(
        self,
        *,
        session_id: str,
        style_name: str | None = None,
        current_question: str | None = None,
        system_prompt: str | None = None,
        has_screen_context: bool = False,
        screen_ocr_hint: str | None = None,
    ) -> AssembledPrompt:
        session = self.context_memory.ensure_session(session_id)
        effective_style = resolve_style(style_name or session.get("active_style"))
        recent_turns = self.context_memory.get_recent_turns(session_id=session_id, limit=10)

        inferred_question = (current_question or "").strip()
        if not inferred_question:
            for turn in reversed(recent_turns):
                if turn.speaker in ("Other", "You"):
                    inferred_question = f"[{turn.speaker}] {turn.content}"
                    break
        if not inferred_question:
            inferred_question = "Assist [You] with the best next response based on the session context."

        rag_query_parts = [inferred_question]
        if recent_turns:
            rag_query_parts.append(self.context_memory.format_turns(recent_turns[-3:]))
        rag_result = self.rag_engine.search_top_k(
            "\n".join(rag_query_parts),
            top_k=3,
            session_id=session_id,
        )

        # 1. [Active Style Instructions]
        style_section = (
            f"[Active Style Instructions]\n"
            f"Style: {effective_style.name}\n"
            f"{effective_style.instructions}"
        )

        # 2. [Top 3 RAG Document Chunks]
        if rag_result.chunks:
            chunk_lines = [
                f"- ({c.filename} #chunk-{c.chunk_index}, dist={c.distance:.4f}) {c.content}"
                for c in rag_result.chunks
            ]
            rag_section = "[Top 3 RAG Document Chunks]\n" + "\n".join(chunk_lines)
        else:
            rag_section = "[Top 3 RAG Document Chunks]\n(no knowledge-base documents uploaded)"

        # 3. [Last 10 Conversation Turns]
        transcript = self.context_memory.format_turns(recent_turns)
        turns_section = "[Last 10 Conversation Turns]\n" + (
            transcript if transcript else "(no prior conversation turns)"
        )

        # 4. [Current Question & Screen Context]
        screen_note = "Screen Frame: Attached (1280x720 JPEG)" if has_screen_context else "Screen Frame: None"
        if screen_ocr_hint and screen_ocr_hint.strip():
            screen_note += f"\nScreen OCR Text: {screen_ocr_hint.strip()}"
        question_section = (
            f"[Current Question & Screen Context]\n"
            f"Current Question: {inferred_question}\n"
            f"{screen_note}"
        )

        user_message = "\n\n".join(
            [style_section, rag_section, turns_section, question_section]
        )
        system_msg = (system_prompt or DEFAULT_SYSTEM_PROMPT).strip()
        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_message},
        ]

        return AssembledPrompt(
            style_name=effective_style.name,
            system_message=system_msg,
            user_message=user_message,
            messages=messages,
            rag_chunks=rag_result.chunks,
            rag_retrieval_ms=rag_result.retrieval_ms,
            recent_turns=recent_turns,
            current_question=inferred_question,
            has_screen_context=has_screen_context,
        )
