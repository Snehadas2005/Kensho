import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

import ui_theme as ui
from core import __version__
from core.errors import friendly_error
from core.github_client import fetch_github_item
from core.graph import build_triage_graph
from core.schemas import ContributorProfile
from core.stack_detector import StackSpec
from core.arch_graph import (
    RGB_LAYERS, 
    build_repo_summary, 
    build_repo_tree, 
    build_sample_file_questions, 
    get_file_summary_and_keywords
)
from core.auth_guard import (
    check_run_permission,
    get_active_actor,
    record_run_claim,
)
from core.arch_canvas import render_interactive_arch_canvas
from core.guider_agent import ask_guider


_app_dir = Path(__file__).resolve().parent
_logo_path = next(
    (p for p in (_app_dir / "assets" / "kensho-logo.png", _app_dir.parent / "assets" / "kensho-logo.png") if p.is_file()),
    None,
)
st.set_page_config(
    page_title="Kensho",
    page_icon=str(_logo_path) if _logo_path else "🔍",
    layout="wide",
    initial_sidebar_state="expanded",
)

ROOT = Path(__file__).resolve().parent
WORKSPACE_DIR = ROOT / "workspace"
FALLBACK_REPO = "Snehadas2005/Kensho"
PENDING_RUN_PATH = WORKSPACE_DIR / "pending_run.json"

NODE_LABELS = {
    "triage": "Triage & localization",
    "explorer_coder": "Writing reproduction test",
    "sandbox": "Running in Docker sandbox",
    "judge": "Judging result",
}


# ---------- small helpers ----------
def _git(*args: str, cwd: str | None = None) -> str:
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def _slug(url: str) -> str:
    m = re.search(r"github\.com[:/]+([^/\s]+/[^/\s]+?)(?:\.git)?/?$", url or "")
    return m.group(1) if m else ""


@st.cache_data(ttl=300, show_spinner=False)
def detect_repo_context(repo_dir: str) -> dict:
    """Fork / upstream relationship read from the git remotes of the target clone."""
    if not Path(repo_dir).is_dir():
        return {}
    return {
        "origin": _slug(_git("remote", "get-url", "origin", cwd=repo_dir)),
        "upstream": _slug(_git("remote", "get-url", "upstream", cwd=repo_dir)),
    }


