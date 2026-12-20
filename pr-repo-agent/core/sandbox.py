import io
import os
import shlex
import tarfile
import time
import uuid
from pathlib import Path

import docker
from pydantic import BaseModel

from core.go_module import (
    SKIP_DIRS,
    detect_go_package,
    find_all_go_modules,
    find_go_module_root,
    local_replace_dirs,
    module_relative_pkg,
    resolve_go_test_dir,
    rewrite_package_clause,
)

# Persistent Docker volumes so module downloads / compiled deps survive between runs.
GO_MOD_VOLUME = "kensho-go-mod"
GO_BUILD_VOLUME = "kensho-go-build"
GO_DEPS_TIMEOUT_SEC = 900      # first `go mod download` (incl. toolchain) can be slow
GO_TEST_MIN_TIMEOUT_SEC = 300  # first compile of a large dependency tree is slow
MAX_FILE_BYTES = 2_000_000
GO_FAST_GCFLAGS = "all=-N -l"
MAX_TAR_BYTES = 250_000_000
GO_KEEP_DIRS = {"build", "dist"}   # SKIP_DIRS holds these, but real Go packages can live there (G4)
DEP_MISS_MARKERS = ("missing go.sum", "no required module", "GOPROXY=off", "module lookup disabled",
                    "cannot find module providing package", "updates to go.mod needed", "missing go.sum entry")
TRANSIENT_DOCKER_ERRORS = ("no such container", "connection aborted", "connection reset", "broken pipe",
                           "remote end closed", "is not running", "container is gone")


def _mem() -> str:
    return os.getenv("KENSHO_SANDBOX_MEM", "4g")


class SandboxResult(BaseModel):
    language: str
    exit_code: int
    stdout: str
    stderr: str
    duration_sec: float
    timed_out: bool = False
    warnings: list[str] = []


