from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.arch_graph import build_repo_tree, get_file_summary_and_keywords
from core.tools import grep_codebase, read_file_snippet

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_DIRECT_PATCH_PATTERNS = [
    re.compile(r"\bhere is the (?:code|solution|fix|patch|implementation)\b", re.IGNORECASE),
    re.compile(r"\bcopy and paste\b", re.IGNORECASE),
    re.compile(r"\breplace .* with\b", re.IGNORECASE),
]


@dataclass
class GuiderReply:
    question: str
    simple_explanation: str
    where_to_look: list[str] = field(default_factory=list)
    guiding_question: str = ""
    filtered_code_blocks: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "simple_explanation": self.simple_explanation,
            "where_to_look": self.where_to_look,
            "guiding_question": self.guiding_question,
            "filtered_code_blocks": self.filtered_code_blocks,
        }


def _strip_code_solutions(text: str) -> tuple[str, bool]:
    """Removes fenced code blocks and solution-dump phrasing so the guider stays hint-only."""
    had_code = bool(_CODE_FENCE_RE.search(text or ""))
    cleaned = _CODE_FENCE_RE.sub(
        "[Code example omitted — inspect the referenced files and try outlining the logic yourself first.]",
        text or "",
    )
    for pat in _DIRECT_PATCH_PATTERNS:
        cleaned = pat.sub("Consider how this behavior is structured in", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, had_code


def _collect_repo_clues(
    repo_dir: Path,
    question: str,
    repo_map: dict[str, Any] | None = None,
    *,
    selected_file: str | None = None,
) -> tuple[list[str], str]:
    """Gathers non-code architectural clues, file pointers, and keyword context."""
    pointers: list[str] = []
    notes: list[str] = []

    if selected_file:
        clean_sel = selected_file.replace("\\", "/").lstrip("/")
        info = get_file_summary_and_keywords(repo_dir, clean_sel, use_llm=False)
        pointers.append(clean_sel)
        kw_str = ", ".join(info.keywords[:6]) if info.keywords else "none listed"
        notes.append(f"Selected file `{clean_sel}`: {info.summary} Keywords: {kw_str}.")

    terms = [
        tok
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_-]{2,}", question or "")
        if tok.lower()
        not in {
            "what",
            "does",
            "mean",
            "meaning",
            "how",
            "why",
            "where",
            "which",
            "this",
            "that",
            "repo",
            "repository",
            "keyword",
            "explain",
            "simple",
            "terms",
            "give",
            "code",
            "solution",
            "fix",
        }
    ]

    if isinstance(repo_map, dict):
        overview = str(repo_map.get("overview") or repo_map.get("summary") or "").strip()
        if overview:
            notes.append(f"Repo overview: {overview}")
        for mod in (repo_map.get("modules") or [])[:8]:
            if not isinstance(mod, dict):
                continue
            m_path = str(mod.get("path") or mod.get("name") or "").strip("/")
            m_desc = str(mod.get("summary") or mod.get("description") or "").strip()
            if m_path:
                pointers.append(m_path)
            if m_desc:
                notes.append(f"Module `{m_path}`: {m_desc}")

    if not pointers and Path(repo_dir).is_dir():
        tree = build_repo_tree(Path(repo_dir), repo_map=repo_map, max_depth=2)
        for sf in (tree.get("subfolders") or [])[:6]:
            if sf.get("path"):
                pointers.append(str(sf["path"]))

    if Path(repo_dir).is_dir():
        for kw in terms[:3]:
            hits = grep_codebase(Path(repo_dir), kw)
            if hits and "no matches" not in hits.lower():
                for line in hits.splitlines()[:4]:
                    fpath = line.split(":", 1)[0].strip()
                    if fpath and fpath not in pointers:
                        pointers.append(fpath)
                notes.append(f"Keyword `{kw}` appears in codebase search results.")

    # Deduplicate while preserving order
    unique_pointers: list[str] = []
    for p in pointers:
        if p and p not in unique_pointers:
            unique_pointers.append(p)

    return unique_pointers[:6], "\n".join(notes[:10])


def ask_guider(
    repo_dir: Path,
    question: str,
    *,
    repo_map: dict[str, Any] | None = None,
    selected_file: str | None = None,
    use_llm: bool = True,
) -> GuiderReply:
    """
    Answers a repository or keyword question in simple, beginner-friendly language
    with file/folder pointers and a guiding question—never direct code solutions.
    """
    q = (question or "").strip()
    if not q:
        return GuiderReply(
            question="",
            simple_explanation="Ask about a folder, workflow, or keyword in this repository and I will break it down in simple terms.",
            where_to_look=[],
            guiding_question="Which part of the repository or which keyword feels unclear right now?",
            filtered_code_blocks=False,
        )

    pointers, context_notes = _collect_repo_clues(
        Path(repo_dir),
        q,
        repo_map=repo_map,
        selected_file=selected_file,
    )

    fallback_explanation = (
        f"In simple terms, `{q}` relates to how pieces of this repository coordinate their responsibilities and data flow. "
        + (f"Here is what is visible from the repo index: {context_notes}" if context_notes else "Start by tracing how inputs enter the module and where state or output is produced.")
    )
    fallback_guiding_q = (
        f"If you open `{pointers[0]}` first, what inputs go in and what responsibility does that file/folder own?"
        if pointers
        else "Which folder seems closest to this behavior, and what state or data flows through it?"
    )

    has_key = any(os.environ.get(k) for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY"))
    if not use_llm or not has_key:
        cleaned_exp, had_code = _strip_code_solutions(fallback_explanation)
        return GuiderReply(
            question=q,
            simple_explanation=cleaned_exp,
            where_to_look=pointers,
            guiding_question=fallback_guiding_q,
            filtered_code_blocks=had_code,
        )

    try:
        from pydantic import BaseModel
        from core.llm import call_structured_llm

        class _GuiderSchema(BaseModel):
            simple_explanation: str
            where_to_look: list[str]
            guiding_question: str

        system_prompt = (
            "You are Kensho's Guider Agent—a patient mentor helping a developer understand a codebase "
            "and its keywords in very simple, everyday language. "
            "STRICT RULE: NEVER write full code solutions, ready-to-paste code snippets, or direct fix implementations. "
            "Instead, explain the concept/keyword simply, name relevant folders/files to inspect, and end with one guiding question "
            "that helps the user reason out the next step themselves."
        )
        user_prompt = (
            f"User Question / Keyword: {q}\n"
            f"Suggested Pointers: {', '.join(pointers) if pointers else 'None yet'}\n"
            f"Repo Context:\n{context_notes or 'No extra notes indexed.'}"
        )
        parsed = call_structured_llm(system_prompt, user_prompt, _GuiderSchema)
        cleaned_exp, had_code_1 = _strip_code_solutions(parsed.simple_explanation or fallback_explanation)
        cleaned_gq, had_code_2 = _strip_code_solutions(parsed.guiding_question or fallback_guiding_q)
        merged_pointers = parsed.where_to_look or pointers

        return GuiderReply(
            question=q,
            simple_explanation=cleaned_exp,
            where_to_look=[str(p) for p in merged_pointers[:6]],
            guiding_question=cleaned_gq,
            filtered_code_blocks=bool(had_code_1 or had_code_2),
        )
    except Exception:  # noqa: BLE001
        cleaned_exp, had_code = _strip_code_solutions(fallback_explanation)
        return GuiderReply(
            question=q,
            simple_explanation=cleaned_exp,
            where_to_look=pointers,
            guiding_question=fallback_guiding_q,
            filtered_code_blocks=had_code,
        )