@st.cache_data(ttl=3600, show_spinner=False)
def github_username(token: str, fallback: str) -> str:
    """Authenticated GitHub login (needs GITHUB_TOKEN), else git config / remote owner."""
    if token:
        try:
            req = urllib.request.Request(
                "https://api.github.com/user",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                login = json.loads(resp.read().decode()).get("login")
                if login:
                    return login
        except Exception:  # noqa: BLE001
            pass
    return fallback or _git("config", "user.name")


def pick(source: dict, *keys, default=None):
    """First non-empty value among several possible state keys."""
    for k in keys:
        v = source.get(k)
        if v not in (None, "", [], {}):
            return v
    return default


def excerpt(text: str, limit: int = 260) -> str:
    t = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    t = re.sub(r"[#>*`_\[\]]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:limit].rstrip() + "…" if len(t) > limit else t


def as_list(value) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [v.strip() for v in re.split(r"[,\n]", value) if v.strip()]
    return [str(v) for v in value]


def runtime_stack(repo_map: dict) -> str:
    stack = pick(repo_map, "runtimes", "runtime_stack", "languages", "stack")
    if isinstance(stack, dict):
        stack = list(stack.keys())
    if not stack:
        stack = {m.get("language") for m in repo_map.get("modules", []) if isinstance(m, dict) and m.get("language")}
    return ", ".join(sorted(as_list(list(stack) if not isinstance(stack, (str, list)) else stack)))


def build_sample_file_questions(info) -> list[str]:
    """Starter questions for the Guider, based on the selected file's name and keywords."""
    kws = list(getattr(info, "keywords", None) or [])[:3]
    name = getattr(info, "name", None) or getattr(info, "path", "this file")
    qs = [
        f"What is the role of {name} in this repo?",
        f"Which other files does {name} depend on or interact with?",
    ]
    if kws:
        qs.append(f"What does '{kws[0]}' mean in {name}?")
    return qs


# ---------- Mermaid diagram renderer ----------
def _safe_mermaid_label(text: str, max_len: int = 48) -> str:
    cleaned = re.sub(r"[\[\]\(\)\{\}<>\"`#&]", " ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 1].rstrip() + "…"
    return cleaned or "Node"


def render_mermaid_diagram(mermaid_code: str, *, mode: str = "light", height: int = 420) -> None:
    """Renders Mermaid inside a full-width pan & zoom viewport with cursor drag and +/- controls."""
    code = (mermaid_code or "").strip()
    if not code:
        st.info("No Mermaid flowchart available for this view yet.")
        return

    mermaid_theme = "dark" if mode == "dark" else "default"
    bg_color = "#18181B" if mode == "dark" else "#FFFFFF"
    toolbar_bg = "#242429" if mode == "dark" else "#F4F6F9"
    border_color = "#3A3A3A" if mode == "dark" else "#D9D9D9"
    text_color = "#F3F4F6" if mode == "dark" else "#111827"
    escaped = code.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    html_doc = f"""
    <!DOCTYPE html>
    <html>
    <head>
      <meta charset="utf-8" />
      <style>
        * {{ box-sizing: border-box; }}
        body {{
          margin: 0;
          padding: 0;
          background: transparent;
          font-family: sans-serif;
          color: {text_color};
        }}
        .k-graph-shell {{
          width: 100%;
          height: {height - 16}px;
          border: 1px solid {border_color};
          border-radius: 10px;
          background: {bg_color};
          display: flex;
          flex-direction: column;
          overflow: hidden;
        }}
        .k-graph-bar {{
          display: flex;
          align-items: center;
          justify-content: space-between;
          padding: 6px 10px;
          background: {toolbar_bg};
          border-bottom: 1px solid {border_color};
          font-size: 12px;
          user-select: none;
        }}
        .k-graph-controls {{
          display: flex;
          gap: 6px;
          align-items: center;
        }}
        .k-graph-controls button {{
          border: 1px solid {border_color};
          background: {bg_color};
          color: {text_color};
          border-radius: 6px;
          padding: 2px 9px;
          font-size: 12px;
          cursor: pointer;
        }}
        .k-graph-controls button:hover {{
          opacity: 0.85;
        }}
        .k-graph-viewport {{
          flex: 1;
          width: 100%;
          overflow: hidden;
          cursor: grab;
          position: relative;
          display: flex;
          align-items: center;
          justify-content: center;
        }}
        .k-graph-viewport.dragging {{
          cursor: grabbing;
        }}
        .k-graph-stage {{
          transform-origin: center center;
          transition: transform 0.08s ease-out;
          width: 100%;
          display: flex;
          align-items: center;
          justify-content: center;
        }}
        .mermaid {{
          width: 100%;
          display: flex;
          align-items: center;
          justify-content: center;
        }}
        .mermaid svg {{
          max-width: 100% !important;
          height: auto;
        }}
      </style>
    </head>
    <body>
      <div class="k-graph-shell">
        <div class="k-graph-bar">
          <span>Drag canvas to pan · Use buttons to zoom</span>
          <div class="k-graph-controls">
            <button type="button" id="zoom-out">−</button>
            <span id="zoom-label">100%</span>
            <button type="button" id="zoom-in">+</button>
            <button type="button" id="zoom-reset">Reset</button>
          </div>
        </div>
        <div class="k-graph-viewport" id="viewport">
          <div class="k-graph-stage" id="stage">
            <pre class="mermaid">{escaped}</pre>
          </div>
        </div>
      </div>
      <script type="module">
        import mermaid from 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.esm.min.mjs';
        mermaid.initialize({{ startOnLoad: true, theme: '{mermaid_theme}', securityLevel: 'loose' }});
      </script>
      <script>
        const viewport = document.getElementById('viewport');
        const stage = document.getElementById('stage');
        const label = document.getElementById('zoom-label');
        let scale = 1.0;
        let tx = 0;
        let ty = 0;
        let dragging = false;
        let startX = 0;
        let startY = 0;

        function applyTransform() {{
          stage.style.transform = `translate(${{tx}}px, ${{ty}}px) scale(${{scale}})`;
          label.textContent = `${{Math.round(scale * 100)}}%`;
        }}

        function stopDrag() {{
          dragging = false;
          viewport.classList.remove('dragging');
        }}

        document.getElementById('zoom-in').addEventListener('click', () => {{
          scale = Math.min(2.5, +(scale + 0.15).toFixed(2));
          applyTransform();
        }});
        document.getElementById('zoom-out').addEventListener('click', () => {{
          scale = Math.max(0.5, +(scale - 0.15).toFixed(2));
          applyTransform();
        }});
        document.getElementById('zoom-reset').addEventListener('click', () => {{
          scale = 1.0; tx = 0; ty = 0;
          applyTransform();
        }});

        viewport.addEventListener('mousedown', (e) => {{
          if (e.target.tagName === 'BUTTON') return;
          dragging = true;
          startX = e.clientX - tx;
          startY = e.clientY - ty;
          viewport.classList.add('dragging');
        }});
        window.addEventListener('mousemove', (e) => {{
          if (!dragging) return;
          tx = e.clientX - startX;
          ty = e.clientY - startY;
          applyTransform();
        }});
        window.addEventListener('mouseup', stopDrag);
        document.addEventListener('mouseleave', stopDrag);
        window.addEventListener('blur', stopDrag);
      </script>
    </body>
    </html>
    """
    components.html(html_doc, height=height, scrolling=False)


# ---------- state defaults & CLI handoff ----------
# A pending request written by `git kensho issue <n>` / `pr <n>` always takes precedence.
if PENDING_RUN_PATH.exists():
    try:
        st.session_state.update(json.loads(PENDING_RUN_PATH.read_text(encoding="utf-8")))
        st.session_state["autorun"] = True
        st.session_state["upstream_error"] = False
    except (json.JSONDecodeError, OSError):
        pass
    finally:
        PENDING_RUN_PATH.unlink(missing_ok=True)

if "repo_name" not in st.session_state:
    cwd_ctx = detect_repo_context(str(Path.cwd()))
    detected_upstream = cwd_ctx.get("upstream") or ""
    if detected_upstream and detected_upstream.lower() != FALLBACK_REPO.lower():
        st.session_state["repo_name"] = detected_upstream
        st.session_state["repo_dir"] = str(Path.cwd())
        st.session_state["map_path"] = str(Path.cwd() / ".kensho" / "repo_map.json")
        st.session_state["stack_path"] = str(Path.cwd() / ".kensho" / "stack_spec.json")
        st.session_state["last_run_path"] = str(Path.cwd() / ".kensho" / "last_run.json")
        st.session_state["upstream_error"] = False
    else:
        st.session_state["repo_name"] = FALLBACK_REPO
        st.session_state["repo_dir"] = str(ROOT.parent)
        st.session_state["map_path"] = str(ROOT.parent / ".kensho" / "repo_map.json")
        st.session_state["stack_path"] = str(ROOT.parent / ".kensho" / "stack_spec.json")
        st.session_state["last_run_path"] = str(WORKSPACE_DIR / "last_run.json")
        st.session_state["upstream_error"] = True

st.session_state.setdefault("item_type", "issue")
st.session_state.setdefault("item_number", 1)
st.session_state.setdefault("max_retries", 2)

REPO_DIR = Path(st.session_state.get("repo_dir", str(ROOT.parent)))
MAP_PATH = Path(st.session_state.get("map_path", str(REPO_DIR / ".kensho" / "repo_map.json")))
STACK_PATH = Path(st.session_state.get("stack_path") or (REPO_DIR / ".kensho" / "stack_spec.json"))
LAST_RUN_PATH = Path(st.session_state.get("last_run_path") or (REPO_DIR / ".kensho" / "last_run.json"))

repo_map: dict = {}
if MAP_PATH.exists():
    try:
        repo_map = json.loads(MAP_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        repo_map = {}

stack_spec: StackSpec | None = None
if STACK_PATH.is_file():
    try:
        stack_spec = StackSpec.model_validate_json(STACK_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        stack_spec = None

# ---------- Sidebar ----------
with st.sidebar:
    mode = ui.theme_toggle("Theme")
    st.markdown(ui.sidebar_title_html("Target"), unsafe_allow_html=True)
    repo_name = st.text_input("GitHub repository", key="repo_name")
    item_type = st.session_state.get("item_type", "issue")
    item_label = "PR" if item_type == "pr" else "Issue"
    st.markdown(
        '<div class="k-field-label">Item Type</div>'
        f'<div class="k-static-box">{ui.esc(item_label)}</div>',
        unsafe_allow_html=True,
    )
    item_number = st.number_input("Issue / PR Number", min_value=1, step=1, key="item_number")
    max_retries = st.slider("Maximum self-correction retries", 0, 3, key="max_retries")
    run_btn = st.button("Run Triage & Repro", type="primary", use_container_width=True)
    run_btn = run_btn or st.session_state.pop("autorun", False)

    ctx = detect_repo_context(str(REPO_DIR))
    token = os.environ.get("GITHUB_TOKEN", "")
    owner_fallback = (ctx.get("origin") or "").split("/")[0]
    user = github_username(token, owner_fallback)

    def row(label: str, value: str) -> str:
        return f'<div class="k-meta-row"><span>{ui.esc(label)}</span><b>{ui.esc(value)}</b></div>'

    rows = [row("GitHub user", f"@{user}" if user else "unknown")]

    actor = get_active_actor(REPO_DIR, github_token=token)
    rows.append(row("Role", f"{actor.role} ({actor.source})"))

    if ctx.get("upstream") and ctx.get("origin"):
        rows.append(row("Fork → Upstream", f"{ctx['origin']} → {ctx['upstream']}"))
    elif ctx.get("origin"):
        rows.append(row("Remote", ctx["origin"]))
    if repo_map:
        sha = str(repo_map.get("last_indexed_sha", ""))[:7] or "—"
        rows.append(row("Repo map", f"{sha} · {len(repo_map.get('modules', []))} modules"))
        stack = runtime_stack(repo_map)
        if stack:
            rows.append(row("Runtime stack", stack))
    elif MAP_PATH.exists():
        rows.append('<div class="k-meta-warn">repo_map.json unreadable. Re-run <code>git kensho init</code>.</div>')
    image = stack_spec.image_tag if stack_spec else (
        "kensho-sandbox-" + re.sub(r"[^a-z0-9]+", "-", repo_name.lower()).strip("-") + ":latest"
    )
    rows.append(row("Sandbox image", image))
    if not token:
        rows.append('<div class="k-meta-warn">⚠ GITHUB_TOKEN is not set (rate limits apply)</div>')
    st.markdown(f'<div class="k-meta">{"".join(rows)}</div>', unsafe_allow_html=True)

st.markdown(ui.build_css(mode), unsafe_allow_html=True)


# ---------- Agent ----------
def run_agent() -> dict | None:
    """Runs the graph, streaming node progress into the UI. Returns final state or None on failure."""
    actor = get_active_actor(REPO_DIR, github_token=os.environ.get("GITHUB_TOKEN", ""))
    perm = check_run_permission(REPO_DIR, actor, item_type, int(item_number))
    if not perm.allowed:
        st.warning(f"🔒 {perm.reason}")
        return None
    record_run_claim(REPO_DIR, actor, item_type, int(item_number), status="running")

    try:
        with st.status("Running agent loop…", expanded=True) as status:
            st.write(f"Fetching {item_type} #{int(item_number)} from {repo_name}…")
            work_item = fetch_github_item(repo_name, int(item_number), item_type=item_type)
            graph = build_triage_graph(REPO_DIR, stack_spec=stack_spec)
            initial = {
                "repo_name": repo_name,
                "repo_root": str(REPO_DIR),
                "item_type": item_type,
                "item_number": int(item_number),
                "title": work_item.title,
                "body": work_item.body,
                "diff_summary": work_item.diff_summary,
                "repo_map_json": MAP_PATH.read_text(encoding="utf-8"),
                "retry_count": 0,
                "max_retries": max_retries,
            }
            final = dict(initial)
            for update in graph.stream(initial, stream_mode="updates"):
                for node, delta in update.items():
                    final.update(delta or {})
                    label = NODE_LABELS.get(node, node)
                    extra = ""
                    if node == "sandbox":
                        extra = f" (exit code {final.get('exit_code')}, attempt {final.get('retry_count')})"
                    st.write(f"✓ {label}{extra}")
            status.update(label="Agent loop finished", state="complete", expanded=False)
    except Exception as exc:  # noqa: BLE001
        st.error(friendly_error(exc))
        return None

    LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    LAST_RUN_PATH.write_text(json.dumps(final, indent=2, default=str), encoding="utf-8")
    return final


# ---------- Masthead ----------
st.markdown(ui.masthead_html(__version__), unsafe_allow_html=True)

if st.session_state.get("upstream_error") or repo_name.strip().lower() == FALLBACK_REPO.lower():
    st.error(
        f"Could not detect an upstream forked repository. Falling back to `{FALLBACK_REPO}`. "
        "Run `git kensho issue <number>` from inside your initialized repository (`git kensho init`), "
        f"or contact the owner at https://github.com/{FALLBACK_REPO}."
    )

# ---------- Load / run ----------
state = None
is_last_run = False

if run_btn:
    if not MAP_PATH.exists():
        st.error(f"`{MAP_PATH}` not found. Run `git kensho init` inside your target repository first.")
    else:
        state = run_agent()
elif LAST_RUN_PATH.exists():
    try:
        state = json.loads(LAST_RUN_PATH.read_text(encoding="utf-8"))
        is_last_run = True
    except json.JSONDecodeError:
        st.warning("`last_run.json` is corrupted. Run the agent again.")

if not state or "verdict" not in state:
    st.info("Pick an issue or PR in the sidebar and click **Run Triage & Repro**, or run `git kensho issue <number>` in your terminal.")
    st.stop()

# ---------- Results: banner + metrics ----------
verdict = state.get("verdict") or {}
raw_status = str(verdict.get("status", "UNKNOWN")).upper()
exit_code = state.get("exit_code")

if raw_status == "VERIFIED":
    kind, label = "ok", "VERIFIED"
elif raw_status == "NOT_REPRODUCED":
    kind, label = "warn", "NOT REPRODUCED"
elif exit_code == 124:
    kind, label = "err", "TIMEOUT"
elif "SANDBOX" in raw_status:
    kind, label = "err", "SANDBOX ERROR"
elif "ERROR" in raw_status:
    kind, label = "err", "TEST ERROR"
else:
    kind, label = "err", raw_status.replace("_", " ")

if is_last_run:
    st.markdown(
        ui.caption_html("Showing your last saved run. Click Run Triage & Repro for a new one"),
        unsafe_allow_html=True,
    )

banner_title = f"{label} - #{state.get('item_number', '?')}: {state.get('title', '')}"
st.markdown(ui.banner_html(kind, banner_title, excerpt(state.get("body", ""))), unsafe_allow_html=True)

try:
    duration = f"{float(state.get('duration_sec', 0)):.2f}s"
except (TypeError, ValueError):
    duration = "—"

st.markdown(
    ui.metrics_html(
        [
            ("Status", label),
            ("Runtime", str(state.get("target_language") or "—").upper()),
            ("Attempts", str(state.get("retry_count", "—"))),
            ("Sandbox time", duration),
        ]
    ),
    unsafe_allow_html=True,
)

# ---------- Tabs ----------
(
    tab_triage,
    tab_test,
    tab_sandbox,
    tab_report,
    tab_similar,
    tab_profile,
    tab_arch,
    tab_guider,
) = st.tabs(
    ["Triage", "Test", "Sandbox", "Report", "Similar PRs", "Profile", "Architecture", "Guider Search"]
)

with tab_triage:
    lang = str(state.get("target_language") or "—").lower()
    subdir = state.get("target_subdir") or ""
    target_txt = f"{lang} in {subdir}" if subdir else lang
    st.markdown(f'<div class="k-line"><b>Target</b>: {ui.esc(target_txt)}</div>', unsafe_allow_html=True)

    suspects = as_list(state.get("suspect_files"))
    st.markdown('<div class="k-line"><b>Suspected files</b></div>', unsafe_allow_html=True)
    if suspects:
        items = "".join(f"<li>{ui.esc(f)}</li>" for f in suspects)
        st.markdown(f'<ul class="k-list">{items}</ul>', unsafe_allow_html=True)
    else:
        st.markdown('<div class="k-list k-muted">None identified.</div>', unsafe_allow_html=True)

    keywords = as_list(pick(state, "search_keywords", "keywords", "symbols") or pick(verdict, "search_keywords", "keywords"))
    chips = "".join(f'<span class="k-chip">{ui.esc(k)}</span>' for k in keywords) or '<span class="k-muted">—</span>'
    st.markdown(f'<div class="k-line"><b>Search Keywords:</b> {chips}</div>', unsafe_allow_html=True)

    st.markdown('<div class="k-line"><b>Hypothesis</b></div>', unsafe_allow_html=True)
    st.markdown(state.get("hypothesis") or "—")

    st.markdown('<div class="k-line"><b>Issue Flow</b></div>', unsafe_allow_html=True)
    raw_issue_mermaid = state.get("issue_flowchart_mermaid")
    if not raw_issue_mermaid:
        def _clean_lbl(s: str, lim: int = 38) -> str:
            t = re.sub(r"[\[\]\(\)\{\}<>\"`]", " ", str(s or ""))
            t = re.sub(r"\s+", " ", t).strip()
            return (t[: lim - 1] + "…") if len(t) > lim else (t or "Step")

        n1 = _clean_lbl(f"#{state.get('item_number', '?')} {state.get('title', '')}", 34)
        n2 = _clean_lbl(suspects[0] if suspects else (subdir or "target module"), 34)
        n3 = _clean_lbl(state.get("hypothesis") or "Trace bug condition", 38)
        raw_issue_mermaid = (
            "flowchart LR\n"
            f'    A["{n1}"] --> B["{n2}"]\n'
            f'    B --> C["{n3}"]\n'
            '    C --> D["Sandbox Repro & Judge"]'
        )
    render_mermaid_diagram(raw_issue_mermaid, mode=mode, height=270)

    models = pick(state, "models", "models_used", "model_telemetry")
    if models:
        if isinstance(models, dict):
            txt = " · ".join(f"{k}: {v}" for k, v in models.items())
        else:
            txt = ", ".join(as_list(models))
        st.markdown(f'<div class="k-line"><b>Models</b>: <span class="k-muted">{ui.esc(txt)}</span></div>', unsafe_allow_html=True)

with tab_test:
    st.code(
        state.get("test_code", "") or "(no test generated)",
        language=str(state.get("target_language") or "python").lower(),
        line_numbers=True,
    )

with tab_sandbox:
    if state.get("checkout_note"):
        st.markdown(f'<div class="k-line k-muted">{ui.esc(state["checkout_note"])}</div>', unsafe_allow_html=True)
    if exit_code == 0:
        meaning, pill_cls = "clean exit", ""
    elif exit_code == 124:
        meaning, pill_cls = "timed out", "err"
    else:
        meaning, pill_cls = "non-zero exit", ""
    st.markdown(
        f'<div class="k-line"><b>Exit code</b>: <span class="k-pill {pill_cls}">{ui.esc(exit_code)} · {meaning}</span>'
        f' &nbsp; <b>Sandbox time</b>: {ui.esc(duration)} &nbsp; <b>Attempts</b>: {ui.esc(state.get("retry_count", "—"))}</div>',
        unsafe_allow_html=True,
    )
    with st.expander("STDOUT", expanded=True):
        st.code(state.get("stdout", "") or "(empty)", language="text")
    with st.expander("STDERR", expanded=bool(state.get("stderr"))):
        st.code(state.get("stderr", "") or "(empty)", language="text")

with tab_report:
    if verdict.get("root_cause_summary"):
        st.markdown('<div class="k-line"><b>Root cause</b></div>', unsafe_allow_html=True)
        st.markdown(verdict["root_cause_summary"])
    if verdict.get("suggested_fix_direction"):
        st.markdown('<div class="k-line"><b>Suggested fix direction</b></div>', unsafe_allow_html=True)
        st.markdown(verdict["suggested_fix_direction"])

    report = verdict.get("github_markdown_report", "")
    st.markdown('<div class="k-line"><b>GitHub comment</b> <span class="k-muted">(copy icon, top-right of the block)</span></div>', unsafe_allow_html=True)
    col_raw, col_prev = st.columns(2)
    with col_raw:
        st.code(report or "(no report)", language="markdown")
    with col_prev:
        with st.container(border=True):
            st.markdown(report or "_(no report)_")

with tab_similar:
    similar = state.get("similar_prs") or []
    if not similar:
        st.markdown('<div class="k-list k-muted">No similar past bugs in memory yet. Verified and not-reproduced runs are saved automatically and show up here next time.</div>', unsafe_allow_html=True)
    for match in similar:
        pill_cls = "" if match.get("status") == "VERIFIED" else "err"
        with st.container(border=True):
            st.markdown(
                f'<div class="k-line"><b>{ui.esc(match.get("item_id", ""))}</b> · {ui.esc(match.get("title", ""))} '
                f'<span class="k-pill {pill_cls}">{ui.esc(match.get("status", ""))}</span> '
                f'<span class="k-muted">distance {ui.esc(match.get("distance", ""))}</span></div>',
                unsafe_allow_html=True,
            )
            st.markdown(f"**Root cause:** {match.get('root_cause', '') or '—'}")
            if match.get("test_snippet"):
                with st.expander("Test snippet"):
                    st.code(match["test_snippet"], language=str(state.get("target_language") or "python").lower())

with tab_profile:
    profile_path = REPO_DIR / ".kensho" / "profile.json"
    profile = None
    if profile_path.exists():
        try:
            profile = ContributorProfile.model_validate_json(profile_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            st.warning("`.kensho/profile.json` could not be read. Run `git kensho onboard` again.")
    if profile is None:
        st.markdown('<div class="k-list k-muted">No contributor profile yet. Run <code>git kensho onboard</code> in your terminal.</div>', unsafe_allow_html=True)
    else:
        def chips_html(values: list[str]) -> str:
            return "".join(f'<span class="k-chip">{ui.esc(v)}</span>' for v in values) or '<span class="k-muted">—</span>'

        st.markdown(f'<div class="k-line"><b>@{ui.esc(profile.github_username)}</b> · {ui.esc(profile.experience_level)}</div>', unsafe_allow_html=True)
        st.markdown(profile.summary_bio or "—")
        st.markdown(f'<div class="k-line"><b>Languages:</b> {chips_html(profile.preferred_languages)}</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="k-line"><b>Focus areas:</b> {chips_html(profile.focus_areas)}</div>', unsafe_allow_html=True)
        st.markdown(f'<div class="k-line"><b>Focus modules</b> <span class="k-muted">(learned from your runs and merged PRs)</span>: {chips_html(profile.focus_modules)}</div>', unsafe_allow_html=True)
        for title, notes in (("Coding style", profile.coding_style), ("Review preferences", profile.review_preferences)):
            st.markdown(f'<div class="k-line"><b>{title}</b></div>', unsafe_allow_html=True)
            if notes:
                st.markdown(f'<ul class="k-list">{"".join(f"<li>{ui.esc(n)}</li>" for n in notes)}</ul>', unsafe_allow_html=True)
            else:
                st.markdown('<div class="k-list k-muted">Nothing learned yet. Run <code>git kensho profile --sync</code> after you merge a PR.</div>', unsafe_allow_html=True)
        if profile.updated_at:
            st.markdown(f'<div class="k-line k-muted">Last updated {ui.esc(profile.updated_at)} · last merged PR synced: #{ui.esc(profile.last_synced_pr or "—")}</div>', unsafe_allow_html=True)

# ---------- Architecture (RGB explorer + whole-repo summary) ----------
with tab_arch:
    st.markdown('<div class="k-line"><b>RGB Layer Legend</b></div>', unsafe_allow_html=True)
    legend_html = "".join(
        f'<span class="k-chip" style="border-color:{meta["rgb"]}; background:{meta["bg_rgba"]};">'
        f'{ui.esc(meta["label"])}</span>'
        for meta in RGB_LAYERS.values()
    )
    st.markdown(f"<div>{legend_html}</div>", unsafe_allow_html=True)

    repo_tree = build_repo_tree(REPO_DIR, repo_map=repo_map)
    clicked_file = render_interactive_arch_canvas(
        repo_tree,
        selected_file=st.session_state.get("arch_selected_file"),
        mode=mode,
        height=500,
    )
    if clicked_file:
        st.session_state["arch_selected_file"] = clicked_file

    chosen_file = st.session_state.get("arch_selected_file")
    if chosen_file:
        info = get_file_summary_and_keywords(REPO_DIR, chosen_file, use_llm=True)
        f_meta = RGB_LAYERS.get(info.layer, RGB_LAYERS["core"])
        fill_col = f_meta["dark_fill"] if mode == "dark" else f_meta["light_fill"]
        txt_col = f_meta["dark_text"] if mode == "dark" else f_meta["light_text"]

        st.markdown('<div class="k-line"><b>File Summary &amp; Keywords</b></div>', unsafe_allow_html=True)
        st.markdown(
            f'<div class="k-banner" style="border-color:{f_meta["rgb"]}; background:{fill_col}; color:{txt_col};">'
            f'<div class="k-banner-title"><b>{ui.esc(info.path)}</b> · {ui.esc(f_meta["label"])}</div>'
            f'<div class="k-banner-body">{ui.esc(info.summary)}</div>'
            f"</div>",
            unsafe_allow_html=True,
        )
        kw_chips = "".join(f'<span class="k-chip">{ui.esc(k)}</span>' for k in info.keywords) or '<span class="k-muted">—</span>'
        st.markdown(f'<div class="k-line"><b>Keywords:</b> {kw_chips}</div>', unsafe_allow_html=True)

        follow_ups = build_sample_file_questions(info)
        st.markdown('<div class="k-line"><b>Follow-Up Questions</b></div>', unsafe_allow_html=True)
        for q_idx, q_text in enumerate(follow_ups):
            if st.button(f"💬 {q_text}", key=f"followup_q_{q_idx}_{info.path}", use_container_width=True):
                st.session_state["guider_prefill"] = q_text
                reply = ask_guider(
                    REPO_DIR,
                    q_text,
                    repo_map=repo_map,
                    selected_file=info.path,
                    use_llm=True,
                )
                st.session_state["last_guider_reply"] = reply.to_dict()
                st.session_state["last_guider_question"] = q_text

        active_q = st.session_state.get("last_guider_question")
        active_ans = st.session_state.get("last_guider_reply")
        if active_ans and active_q in follow_ups:
            st.markdown('<div class="k-line"><b>Dora Response</b></div>', unsafe_allow_html=True)
            st.markdown(active_ans["simple_explanation"])
            if active_ans.get("guiding_question"):
                st.markdown(
                    ui.banner_html("warn", "Guiding Question", active_ans["guiding_question"]),
                    unsafe_allow_html=True,
                )

    repo_summary = build_repo_summary(repo_tree, repo_map=repo_map)
    st.markdown('<div class="k-line"><b>Whole-Repository Summary</b></div>', unsafe_allow_html=True)
    st.markdown(repo_summary["narrative"])

# ---------- Guider Search ----------
with tab_guider:
    st.markdown(
        '<div class="k-line"><b>Dora (Repo Guider)</b> '
        '<span class="k-muted">(plain explanations, file pointers &amp; hints — no direct code solutions)</span></div>',
        unsafe_allow_html=True,
    )
    guider_q = st.text_input(
        "Ask about a folder, workflow, or keyword in this repo",
        placeholder="e.g., What does WorkspaceKind mean, or how does backend validation connect to handlers?",
        key="guider_query_input",
    )

    if st.button("Ask Dora", type="primary", key="run_guider_btn") and guider_q.strip():
        with st.spinner("Thinking through the codebase structure…"):
            reply = ask_guider(
                REPO_DIR,
                guider_q,
                repo_map=repo_map,
                selected_file=st.session_state.get("arch_selected_file"),
                use_llm=True,
            )
            st.session_state["last_guider_reply"] = reply.to_dict()
            st.session_state["last_guider_question"] = guider_q

    last_reply = st.session_state.get("last_guider_reply")
    if last_reply:
        st.markdown('<div class="k-line"><b>Simple Explanation</b></div>', unsafe_allow_html=True)
        st.markdown(last_reply["simple_explanation"])

        ptrs = last_reply.get("where_to_look") or []
        if ptrs:
            ptr_items = "".join(f"<li><code>{ui.esc(p)}</code></li>" for p in ptrs)
            st.markdown('<div class="k-line"><b>Where to Look Next</b></div>', unsafe_allow_html=True)
            st.markdown(f'<ul class="k-list">{ptr_items}</ul>', unsafe_allow_html=True)

        if last_reply.get("guiding_question"):
            st.markdown(
                ui.banner_html("warn", "Guiding Question", last_reply["guiding_question"]),
                unsafe_allow_html=True,
            )