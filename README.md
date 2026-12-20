# Kensho (`v3.0.0`)

**Agentic GitHub Issue & Pull Request Reproduction, Visual RGB Architecture Explorer, and No-Solution Contributor Guider**

Kensho is a local-first, polyglot AI engineering assistant built to help open-source contributors understand large upstream repositories (`kubeflow/notebooks`, `kubeflow/pipelines`, etc.), verify bug reports inside isolated Docker sandboxes, visualize repository structure on an interactive RGB canvas, and learn codebase workflows through **Dora**—an agentic repository guider that explains concepts and symbols without handing out direct code solutions.

---

## Table of Contents

- [Key Capabilities](#key-capabilities)
- [Visual Tour (`v3` Screenshots)](#visual-tour-v3-screenshots)
- [How Agentic AI & Generative AI Work in Kensho](#how-agentic-ai--generative-ai-work-in-kensho)
- [System Architecture](#system-architecture)
- [Project Structure](#project-structure)
- [Technologies Used](#technologies-used)
- [Quickstart & Installation](#quickstart--installation)
- [CLI & UI Usage Examples](#cli--ui-usage-examples)
- [Role-Based Access & Claim Protection](#role-based-access--claim-protection)
- [Running Tests](#running-tests)

---

## Key Capabilities

- **Autonomous Bug & PR Reproduction (`Triage -> Coder -> Sandbox -> Judge`):** Fetches GitHub issues or pull requests, localizes suspect files, writes minimal reproduction tests (`pytest` / `go test`), executes them in network-isolated Docker containers (`--network none`), and self-corrects failing test drafts across retries.
- **Interactive RGB Repository Architecture Canvas:** Maps folders, subfolders, and files onto a pan-and-zoom canvas with a semantic RGB layer palette (`R` = Core/Engine, `G` = API/UI/CLI/SDK, `B` = Data/Schemas/Config, `RGB` = Tests/Docs/Tooling), optional sketch styling, and focus-folder filtering.
- **Click-to-Inspect File Summaries & Keywords:** Selecting any file node on the canvas displays its plain-English summary, architectural layer badge, and extracted code symbols/keywords outside the canvas.
- **Dora — Agentic Repository Guider (No-Solution Guardrail):** Inspects actual files, AST/symbol definitions, and codebase grep matches to answer easy-to-hard questions in simple language, surface relevant file pointers, and ask a guiding question—while stripping or refusing direct fix patches and full code dumps.
- **Git User Identity & Role-Based Claim Guard:** Resolves the active Git/GitHub contributor (`GITHUB_TOKEN` or `git config`) and enforces role policies (`maintainer`, `contributor`, `viewer`) so claimed issue/PR runs cannot be silently overwritten.
- **Adaptive Contributor Memory (`v2+`):** Tracks contributor focus areas, past merged PR patterns, and verified reproduction traces in local vector/JSON memory.

---

## Visual Tour (`v3` Screenshots)

> Place your four screenshots inside `docs/images/` (or update the relative paths below) to render them directly on GitHub.

### 1. Interactive RGB Repository Architecture Canvas
*Explore folders, subfolders, and files with zoom/pan controls, sketch-style toggle, focus-folder filtering, and semantic RGB layer color coding.*

![Interactive RGB Architecture Canvas](docs/images/arch-file.jpg)

### 2. File Summary, Extracted Keywords & Sample Follow-Up Questions
*Clicking any file on the canvas displays its plain-English summary, symbol keywords, and one-click sample questions that send directly to Dora.*

![File Summary and Keywords](docs/images/summary-file.jpg)

### 3. Contextual Sample Questions & Instant Guider Feedback
*Inspecting a file surfaces tailored conceptual questions alongside Dora's explanation, file pointers, and next-step guiding prompt.*

![Sample Questions and Dora Response](docs/images/sample-quest.jpg)

### 4. Dora · Agentic Repository Guider Tab
*Ask easy or deep architectural questions across the repository and receive grounded explanations, file pointers, and guiding questions without direct code solutions.*

![Dora Agentic Repository Guider](docs/images/dora-guider.jpg)

---

## How Agentic AI & Generative AI Work in Kensho

Kensho combines **deterministic static tooling** (AST parsing, Git diff/blame, `ripgrep`/codebase search, Docker tar-stream execution) with **bounded Generative AI agents**:

| Subsystem | Agent / Module | How GenAI & Agentic AI Are Used | Guardrails & Grounding |
| --- | --- | --- | --- |
| **Issue & PR Reproduction Loop** | `core/graph.py` (`LangGraph`) | Stateful 4-node cyclic graph (**Triage** $\rightarrow$ **Explorer/Coder** $\rightarrow$ **Docker Sandbox** $\rightarrow$ **Judge**) that inspects diffs/issues, drafts reproduction tests, reads container `stderr`, and iteratively repairs broken test scripts. | Pydantic structured outputs (`core/schemas.py`), Qodo-style diff noise filtering (`*.pb.go`, lockfiles), `--network none` Docker isolation, and bounded retry limits. |
| **Dora · Repository Guider** | `core/guider_agent.py` | Multi-step evidence-gathering agent that resolves target files, extracts real function/class/type symbols, searches callers via `grep_codebase`, and synthesizes plain-English explanations + follow-up guiding questions. | **No-Solution Guardrail:** System prompt + regex post-processor strips fenced code blocks (` ``` `) and direct patch language so Dora mentors rather than handing out issue fixes. |
| **File Summary & Keyword Extractor** | `core/arch_graph.py` | Extracts structural symbols locally and uses structured LLM calls to produce concise 1–2 sentence file summaries and domain keywords on click. | Content-hashed / mtime-keyed local caching in `.kensho/arch_cache.json` to avoid redundant token usage. |
| **LLM Router & Telemetry** | `core/llm.py` | Routes structured and text prompts across configured providers (Gemini, Groq, OpenAI-compatible endpoints) with automatic model failover and per-node token/latency tracking. | Strict schema validation and graceful deterministic fallbacks when API keys are offline. |

---

## System Architecture

```mermaid
flowchart LR
    subgraph Input["1. Target & Identity"]
        CLI["Typer CLI / Streamlit UI"]
        AUTH["auth_guard.py\n(Git User & Role Check)"]
    end

    subgraph Repro["2. Agentic Repro Loop (LangGraph)"]
        TRIAGE["Triage Node\n(Localize & Hypothesis)"]
        CODER["Explorer / Coder Node\n(Draft pytest / go test)"]
        SANDBOX["Docker Sandbox\n(--network none)"]
        JUDGE["Judge Node\n(Verdict & Retry Router)"]
        TRIAGE --> CODER --> SANDBOX --> JUDGE
        JUDGE -- "TEST_ERROR (retry)" --> CODER
    end

    subgraph Explore["3. Visual Explorer & Dora Guider"]
        ARCH["arch_graph.py + arch_canvas.py\n(RGB Tree, Summaries & Keywords)"]
        DORA["guider_agent.py (Dora)\n(Evidence Lookup & Hint-Only Q&A)"]
    end

    CLI --> AUTH --> TRIAGE
    CLI --> ARCH
    ARCH -- "Selected File & Sample Questions" --> DORA

```

---

## Project Structure

```text
Kensho/
├── .env.example                     # Sample environment variables (GEMINI_API_KEY, GITHUB_TOKEN, etc.)
├── .gitignore                       # Ignores .venv/, __pycache__/, .kensho/, *.log
├── pyproject.toml                   # Package metadata & `kensho` / `git-kensho` CLI entrypoints
├── requirements.txt                 # Python dependencies
├── README.md                        # Project documentation
├── main.py                          # Typer + Rich CLI entrypoint (`init`, `index`, `sync`, `issue`, `pr`, etc.)
├── ui_theme.py                      # Light/Dark theme CSS, RGB badges, and layout helpers
├── app.py                           # Streamlit Studio (Triage, Test, Sandbox, Report, Architecture, Dora)
│
├── core/
│   ├── __init__.py
│   ├── __version__.py               # Version metadata ("3.0.0")
│   ├── schemas.py                   # Pydantic v2 models (AgentState, TriageDecision, JudgeVerdict, etc.)
│   ├── llm.py                       # LiteLLM router, structured JSON parsing & failover telemetry
│   ├── errors.py                    # Clean CLI & UI error formatting
│   ├── repo_indexer.py              # Builds & incrementally syncs `.kensho/repo_map.json`
│   ├── github_client.py             # GitHub API client & diff noise filter
│   ├── tools.py                     # Read-only repo tools (`read_file_snippet`, `grep_codebase`, etc.)
│   ├── sandbox.py                   # Polyglot Docker tar-stream runner (Python & Go)
│   ├── graph.py                     # 4-node LangGraph reproduction & self-correction workflow
│   ├── auth_guard.py                # [v3] Git/GitHub user resolution, role policies & run claim locks
│   ├── arch_graph.py                # [v3] RGB layer classifier, repo tree builder, file summaries & keywords
│   ├── arch_canvas.py               # [v3] Interactive pan/zoom SVG/JS architecture graph canvas
│   └── guider_agent.py              # [v3] Dora agentic repo Q&A & keyword explainer (no-solution mode)
│
├── memory/                          # Contributor profile & semantic past-run retrieval
│   ├── user_profiler.py
│   ├── vector_store.py
│   └── updater.py
│
├── docker/
│   ├── Dockerfile.python            # Isolated Python test sandbox image
│   └── Dockerfile.go                # Isolated Go test sandbox image
│
├── docs/
│   └── images/                      # README screenshots (arch-file.jpg, summary-file.jpg, etc.)
│
├── tests/
│   ├── test_sandbox.py              # Container isolation & timeout tests
│   ├── test_auth_guard.py           # [v3] Role permissions & claim ownership tests
│   ├── test_arch_graph.py           # [v3] RGB classification, tree & summary/keyword tests
│   └── test_guider_agent.py         # [v3] No-solution guardrail & evidence-gathering tests
│
└── .kensho/                         # Local runtime state (git-ignored per target repo)
    ├── repo_map.json                # Indexed repository architecture map
    ├── roles.json                   # Optional user -> role mapping (`maintainer`, `contributor`, `viewer`)
    ├── claims.json                  # Active issue/PR run ownership & audit log
    ├── arch_cache.json              # Cached file summaries & extracted keywords
    └── last_run.json                # Latest LangGraph execution trace

```

---

## Technologies Used

| Category | Stack |
| --- | --- |
| **Agent Orchestration & Routing** | `LangGraph` (`StateGraph`, conditional retry edges), `LiteLLM`, `Pydantic v2` |
| **Generative AI Models** | Google `Gemini` (`gemini-2.5-flash-lite` / `gemini-2.5-flash`), optional `Groq` / OpenAI-compatible fallbacks |
| **Code & Architecture Analysis** | Python `ast`, regex symbol extractors, `git` CLI (`diff`, `log`, `config`), `PyGithub` |
| **Sandboxed Execution** | `Docker SDK for Python` (`docker-py` tar archive streaming, `--network none` isolation) |
| **CLI & Interactive Studio UI** | `Typer`, `Rich`, `Streamlit`, custom HTML5/SVG/JS pan-zoom interactive canvas, `Mermaid.js` |
| **Persistence & Memory** | Local JSON state (`.kensho/`), `ChromaDB` / vector embeddings for similar-PR recall |
| **Testing & Packaging** | `pytest`, `pyproject.toml` editable CLI scripts (`kensho`, `git-kensho`) |

---

## Quickstart & Installation

### Prerequisites

* **Python 3.11+**
* **Docker Desktop / Docker Engine** running locally (for sandboxed bug reproduction)
* **Git** configured (`git config user.name` and `git config user.email`)
* At least one LLM key. Recommended free setup (no credit card): **Gemini** (`GEMINI_API_KEY`, Google AI Studio) as primary plus **Groq** (`GROQ_API_KEY`) as the fast fallback. Optional: `OPENROUTER_API_KEY` (`openrouter/free`), `NVIDIA_API_KEY` (build.nvidia.com), `KILO_API_KEY`, `OPENCODE_ZEN_API_KEY`. Providers are tried in that order; change it with `KENSHO_PROVIDER_ORDER`.
  * **Privacy:** Google may use free-tier Gemini inputs to improve its products. For private repositories use `KENSHO_PROVIDER_ORDER=groq,gemini` (or paid keys).
  * Free tiers allow only ~5-30 requests/minute; Kensho cools a rate-limited model down for 65 s and trims prompts for Groq's small token budget.
* A **GitHub Personal Access Token** (`GITHUB_TOKEN`)
* **Windows:** use Docker Desktop with the **WSL2 backend** and keep the repo inside the WSL filesystem (e.g. `~/Kensho`); bind-mounted Windows folders make the first Docker build and Go compiles many times slower

### Install (from source, once)

```bash
git clone -b version-3 https://github.com/Snehadas2005/Kensho.git
cd Kensho
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e .          # -e matters: the UI needs components/, assets/ and .streamlit/ that a normal install leaves out
git kensho config         # paste your Gemini / Groq keys
```

### Check the UI locally (no target repo needed)

```bash
cd Kensho
git kensho ui             # or: cd pr-repo-agent && python -m streamlit run app.py
```

Open http://127.0.0.1:8501. Start Docker first if you want to run a triage.

### v2 vs. v3

Here is a `v2` vs. `v3` comparison table you can paste directly into your `README.md` or release notes:

| Area | Kensho `v2` | Kensho `v3` |
| --- | --- | --- |
| **Repository Architecture View** | Relies on `repo_map.json` / CLI & trace inspection without a dedicated interactive RGB canvas. | Adds an interactive pan-and-zoom **RGB Architecture Canvas** (`core/arch_graph.py`, `core/arch_canvas.py`) with `R`/`G`/`B`/`RGB` layer coding, sketch style option, click-to-inspect file summaries & keywords, one-click sample questions, and whole-repo summary. |
| **Issue Flow Visualization** | Focuses on text hypotheses, reproduction tests, sandbox logs, and report views. | Adds visual **Mermaid** issue flowcharts alongside hypotheses for clearer end-to-end bug/workflow tracing. |
| **Repository Q&A & Guidance** | Focuses on issue/PR triage, reproduction, contributor profiles, and similar PRs. | Adds **Dora** (`core/guider_agent.py`), an evidence-grounded repository guider that inspects real files/symbols/grep hits and answers easy-to-deep questions with hints and guiding questions while enforcing a **no-code-solution** guardrail. |
| **Access & Run Ownership** | Open local/fork workflow without role-based claim protection. | Adds **Git User & Role Guard** (`core/auth_guard.py`, `.kensho/roles.json`, `.kensho/claims.json`) supporting `maintainer`, `contributor`, and `viewer` roles to prevent unauthorized overwrites of claimed runs. |
| **Tests & Verification** | Sandbox and memory test coverage. | Adds dedicated `v3` unit tests (`tests/test_auth_guard.py`, `tests/test_arch_graph.py`, `tests/test_guider_agent.py`) alongside `test_sandbox.py`. |


---

## CLI & UI Usage Examples

Run Kensho from inside any target repository (for example, `kubeflow/notebooks` or `kubeflow/pipelines`):

```bash
# 1. Build the local repository architecture map (.kensho/repo_map.json)
kensho index

# 2. Incrementally sync repo_map.json after pulling upstream changes
kensho sync

# 3. Open the Streamlit Studio for an issue (Triage, RGB Architecture Canvas & Dora Guider)
kensho issue 1596

# 4. Run headless triage & sandbox reproduction directly in the terminal
kensho issue 1596 --cli

# 5. Verify a pull request diff in the sandbox
kensho pr 1501 --cli

```

### Example Dora Guider Prompts

* **Beginner / Keyword Lookup:** *"What does `WorkspaceKind` mean inside `workspacekind_types.go`, and which files consume it?"*
* **Function & Flow Understanding:** *"What are the main functions in `workspaces/frontend/src/generated/Workspacekinds.ts` and what does each do?"*
* **Deep Architecture & Edge Cases:** *"How do persistence and validation boundaries interact when filter rules are updated across frontend and backend?"*

---

## Role-Based Access & Claim Protection

To prevent accidental overwrites or unauthorized re-claiming of active issue/PR investigations in shared forks or team environments, `core/auth_guard.py` resolves the active user (`GITHUB_TOKEN` login $\rightarrow$ `git config user.name` $\rightarrow$ `git config user.email`) and checks `.kensho/roles.json`:

```json
{
  "default_role": "contributor",
  "users": {
    "Snehadas2005": "maintainer",
    "teammate-handle": "contributor",
    "observer-handle": "viewer"
  }
}

```

* **`maintainer`:** Can run, inspect, and override any claimed issue/PR trace.
* **`contributor`:** Can claim unclaimed issues/PRs and update their own runs, while being blocked from overwriting another contributor's active claim without explicit override.
* **`viewer`:** Read-only access to the Architecture Canvas, Dora Guider, and existing traces.

