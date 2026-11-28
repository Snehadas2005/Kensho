# AI, Agentic AI & Systems Architecture in Kensho (`v3.0.0`)

Back to [README.md](../README.md) · See [Release History](RELEASE_HISTORY.md)

## Overview

Kensho (`v3.0.0`) is designed around a core engineering principle: **use Generative AI and Agentic AI where reasoning, synthesis, and iterative exploration shine—and pair them with deterministic code, static analysis, and isolated execution where exactness and safety are required.**

Rather than relying on a single prompt to guess a fix, Kensho combines:
1. **Stateful Agentic Workflows** (`LangGraph` cyclic reproduction loop + **Dora** evidence-first repository guider)
2. **Structured Generative AI & Failover Routing** (`Gemini` models via `LiteLLM` + `Pydantic v2` schemas)
3. **Deterministic Static & Runtime Systems** (`repo_map.json` indexing, AST/symbol extraction, `git` diff/blame/worktrees, `Docker` `--network none` sandboxes, `ChromaDB` semantic recall, and `auth_guard.py` role/claim protection)

---

## 1. Agentic AI in Kensho

In Kensho, an **agent** is not just a text generator—it is a loop or tool-using workflow that **observes repository evidence, takes an action or runs a check, inspects feedback, and adapts**.

### A. Autonomous Issue & PR Reproduction Loop (`core/graph.py`)

Kensho models bug and PR reproduction as a cyclic `LangGraph` state machine (`AgentState` defined in `core/schemas.py`) across four core stages plus checkout/memory hooks:

1. **`prepare_checkout` (PR mode):** Fetches `pull/<n>/head` into an isolated temporary `git worktree` so your working branch and local changes remain untouched.
2. **Triage & Localization (`Triage`):**
   - Reads `.kensho/repo_map.json`, symbol/AST context, and prior run/PR memory.
   - Selects the target runtime (`python` or `go`), target subdirectory, suspect files, search keywords, and a concrete bug/behavior hypothesis.
3. **Explorer & Reproduction Coder (`Coder`):**
   - Inspects real code snippets and `git blame` context via read-only tools (`core/tools.py`).
   - Writes a minimal reproduction test (`pytest` or `go test`) aimed at triggering the reported issue behavior on unpatched code (or verifying behavior on a PR).
4. **Sandboxed Execution (`core/sandbox.py`):**
   - Streams the test and required context into an ephemeral Docker container running with `--network none` and a strict execution timeout.
   - Captures exit code (`0`, `1`, `124`, etc.), `STDOUT`, and `STDERR`.
5. **Judge & Self-Correction Router (`Judge`):**
   - Evaluates exit code, `STDOUT`, and `STDERR` into a structured verdict (`VERIFIED`, `NOT REPRODUCED`, `TEST ERROR`, `TIMEOUT`, `SANDBOX ERROR`).
   - If the generated test fails to compile, import, or run cleanly (`TEST ERROR`) and `attempt <= max_retries`, control loops back to the `Coder` with the exact `STDERR` trace so the agent can self-correct.
6. **`memory_updater` (`memory/`):**
   - Records the run in local memory (`ChromaDB` / profile state) and removes temporary PR worktrees.

#### Example: Self-Correction Loop on a Broken Test Draft
- **Attempt 1:** The generated test imports a helper with the wrong package path; Docker exits with `1` and `STDERR` reports an import/module error.
- **Judge:** Classifies the outcome as `TEST ERROR` (not a verified bug) and routes back to `Coder`.
- **Attempt 2:** `Coder` inspects the actual symbol path from `repo_map.json` / `read_file_snippet`, updates the import in the test, re-runs inside the sandbox, and `Judge` produces a clean `VERIFIED` or `NOT REPRODUCED` verdict.

---

### B. Dora — Evidence-First, No-Solution Repository Guider (`core/guider_agent.py`)

**Dora** is Kensho's interactive repository guider (accessible from the **Dora · Repo Guider** tab and via one-click **Sample Questions** on any file inspected in the **Architecture** tab).

Unlike a general chat assistant that might hand over a full patch or guess blindly from a filename, Dora follows an **evidence-first, hint-only** workflow:

