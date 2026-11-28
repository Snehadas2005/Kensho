# Kensho Release & Version History

Back to [README.md](../README.md) · See [AI/ML Architecture](AI_ML_ARCHITECTURE.md)

This document tracks the evolution of **Kensho** across major releases—detailing what each version introduced, architectural shifts, CLI & UI capabilities, and upgrade paths.

---

## Quick Version Overview

| Version | Release Focus | Primary Interface | Key Architectural Additions |
| --- | --- | --- | --- |
| **`v3.0.0`** *(Latest)* | **Visual RGB Architecture Studio, Dora Guider & Role Guard** | CLI (`kensho` / `git kensho`) + 8-Tab Streamlit Studio | Interactive pan/zoom RGB architecture canvas, click-to-inspect file summaries & keywords, one-click sample questions, **Dora** no-solution repository guider, Mermaid issue flowcharts, and Git user/role claim protection. |
| **`v2.0.0`** | **Contributor Profiling & Adaptive Semantic Memory** | CLI + Streamlit Trace & Profile Viewer | Contributor PR history scanner, 3-question onboarding, skill-matched issue recommender, `ChromaDB` semantic index of past verified runs, Tree-sitter AST symbol indexing, and automatic post-run memory updates. |
| **`v1.0.0`** | **Core Local Triage & Sandboxed Bug Reproduction Engine** | Typer + Rich CLI + Single-File Streamlit Viewer | Living `.kensho/repo_map.json`, 4-node cyclic `LangGraph` self-correction loop (`Triage -> Coder -> Sandbox -> Judge`), polyglot Python & Go `--network none` Docker sandboxes, and Qodo-style diff noise filtering. |

---

## Detailed Release Breakdown

### `v3.0.0` — Visual RGB Architecture Canvas, Dora Repository Guider & Role-Based Guardrails

**Summary:**
`v3.0.0` transforms Kensho from a pure issue/PR reproduction runner into an interactive codebase onboarding and architectural exploration studio—while hardening multi-contributor workflows against accidental run overwrites.

#### What Was Added in `v3.0.0`
1. **Interactive RGB Architecture Canvas (`core/arch_graph.py`, `core/arch_canvas.py`):**
   - Renders repository folders, subfolders, and files on an interactive pan-and-zoom SVG/JS canvas with Light and Dark theme palettes.
   - Assigns semantic **RGB architectural layer badges** across the codebase:
     - **Red (`R`) — Core / Engine:** Domain logic, controllers, planners, and state engines.
     - **Green (`G`) — API / UI / CLI / SDK:** Handlers, routes, frontend components, and entrypoints.
     - **Blue (`B`) — Data / Schemas / Config:** Models, CRDs, contracts, migrations, and configuration files.
     - **Purple (`RGB`) — Tests / Docs / Tooling:** Test suites, documentation, scripts, and build helpers.
   - Supports focus-folder filtering, configurable files-per-folder sliders, optional hand-drawn sketch styling, and a whole-repository architectural narrative summary.
2. **Click-to-Inspect File Summaries, Keywords & Sample Questions:**
   - Clicking any file node on the canvas displays a plain-English summary, architectural layer tag, extracted code symbols/keywords, and tailored conceptual follow-up questions outside the canvas—cached locally in `.kensho/arch_cache.json` keyed by file modification time.
3. **Dora — Agentic Repository Guider (`core/guider_agent.py`):**
   - Multi-step evidence-gathering mentor that inspects real files, extracts function/class/type symbols, searches cross-file references via `grep_codebase`, and answers easy-to-deep questions in simple, jargon-free language.
   - Enforces a **strict no-solution guardrail** (system prompt + regex post-processor) that strips code blocks and refuses direct issue fixes or copy-paste patches—providing conceptual clarity, file pointers (`Where to look next`), and a `Guiding Question` instead.
4. **Mermaid Issue Flowcharts (`app.py`):**
   - Renders visual Mermaid flowcharts alongside text hypotheses in the **Triage** tab so complex multi-step issues can be traced visually before running reproduction tests.
5. **Git User Identity & Role-Based Claim Guard (`core/auth_guard.py`):**
   - Resolves the active contributor (`GITHUB_TOKEN` login $\rightarrow$ `git config user.name` $\rightarrow$ `git config user.email`) and checks role policies (`maintainer`, `contributor`, `viewer`) via `.kensho/roles.json` and `.kensho/claims.json` so active issue/PR runs cannot be silently overwritten by unauthorized users.
6. **Expanded Unit Test Suite (`tests/`):**
   - Added `tests/test_auth_guard.py`, `tests/test_arch_graph.py`, and `tests/test_guider_agent.py` to verify permissions, RGB classification, tree construction, and no-solution guardrails.

---

