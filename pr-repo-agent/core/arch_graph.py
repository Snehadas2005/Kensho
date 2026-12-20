from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

IGNORE_DIRS = {
    ".git",
    ".github",
    ".kensho",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "dist",
    "build",
    "vendor",
    ".next",
    ".idea",
    ".vscode",
}

TEXT_EXTENSIONS = {
    ".py",
    ".go",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".java",
    ".rs",
    ".md",
    ".yaml",
    ".yml",
    ".json",
    ".toml",
    ".sql",
    ".sh",
    ".dockerfile",
}

RGB_LAYERS: dict[str, dict[str, str]] = {
    "core": {
        "key": "core",
        "label": "Core / Engine (R)",
        "channel": "R",
        "rgb": "rgb(220, 38, 38)",              # red
        "bg_rgba": "rgba(220, 38, 38, 0.14)",
        "light_fill": "#FEF2F2",
        "light_text": "#991B1B",
        "dark_fill": "#3B151A",
        "dark_text": "#FFE4E6",
    },
    "interface": {
        "key": "interface",
        "label": "API / UI / CLI / SDK (G)",
        "channel": "G",
        "rgb": "rgb(22, 163, 74)",              # green
        "bg_rgba": "rgba(22, 163, 74, 0.14)",
        "light_fill": "#F0FDF4",
        "light_text": "#166534",
        "dark_fill": "#113324",
        "dark_text": "#DCFCE7",
    },
    "data": {
        "key": "data",
        "label": "Data / Schemas / Config (B)",
        "channel": "B",
        "rgb": "rgb(37, 99, 235)",              # blue
        "bg_rgba": "rgba(37, 99, 235, 0.14)",
        "light_fill": "#EFF6FF",
        "light_text": "#1E40AF",
        "dark_fill": "#122645",
        "dark_text": "#DBEAFE",
    },
    "support": {
        "key": "support",
        "label": "Tests / Docs / Tooling (RGB)",
        "channel": "RGB",
        "rgb": "rgb(147, 51, 234)",             # purple
        "bg_rgba": "rgba(147, 51, 234, 0.14)",
        "light_fill": "#FAF5FF",
        "light_text": "#6B21A8",
        "dark_fill": "#27163B",
        "dark_text": "#F3E8FF",
    },
}


def build_sample_file_questions(info: FileInspection) -> list[str]:
    """Generates 3 conceptual follow-up questions for a selected file."""
    kw_list = [k for k in (info.keywords or []) if k]
    primary_kw = kw_list[0] if kw_list else "its main responsibility"
    secondary_kw = kw_list[1] if len(kw_list) > 1 else "connected modules"
    return [
        f"What role does {info.name} play in this repository?",
        f"How does {primary_kw} in {info.name} work conceptually?",
        f"How do {primary_kw} and {secondary_kw} interact here?",
    ]


@dataclass
class FileInspection:
    path: str
    name: str
    layer: str
    summary: str
    keywords: list[str] = field(default_factory=list)
    line_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "layer": self.layer,
            "summary": self.summary,
            "keywords": self.keywords,
            "line_count": self.line_count,
        }


def classify_rgb_layer(rel_path: str) -> str:
    """Assigns a semantic RGB layer key ('core', 'interface', 'data', or 'support')."""
    p = (rel_path or "").lower().replace("\\", "/")
    parts = [seg for seg in p.split("/") if seg]
    fname = parts[-1] if parts else ""

    if any(tok in parts for tok in ("test", "tests", "__tests__", "docs", "doc", "examples", "scripts", "hack")):
        return "support"
    if fname.startswith("test_") or fname.endswith(("_test.go", ".test.js", ".test.ts", ".test.tsx", ".spec.ts", "readme.md")):
        return "support"

    if any(tok in parts for tok in ("schema", "schemas", "models", "model", "config", "configs", "migrations", "db", "data", "contracts")):
        return "data"
    if fname.endswith((".json", ".yaml", ".yml", ".toml", ".sql", ".schema.json")) or "schema" in fname or "config" in fname:
        return "data"

    if any(tok in parts for tok in ("api", "routes", "router", "handlers", "handler", "ui", "frontend", "viewer", "web", "cli", "sdk", "cmd")):
        return "interface"
    if any(tok in fname for tok in ("cli", "app", "route", "handler", "server", "client", "view")):
        return "interface"

    return "core"


