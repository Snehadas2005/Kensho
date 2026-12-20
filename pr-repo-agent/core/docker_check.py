"""Docker pre-flight: tell the user to start Docker BEFORE spending LLM calls on a run."""
from __future__ import annotations

DOCKER_DOWN_HELP = (
    "Docker is not running. Start Docker Desktop (Windows/macOS: open it and wait until it says "
    "'Engine running'; WSL2: enable WSL integration in Docker Desktop, or run `sudo service docker start`), "
    "then run Triage & Repro again."
)


def docker_status(image: str | None = None) -> tuple[bool, str]:
    """(ok, message). Pings the daemon quickly; optionally checks that `image` exists locally."""
    try:
        import docker

        client = docker.from_env(timeout=5)
        client.ping()
    except Exception as exc:  # noqa: BLE001
        return False, f"{DOCKER_DOWN_HELP} ({type(exc).__name__})"
    if image:
        try:
            client.images.get(image)
        except Exception:  # noqa: BLE001
            return True, f"Docker is running, but the sandbox image `{image}` is not built yet. Run `git kensho init` once (first build is slow)."
    return True, "Docker is running."
