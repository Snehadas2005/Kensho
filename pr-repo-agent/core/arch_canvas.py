from __future__ import annotations

import json
from typing import Any

import streamlit.components.v1 as components

from core.arch_graph import RGB_LAYERS


def _palette_for_mode(mode: str) -> dict[str, dict[str, str]]:
    is_dark = (mode or "light").lower() == "dark"
    out: dict[str, dict[str, str]] = {}
    for key, meta in RGB_LAYERS.items():
        if is_dark:
            out[key] = {
                "fill": meta["dark_fill"],
                "stroke": meta["rgb"],
                "text": meta["dark_text"],
                "badge_bg": meta["bg_rgba"],
            }
        else:
            out[key] = {
                "fill": meta["light_fill"],
                "stroke": meta["rgb"],
                "text": meta["light_text"],
                "badge_bg": meta["bg_rgba"],
            }
    return out


def render_interactive_arch_canvas(
    tree: dict[str, Any],
    *,
    selected_file: str | None = None,
    mode: str = "light",
    height: int = 500,
    key: str = "arch_interactive_canvas",
) -> str | None:
    """
    Renders an interactive folder/subfolder/file graph on a pan-and-zoom canvas.
    Clicking a folder/subfolder toggles its children on the canvas; clicking a file
    returns its relative path so summary/keywords and follow-up questions appear outside.
    """
    is_dark = (mode or "light").lower() == "dark"
    canvas_bg = "#141417" if is_dark else "#F8FAFC"
    bar_bg = "#1E1E24" if is_dark else "#EEF2F6"
    border_col = "#34343C" if is_dark else "#CBD5E1"
    text_col = "#F3F4F6" if is_dark else "#0F172A"
    muted_col = "#A1A1AA" if is_dark else "#475569"
    edge_col = "#71717A" if is_dark else "#94A3B8"

    palette_json = json.dumps(_palette_for_mode(mode))
    tree_json = json.dumps(tree)
    selected_json = json.dumps(selected_file or "")

    html = f"""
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
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
          color: {text_col};
        }}
        .wrap {{
          width: 100%;
          height: {height - 12}px;
          border: 1px solid {border_col};
          border-radius: 12px;
          background: {canvas_bg};
          display: flex;
          flex-direction: column;
          overflow: hidden;
        }}
        .toolbar {{
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 8px;
          padding: 7px 12px;
          background: {bar_bg};
          border-bottom: 1px solid {border_col};
          font-size: 12px;
          user-select: none;
        }}
        .hint {{
          color: {muted_col};
        }}
        .controls {{
          display: flex;
          align-items: center;
          gap: 6px;
        }}
        .controls button {{
          border: 1px solid {border_col};
          background: {canvas_bg};
          color: {text_col};
          border-radius: 6px;
          padding: 3px 9px;
          font-size: 12px;
          cursor: pointer;
        }}
        .controls button:hover {{
          filter: brightness(0.96);
        }}
        .viewport {{
          flex: 1;
          width: 100%;
          height: 100%;
          overflow: hidden;
          cursor: grab;
          position: relative;
        }}
        .viewport.panning {{
          cursor: grabbing;
        }}
        svg {{
          width: 100%;
          height: 100%;
          display: block;
        }}
        .node-group {{
          cursor: pointer;
        }}
        .node-rect {{
          stroke-width: 1.8;
          rx: 9;
          ry: 9;
        }}
        .node-selected {{
          stroke-width: 3.2 !important;
          stroke-dasharray: 5 2;
        }}
        .node-title {{
          font-size: 12px;
          font-weight: 600;
          pointer-events: none;
        }}
        .node-sub {{
          font-size: 10.5px;
          pointer-events: none;
          opacity: 0.85;
        }}
        .edge-path {{
          fill: none;
          stroke: {edge_col};
          stroke-width: 1.5;
        }}
      </style>
    </head>
    <body>
      <div class="wrap">
        <div class="toolbar">
          <span class="hint">Click folder/subfolder to expand · Click file for summary &amp; questions · Drag to move</span>
          <div class="controls">
            <button type="button" id="btn-out">−</button>
            <span id="zoom-txt">100%</span>
            <button type="button" id="btn-in">+</button>
            <button type="button" id="btn-reset">Reset</button>
          </div>
        </div>
        <div class="viewport" id="vp">
          <svg id="svg" viewBox="0 0 1200 680" preserveAspectRatio="xMidYMid meet">
            <g id="pan-layer" transform="translate(0,0) scale(1)">
              <g id="edges"></g>
              <g id="nodes"></g>
            </g>
          </svg>
        </div>
      </div>

      <script>
        const TREE = {tree_json};
        const PALETTE = {palette_json};
        let selectedFile = {selected_json};

        // Expand top-level folders by default so the user sees folders -> subfolders/files right away
        const expandedPaths = new Set([TREE.path || "."]);
        (TREE.subfolders || []).forEach(sf => {{
          if (sf.path) expandedPaths.add(sf.path);
        }});

        function sendSelectedFile(filePath) {{
          selectedFile = filePath;
          window.parent.postMessage({{
            isStreamlitMessage: true,
            type: "streamlit:setComponentValue",
            value: filePath
          }}, "*");
          renderGraph();
        }}

        function collectVisibleNodes() {{
          const visible = [];
          const edges = [];

          function addNode(node, depth, parentId) {{
            const id = node.path || node.name || ("n_" + visible.length);
            const isFolder = Array.isArray(node.subfolders) || Array.isArray(node.files);
            const hasChildren = (node.subfolders && node.subfolders.length > 0) || (node.files && node.files.length > 0);
            const item = {{
              id,
              name: node.name || id,
              path: node.path || id,
              layer: node.layer || "core",
              depth,
              isFolder,
              hasChildren,
              fileTotal: node.file_total ?? ((node.files || []).length),
              expanded: expandedPaths.has(id),
            }};
            visible.push(item);
            if (parentId) {{
              edges.push({{ from: parentId, to: id }});
            }}
            if (hasChildren && expandedPaths.has(id)) {{
              (node.subfolders || []).forEach(sub => addNode(sub, depth + 1, id));
              (node.files || []).forEach(f => addNode({{ ...f, isFile: true }}, depth + 1, id));
            }}
          }}

          addNode(TREE, 0, null);
          return {{ visible, edges }};
        }}

        function renderGraph() {{
          const {{ visible, edges }} = collectVisibleNodes();
          const byDepth = {{}};
          visible.forEach(n => {{
            byDepth[n.depth] = byDepth[n.depth] || [];
            byDepth[n.depth].push(n);
          }});

          const positions = {{}};
          const colGap = 245;
          const rowGap = 66;
          const startX = 40;
          const startY = 36;

          Object.keys(byDepth).forEach(dStr => {{
            const d = Number(dStr);
            const group = byDepth[d];
            group.forEach((n, idx) => {{
              positions[n.id] = {{
                x: startX + d * colGap,
                y: startY + idx * rowGap,
                w: 196,
                h: 46,
              }};
            }});
          }});

          const maxX = Math.max(1160, ...Object.values(positions).map(p => p.x + p.w + 60));
          const maxY = Math.max(540, ...Object.values(positions).map(p => p.y + p.h + 60));
          document.getElementById("svg").setAttribute("viewBox", `0 0 ${{maxX}} ${{maxY}}`);

          const edgesEl = document.getElementById("edges");
          const nodesEl = document.getElementById("nodes");
          edgesEl.innerHTML = "";
          nodesEl.innerHTML = "";

          edges.forEach(e => {{
            const a = positions[e.from];
            const b = positions[e.to];
            if (!a || !b) return;
            const x1 = a.x + a.w;
            const y1 = a.y + a.h / 2;
            const x2 = b.x;
            const y2 = b.y + b.h / 2;
            const mx = (x1 + x2) / 2;
            const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
            path.setAttribute("class", "edge-path");
            path.setAttribute("d", `M ${{x1}} ${{y1}} C ${{mx}} ${{y1}}, ${{mx}} ${{y2}}, ${{x2}} ${{y2}}`);
            edgesEl.appendChild(path);
          }});

          visible.forEach(n => {{
            const pos = positions[n.id];
            const pal = PALETTE[n.layer] || PALETTE.core;
            const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
            g.setAttribute("class", "node-group");
            g.setAttribute("transform", `translate(${{pos.x}}, ${{pos.y}})`);

            const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
            const isSel = !n.isFolder && selectedFile && n.path === selectedFile;
            rect.setAttribute("class", "node-rect" + (isSel ? " node-selected" : ""));
            rect.setAttribute("width", pos.w);
            rect.setAttribute("height", pos.h);
            rect.setAttribute("fill", pal.fill);
            rect.setAttribute("stroke", pal.stroke);
            g.appendChild(rect);

            const icon = n.isFolder ? (n.expanded ? "📂 " : "📁 ") : "📄 ";
            const labelText = (icon + n.name).slice(0, 24);
            const t1 = document.createElementNS("http://www.w3.org/2000/svg", "text");
            t1.setAttribute("class", "node-title");
            t1.setAttribute("x", 10);
            t1.setAttribute("y", 19);
            t1.setAttribute("fill", pal.text);
            t1.textContent = labelText;
            g.appendChild(t1);

            const t2 = document.createElementNS("http://www.w3.org/2000/svg", "text");
            t2.setAttribute("class", "node-sub");
            t2.setAttribute("x", 10);
            t2.setAttribute("y", 35);
            t2.setAttribute("fill", pal.text);
            t2.textContent = n.isFolder
              ? `${{n.fileTotal}} files · ${{n.expanded ? "open" : "click"}}`
              : `${{n.layer.toUpperCase()}} · click to inspect`;
            g.appendChild(t2);

            g.addEventListener("click", (ev) => {{
              ev.stopPropagation();
              if (n.isFolder && n.hasChildren) {{
                if (expandedPaths.has(n.id)) expandedPaths.delete(n.id);
                else expandedPaths.add(n.id);
                renderGraph();
              }} else if (!n.isFolder) {{
                sendSelectedFile(n.path);
              }}
            }});

            nodesEl.appendChild(g);
          }});
        }}

        // Pan & Zoom
        const vp = document.getElementById("vp");
        const panLayer = document.getElementById("pan-layer");
        const zoomTxt = document.getElementById("zoom-txt");
        let scale = 1.0, tx = 0, ty = 0, isPan = false, sx = 0, sy = 0;

        function updatePanZoom() {{
          panLayer.setAttribute("transform", `translate(${{tx}}, ${{ty}}) scale(${{scale}})`);
          zoomTxt.textContent = `${{Math.round(scale * 100)}}%`;
        }}

        document.getElementById("btn-in").onclick = () => {{
          scale = Math.min(2.4, +(scale + 0.15).toFixed(2));
          updatePanZoom();
        }};
        document.getElementById("btn-out").onclick = () => {{
          scale = Math.max(0.5, +(scale - 0.15).toFixed(2));
          updatePanZoom();
        }};
        document.getElementById("btn-reset").onclick = () => {{
          scale = 1.0; tx = 0; ty = 0;
          updatePanZoom();
        }};

        vp.addEventListener("mousedown", (e) => {{
          if (e.target.closest(".node-group") || e.target.tagName === "BUTTON") return;
          isPan = true;
          sx = e.clientX - tx;
          sy = e.clientY - ty;
          vp.classList.add("panning");
        }});
        window.addEventListener("mousemove", (e) => {{
          if (!isPan) return;
          tx = e.clientX - sx;
          ty = e.clientY - sy;
          updatePanZoom();
        }});
        window.addEventListener("mouseup", () => {{
          isPan = false;
          vp.classList.remove("panning");
        }});

        renderGraph();
      </script>
    </body>
    </html>
    """
    clicked = components.html(html, height=height, scrolling=False)
    return clicked if isinstance(clicked, str) and clicked.strip() else None