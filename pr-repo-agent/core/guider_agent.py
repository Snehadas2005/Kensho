from __future__ import annotations

import os
import re
import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.arch_graph import build_repo_tree, get_file_summary_and_keywords
from core.tools import grep_codebase, read_file_snippet

def _read_snippet_safe(repo_path: Path, rel_file: str, start_line: int = 1, count: int = 220) -> str:
    sig = inspect.signature(read_file_snippet)
    params = list(sig.parameters.keys())
    kwargs: dict[str, Any] = {}
    for name in ("start_line", "start", "line_start", "offset"):
        if name in params:
            kwargs[name] = start_line
            break
    for name in ("max_lines", "limit", "num_lines", "line_count", "lines"):
        if name in params:
            kwargs[name] = count
            break
    return str(read_file_snippet(repo_path, rel_file, **kwargs))

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```", re.MULTILINE)
_DIRECT_PATCH_PATTERNS = [
    re.compile(r"\bhere is the (?:code|solution|fix|patch|implementation)\b", re.IGNORECASE),
    re.compile(r"\bto solve this (?:issue|bug),? (?:add|change|write|update)\b", re.IGNORECASE),
    re.compile(r"\bcopy and paste\b", re.IGNORECASE),
    re.compile(r"\breplace .* with\b", re.IGNORECASE),
]
_FILE_PATH_RE = re.compile(r"([A-Za-z0-9_./-]+\.(?:py|go|ts|tsx|js|jsx|yaml|yml|json|md))")

SAMPLE_GUIDER_QUESTIONS: list[dict[str, str]] = [
    {
        "level": "Easy",
        "question": "What does this folder or keyword mean in simple terms?",
    },
    {
        "level": "Easy",
        "question": "What are the main functions or types in this file and what does each one do?",
    },
    {
        "level": "Medium",
        "question": "How does data move between the UI/API layer and the core logic here?",
    },
    {
        "level": "Hard",
        "question": "Where could state get out of sync or fail silently during edge cases in this flow?",
    },
    {
        "level": "Hard",
        "question": "Which boundaries, schemas, or lifecycle hooks govern persistence and validation here?",
    },
]

_FEW_SHOT_EXAMPLES = """
Example 1 (Easy — Keyword / File Role):
Question: "What does `Workspacekinds.ts` do in simple terms?"
Good Guider Answer:
- Explanation: `Workspacekinds.ts` defines the data shapes and client request helpers used to fetch or manage workspace kind definitions on the frontend. Think of it as the typed contract that keeps frontend requests aligned with what the backend expects.
- Where to look: `workspaces/frontend/src/generated/Workspacekinds.ts`, `workspaces/frontend/src/`
- Guiding Question: Which exported functions or types in `Workspacekinds.ts` deal with reading vs. mutating workspace kinds?

Example 2 (Medium — Cross-Layer Flow):
Question: "How do filter rules move from user input to saved state?"
Good Guider Answer:
- Explanation: User edits start in the frontend state/form layer, get serialized into a request payload, pass through backend handler and validation checks, and then persist into the underlying resource representation. Checking each hop shows where filtering or YAML/JSON mapping happens.
- Where to look: `workspaces/frontend/src/`, `workspaces/backend/pkg/handler/`, `workspaces/backend/pkg/validation/`
- Guiding Question: At which boundary does the incoming filter rule structure first get validated or transformed?

Example 3 (Hard — Deep Edge Cases & State Without Giving a Fix):
Question: "How do I fix persistence and race/edge cases in this workflow?"
Good Guider Answer:
- Explanation: Instead of a direct fix, look at how state is read, validated, and written across async or multi-step updates. Deep issues here usually trace back to stale local state, partial validation, or mismatched field names between request payloads and stored resources.
- Where to look: `workspaces/backend/pkg/service/`, `workspaces/backend/pkg/apis/`, `workspaces/frontend/src/`
- Guiding Question: If two updates happen or a field is omitted mid-flow, which layer currently decides whether the old or new state wins?
""".strip()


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
    """Removes fenced code blocks and direct fix/solution phrasing so Dora stays a guider."""
    had_code = bool(_CODE_FENCE_RE.search(text or ""))
    cleaned = _CODE_FENCE_RE.sub(
        "[Code example omitted — Dora guides your investigation rather than providing code solutions.]",
        text or "",
    )
    for pat in _DIRECT_PATCH_PATTERNS:
        cleaned = pat.sub("To explore this behavior yourself, trace", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned, had_code


def _extract_symbols_from_code(snippet: str) -> list[str]:
    """Extracts function, method, class, interface, and exported symbol names from file text."""
    symbols: list[str] = []
    patterns = [
        r"\bexport\s+(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)",
        r"\bfunction\s+([A-Za-z_][A-Za-z0-9_]*)",
        r"\bexport\s+const\s+([A-Za-z_][A-Za-z0-9_]*)\s*=",
        r"\bdef\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(",
        r"\bfunc\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(",
        r"\b(?:class|interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)",
    ]
    for pat in patterns:
        for match in re.findall(pat, snippet or ""):
            if match not in symbols and not match.startswith("_"):
                symbols.append(match)
    return symbols[:20]


def _resolve_target_files(repo_dir: Path, question: str, selected_file: str | None) -> list[str]:
    """Resolves explicit file paths from the question plus the currently selected file."""
    targets: list[str] = []
    if selected_file:
        clean = selected_file.replace("\\", "/").lstrip("/")
        if clean:
            targets.append(clean)

    for m in _FILE_PATH_RE.findall(question or ""):
        cand = m.replace("\\", "/").lstrip("/")
        if (repo_dir / cand).is_file() and cand not in targets:
            targets.append(cand)
        else:
            fname = Path(cand).name
            for found in repo_dir.rglob(fname):
                if ".git" not in found.parts and "node_modules" not in found.parts:
                    rel = found.relative_to(repo_dir).as_posix()
                    if rel not in targets:
                        targets.append(rel)
                    break
    return targets[:3]


def _agentic_gather_evidence(
    repo_dir: Path,
    question: str,
    repo_map: dict[str, Any] | None = None,
    *,
    selected_file: str | None = None,
) -> tuple[list[str], list[str], str]:
    """Reads relevant files, extracts symbols, and greps across the repo for context."""
    repo_path = Path(repo_dir)
    pointers: list[str] = []
    discovered_symbols: list[str] = []
    evidence_blocks: list[str] = []

    target_files = _resolve_target_files(repo_path, question, selected_file)
    for rel_file in target_files:
        pointers.append(rel_file)
        abs_f = repo_path / rel_file
        if abs_f.is_file():
            snippet = _read_snippet_safe(repo_path, rel_file, start_line=1, count=220)
            syms = _extract_symbols_from_code(snippet)
            for s in syms:
                if s not in discovered_symbols:
                    discovered_symbols.append(s)
            info = get_file_summary_and_keywords(repo_path, rel_file, use_llm=False)
            evidence_blocks.append(
                f"### File: `{rel_file}`\n"
                f"Summary: {info.summary}\n"
                f"Symbols: {', '.join(syms) if syms else 'None detected'}\n"
                f"Excerpt:\n{snippet[:4500]}"
            )

    query_terms = [
        tok
        for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", question or "")
        if tok.lower()
        not in {
            "what", "are", "the", "functions", "which", "being", "used", "in",
            "does", "mean", "how", "why", "where", "this", "that", "from",
            "with", "for", "and", "file", "repo", "repository", "explain",
            "solve", "solution", "fix", "issue", "easy", "hard", "deep",
        }
    ]
    search_terms = list(dict.fromkeys(query_terms[:3] + discovered_symbols[:2]))
    if repo_path.is_dir():
        for term in search_terms[:4]:
            hits = grep_codebase(repo_path, term)
            if hits and "no matches" not in hits.lower():
                hit_lines = hits.splitlines()[:6]
                for line in hit_lines:
                    fpath = line.split(":", 1)[0].strip()
                    if fpath and fpath not in pointers:
                        pointers.append(fpath)
                evidence_blocks.append(f"### Grep for `{term}`:\n" + "\n".join(hit_lines))

    if not pointers and repo_path.is_dir():
        tree = build_repo_tree(repo_path, repo_map=repo_map, max_depth=2)
        for sf in (tree.get("subfolders") or [])[:5]:
            if sf.get("path"):
                pointers.append(str(sf["path"]))

    unique_pointers = list(dict.fromkeys(p for p in pointers if p))[:6]
    return unique_pointers, discovered_symbols, "\n\n".join(evidence_blocks)[:9000]


def ask_guider(
    repo_dir: Path,
    question: str,
    *,
    repo_map: dict[str, Any] | None = None,
    selected_file: str | None = None,
    use_llm: bool = True,
) -> GuiderReply:
    """
    Dora: answers easy-to-hard repository and keyword questions in simple terms
    using real codebase evidence, while strictly refusing to give direct code
    solutions or issue fixes.
    """
    q = (question or "").strip()
    if not q:
        return GuiderReply(
            question="",
            simple_explanation="Ask any easy or deep question about a file, keyword, or workflow in this repository.",
            where_to_look=[],
            guiding_question="Which concept, keyword, or part of the repository do you want to unpack first?",
            filtered_code_blocks=False,
        )

    pointers, symbols, evidence = _agentic_gather_evidence(
        Path(repo_dir),
        q,
        repo_map=repo_map,
        selected_file=selected_file,
    )

    if symbols:
        sym_txt = ", ".join(f"`{s}`" for s in symbols[:12])
        fallback_exp = (
            f"In `{pointers[0] if pointers else 'the inspected file'}`, key symbols/functions include {sym_txt}. "
            "Each one represents a distinct responsibility in this module's workflow—focus on understanding what inputs each takes and what state or result it produces rather than jumping straight to edits."
        )
    else:
        fallback_exp = (
            f"Looking at `{pointers[0] if pointers else 'the repository'}`, this question touches how components in this codebase coordinate state, data, or execution. "
            "Start by mapping the entry point, intermediate checks, and output/persistence step."
        )

    fallback_gq = (
        f"Looking at `{symbols[0]}` in `{pointers[0]}`, what inputs does it receive and where is its output consumed?"
        if (symbols and pointers)
        else f"In `{pointers[0]}`, what step happens right before and right after the behavior you are investigating?"
        if pointers
        else "Which module owns this responsibility, and what data passes through it?"
    )

    from core.llm import has_llm_key
    has_key = has_llm_key()
    if not use_llm or not has_key:
        if use_llm and not has_key:
            fallback_exp = "⚠ No API key is configured (run `git kensho config`), so this is a search-only answer. " + fallback_exp
        cleaned_exp, had_code = _strip_code_solutions(fallback_exp)
        return GuiderReply(
            question=q,
            simple_explanation=cleaned_exp,
            where_to_look=pointers,
            guiding_question=fallback_gq,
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
            "You are Dora, Kensho's Agentic Repository Guider—similar to Gemini in clarity and depth, "
            "helping the user understand the entire repository from basic keywords/functions up to deep architectural topics. "
            "STRICT GUARDRAILS:\n"
            "1. NEVER give direct code solutions, code blocks, patches, or step-by-step issue fixes.\n"
            "2. Answer EVERY question—easy or deep—using simple, clear explanations grounded in the real files/symbols provided.\n"
            "3. Even if the user asks how to solve an issue, explain the underlying concepts, failure mechanisms, and places to inspect—never give the solution.\n"
            "4. Provide concrete file/folder pointers and end with one thought-provoking guiding question.\n\n"
            f"Examples of the tone and depth expected:\n{_FEW_SHOT_EXAMPLES}"
        )
        user_prompt = (
            f"User Question: {q}\n"
            f"Extracted Symbols: {', '.join(symbols) if symbols else 'None'}\n"
            f"Candidate Files: {', '.join(pointers) if pointers else 'None'}\n\n"
            f"Repository Evidence:\n{evidence or 'No direct file snippet loaded.'}"
        )
        parsed = call_structured_llm(system_prompt, user_prompt, _GuiderSchema)
        cleaned_exp, had_code_1 = _strip_code_solutions(parsed.simple_explanation or fallback_exp)
        cleaned_gq, had_code_2 = _strip_code_solutions(parsed.guiding_question or fallback_gq)
        # D4: only keep pointers that really exist; real search hits come first
        merged_pointers: list[str] = []
        for cand in [*pointers, *(parsed.where_to_look or [])]:
            if cand not in merged_pointers and (Path(repo_dir) / cand).exists():
                merged_pointers.append(cand)
        merged_pointers = merged_pointers[:6] or list(pointers)[:6]

        return GuiderReply(
            question=q,
            simple_explanation=cleaned_exp,
            where_to_look=merged_pointers,
            guiding_question=cleaned_gq,
            filtered_code_blocks=bool(had_code_1 or had_code_2),
        )
    except Exception as exc:  # noqa: BLE001
        # D2: say plainly that the model was NOT consulted, instead of passing boilerplate off as an answer
        cleaned_exp, had_code = _strip_code_solutions(
            f"⚠ The AI model could not be reached ({type(exc).__name__}); this is a search-only answer built from file matches. "
            + fallback_exp
        )
        return GuiderReply(
            question=q,
            simple_explanation=cleaned_exp,
            where_to_look=pointers,
            guiding_question=fallback_gq,
            filtered_code_blocks=had_code,
        )