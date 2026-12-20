"""Turns raw sandbox output into a human reason + fix, so a TEST ERROR is never a mystery."""
from __future__ import annotations

import re


def explain_failure(state: dict) -> dict | None:
    """Returns {"kind","title","why","fix","retryable"} or None when the run needs no explanation."""
    exit_code = state.get("exit_code")
    if state.get("unsupported"):
        exit_code = exit_code if exit_code is not None else 0
    out = f"{state.get('stdout') or ''}\n{state.get('stderr') or ''}"
    low = out.lower()
    status = (state.get("verdict") or {}).get("status")
    if exit_code is None:
        return None

    def mk(kind, title, why, fix, retryable=False):
        return {"kind": kind, "title": title, "why": why, "fix": fix, "retryable": retryable}

    if "sandbox execution error" in low and any(
        s in low for s in ("error while fetching server api version", "connection refused", "docker_engine",
                           "connection aborted", "cannot connect to the docker", "the system cannot find the file")
    ):
        return mk("docker_down", "Docker is not running",
                  "Kensho could not reach the Docker daemon, so the test never started.",
                  "Start Docker Desktop (wait for 'Engine running'; on WSL2 enable WSL integration), then run again.")
    if "no such image" in low or "imagenotfound" in low or "pull access denied" in low:
        return mk("image_missing", "Sandbox image is not built",
                  "The Docker image for this repository does not exist yet.",
                  "Run `git kensho init` (or `git kensho init --rebuild-image`) once. The first build is slow.")
    if exit_code == 124 or "timed out" in low:
        return mk("timeout", "Sandbox timed out",
                  "The container did not finish within the time limit (first Go compile of a big repo is slow).",
                  "Run again (compiled dependencies are cached after the first run) or narrow the target package.")
    if exit_code == 137 or "out of memory" in low or "oom" in low:
        return mk("oom", "Sandbox ran out of memory",
                  "The container was killed for using too much memory.",
                  "Raise `KENSHO_SANDBOX_MEM` (e.g. 8g) or close other heavy programs.")
    if state.get("unsupported"):
        return mk("unsupported", f"This bug is in {state['unsupported']}, which Kensho cannot run",
                  "Kensho reproduces bugs by running a generated Python (pytest) or Go test. The suspect files are frontend code, so no test was attempted.",
                  "Use Triage, Dora and the Architecture view to locate the code; reproduce it with the project's own frontend test tooling (e.g. Jest/Playwright).")
    if "updates to go.mod needed" in low or "go mod tidy" in low:
        return mk("go_mod_update", "The generated test imports a package that is not a dependency of this module",
                  "Go refused to run because the AI-written test uses a module that is not listed in go.mod.",
                  "Kensho now lets Go add it inside the throw-away container and retries with this error as feedback. If it keeps happening, the test is importing something that does not exist: raise retries or use a stronger model.",
                  retryable=True)
    if "go.mod file not found" in low:
        return mk("go_mod_missing", "No Go module found",
                  "No go.mod exists for the target directory, so Go tests cannot run.",
                  "Pick an issue in a Go module, or check the repo checkout is complete.")
    if "go mod download failed" in low or "module lookup disabled" in low or "goproxy=off" in low or "proxy.golang.org" in low:
        return mk("go_deps", "Go dependencies could not be downloaded",
                  "The generated test needs Go modules that are not in the local cache, and the offline test "
                  "container cannot download them. Kensho downloads them in a separate online step first; that step failed or was skipped.",
                  "Make sure Docker has internet access (VPN/proxy off), then run again. Downloads are cached after the first success.")
    if any(m in out for m in ("[build failed]", "[setup failed]", "undefined:", "cannot find package",
                              "no required module provides", "SyntaxError", "IndentationError")):
        return mk("test_compile", "The generated test did not compile",
                  "The AI-written test has a compile/import/syntax error, so the target code never ran.",
                  "Kensho retries with the compiler output as feedback (max retries in the sidebar). If it keeps failing, raise retries or re-run.",
                  retryable=True)
    # A panic whose first repo frame is the generated test file = the test crashed in its own setup (nil client,
    # uninitialised reconciler, ...). That proves nothing about the bug; rewriting the test is the right response.
    if re.search(r"panic:.*(nil pointer|index out of range)", out) and re.search(r"/(repro_\w+_test\.go|test_repro_\w+\.py):\d+", out):
        return mk("test_panic", "The generated test crashed in its own setup",
                  "The panic happened inside the AI-written test file (typically a nil client/reconciler that the test never created), "
                  "not in the project's code, so it does not prove the bug.",
                  "Kensho retries with this trace as feedback. If every retry crashes the same way, re-run with more retries or a different model "
                  "(set KILO_MODELS), or write the setup by hand from the existing tests in that package.",
                  retryable=True)
    if "ModuleNotFoundError" in out or "ImportError" in out:
        return mk("py_deps", "A Python dependency is missing in the sandbox",
                  "The repo's own dependencies are not installed in the sandbox image.",
                  "Run `git kensho init --rebuild-image` so the image installs the repo's requirements.")
    if exit_code == 0 and status == "NOT_REPRODUCED":
        return mk("passed", "The test passed", "The generated test ran and passed, so the bug was not triggered.",
                  "Add more detail to the issue or try a different target; the bug may already be fixed.")
    if exit_code not in (0, None) and status == "VERIFIED":
        return None
    if exit_code not in (0, None):
        return mk("other", "The test failed for another reason", "See STDOUT/STDERR below for the raw output.",
                  "Re-run; if it repeats, copy the output into an issue.", retryable=True)
    return None