def _dominant_layer(layers: list[str]) -> str:
    if not layers:
        return "core"
    counts: dict[str, int] = {}
    for l in layers:
        counts[l] = counts.get(l, 0) + 1
    return max(counts.items(), key=lambda kv: kv[1])[0]


def build_repo_tree(
    repo_dir: Path,
    repo_map: dict[str, Any] | None = None,
    *,
    max_depth: int = 4,
    max_files_per_dir: int = 40,
) -> dict[str, Any]:
    """
    Builds a nested folder -> subfolder -> file tree with RGB layer tags.
    Falls back to `repo_map` modules if `repo_dir` does not exist on disk.
    """
    root = Path(repo_dir)
    if not root.is_dir():
        return _tree_from_repo_map(repo_map or {}, root_name=root.name or "repository")

    def walk_dir(current: Path, depth: int) -> dict[str, Any]:
        rel = "" if current == root else current.relative_to(root).as_posix()
        name = root.name if current == root else current.name

        subfolders: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        child_layers: list[str] = []

        try:
            entries = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            entries = []

        file_count = 0
        for entry in entries:
            if entry.name.startswith(".") and entry.name not in {".github"}:
                continue
            if entry.is_dir():
                if entry.name in IGNORE_DIRS or depth >= max_depth:
                    continue
                sub = walk_dir(entry, depth + 1)
                if sub["file_total"] > 0 or sub["subfolders"]:
                    subfolders.append(sub)
                    child_layers.append(sub["layer"])
            elif entry.is_file():
                if file_count >= max_files_per_dir:
                    continue
                file_count += 1
                f_rel = entry.relative_to(root).as_posix()
                f_layer = classify_rgb_layer(f_rel)
                child_layers.append(f_layer)
                files.append(
                    {
                        "name": entry.name,
                        "path": f_rel,
                        "layer": f_layer,
                    }
                )

        layer = classify_rgb_layer(rel) if rel else _dominant_layer(child_layers)
        if rel and child_layers:
            # Blend directory hint with dominant child layer when top-level dir is generic like 'src' or 'pkg'
            if name.lower() in {"src", "pkg", "lib", "internal", "packages"}:
                layer = _dominant_layer(child_layers)

        file_total = len(files) + sum(sf["file_total"] for sf in subfolders)
        return {
            "name": name,
            "path": rel or ".",
            "layer": layer,
            "subfolders": subfolders,
            "files": files,
            "file_total": file_total,
        }

    return walk_dir(root, depth=0)


def _tree_from_repo_map(repo_map: dict[str, Any], root_name: str) -> dict[str, Any]:
    subfolders: list[dict[str, Any]] = []
    for mod in repo_map.get("modules", []) or []:
        if not isinstance(mod, dict):
            continue
        mod_path = str(mod.get("path") or mod.get("name") or "module").strip("/")
        files = [
            {
                "name": Path(str(f)).name,
                "path": str(f),
                "layer": classify_rgb_layer(str(f)),
            }
            for f in (mod.get("key_files") or [])[:15]
        ]
        layer = classify_rgb_layer(mod_path)
        subfolders.append(
            {
                "name": Path(mod_path).name or mod_path,
                "path": mod_path,
                "layer": layer,
                "subfolders": [],
                "files": files,
                "file_total": len(files),
                "description": str(mod.get("summary") or mod.get("description") or ""),
            }
        )
    return {
        "name": root_name,
        "path": ".",
        "layer": _dominant_layer([sf["layer"] for sf in subfolders]),
        "subfolders": subfolders,
        "files": [],
        "file_total": sum(sf["file_total"] for sf in subfolders),
    }


