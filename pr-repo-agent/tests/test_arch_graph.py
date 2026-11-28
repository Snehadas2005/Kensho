from pathlib import Path
from core.arch_graph import (
    RGB_LAYERS,
    build_repo_mermaid,
    build_repo_summary,
    build_repo_tree,
    classify_rgb_layer,
    get_file_summary_and_keywords,
)


def test_rgb_classification_and_tree_drilldown(tmp_path: Path):
    repo_dir = tmp_path / "demo-repo"
    (repo_dir / "src" / "engine").mkdir(parents=True)
    (repo_dir / "src" / "api").mkdir(parents=True)
    (repo_dir / "schemas").mkdir(parents=True)
    (repo_dir / "tests").mkdir(parents=True)

    (repo_dir / "src" / "engine" / "planner.py").write_text(
        "def run_planner(steps):\n    return steps\n", encoding="utf-8"
    )
    (repo_dir / "src" / "api" / "routes.py").write_text(
        "def health_check():\n    return 'ok'\n", encoding="utf-8"
    )
    (repo_dir / "schemas" / "spec.json").write_text('{"version": 1}\n', encoding="utf-8")
    (repo_dir / "tests" / "test_planner.py").write_text(
        "def test_planner_basic():\n    assert True\n", encoding="utf-8"
    )

    assert classify_rgb_layer("src/engine/planner.py") == "core"
    assert classify_rgb_layer("src/api/routes.py") == "interface"
    assert classify_rgb_layer("schemas/spec.json") == "data"
    assert classify_rgb_layer("tests/test_planner.py") == "support"

    tree = build_repo_tree(repo_dir)
    assert tree["file_total"] == 4
    folder_names = [sf["name"] for sf in tree["subfolders"]]
    assert "src" in folder_names

    info = get_file_summary_and_keywords(repo_dir, "src/engine/planner.py", use_llm=False)
    assert info.layer == "core"
    assert "run_planner" in info.keywords
    assert len(info.summary) > 0

    mermaid_src = build_repo_mermaid(tree)
    assert "flowchart TD" in mermaid_src
    for layer_key in RGB_LAYERS:
        assert f"classDef {layer_key}" in mermaid_src

    summary = build_repo_summary(tree)
    assert summary["total_files"] == 4
    assert summary["narrative"]