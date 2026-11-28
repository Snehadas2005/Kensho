from pathlib import Path
from core.auth_guard import (
    ActorContext,
    check_run_permission,
    get_active_actor,
    record_run_claim,
)


def test_actor_defaults_and_role_override(tmp_path: Path):
    repo_dir = tmp_path / "sample-repo"
    repo_dir.mkdir()
    roles_dir = repo_dir / ".kensho"
    roles_dir.mkdir()
    (roles_dir / "roles.json").write_text(
        '{"default_role": "contributor", "users": {"junior-dev": "viewer", "lead-dev": "maintainer"}}',
        encoding="utf-8",
    )

    actor = get_active_actor(repo_dir, github_token="")
    assert actor.username

    viewer = ActorContext(username="junior-dev", email="j@example.com", role="viewer", source="git_config")
    perm_view = check_run_permission(repo_dir, viewer, "issue", 42)
    assert perm_view.allowed is False
    assert perm_view.actor_role == "viewer"


def test_claim_ownership_and_maintainer_override(tmp_path: Path):
    repo_dir = tmp_path / "fork-repo"
    repo_dir.mkdir()

    dev_a = ActorContext(username="alice", email="alice@example.com", role="contributor", source="git_config")
    dev_b = ActorContext(username="bob", email="bob@example.com", role="contributor", source="git_config")
    maint = ActorContext(username="maintainer-x", email="m@example.com", role="maintainer", source="github_token")

    assert check_run_permission(repo_dir, dev_a, "issue", 101).allowed is True
    record_run_claim(repo_dir, dev_a, "issue", 101, status="verified")

    # Same user can update own claim
    assert check_run_permission(repo_dir, dev_a, "issue", 101).allowed is True

    # Another contributor cannot silently overwrite without explicit override
    blocked = check_run_permission(repo_dir, dev_b, "issue", 101)
    assert blocked.allowed is False
    assert blocked.claimed_by == "alice"

    # Maintainer can update/override
    assert check_run_permission(repo_dir, maint, "issue", 101).allowed is True