def _extract_local_keywords_and_summary(file_path: Path, rel_path: str) -> tuple[str, list[str], int]:
    """Deterministic fallback summary + keywords from source code or markdown."""
    try:
        raw = file_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return (f"File `{rel_path}` in the repository.", [], 0)

    lines = raw.splitlines()
    line_count = len(lines)
    keywords: list[str] = []

    if file_path.suffix.lower() == ".py":
        try:
            tree = ast.parse(raw)
            for node in tree.body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not node.name.startswith("_"):
                        keywords.append(node.name)
        except SyntaxError:
            pass

    if not keywords:
        # Extract camelCase / snake_case / PascalCase identifiers
        tokens = re.findall(r"\b(?:class|def|func|function|interface|type|const|export)\s+([A-Za-z_][A-Za-z0-9_]*)", raw)
        for tok in tokens:
            if tok not in keywords:
                keywords.append(tok)

    if not keywords:
        parts = [p for p in re.split(r"[^A-Za-z0-9]+", file_path.stem) if len(p) > 1]
        keywords.extend(parts[:6])

    keywords = keywords[:8]
    layer_label = RGB_LAYERS.get(classify_rgb_layer(rel_path), RGB_LAYERS["core"])["label"]

    first_doc = ""
    for line in lines[:12]:
        s = line.strip().lstrip("#").strip()
        if len(s) > 12 and not s.startswith(("import ", "from ", "package ", "//", "/*", "*")):
            first_doc = s[:140]
            break

    if first_doc:
        summary = f"{first_doc} ({layer_label}, {line_count} lines)."
    else:
        kw_preview = ", ".join(keywords[:4]) if keywords else file_path.name
        summary = f"Module `{file_path.name}` in `{rel_path}` covering {kw_preview} ({layer_label}, {line_count} lines)."

    return summary, keywords, line_count


def _llm_enrich_file(rel_path: str, snippet: str, fallback_summary: str, fallback_keywords: list[str]) -> tuple[str, list[str]]:
    """Optional LLM summary + keyword refinement when an API key is configured."""
    from core.llm import has_llm_key
    has_key = has_llm_key()
    if not has_key or not snippet.strip():
        return fallback_summary, fallback_keywords

    try:
        from pydantic import BaseModel
        from core.llm import call_structured_llm

        class _FileCard(BaseModel):
            summary: str
            keywords: list[str]

        res = call_structured_llm(
            "You summarize source files for developers learning a repository. Keep summary to 1-2 clear sentences and return 4-7 key terms/symbols.",
            f"File: {rel_path}\nSnippet:\n{snippet[:3500]}",
            _FileCard,
        )
        clean_kw = [str(k).strip() for k in (res.keywords or []) if str(k).strip()][:8]
        return (res.summary.strip() or fallback_summary), (clean_kw or fallback_keywords)
    except Exception:  # noqa: BLE001
        return fallback_summary, fallback_keywords


def _cache_path(repo_dir: Path) -> Path:
    return Path(repo_dir) / ".kensho" / "arch_cache.json"


def _load_cache(repo_dir: Path) -> dict[str, dict[str, Any]]:
    p = _cache_path(repo_dir)
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(repo_dir: Path, cache: dict[str, dict[str, Any]]) -> None:
    p = _cache_path(repo_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(cache, indent=2), encoding="utf-8")


def get_file_summary_and_keywords(
    repo_dir: Path,
    rel_path: str,
    *,
    use_llm: bool = True,
) -> FileInspection:
    """Returns a summary and keywords for a file, caching results under `.kensho/arch_cache.json`."""
    clean_rel = (rel_path or "").replace("\\", "/").lstrip("/")
    name = Path(clean_rel).name or clean_rel
    layer = classify_rgb_layer(clean_rel)
    abs_path = Path(repo_dir) / clean_rel

    cache = _load_cache(Path(repo_dir))
    mtime_tag = ""
    if abs_path.is_file():
        try:
            mtime_tag = str(abs_path.stat().st_mtime_ns)
        except OSError:
            mtime_tag = ""

    cached = cache.get(clean_rel)
    if cached and cached.get("mtime_tag") == mtime_tag and cached.get("summary"):
        return FileInspection(
            path=clean_rel,
            name=name,
            layer=cached.get("layer") or layer,
            summary=cached["summary"],
            keywords=list(cached.get("keywords") or []),
            line_count=int(cached.get("line_count") or 0),
        )

    summary, keywords, line_count = _extract_local_keywords_and_summary(abs_path, clean_rel)
    if use_llm and abs_path.is_file() and abs_path.suffix.lower() in TEXT_EXTENSIONS:
        try:
            snippet = abs_path.read_text(encoding="utf-8", errors="ignore")[:3500]
        except OSError:
            snippet = ""
        summary, keywords = _llm_enrich_file(clean_rel, snippet, summary, keywords)

    info = FileInspection(
        path=clean_rel,
        name=name,
        layer=layer,
        summary=summary,
        keywords=keywords,
        line_count=line_count,
    )
    cache[clean_rel] = {
        **info.to_dict(),
        "mtime_tag": mtime_tag,
    }
    _save_cache(Path(repo_dir), cache)
    return info