1. **Context & Target Resolution:** Takes the active `selected_file` from the Architecture canvas and/or any file paths mentioned in the user's question.
2. **Direct File & Symbol Inspection:** Reads file content safely (`_read_snippet_safe`) and extracts real functions, methods, classes, types, or exported constants rather than relying solely on a short summary.
3. **Cross-Codebase Search:** Runs `grep_codebase` on key terms and extracted symbols to find where definitions and usages live across folders.
4. **Structured Guidance + No-Solution Guardrail:**
   - Explains concepts, keywords, functions, or deep edge cases in plain, accessible language.
   - Lists concrete `where_to_look` file/folder pointers.
   - Ends with a focused `guiding_question` to help the contributor reason through the next step.
   - **Never provides direct issue fixes or implementation code:** Strips fenced code blocks (` ``` `) and rewrites direct patch/solution phrasing into investigative guidance.

#### Example: Easy vs. Deep Questions with Dora
- **Easy / Keyword Question:** *"What does `WorkspaceKind` mean inside `workspacekind_types.go`?"*
  - Dora explains the concept in plain terms, points to the relevant type/API files, and asks how the spec fields relate to runtime resources.
- **Medium / Symbol Question:** *"What are the functions used in `Workspacekinds.ts`?"*
  - Dora inspects the file's real symbols/exports, summarizes what each group of functions does in plain language, and points to caller files.
- **Hard / Architectural Edge-Case Question:** *"How do persistence and race/edge cases behave when filter rules are edited and saved?"*
  - Dora breaks down state read $\rightarrow$ validation $\rightarrow$ persistence boundaries and asks which layer owns authority when concurrent or partial updates happen—without writing the fix.

---

## 2. Generative AI & Model Routing (`core/llm.py`, `core/schemas.py`)

### Structured Outputs with Pydantic v2
Free-form LLM text is brittle when downstream code needs file paths, verdicts, or UI cards. Kensho uses `Pydantic v2` models (`core/schemas.py` and dedicated schemas in `arch_graph.py` / `guider_agent.py`) so model responses conform to predictable fields (such as hypothesis, suspect files, search keywords, judge verdict, root cause, file summaries, and guider responses).

### Multi-Provider Routing & Failover
- **Primary Provider:** Google `Gemini` models (`gemini-2.5-flash-lite`, `gemini-2.5-flash`, etc.) for fast triage, test generation, file summaries, and Dora guidance.
- **Fallback & Telemetry:** Routes through `LiteLLM` with optional fallback providers (such as OpenCode Zen / OpenAI-compatible endpoints) and tracks token usage, latency, and failovers per stage.
- **Offline / No-Key Resilience:** Where applicable (such as file symbol extraction, RGB tree building, and guider fallbacks), Kensho degrades gracefully to deterministic local analysis when no LLM API key is configured.

---

## 3. Visual Architecture & Non-LLM Engineering Stack

Not every problem in a repository should be solved with an LLM. Kensho pairs AI components with deterministic tools:

| Component | Module(s) | What It Does & Why It Is Deterministic |
| --- | --- | --- |
| **Repository Indexer** | `core/repo_indexer.py` | Scans directory trees, languages, modules, and commit SHAs into `.kensho/repo_map.json` with incremental `kensho sync` updates. |
| **RGB Architecture Classifier & Canvas** | `core/arch_graph.py`, `core/arch_canvas.py` | Classifies folders and files into `R` (Core/Engine), `G` (API/UI/CLI/SDK), `B` (Data/Schemas/Config), and `RGB` (Tests/Docs/Tooling), renders an interactive pan/zoom canvas with sketch mode, and caches file summaries/keywords in `.kensho/arch_cache.json`. |
| **Read-Only Code Tools** | `core/tools.py` | Performs bounded snippet reads and regex/keyword codebase searches without mutating the repository. |
| **Docker Sandbox Runner** | `core/sandbox.py`, `docker/` | Runs untrusted or generated test scripts in isolated containers (`--network none`, timeouts, tar streaming) so host dependencies and network state cannot leak. |
| **Contributor & PR Memory** | `memory/` | Stores contributor preferences, past runs, and similar PR/test context (`ChromaDB` / local JSON) to surface relevant past examples. |
| **Git Identity & Role Guard** | `core/auth_guard.py` | Resolves the active Git/GitHub user (`GITHUB_TOKEN` login or `git config`) and checks `.kensho/roles.json` + `.kensho/claims.json` (`maintainer`, `contributor`, `viewer`) to prevent conflicting overwrites. |

---

## 4. End-to-End Example: Investigating Issue `#1596` in `kubeflow/notebooks`

1. **Launch Studio:** Run `kensho issue 1596` inside your fork.
2. **Explore Visually (`Architecture` tab):** Pan/zoom the RGB canvas, toggle sketch mode if desired, and click a file such as `workspacekind_types.go` or `Workspacekinds.ts` to inspect its summary, extracted keywords, and one-click sample questions.
3. **Ask Deep Questions (`Dora · Repo Guider` tab):** Ask how filter rules, API payloads, or state transitions behave across layers—getting grounded explanations, file pointers, and guiding questions without direct code solutions.
4. **Run Sandboxed Reproduction (`Triage` / `Test` / `Sandbox` / `Report` tabs):** Let the `LangGraph` agent localize suspect files, generate a test, execute it inside the isolated Docker sandbox (`--network none`), self-correct if a test setup error occurs, and record the final verdict.