### `v2.0.0` — Contributor Profiling, Onboarding & Semantic Run Memory

**Summary:**
`v2.0.0` introduced persistent contributor awareness and semantic recall so Kensho learns from past pull requests and verified bug reproductions rather than starting from zero on every run.

#### What Was Added in `v2.0.0`
1. **Contributor Onboarding & Skill Profiling (`kensho onboard`, `memory/user_profiler.py`):**
   - Scans a contributor's past merged PRs and commit history alongside a 3-question interactive onboarding flow to build a personalized contributor profile (`profile.json`).
2. **Skill-Matched Issue Recommender (`kensho recommend`):**
   - Ranks open upstream issues based on the contributor's preferred languages, focus modules, and historical repository activity.
3. **Semantic Similar-PR & Past-Run Memory (`memory/vector_store.py`, `memory/updater.py`):**
   - Stores verified reproduction tests and resolved PR summaries in `ChromaDB` so new triage runs retrieve relevant past test patterns (`Similar PRs` tab) and automatically update memory after each run.
4. **AST-Aware Symbol Indexing (`core/repo_indexer.py`):**
   - Enhanced `.kensho/repo_map.json` generation with Tree-sitter symbol extraction alongside repository documentation and build manifests.
5. **Safe PR Worktree Checkouts (`prepare_checkout`):**
   - Fetches `pull/<n>/head` into an isolated temporary `git worktree` during `kensho pr <n>` runs so the contributor's active working branch stays clean.

---

### `v1.0.0` — Core Local Triage & Docker-Sandboxed Reproduction Engine

**Summary:**
`v1.0.0` established Kensho's core agentic reproduction pipeline and CLI workflow for open-source contributors.

#### What Was Included in `v1.0.0`
1. **Living Repository Cartography (`kensho init`, `kensho index`, `kensho sync`):**
   - Indexes repository structure, runtime stacks, and modules into `.kensho/repo_map.json` and syncs incrementally via `git diff`.
2. **4-Node Cyclical LangGraph Workflow (`core/graph.py`):**
   - Implements **Triage & Localization** $\rightarrow$ **Explorer / Coder** $\rightarrow$ **Docker Sandbox** $\rightarrow$ **Judge** with automatic self-correction retries (`--max-retries`) when generated tests hit syntax, import, or compile errors.
3. **Isolated Polyglot Docker Sandboxes (`core/sandbox.py`, `docker/`):**
   - Streams code via `tar` archives into pre-built Python (`pytest`) and Go (`go test`) Linux containers running with `--network none` and strict execution timeouts.
4. **Qodo-Style PR Diff Compression (`core/github_client.py`):**
   - Filters out noisy generated files (`*.pb.go`, `*_pb2.py`, lockfiles, vendor directories) before LLM triage.
5. **CLI & Streamlit Trace Viewer (`main.py`, `app.py`):**
   - Provides `kensho issue <n>`, `kensho pr <n>`, `--cli` headless mode, verdict classification (`VERIFIED`, `NOT REPRODUCED`, `TEST ERROR`, `TIMEOUT`, `SANDBOX ERROR`), and ready-to-post GitHub Markdown reports.

---

## Version Comparison Matrix (`v1` --> `v2` --> `v3`)

| Capability | `v1.0.0` | `v2.0.0` | `v3.0.0` |
| --- | --- | --- | --- |
| **Repo Indexing & Incremental Sync** | Yes (`repo_map.json`) | Yes + Tree-sitter AST symbols | Yes + RGB layer classification & file summary cache |
| **4-Node Self-Correcting Repro Loop** | Yes (`Triage -> Coder -> Sandbox -> Judge`) | Yes + memory-guided few-shot context | Yes + Mermaid issue flowcharts & claim audit metadata |
| **Isolated Python & Go Docker Sandboxes** | Yes (`--network none`, tar stream) | Yes + `git worktree` PR isolation | Yes + dynamic fork/upstream repo detection |
| **Contributor Profile & Issue Matching** | — | Yes (`onboard`, `recommend`, `ChromaDB`) | Yes (preserved in `Profile` & `Similar PRs` tabs) |
| **Interactive RGB Architecture Canvas** | — | — | Yes (`Architecture` tab: pan/zoom, click-to-inspect files) |
| **No-Solution Repository Guider (Dora)** | — | — | Yes (`Dora · Repo Guider` tab + file sample questions) |
| **Git User & Role-Based Run Protection** | — | — | Yes (`maintainer`, `contributor`, `viewer` roles & claims) |

---

## Upgrading Between Versions

To install or switch to the latest `v3.0.0` release inside your target repository's virtual environment:

```bash
pip install --upgrade "git+https://github.com/Snehadas2005/Kensho.git@version-3"
```

After upgrading an existing repository workspace, refresh your local repository map:

```bash
kensho sync
```