def _mermaid_id(label: str, idx: int) -> str:
    slug = re.sub(r"[^A-Za-z0-9_]", "_", label).strip("_") or "node"
    return f"N_{idx}_{slug[:24]}"


def _mermaid_escape(text: str) -> str:
    return (text or "").replace('"', "'").replace("\n", " ").strip()


def build_repo_mermaid(
    tree: dict[str, Any],
    *,
    selected_folder: str | None = None,
    max_top_folders: int = 8,
    max_children_per_folder: int = 5,
) -> str:
    """
    Generates a Mermaid `flowchart TD` with RGB class styling for folders,
    subfolders, and files.
    """
    root_name = _mermaid_escape(tree.get("name") or "Repository")
    lines = [
        "flowchart TD",
        "    classDef core fill:#3B151A,stroke:#DC4452,stroke-width:2px,color:#FFE4E6;",
        "    classDef interface fill:#113324,stroke:#22A06B,stroke-width:2px,color:#DCFCE7;",
        "    classDef data fill:#122645,stroke:#3880E8,stroke-width:2px,color:#DBEAFE;",
        "    classDef support fill:#27163B,stroke:#9C5CDB,stroke-width:2px,color:#F3E8FF;",
        f'    ROOT["📁 {root_name}"]',
    ]

    counter = 1
    top_folders = (tree.get("subfolders") or [])[:max_top_folders]
    for folder in top_folders:
        f_id = _mermaid_id(folder.get("name") or "dir", counter)
        counter += 1
        f_name = _mermaid_escape(folder.get("name") or "dir")
        f_path = folder.get("path") or f_name
        f_layer = folder.get("layer") or "core"
        marker = " ▸" if selected_folder and f_path == selected_folder else ""
        lines.append(f'    {f_id}["📂 {f_name}{marker} ({folder.get("file_total", 0)} files)"]:::{f_layer}')
        lines.append(f"    ROOT --> {f_id}")

        children: list[tuple[str, str, str]] = []
        for sub in (folder.get("subfolders") or [])[:max_children_per_folder]:
            children.append((f"📂 {sub.get('name')}", sub.get("layer") or f_layer, sub.get("layer") or f_layer))
        for f in (folder.get("files") or [])[: max(0, max_children_per_folder - len(children))]:
            children.append((f"📄 {f.get('name')}", f.get("layer") or f_layer, f.get("layer") or f_layer))

        for c_label, c_layer, _ in children:
            c_id = _mermaid_id(c_label, counter)
            counter += 1
            lines.append(f'    {c_id}["{_mermaid_escape(c_label)}"]:::{c_layer}')
            lines.append(f"    {f_id} --> {c_id}")

    return "\n".join(lines)


def build_repo_summary(
    tree: dict[str, Any],
    repo_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produces a structured whole-repository summary for the bottom of the Architecture tab."""
    top_folders = tree.get("subfolders") or []
    folder_names = [f.get("name") for f in top_folders if f.get("name")]
    total_files = int(tree.get("file_total") or 0)

    layer_counts: dict[str, int] = {k: 0 for k in RGB_LAYERS}

    def count_node(node: dict[str, Any]) -> None:
        for f in node.get("files") or []:
            lyr = f.get("layer") or "core"
            layer_counts[lyr] = layer_counts.get(lyr, 0) + 1
        for sf in node.get("subfolders") or []:
            count_node(sf)

    count_node(tree)

    map_overview = ""
    if isinstance(repo_map, dict):
        map_overview = str(repo_map.get("overview") or repo_map.get("summary") or "").strip()

    dirs_preview = ", ".join(folder_names[:6]) if folder_names else "root files"
    if map_overview:
        narrative = f"{map_overview} Primary directories include {dirs_preview}, with {total_files} indexed files across core, interface, data, and test/doc layers."
    else:
        narrative = (
            f"Repository `{tree.get('name', 'repo')}` organizes {total_files} files across key directories "
            f"({dirs_preview}), split into core/engine logic, interfaces/APIs/SDKs, data/schemas, and tests/docs."
        )

    return {
        "repo_name": tree.get("name") or "repository",
        "total_files": total_files,
        "top_folders": folder_names,
        "layer_counts": layer_counts,
        "narrative": narrative,
    }