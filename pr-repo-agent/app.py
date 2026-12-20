import json
import os
import re
import time
import subprocess
import urllib.request
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components

import ui_theme as ui
from core import __version__
from core.docker_check import docker_status
from core.errors import friendly_error
from core.failure import explain_failure
from core.github_client import fetch_github_item
from core.graph import build_triage_graph
from core.schemas import ContributorProfile
from core.stack_detector import StackSpec
from core.arch_graph import (
    RGB_LAYERS,
    build_repo_mermaid,
    build_repo_summary,
    build_repo_tree,
    get_file_summary_and_keywords,
)
from core.auth_guard import (
    check_run_permission,
    get_active_actor,
    record_run_claim,
)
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
TARGET_CWD = Path(os.environ.get("KENSHO_TARGET_DIR") or Path.cwd())   # repo the user is working in (set by `kensho ui`)
WORKSPACE_DIR = ROOT / "workspace"
FALLBACK_REPO = "Snehadas2005/Kensho"
PENDING_RUN_PATH = WORKSPACE_DIR / "pending_run.json"

NODE_LABELS = {
    "control": "Control run (confirming the result)",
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
    html_doc = html_doc.strip()
    if hasattr(st, "iframe"):  # newer Streamlit: components.html is deprecated
        st.iframe(html_doc, height=height)
    else:
        components.html(html_doc, height=height, scrolling=False)


@st.cache_data(show_spinner=False, ttl=600, max_entries=8)
def _cached_repo_tree(repo_dir: str, map_json: str):
    """The tree walk touches the whole repo; do it once per (repo, map), not on every click (F3)."""
    return build_repo_tree(Path(repo_dir), repo_map=json.loads(map_json) if map_json else None)


# ---------- Architecture canvas (Mermaid tree, click-to-inspect) ----------
_ARCH_COMPONENT_DIR = Path(__file__).resolve().parent / "components" / "arch_canvas"
_ARCH_CANVAS = (
    components.declare_component("kensho_arch_canvas", path=str(_ARCH_COMPONENT_DIR))
    if (_ARCH_COMPONENT_DIR / "index.html").is_file()
    else None
)
# Folders get warmer and deeper as they nest: amber -> orange -> burnt orange -> rust.
_FOLDER_BASES = ["#F59E0B", "#F97316", "#EA580C", "#C2410C"]
# Used only when a layer's own colour in RGB_LAYERS can't be parsed.
_LAYER_FALLBACKS = ["#3B82F6", "#EF4444", "#22C55E", "#8B5CF6", "#06B6D4", "#EC4899"]


def _hex(color, fallback: str) -> str:
    """Normalise '#abc', '#aabbcc', 'rgb(1,2,3)' or (1, 2, 3) to '#RRGGBB'."""
    s = str(color or "").strip()
    m = re.fullmatch(r"#([0-9a-fA-F]{6})", s)
    if m:
        return "#" + m.group(1).upper()
    m = re.fullmatch(r"#([0-9a-fA-F]{3})", s)
    if m:
        return "#" + "".join(ch * 2 for ch in m.group(1)).upper()
    nums = re.findall(r"\d+(?:\.\d+)?", s)
    if len(nums) >= 3 and (s.lower().startswith("rgb") or "," in s):
        r, g, b = (max(0, min(255, int(float(n)))) for n in nums[:3])
        return f"#{r:02X}{g:02X}{b:02X}"
    return fallback


def _mix(a: str, b: str, t: float) -> str:
    """Blend colour a toward colour b by t (0..1)."""
    ca = [int(a[i : i + 2], 16) for i in (1, 3, 5)]
    cb = [int(b[i : i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x * (1 - t) + y * t):02X}" for x, y in zip(ca, cb))


def _arch_colors(mode: str) -> dict:
    dark = mode == "dark"
    return {
        "edge": "#94A3B8" if dark else "#64748B",
        "text": "#E5E7EB" if dark else "#1F2937",
        "root_fill": "#334155" if dark else "#1E293B",
        "root_stroke": "#64748B" if dark else "#0F172A",
        "tint_to": "#14161B" if dark else "#FFFFFF",
        "tint": 0.72 if dark else 0.84,
    }


def _layer_bases() -> dict[str, str]:
    """Stroke colour per RGB layer key, taken from RGB_LAYERS."""
    return {
        key: _hex((meta or {}).get("rgb"), _LAYER_FALLBACKS[i % len(_LAYER_FALLBACKS)])
        for i, (key, meta) in enumerate(RGB_LAYERS.items())
    }


def _build_arch_flow(
    repo_tree: dict,
    focus_node: dict | None,
    *,
    mode: str,
    files_per_folder: int = 8,
    max_nodes: int = 150,
) -> tuple[str, dict, dict]:
    """Repo tree -> (mermaid code, {node_id: file_path}, stats). Top-down, like a file-tree poster."""
    c = _arch_colors(mode)
    bases = _layer_bases()
    layer_cls = {key: f"lyr{i}" for i, key in enumerate(RGB_LAYERS)}
    default_cls = layer_cls.get("core") or next(iter(layer_cls.values()), "lyr0")
    max_depth = 6 if focus_node else 3

    lines = ["flowchart TB"]
    members: dict[str, list[str]] = {}
    node_map: dict[str, str] = {}
    stats = {"folders": 0, "files": 0, "hidden": 0}
    counter = {"n": 0}

    def new_id(prefix: str) -> str:
        counter["n"] += 1
        return f"{prefix}{counter['n']}"

    def tag(node_id: str, cls: str) -> None:
        members.setdefault(cls, []).append(node_id)

    def add_more(parent: str, text: str) -> None:
        mid = new_id("M")
        lines.append(f'    {mid}["{_safe_mermaid_label(text, 30)}"]')
        lines.append(f"    {parent} --> {mid}")
        tag(mid, "more")

    def add_files(node: dict, parent: str) -> None:
        files = list(node.get("files") or [])
        for f in files[:files_per_folder]:
            if counter["n"] >= max_nodes:
                stats["hidden"] += 1
                continue
            path = f.get("path") or f.get("name")
            if not path:
                continue
            fid = new_id("F")
            lines.append(f'    {fid}["📄 {_safe_mermaid_label(f.get("name") or path, 26)}"]')
            lines.append(f"    {parent} --> {fid}")
            tag(fid, layer_cls.get(f.get("layer", "core"), default_cls))
            node_map[fid] = path
            stats["files"] += 1
        rest = len(files) - files_per_folder
        if rest > 0:
            stats["hidden"] += rest
            if counter["n"] < max_nodes:
                add_more(parent, f"+ {rest} more files")

    def add_folders(node: dict, parent: str, depth: int) -> None:
        subs = list(node.get("subfolders") or [])
        if subs and depth >= max_depth:
            stats["hidden"] += len(subs)
            add_more(parent, f"+ {len(subs)} folders")
            return
        for sub in subs:
            if counter["n"] >= max_nodes:
                stats["hidden"] += 1
                continue
            did = new_id("D")
            lines.append(f'    {did}["📁 {_safe_mermaid_label(sub.get("name") or sub.get("path"), 26)}"]')
            lines.append(f"    {parent} --> {did}")
            tag(did, f"dir{min(depth, len(_FOLDER_BASES) - 1)}")
            stats["folders"] += 1
            walk(sub, did, depth + 1, files_first=True)

    def walk(node: dict, parent: str, depth: int, files_first: bool) -> None:
        if files_first:
            add_files(node, parent)
            add_folders(node, parent, depth)
        else:
            add_folders(node, parent, depth)
            add_files(node, parent)

    source = focus_node or repo_tree
    root_label = (focus_node.get("path") if focus_node else None) or "Repository Root"
    lines.append(f'    R0(["📁 {_safe_mermaid_label(root_label, 30)}"])')
    tag("R0", "root")
    walk(source, "R0", 0, files_first=False)  # root: folders first, loose files last

    # --- colour grading ---
    tint = lambda base: _mix(base, c["tint_to"], c["tint"])  # noqa: E731
    lines.append(f"    classDef root fill:{c['root_fill']},stroke:{c['root_stroke']},color:#FFFFFF,stroke-width:2.5px")
    for i, base in enumerate(_FOLDER_BASES):
        lines.append(f"    classDef dir{i} fill:{tint(base)},stroke:{base},color:{c['text']},stroke-width:2.5px")
    for key, cls in layer_cls.items():
        base = bases[key]
        lines.append(f"    classDef {cls} fill:{tint(base)},stroke:{base},color:{c['text']},stroke-width:1.8px")
    lines.append(f"    classDef more fill:transparent,stroke:{c['edge']},color:{c['edge']},stroke-dasharray:4 3")
    for cls, ids in members.items():
        lines.append(f"    class {','.join(ids)} {cls}")
    return "\n".join(lines), node_map, stats


def _build_arch_graph(
    repo_tree: dict,
    focus_node: dict | None,
    *,
    files_per_folder: int = 8,
    max_nodes: int = 800,
    max_depth: int = 3,
) -> tuple[dict, dict]:
    """Repo tree -> ({"nodes": [...]}, stats) for the pipeline-style canvas.
    Each node: id, parent, kind (root|folder|file|more), label, path, sub, color, tint, badge."""
    bases = _layer_bases()
    nodes: list[dict] = []
    stats = {"folders": 0, "files": 0, "hidden": 0}

    def add(**kw) -> str:
        nid = f"n{len(nodes)}"
        nodes.append({"id": nid, **kw})
        return nid

    def walk(node: dict, parent: str, depth: int, max_depth: int) -> None:
        files = list(node.get("files") or [])
        for f in files[:files_per_folder]:
            if len(nodes) >= max_nodes:
                stats["hidden"] += 1
                continue
            path = f.get("path") or f.get("name")
            if not path:
                continue
            key = f.get("layer", "core")
            meta = RGB_LAYERS.get(key, RGB_LAYERS["core"])
            base = bases.get(key, "#94A3B8")
            add(parent=parent, kind="file", label=f.get("name") or path, path=path, sub=meta["label"].split(" (")[0],
                color=base, tint=_mix(base, "#FFFFFF", 0.86), badge=meta.get("channel", "")[:3])
            stats["files"] += 1
        rest = len(files) - files_per_folder
        if rest > 0:
            stats["hidden"] += rest
            if len(nodes) < max_nodes:
                add(parent=parent, kind="more", label=f"+ {rest} more files", path="")
        subs = list(node.get("subfolders") or [])
        if subs and depth >= max_depth:
            stats["hidden"] += len(subs)
            add(parent=parent, kind="more", label=f"+ {len(subs)} folders", path="")
            return
        for sub in subs:
            if len(nodes) >= max_nodes:
                stats["hidden"] += 1
                continue
            total = sub.get("file_total", len(sub.get("files") or []))
            did = add(parent=parent, kind="folder", label=sub.get("name") or sub.get("path"), path=sub.get("path", ""),
                      sub=f"{total} files")
            stats["folders"] += 1
            walk(sub, did, depth + 1, max_depth)

    source = focus_node or repo_tree
    root_label = (focus_node.get("path") if focus_node else None) or "Repository Root"
    root = add(parent=None, kind="root", label=root_label, path="", sub="repository")
    walk(source, root, 0, max_depth)
    return {"nodes": nodes}, stats



def _flatten_files(node: dict) -> list[str]:
    out = [f.get("path") for f in node.get("files") or [] if f.get("path")]
    for sub in node.get("subfolders") or []:
        out.extend(_flatten_files(sub))
    return out


def arch_canvas_view(graph: dict, *, mode: str, selected: str | None, height: int, fallback_code: str = ""):
    """Interactive pipeline-style canvas (returns the clicked file) or a static fallback if the component is missing."""
    if _ARCH_CANVAS is None:
        st.warning(f"`{_ARCH_COMPONENT_DIR / 'index.html'}` not found, so this is the old static diagram. You are running an incomplete copy of Kensho: reinstall with `pip install -e .` from the cloned repo (see README).")
        if fallback_code:
            render_mermaid_diagram(fallback_code, mode=mode, height=height)
        return None
    return _ARCH_CANVAS(
        graph=graph,
        mode=mode,
        selected=selected or "",
        height=height,
        key="arch_canvas",
        default=None,
    )


# ---------- File details + Dora (Repo Guider) helpers ----------
def _cached_file_info(path: str):
    cache = st.session_state.setdefault("_file_info_cache", {})
    ck = f"{REPO_DIR}::{path}"
    if ck not in cache:
        cache[ck] = get_file_summary_and_keywords(REPO_DIR, path, use_llm=True)
    return cache[ck]


def build_followup_questions(info) -> list[str]:
    """Follow-ups that always name the selected file, phrased so Dora answers with hints."""
    name = getattr(info, "name", None) or Path(info.path).name
    kws = [k for k in (getattr(info, "keywords", None) or []) if k][:2]
    qs = [
        f"In plain words, what job does {name} do in this repo?",
        f"Which files should I read first to see how {name} fits in?",
    ]
    qs += [f"What does '{kw}' mean inside {name}, and where should I look for it?" for kw in kws]
    qs.append(f"If something breaks in {name}, where would I start investigating?")
    return qs[:5]


def _hints_only(text: str) -> str:
    """Dora gives hints and pointers, never code. Strip any fenced code that slips through."""
    note = "_(Dora keeps code out of her hints. Open the file and trace it yourself.)_"
    t = re.sub(r"```.*?```", note, text or "", flags=re.S)
    return re.sub(r"```.*$", note, t, flags=re.S)


def _ask_dora(question: str, file_path: str | None) -> None:
    with st.spinner("Dora is looking through the repo…"):
        reply = ask_guider(
            REPO_DIR,
            question,
            repo_map=repo_map,
            selected_file=file_path,
            use_llm=True,
        )
    st.session_state["last_guider_reply"] = reply.to_dict()
    st.session_state["last_guider_question"] = question
    st.session_state["last_guider_file"] = file_path


def _render_dora_reply(data: dict) -> None:
    st.markdown(_hints_only(data.get("simple_explanation", "")))
    ptrs = data.get("where_to_look") or []
    if ptrs:
        items = "".join(f"<li><code>{ui.esc(p)}</code></li>" for p in ptrs)
        st.markdown('<div class="k-line"><b>Where to look next</b></div>', unsafe_allow_html=True)
        st.markdown(f'<ul class="k-list">{items}</ul>', unsafe_allow_html=True)
    if data.get("guiding_question"):
        st.markdown(
            ui.banner_html("warn", "Guiding Question", _hints_only(data["guiding_question"])),
            unsafe_allow_html=True,
        )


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
    cwd_ctx = detect_repo_context(str(TARGET_CWD))
    detected_upstream = cwd_ctx.get("upstream") or ""
    if detected_upstream and detected_upstream.lower() != FALLBACK_REPO.lower():
        st.session_state["repo_name"] = detected_upstream
        st.session_state["repo_dir"] = str(TARGET_CWD)
        st.session_state["map_path"] = str(TARGET_CWD / ".kensho" / "repo_map.json")
        st.session_state["stack_path"] = str(TARGET_CWD / ".kensho" / "stack_spec.json")
        st.session_state["last_run_path"] = str(TARGET_CWD / ".kensho" / "last_run.json")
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
    docker_ok, docker_msg = docker_status()
    rows.append(row("Docker", "running" if docker_ok else "NOT running"))
    if not docker_ok:
        rows.append(f'<div class="k-meta-warn">⚠ {ui.esc(docker_msg)}</div>')
    if not token:
        rows.append('<div class="k-meta-warn">⚠ GITHUB_TOKEN is not set (rate limits apply)</div>')
    st.markdown(f'<div class="k-meta">{"".join(rows)}</div>', unsafe_allow_html=True)

st.markdown(ui.build_css(mode), unsafe_allow_html=True)


# ---------- Agent ----------
def run_agent() -> dict | None:
    """Runs the graph, streaming node progress into the UI. Returns final state or None on failure."""
    ok, why = docker_status()
    if not ok:   # ask for Docker BEFORE spending any LLM calls
        st.error(why)
        return None
    run_started = time.perf_counter()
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
                "base_sha": getattr(work_item, "base_sha", ""),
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
                    if node == "control" and (final.get("control") or {}).get("ran"):
                        extra = " (re-ran the test to confirm)"
                    st.write(f"✓ {label}{extra}")
            status.update(label="Agent loop finished", state="complete", expanded=False)
    except Exception as exc:  # noqa: BLE001
        st.error(friendly_error(exc))
        return None

    final["total_sec"] = round(time.perf_counter() - run_started, 1)
    LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
    LAST_RUN_PATH.write_text(json.dumps(final, indent=2, default=str), encoding="utf-8")
    return final


# ---------- Masthead ----------
st.markdown(ui.masthead_html(__version__), unsafe_allow_html=True)

if st.session_state.get("upstream_error") or repo_name.strip().lower() == FALLBACK_REPO.lower():
    st.markdown(
        ui.banner_html(
            "ok",
            "No upstream repository detected",
            f"Using `{FALLBACK_REPO}`. Run `git kensho issue <number>` from inside your initialized repository "
            f"(`git kensho init`), or contact the owner at https://github.com/{FALLBACK_REPO}.",
        ),
        unsafe_allow_html=True,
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
            ("Runtime", (f"{state['unsupported']} (not runnable)" if state.get("unsupported") else str(state.get("target_language") or "—").upper())),
            ("Attempts", str(state.get("retry_count", "—"))),
            ("Sandbox time", duration),
            ("Total time", f"{float(state.get('total_sec')):.0f}s" if state.get("total_sec") else "—"),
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
    ["Triage", "Test", "Sandbox", "Report", "Similar PRs", "Profile", "Architecture", "Dora · Repo Guider"]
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
    issue_mermaid = state.get("issue_flowchart_mermaid")
    if not issue_mermaid:
        item_lbl = _safe_mermaid_label(f"Issue {state.get('item_number', '?')} {state.get('title', '')}", 36)
        target_lbl = _safe_mermaid_label(suspects[0] if suspects else (subdir or "target module"), 36)
        hyp_lbl = _safe_mermaid_label(state.get("hypothesis") or "Trace bug condition", 40)
        issue_mermaid = (
            "flowchart LR\n"
            f'    N1["{item_lbl}"] --> N2["{target_lbl}"]\n'
            f'    N2 --> N3["{hyp_lbl}"]\n'
            '    N3 --> N4["Sandbox Repro and Judge"]'
        )
    render_mermaid_diagram(issue_mermaid, mode=mode, height=260)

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
    why = explain_failure(state)
    if why:
        used = max(int(state.get("retry_count") or 1) - 1, 0)
        cap = state.get("max_retries", "?")
        if not why["retryable"]:
            retries_note = f"Retries used: {used} of {cap}. Rewriting the test cannot fix this, so Kensho did not spend retries on it."
        elif str(used) == str(cap):
            retries_note = f"Retries used: {used} of {cap} (all of them). Raise the slider (max 3) to give it more attempts."
        else:
            retries_note = f"Retries used: {used} of {cap}."
        st.markdown(
            ui.banner_html("err", (f"Not attempted: {why['title']}" if why["kind"] == "unsupported" else f"Why it failed: {why['title']}"), f"{why['why']}  What to do: {why['fix']}  {retries_note}"),
            unsafe_allow_html=True,
        )
    for warn in state.get("sandbox_warnings") or []:
        st.markdown(ui.banner_html("warn", "Sandbox warning", warn), unsafe_allow_html=True)
    ctrl_text = (state.get("verdict") or {}).get("control_summary")
    if ctrl_text:
        st.markdown(ui.banner_html("warn" if state.get("unsupported") or (state.get("control") or {}).get("ok") is False else "ok", "Control run", ctrl_text), unsafe_allow_html=True)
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

# ---------- Architecture (tree canvas + file details + Dora follow-ups) ----------
with tab_arch:
    # Legend: folders (graded orange) + one chip per RGB layer
    legend_html = (
        '<span class="k-chip" style="border-color:#3B82F6; background:rgba(59,130,246,.16);">📁 Folder</span>'
        + "".join(
            f'<span class="k-chip" style="border-color:{meta["rgb"]}; background:{meta["bg_rgba"]};">'
            f'📄 {ui.esc(meta["label"])}</span>'
            for meta in RGB_LAYERS.values()
        )
    )
    st.markdown('<div class="k-line"><b>Legend</b></div>', unsafe_allow_html=True)
    st.markdown(f"<div>{legend_html}</div>", unsafe_allow_html=True)

    repo_tree = _cached_repo_tree(str(REPO_DIR), json.dumps(repo_map, sort_keys=True, default=str) if repo_map else "")
    top_folders = repo_tree.get("subfolders") or []

    c_focus, c_files, c_depth = st.columns([2, 1.4, 1.2])
    with c_focus:
        selected_folder = st.selectbox(
            "Focus folder",
            ["(All top-level folders)"] + [f["path"] for f in top_folders],
            key="arch_focus_folder",
        )
    with c_files:
        files_per_folder = st.slider("Files shown per folder", 3, 30, 8, key="arch_files_per_folder")
    with c_depth:
        folder_depth = st.slider("Folder depth", 1, 6, 6 if selected_folder != "(All top-level folders)" else 3, key="arch_depth")

    focus_arg = None if selected_folder == "(All top-level folders)" else selected_folder
    focus_node = next((f for f in top_folders if f["path"] == focus_arg), None)

    arch_graph, flow_stats = _build_arch_graph(repo_tree, focus_node, files_per_folder=files_per_folder, max_depth=folder_depth)
    flow_code = ""
    if _ARCH_CANVAS is None:  # mermaid is only needed for the static fallback
        flow_code, _, _ = _build_arch_flow(repo_tree, focus_node, mode=mode, files_per_folder=files_per_folder)
    st.markdown(
        f'<div class="k-line k-muted">{flow_stats["folders"]} folders · {flow_stats["files"]} files shown'
        + (f' · {flow_stats["hidden"]} hidden (raise "Files shown per folder" or focus a folder)' if flow_stats["hidden"] else "")
        + "</div>",
        unsafe_allow_html=True,
    )

    click = arch_canvas_view(
        arch_graph,
        mode=mode,
        selected=st.session_state.get("arch_selected_file"),
        height=min(900, max(520, 300 + 22 * len(arch_graph["nodes"]))),
        fallback_code=flow_code,
    )
    if isinstance(click, dict) and click.get("path") and click.get("ts") != st.session_state.get("_arch_click_ts"):
        st.session_state["_arch_click_ts"] = click["ts"]
        st.session_state["arch_selected_file"] = click["path"]

    with st.expander("Browse files as a list"):
        all_files = _flatten_files(focus_node or repo_tree)
        picked = st.selectbox("File", ["—"] + all_files, key="arch_file_picker")
        if picked != "—" and picked != st.session_state.get("_arch_picker_prev"):
            st.session_state["_arch_picker_prev"] = picked
            st.session_state["arch_selected_file"] = picked

    # ----- Details live OUTSIDE the canvas -----
    st.markdown("---")
    chosen_file = st.session_state.get("arch_selected_file")
    if not chosen_file:
        st.info("Click any file on the canvas to see its summary, keywords, and follow-up questions for Dora.")
    else:
        info = _cached_file_info(chosen_file)
        f_meta = RGB_LAYERS.get(info.layer, RGB_LAYERS["core"])
        col_info, col_dora = st.columns([1, 1])

        with col_info:
            st.markdown('<div class="k-line"><b>File Summary &amp; Keywords</b></div>', unsafe_allow_html=True)
            st.markdown(
                f'<div class="k-banner" style="border-color:{f_meta["rgb"]}; background:{f_meta["bg_rgba"]}; color:var(--text);">'
                f'<div class="k-banner-title"><b>{ui.esc(info.path)}</b> · {ui.esc(f_meta["label"])}</div>'
                f'<div class="k-banner-body">{ui.esc(info.summary)}</div>'
                f"</div>",
                unsafe_allow_html=True,
            )
            kw_chips = "".join(f'<span class="k-chip">{ui.esc(k)}</span>' for k in info.keywords) or '<span class="k-muted">—</span>'
            st.markdown(f'<div class="k-line"><b>Keywords:</b> {kw_chips}</div>', unsafe_allow_html=True)

        with col_dora:
            st.markdown(
                '<div class="k-line"><b>Ask Dora about this file</b> '
                '<span class="k-muted">(Repo Guider · hints and pointers, no code answers)</span></div>',
                unsafe_allow_html=True,
            )
            for idx, q_text in enumerate(build_followup_questions(info)):
                if st.button(f"💡 {q_text}", key=f"followup_{idx}_{info.path}", use_container_width=True):
                    st.session_state["guider_query_input"] = q_text  # also prefill the Dora tab
                    _ask_dora(q_text, info.path)

            if st.session_state.get("last_guider_reply") and st.session_state.get("last_guider_file") == info.path:
                st.markdown(
                    f'<div class="k-line"><b>Dora says</b> <span class="k-muted">— {ui.esc(st.session_state.get("last_guider_question", ""))}</span></div>',
                    unsafe_allow_html=True,
                )
                _render_dora_reply(st.session_state["last_guider_reply"])

    repo_summary = build_repo_summary(repo_tree, repo_map=repo_map)
    st.markdown('<div class="k-line"><b>Whole-Repository Summary</b></div>', unsafe_allow_html=True)
    st.markdown(repo_summary["narrative"])

# ---------- Dora (Repo Guider) ----------
with tab_guider:
    st.markdown(
        '<div class="k-line"><b>Dora · Agentic Repository Guider</b> '
        '<span class="k-muted">(plain explanations, file pointers &amp; hints — never direct code solutions)</span></div>',
        unsafe_allow_html=True,
    )
    ctx_file = st.session_state.get("arch_selected_file")
    if ctx_file:
        st.markdown(f'<div class="k-line k-muted">Context file: <code>{ui.esc(ctx_file)}</code> (from the Architecture tab)</div>', unsafe_allow_html=True)

    guider_q = st.text_input(
        "Ask about a folder, workflow, or keyword in this repo",
        placeholder="e.g., What does WorkspaceKind mean, or how does backend validation connect to handlers?",
        key="guider_query_input",
    )
    if st.button("Ask Dora", type="primary", key="run_guider_btn") and guider_q.strip():
        _ask_dora(guider_q, ctx_file)

    last_reply = st.session_state.get("last_guider_reply")
    if last_reply:
        st.markdown('<div class="k-line"><b>Simple Explanation</b></div>', unsafe_allow_html=True)
        _render_dora_reply(last_reply)