class PolyglotSandbox:
    def __init__(self, repo_dir: Path, timeout_sec: int = 180, stack_spec=None):
        self.repo_dir = repo_dir.resolve()
        self.timeout_sec = timeout_sec
        self.stack_spec = stack_spec
        self._client = None
        self._tar_cache: dict = {}
        self.warnings: list[str] = []

    @property
    def client(self):
        if self._client is None:
            self._client = docker.from_env()
        return self._client

    def run_repro(
        self,
        language: str,
        test_code: str,
        target_subdir: str = "",
        suspect_files: list[str] | None = None,
    ) -> SandboxResult:
        lang = language.lower().strip()
        if lang not in ("python", "go"):
            raise ValueError(f"Unsupported sandbox language: {language}")

        if lang == "go":
            image = self.stack_spec.image_tag if self.stack_spec is not None else "repro-go:latest"
            return self._run_go(image, test_code, target_subdir, suspect_files)

        if self.stack_spec is not None:
            return self._run_with_stack_spec(lang, test_code, target_subdir)
        return self._run_python(test_code, target_subdir)

    # ------------------------------------------------------------------ Python
    def _run_with_stack_spec(self, lang: str, test_code: str, target_subdir: str) -> SandboxResult:
        run_id = uuid.uuid4().hex[:8]
        start = time.perf_counter()
        rel_dir = Path(target_subdir) if target_subdir else Path(".")
        rel_test_path = (rel_dir / f"test_repro_{run_id}.py").as_posix()
        container_test_path = f"/repo/{rel_test_path}"
        base_cmd = self.stack_spec.test_command_by_lang.get(lang, "pytest -v --tb=short")
        command = shlex.split(base_cmd) + ["-o", "cache_dir=/tmp/pytest_cache", container_test_path]
        return self._exec_in_container(
            image=self.stack_spec.image_tag,
            command=command,
            language=lang,
            start_time=start,
            tar_bytes=[self._cached_python_base_tar(), self._test_file_tar(rel_test_path, test_code)],
            env=self._python_env(target_subdir, self.repo_dir),
        )

    def _run_python(self, test_code: str, target_subdir: str) -> SandboxResult:
        run_id = uuid.uuid4().hex[:8]
        rel_dir = Path(target_subdir) if target_subdir else Path(".")
        rel_test_path = (rel_dir / f"test_repro_{run_id}.py").as_posix()
        container_test_path = f"/repo/{rel_test_path}"
        start = time.perf_counter()
        return self._exec_in_container(
            image="repro-py:latest",
            command=[
                "pytest", "-v", "--tb=short",
                "-o", "cache_dir=/tmp/pytest_cache",
                "--noconftest",
                container_test_path,
            ],
            language="python",
            start_time=start,
            tar_bytes=[self._cached_python_base_tar(), self._test_file_tar(rel_test_path, test_code)],
            env=self._python_env(target_subdir, self.repo_dir),
        )

    @staticmethod
    def _python_env(target_subdir: str, repo_dir: Path | None = None) -> dict[str, str]:
        paths = ["/repo"]
        if repo_dir is None or (Path(repo_dir) / "sdk" / "python").is_dir():   # G3: no hard-coded foreign path
            paths.insert(0, "/repo/sdk/python")
        if target_subdir and target_subdir != ".":
            paths.insert(0, f"/repo/{Path(target_subdir).as_posix()}")
        return {"PYTHONPATH": ":".join(paths), "PYTHONDONTWRITEBYTECODE": "1"}

    # ----------------------------------------------------------------------- Go
    def _run_go(
        self,
        image: str,
        test_code: str,
        target_subdir: str,
        suspect_files: list[str] | None,
    ) -> SandboxResult:
        start = time.perf_counter()
        run_id = uuid.uuid4().hex[:8]

        module_root = find_go_module_root(self.repo_dir, target_subdir, suspect_files)
        if module_root is None:
            return self._env_error(
                "go", start,
                "go: go.mod file not found in the repository (looked at the target dir, "
                "suspect files and the whole repo). Kensho cannot run Go tests without a Go module.",
            )

        test_dir = resolve_go_test_dir(self.repo_dir, module_root, target_subdir, suspect_files)
        pkg_name = detect_go_package(self.repo_dir, test_dir)
        test_code = rewrite_package_clause(test_code, pkg_name)

        rel_test_path = (Path(test_dir) / f"repro_{run_id}_test.go").as_posix()
        pkg_path = module_relative_pkg(module_root, test_dir)
        container_workdir = "/repo" if module_root == "." else f"/repo/{module_root}"

        extra_dirs = local_replace_dirs(self.repo_dir, module_root)
        # The repo archive is built ONCE per sandbox and reused across retries/control runs (F2);
        # only the tiny generated-test archive changes.
        parts = [self._cached_go_base_tar(module_root, extra_dirs), self._test_file_tar(rel_test_path, test_code)]
        # `-mod=mod` lets Go add a requirement the generated test imports (it is only edited inside the throw-away
        # container). Without it Go stops with "updates to go.mod needed". Vendored repos keep their default.
        mod_flag = [] if (self.repo_dir / module_root / "vendor").is_dir() else ["-mod=mod"]
        go_cmd = ["go", "test", "-v", "-count=1", "-vet=off", *mod_flag, f"-gcflags={GO_FAST_GCFLAGS}", "-run", "TestRepro", pkg_path]
        run_timeout = max(self.timeout_sec, GO_TEST_MIN_TIMEOUT_SEC)

        def attempt() -> SandboxResult:
            return self._exec_in_container(
                image=image, command=go_cmd, language="go", start_time=start, tar_bytes=parts,
                env=self._go_env(offline=True), workdir=container_workdir, volumes=self._go_volumes(),
                mem_limit=_mem(), timeout_sec=run_timeout,
            )

        # Fast path: offline against the cached volumes.
        res = attempt()

        # If a module the GENERATED TEST imports is not cached yet, download it with the network ON.
        # The test file is part of this phase on purpose: its imports are exactly what is missing
        # (e.g. controller-runtime's fake client pulling json-patch). Then re-run offline.
        if res.exit_code != 0 and any(m in (res.stderr + res.stdout) for m in DEP_MISS_MARKERS):
            dep_error = self._prepare_go_deps(image, parts, container_workdir, pkg_path, compile_tests=True, mod_flag=mod_flag)
            if dep_error:
                return self._env_error("go", start, dep_error)
            res = attempt()
        res.warnings = list(self.warnings)
        return res

    @staticmethod
    def _go_env(offline: bool) -> dict[str, str]:
        env = {
            "GOPATH": "/go",
            "GOMODCACHE": "/gomod",
            "GOCACHE": "/gocache",
            "GOTOOLCHAIN": "auto",
            "GOFLAGS": "-buildvcs=false",
            "CGO_ENABLED": "0",
        }
        if offline:
            env["GOPROXY"] = "off"
        return env

    @staticmethod
    def _go_volumes() -> dict[str, dict[str, str]]:
        return {
            GO_MOD_VOLUME: {"bind": "/gomod", "mode": "rw"},
            GO_BUILD_VOLUME: {"bind": "/gocache", "mode": "rw"},
        }

    def _prepare_go_deps(self, image: str, tar_bytes, workdir: str, pkg_path: str, compile_tests: bool = False, mod_flag: list[str] | None = None) -> str | None:
        """Downloads modules AND pre-compiles the target package's dependencies (network on).

        Everything lands in persistent volumes, so the offline, time-limited test run only
        has to compile the generated test. Returns an error message on failure, else None.
        """
        container = None
        try:
            container = self.client.containers.create(
                image=image,
                command=["sh", "-c", (
                    f"go mod download && (go test -c -o /dev/null -vet=off {' '.join(mod_flag or [])} -gcflags='{GO_FAST_GCFLAGS}' {pkg_path} || true)"
                    if compile_tests else
                    f"go mod download && (go build -gcflags='{GO_FAST_GCFLAGS}' {pkg_path} || true)"
                )],
                working_dir=workdir,
                environment=self._go_env(offline=False),
                network_disabled=False,
                volumes=self._go_volumes(),
                nano_cpus=self._cpu_nanos(),
                mem_limit=_mem(),
                memswap_limit=_mem(),
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
            )
            self._put(container, tar_bytes)
            container.start()
            result = container.wait(timeout=GO_DEPS_TIMEOUT_SEC)
            if result.get("StatusCode", 1) != 0:
                logs = container.logs(stdout=True, stderr=True).decode("utf-8", errors="replace")
                return f"go mod download failed (exit {result.get('StatusCode')}):\n{logs[-3000:]}"
            return None
        except Exception as exc:  # noqa: BLE001
            return (
                f"Sandbox execution error while preparing Go dependencies: {exc}. "
                "Progress is cached in Docker volumes; run the command again to continue."
            )
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    pass

    def _cpu_nanos(self) -> int:
        """Give Go as many CPUs as Docker actually has (capped at 6); too many makes Docker refuse."""
        try:
            ncpu = int(self.client.info().get("NCPU", 2))
        except Exception:  # noqa: BLE001
            ncpu = 2
        cap = int(os.getenv("KENSHO_SANDBOX_CPUS", "6"))
        return max(2, min(ncpu, cap)) * 1_000_000_000

    def warm_go_cache(self, image: str) -> str | None:
        """One-time (cached) download + compile of every Go module in the repo.

        Called from `git kensho init` so later `issue`/`pr` runs only compile the generated test.
        Returns an error message, or None on success.
        """
        for mod in find_all_go_modules(self.repo_dir):
            workdir = "/repo" if mod == "." else f"/repo/{mod}"
            tar_bytes = self._build_go_tar(mod, local_replace_dirs(self.repo_dir, mod), None, "")
            err = self._prepare_go_deps(image, tar_bytes, workdir, "./...")
            if err:
                return f"[{mod}] {err}"
        return None

    # --------------------------------------------------------------------- tars
    @staticmethod
    def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
        info = tarfile.TarInfo(name=name)
        info.size = len(data)
        info.mtime = int(time.time())
        info.mode = 0o644
        tar.addfile(info, io.BytesIO(data))

    @staticmethod
    def _put(container, tar_bytes) -> None:
        for part in ([tar_bytes] if isinstance(tar_bytes, (bytes, bytearray)) else tar_bytes):
            container.put_archive("/repo", part)

    def _test_file_tar(self, rel_path: str, code: str) -> bytes:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            self._add_bytes(tar, rel_path, code.encode("utf-8"))
        return buf.getvalue()

    def _cached_go_base_tar(self, module_root: str, extra_dirs: list[str]) -> bytes:
        key = ("go", module_root, tuple(extra_dirs))
        if key not in self._tar_cache:
            self._tar_cache[key] = self._build_go_tar(module_root, extra_dirs, None, "")
        return self._tar_cache[key]

    def _cached_python_base_tar(self) -> bytes:
        if "py" not in self._tar_cache:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                self._add_tree(tar, ".", [0], keep_vendor=False)
            self._tar_cache["py"] = buf.getvalue()
        return self._tar_cache["py"]

    def _warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def _add_tree(self, tar: tarfile.TarFile, rel_root: str, budget: list[int], keep_vendor: bool, go: bool = False) -> None:
        base = self.repo_dir if rel_root in ("", ".") else self.repo_dir / rel_root
        if not base.exists():
            return
        for root, dirs, files in os.walk(base):
            dirs[:] = [d for d in dirs if (d not in SKIP_DIRS or (go and d in GO_KEEP_DIRS)) and (keep_vendor or d != "vendor")]
            for fname in files:
                full = Path(root) / fname
                try:
                    size = full.stat().st_size
                except OSError:
                    continue
                important = fname in ("go.mod", "go.sum") or fname.endswith(".go")
                if size > MAX_FILE_BYTES and not important:
                    continue
                if budget[0] + size > MAX_TAR_BYTES:
                    self._warn(f"Sandbox archive hit the {MAX_TAR_BYTES // 1_000_000} MB cap: some repo files were NOT copied, so the build may be incomplete (F1).")
                    return
                budget[0] += size
                tar.add(full, arcname=full.relative_to(self.repo_dir).as_posix())

    def _build_go_tar(
        self,
        module_root: str,
        extra_dirs: list[str],
        test_rel_path: str | None,
        test_code: str,
    ) -> bytes:
        """Ships the WHOLE Go module (plus locally replaced modules) so imports resolve."""
        buf = io.BytesIO()
        budget = [0]
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for rel in dict.fromkeys([module_root, *extra_dirs]):
                self._add_tree(tar, rel, budget, keep_vendor=True, go=True)
            for root_file in ("go.work", "go.work.sum"):
                if (self.repo_dir / root_file).is_file():
                    tar.add(self.repo_dir / root_file, arcname=root_file)
            if test_rel_path:
                self._add_bytes(tar, test_rel_path, test_code.encode("utf-8"))
        return buf.getvalue()

    def _build_python_tar(self, test_rel_path: str, test_code: str) -> bytes:
        """Ships the repo (minus junk/large files) plus the generated test."""
        buf = io.BytesIO()
        budget = [0]
        with tarfile.open(fileobj=buf, mode="w") as tar:
            self._add_tree(tar, ".", budget, keep_vendor=False)
            self._add_bytes(tar, test_rel_path, test_code.encode("utf-8"))
        return buf.getvalue()

    # ---------------------------------------------------------------- execution
    def _env_error(self, language: str, start: float, message: str) -> SandboxResult:
        return SandboxResult(
            language=language,
            exit_code=1,
            stdout="",
            stderr=message if "Sandbox execution error" in message else f"Sandbox setup error: {message}",
            duration_sec=round(time.perf_counter() - start, 2),
        )

    def _exec_in_container(self, *args, **kwargs) -> SandboxResult:
        """One automatic retry with a fresh Docker client if the container/daemon connection dropped mid-run."""
        res = self._exec_once(*args, **kwargs)
        if res.exit_code == 1 and res.stderr.startswith("Sandbox execution error") and any(t in res.stderr.lower() for t in TRANSIENT_DOCKER_ERRORS):
            self._client = None
            res = self._exec_once(*args, **kwargs)
            if res.stderr.startswith("Sandbox execution error"):
                res.stderr += "\n(Kensho already retried once: the Docker container kept resetting. Restart Docker Desktop and re-run.)"
        return res

    def _exec_once(
        self,
        image: str,
        command: list[str],
        language: str,
        start_time: float,
        tar_bytes: bytes,
        env: dict[str, str] | None = None,
        workdir: str = "/repo",
        volumes: dict | None = None,
        mem_limit: str = "1g",
        timeout_sec: int | None = None,
    ) -> SandboxResult:
        container = None
        try:
            container = self.client.containers.create(
                image=image,
                command=command,
                working_dir=workdir,
                environment=env or {},
                network_disabled=True,
                volumes=volumes,
                mem_limit=mem_limit,
                memswap_limit=mem_limit,
                nano_cpus=self._cpu_nanos(),  # 2 CPUs
                pids_limit=1024,  # generous: Go builds spawn many threads
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
            )
            self._put(container, tar_bytes)
            container.start()

            result = container.wait(timeout=timeout_sec or self.timeout_sec)
            exit_code = result.get("StatusCode", 1)
            stdout = container.logs(stdout=True, stderr=False).decode("utf-8", errors="replace")
            stderr = container.logs(stdout=False, stderr=True).decode("utf-8", errors="replace")
            duration = round(time.perf_counter() - start_time, 2)

            return SandboxResult(
                language=language,
                exit_code=exit_code,
                stdout=stdout[-6000:],
                stderr=stderr[-6000:],
                duration_sec=duration,
                warnings=list(self.warnings),
            )
        except Exception as e:
            duration = round(time.perf_counter() - start_time, 2)
            is_timeout = "timed out" in str(e).lower() or "read timeout" in str(e).lower()
            return SandboxResult(
                language=language,
                exit_code=124 if is_timeout else 1,
                stdout="",
                stderr=f"Sandbox execution error: {e}",
                duration_sec=duration,
                timed_out=is_timeout,
            )
        finally:
            if container is not None:
                try:
                    container.remove(force=True)
                except Exception:
                    pass