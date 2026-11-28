from __future__ import annotations

import json
import os
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

RoleName = Literal["maintainer", "contributor", "viewer"]

ROLE_RANK: dict[str, int] = {
    "viewer": 1,
    "contributor": 2,
    "maintainer": 3,
}


@dataclass
class ActorContext:
    username: str
    email: str
    role: RoleName
    source: str  # "github_token" | "git_config" | "fallback"


@dataclass
class PermissionResult:
    allowed: bool
    reason: str
    claimed_by: str | None = None
    actor_role: str = "contributor"


def _run_git(repo_dir: Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0:
            return proc.stdout.strip()
    except Exception:  # noqa: BLE001
        pass
    return ""


def _fetch_github_login(token: str) -> str:
    token = (token or "").strip()
    if not token:
        return ""
    try:
        req = urllib.request.Request(
            "https://api.github.com/user",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            login = (payload.get("login") or "").strip()
            return login
    except Exception:  # noqa: BLE001
        return ""


def _normalize_role(raw: str | None) -> RoleName:
    val = (raw or "").strip().lower()
    if val in ROLE_RANK:
        return val  # type: ignore[return-value]
    return "contributor"


def _load_roles_map(repo_dir: Path) -> tuple[dict[str, RoleName], RoleName]:
    """
    Returns ({normalized_actor_key: role}, default_role).
    Supports `.kensho/roles.json` in repo_dir and optional `~/.kensho/roles.json`.
    Expected JSON format:
    {
      "default_role": "contributor",
      "users": {
        "Snehadas2005": "maintainer",
        "junior-dev": "contributor",
        "reader-bot": "viewer"
      }
    }
    """
    users_map: dict[str, RoleName] = {}
    default_role: RoleName = "contributor"

    candidates = [
        Path.home() / ".kensho" / "roles.json",
        repo_dir / ".kensho" / "roles.json",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if "default_role" in data:
                    default_role = _normalize_role(str(data.get("default_role")))
                raw_users = data.get("users")
                if isinstance(raw_users, dict):
                    for k, v in raw_users.items():
                        key = str(k).strip().lstrip("@").lower()
                        if key:
                            users_map[key] = _normalize_role(str(v))
        except (OSError, json.JSONDecodeError):
            continue

    return users_map, default_role


def get_active_actor(repo_dir: Path, github_token: str | None = None) -> ActorContext:
    """Resolves the active Git/GitHub user and their assigned role."""
    repo_path = Path(repo_dir)
    git_name = _run_git(repo_path, "config", "user.name")
    git_email = _run_git(repo_path, "config", "user.email")

    token = github_token if github_token is not None else os.environ.get("GITHUB_TOKEN", "")
    gh_login = _fetch_github_login(token)

    if gh_login:
        username = gh_login
        source = "github_token"
    elif git_name:
        username = git_name
        source = "git_config"
    elif git_email:
        username = git_email.split("@")[0]
        source = "git_config"
    else:
        username = "local-user"
        source = "fallback"

    users_map, default_role = _load_roles_map(repo_path)
    candidates = [
        username.strip().lstrip("@").lower(),
        git_name.strip().lstrip("@").lower(),
        git_email.strip().lower(),
    ]
    role: RoleName = default_role
    for cand in candidates:
        if cand and cand in users_map:
            role = users_map[cand]
            break

    return ActorContext(
        username=username,
        email=git_email,
        role=role,
        source=source,
    )


def _claims_file(repo_dir: Path) -> Path:
    return Path(repo_dir) / ".kensho" / "claims.json"


def _load_claims(repo_dir: Path) -> dict[str, dict]:
    path = _claims_file(repo_dir)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_claims(repo_dir: Path, claims: dict[str, dict]) -> None:
    path = _claims_file(repo_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(claims, indent=2), encoding="utf-8")


def item_key(item_type: str, item_number: int | str) -> str:
    clean_type = re.sub(r"[^a-z0-9_-]+", "", (item_type or "issue").lower()) or "issue"
    return f"{clean_type}:{item_number}"


def check_run_permission(
    repo_dir: Path,
    actor: ActorContext,
    item_type: str,
    item_number: int | str,
    *,
    allow_override: bool = False,
) -> PermissionResult:
    """
    Checks whether `actor` may initiate or overwrite/edit a run for `item_type:item_number`.
    - `viewer`: read-only; cannot start or overwrite runs.
    - `contributor`: can claim an unclaimed item or update their own claimed item; cannot
      overwrite another user's claim unless `allow_override=True` is explicitly passed
      (or `maintainer` performs it).
    - `maintainer`: can claim, update, or override existing claims.
    """
    if actor.role == "viewer":
        return PermissionResult(
            allowed=False,
            reason=f"Role 'viewer' is read-only for @{actor.username}.",
            actor_role=actor.role,
        )

    claims = _load_claims(Path(repo_dir))
    key = item_key(item_type, item_number)
    existing = claims.get(key)
    if not existing:
        return PermissionResult(
            allowed=True,
            reason="Item is unclaimed; available to claim.",
            claimed_by=None,
            actor_role=actor.role,
        )

    owner = str(existing.get("owner") or "")
    same_user = owner.strip().lstrip("@").lower() == actor.username.strip().lstrip("@").lower()

    if same_user:
        return PermissionResult(
            allowed=True,
            reason=f"Owned by current actor @{actor.username}.",
            claimed_by=owner,
            actor_role=actor.role,
        )

    if actor.role == "maintainer":
        return PermissionResult(
            allowed=True,
            reason=f"Maintainer @{actor.username} authorized to update run claimed by @{owner}.",
            claimed_by=owner,
            actor_role=actor.role,
        )

    if allow_override:
        return PermissionResult(
            allowed=True,
            reason=f"Explicit override granted for @{actor.username} on item claimed by @{owner}.",
            claimed_by=owner,
            actor_role=actor.role,
        )

    return PermissionResult(
        allowed=False,
        reason=f"Item {key} is already claimed by @{owner}. Switch user/role or use maintainer permissions to modify.",
        claimed_by=owner,
        actor_role=actor.role,
    )


def record_run_claim(
    repo_dir: Path,
    actor: ActorContext,
    item_type: str,
    item_number: int | str,
    *,
    status: str = "in_progress",
) -> dict:
    """Persists ownership/audit metadata for an issue or PR run."""
    repo_path = Path(repo_dir)
    claims = _load_claims(repo_path)
    key = item_key(item_type, item_number)
    now = datetime.now(timezone.utc).isoformat()

    existing = claims.get(key) or {}
    entry = {
        "item": key,
        "owner": existing.get("owner") or actor.username,
        "last_actor": actor.username,
        "actor_role": actor.role,
        "auth_source": actor.source,
        "status": status,
        "claimed_at": existing.get("claimed_at") or now,
        "updated_at": now,
    }
    claims[key] = entry
    _save_claims(repo_path, claims)
    return entry