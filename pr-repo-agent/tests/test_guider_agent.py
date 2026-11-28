from pathlib import Path

from core.guider_agent import _strip_code_solutions, ask_guider


def test_guider_strips_code_blocks_and_gives_guidance(tmp_path: Path):
    repo_dir = tmp_path / "guided-repo"
    (repo_dir / "pkg").mkdir(parents=True)
    (repo_dir / "pkg" / "worker.py").write_text(
        "def handle_job(payload):\n    return payload\n",
        encoding="utf-8",
    )

    raw_with_code = (
        "Here is the code to fix it:\n"
        "```python\n"
        "def handle_job(payload):\n"
        '    return {"fixed": True}\n'
        "```\n"
        "Check how payloads enter."
    )

    cleaned, had_code = _strip_code_solutions(raw_with_code)
    assert had_code is True
    assert "```" not in cleaned
    assert "Code example omitted" in cleaned

    reply = ask_guider(
        repo_dir,
        "What does handle_job mean in this repo?",
        selected_file="pkg/worker.py",
        use_llm=False,
    )
    assert reply.simple_explanation
    assert reply.guiding_question
    assert "pkg/worker.py" in reply.where_to_look
    assert "```" not in reply.simple_explanation