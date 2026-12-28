from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from .config import (
    ARTIFACT_KINDS,
    CACHE_PATHS,
    FRONTEND_DIRS,
    LOCKFILES,
    PYTHON_MARKERS,
    TOOL_CACHE_DIRS,
    Profile,
)
from .files import THUMBNAIL_DIRS, check_selected_file, check_selected_files, open_directory
from .models import Candidate, Target, TidyError
from .safety import (
    ProcessView,
    cache_link_check,
    check_cargo_settings,
    check_launchers,
    validate_identity,
)
from .scanner import inspect, is_regular_file


def run_command(
    argv: list[str], *, cwd: Path, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )


class Handler:
    def __init__(self, profile: Profile):
        self.profile = profile

    def discover(self) -> list[Target]:
        return list(self.profile.targets)

    def inspect(self, target: Target) -> Candidate:
        return inspect(target)

    def preflight(self, candidate: Candidate, processes: ProcessView) -> list[str]:
        if not candidate.eligible:
            raise TidyError(candidate.reason)
        target = candidate.target
        validate_identity(candidate)
        if any(
            target.path == p or p in target.path.parents or target.path in p.parents
            for p in self.profile.exclude
        ):
            raise TidyError("Target overlaps an exclusion")
        fresh = self.inspect(target)
        if not fresh.eligible:
            raise TidyError(fresh.reason)
        processes.check(target)
        self.check_layout(target)
        if target.kind == "cargo":
            check_cargo_settings(target.path, self.profile.home)
            check_launchers(target.path, self.profile.home)
        if target.kind == "uv":
            cache_link_check(target.path, self.profile.home)
        if candidate.files:
            check_selected_files(candidate)
            return [
                "internal:unlink-selected-cache-files",
                *(str(target.path / entry.path) for entry in candidate.files),
            ]
        return self.preview(target)

    def check_layout(self, target: Target) -> None:
        path = target.path
        names = {p.name for p in path.iterdir()}
        if target.kind in CACHE_PATHS:
            expected = self.profile.home / CACHE_PATHS[target.kind]
            if target.kind in {"thumbnails", "imager"} and path != expected:
                raise TidyError("Desktop cleanup supports only the standard user cache location")
        if target.kind == "npm":
            if path.name != "_cacache" or not names <= {
                "content-v2",
                "index-v5",
                "tmp",
                "CACHEDIR.TAG",
            }:
                raise TidyError("Unrecognized npm cache layout")
            # npm receives the parent directory, so verify its canonical identity too.
            if path.parent.resolve() != path.parent:
                raise TidyError("npm cache parent is not canonical")
        elif target.kind == "uv":
            if "CACHEDIR.TAG" not in names:
                raise TidyError(
                    "Missing uv cache marker; cannot identify this directory as a uv cache"
                )
            if (path / "CACHEDIR.TAG").read_bytes()[
                :43
            ] != b"Signature: 8a477f597d28d172789f06886806bc55":
                raise TidyError("Invalid uv cache marker")
            if any(
                name not in {"CACHEDIR.TAG", ".gitignore", ".lock"}
                and not re.fullmatch(
                    r"(?:archive|wheels|sdists|simple|interpreter|environments|builds|git|flat-index|index|files)-v\d+",
                    name,
                )
                for name in names
            ):
                raise TidyError("Unrecognized uv cache bucket; review before clearing")
        elif target.kind == "pip":
            if not names <= {"http", "http-v2", "wheels", "selfcheck"}:
                raise TidyError("Unrecognized pip cache layout")
        elif target.kind == "cargo":
            self.check_cargo(path, names)
        elif target.kind == "thumbnails":
            if not names <= THUMBNAIL_DIRS:
                raise TidyError("Unrecognized thumbnail cache layout")
            for current, dirs, files in os.walk(path, followlinks=False):
                if (
                    Path(current).relative_to(path).parts[:1] != ("fail",)
                    and Path(current) != path
                    and dirs
                ):
                    raise TidyError("Unexpected nested thumbnail directory")
                for name in files:
                    if not name.endswith(".png"):
                        raise TidyError("Non-thumbnail file in cache; review required")
        elif target.kind == "imager":
            if any(
                name != "lastdownload.cache" and not re.fullmatch(r"oslistcache\d+", name)
                for name in names
            ):
                raise TidyError(
                    "Unsupported Imager layout; only download and OS-list metadata are recognized"
                )
            if "lastdownload.cache" in names and not (path / "lastdownload.cache").is_file():
                raise TidyError("Imager download is not a regular file")
            if any(name != "lastdownload.cache" and not (path / name).is_dir() for name in names):
                raise TidyError("Unexpected Imager OS-list metadata layout")
        elif target.kind in ARTIFACT_KINDS:
            self.check_artifact(target)
        else:
            raise TidyError("Report-only target; no cleanup handler")

    def check_cargo(self, path: Path, names: set[str]) -> None:
        manifest = path.parent / "Cargo.toml"
        if path.name != "target" or manifest.is_symlink() or not manifest.is_file():
            raise TidyError("Expected target beside a regular Cargo.toml")
        allowed = {
            ".rustc_info.json",
            "CACHEDIR.TAG",
            ".rustdoc_fingerprint.json",
            "debug",
            "release",
            "doc",
            "package",
            "tmp",
            "rls",
            "nextest",
        }
        for name in names - allowed:
            # Rust target triples contain at least two hyphens; rust-analyzer writes flycheckN.
            known = name.count("-") >= 2 or re.fullmatch(r"flycheck\d+", name)
            if not known or not (path / name).is_dir():
                raise TidyError("Unrecognized file in build output; preserve for review")
        if not ({".rustc_info.json", "CACHEDIR.TAG"} & names):
            raise TidyError("No Cargo output marker; generated contents cannot be verified")
        if (
            "CACHEDIR.TAG" in names
            and (path / "CACHEDIR.TAG").read_bytes()[:43]
            != b"Signature: 8a477f597d28d172789f06886806bc55"
        ):
            raise TidyError("Invalid Cargo cache marker; preserve for review")
        for current, _, files in os.walk(path, followlinks=False):
            if "Cargo.toml" in files or "Cargo.lock" in files:
                raise TidyError("Project files found inside build output")
        self.check_untracked(path.parent, "target")

    def check_artifact(self, target: Target) -> None:
        path = target.path
        if path.is_symlink() or not path.is_dir():
            raise TidyError("Artifact is not a real directory")
        parent = path.parent
        name = path.name
        if target.kind == "node_modules":
            if name != "node_modules" or not is_regular_file(parent / "package.json"):
                raise TidyError("Expected node_modules beside a regular package.json")
            if not any(is_regular_file(parent / lock) for lock in LOCKFILES):
                raise TidyError(
                    "No lockfile beside node_modules; reinstall may not be reproducible"
                )
        elif target.kind == "venv":
            if name not in {".venv", "venv"} or not is_regular_file(path / "pyvenv.cfg"):
                raise TidyError("Expected a virtual environment containing pyvenv.cfg")
        elif target.kind == "tool_cache":
            if name not in TOOL_CACHE_DIRS or not any(
                is_regular_file(parent / marker) for marker in PYTHON_MARKERS
            ):
                raise TidyError("Expected a Python tool cache beside a project marker")
        elif target.kind == "frontend_cache":
            if name not in FRONTEND_DIRS or not is_regular_file(parent / "package.json"):
                raise TidyError("Expected a frontend build directory beside package.json")
        else:
            raise TidyError("Report-only target; no cleanup handler")
        self.check_untracked(parent, name)

    def check_git_untracked(self, project: Path, folder: str) -> None:
        git = shutil.which("git")
        if not git:
            raise TidyError("git is required to check tracked files before cleanup")
        # -C alone does not override an inherited index, repository or worktree.
        # Ignore global/system configuration and all injected Git options while
        # retaining repository-local config needed by ordinary linked worktrees.
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_SYSTEM=os.devnull,
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_OPTIONAL_LOCKS="0",
            GIT_TERMINAL_PROMPT="0",
            GIT_LITERAL_PATHSPECS="1",
        )
        # Repository-local core.fsmonitor names a program that ls-files would run.
        inspect_git = [git, "-c", "core.fsmonitor=false", "-C", str(project)]
        repo = run_command([*inspect_git, "rev-parse", "--show-toplevel"], cwd=project, env=env)
        if repo.returncode:
            raise TidyError("Project is not in an inspectable Git repository")
        root = Path(repo.stdout.removesuffix("\n"))
        try:
            valid = root.is_absolute() and root.resolve(strict=True) == root
        except (OSError, RuntimeError) as exc:
            raise TidyError("Cannot verify Git worktree root; cleanup blocked") from exc
        if not valid or not project.is_relative_to(root):
            raise TidyError("Git worktree does not contain the project; cleanup blocked")
        tracked = run_command([*inspect_git, "ls-files", "-z", "--", folder], cwd=project, env=env)
        if tracked.returncode or tracked.stdout:
            raise TidyError("Tracked files or Git inspection failure; cleanup blocked")

    def check_untracked(self, project: Path, folder: str) -> None:
        self.check_git_untracked(project, folder)
        # ls-files only sees the parent index. A clone inside the artifact has its own
        # commits, and deleting that .git directory cannot be restored from the lockfile.
        nested = self.find_nested_git(project / folder)
        if nested is not None:
            raise TidyError(
                f"Nested Git repository at {nested}; cleanup blocked so its history is preserved"
            )

    @staticmethod
    def find_nested_git(folder: Path) -> Path | None:
        def abort(exc: OSError) -> None:
            raise TidyError(
                "Could not verify the absence of a nested Git repository; cleanup blocked"
            ) from exc

        for current, dirs, files in os.walk(folder, followlinks=False, onerror=abort):
            if ".git" in files or ".git" in dirs:
                return Path(current) / ".git"
            # A bare clone stores its history directly, without a .git entry.
            # Conservatively preserve recognizable repository layouts as well.
            if "HEAD" in files and {"objects", "refs"} <= set(dirs):
                return Path(current)
            kept: list[str] = []
            for name in dirs:
                child = Path(current) / name
                try:
                    linked = child.is_symlink()
                except OSError as exc:
                    abort(exc)
                if not linked:
                    kept.append(name)
            dirs[:] = kept
        return None

    def preview(self, target: Target) -> list[str]:
        path = str(target.path)
        if target.kind == "npm":
            return [
                self.tool("npm"),
                "cache",
                "clean",
                "--force",
                "--cache",
                str(target.path.parent),
                "--logs-max=0",
                "--update-notifier=false",
            ]
        if target.kind == "uv":
            return [
                self.tool("uv"),
                "--no-config",
                "--offline",
                "cache",
                "clean",
                "--cache-dir",
                path,
            ]
        if target.kind == "pip":
            binary = shutil.which("pip3") or shutil.which("pip")
            if binary:
                prefix = [binary]
            elif importlib.util.find_spec("pip") is not None:
                prefix = [sys.executable, "-m", "pip"]
            else:
                raise TidyError("pip is unavailable in this Python interpreter")
            return [
                *prefix,
                "--isolated",
                "--disable-pip-version-check",
                "--cache-dir",
                path,
                "cache",
                "purge",
            ]
        if target.kind == "cargo":
            # The override pins both artifact and intermediate directories even
            # on newer Cargo versions that support a separate build directory.
            return [
                self.tool("cargo"),
                "clean",
                "--frozen",
                "--manifest-path",
                str(target.path.parent / "Cargo.toml"),
                "--target-dir",
                path,
                "--config",
                "build.build-dir=" + json.dumps(path),
            ]
        if target.kind in {"thumbnails", "imager"}:
            return ["internal:unlink-recognized-cache-files", path]
        if target.kind in ARTIFACT_KINDS:
            return ["internal:unlink-artifact-tree", path]
        raise TidyError("Report-only target")

    @staticmethod
    def tool(name: str) -> str:
        value = shutil.which(name)
        if not value:
            raise TidyError(f"Required tool is missing: {name}")
        return value

    def execute(self, candidate: Candidate, command: list[str]) -> int:
        validate_identity(candidate)
        self.check_layout(candidate.target)
        if candidate.files:
            check_selected_files(candidate)
            for entry in candidate.files:
                with open_directory(candidate, entry.path.parent) as fd:
                    check_selected_file(candidate, entry, fd)
                    os.unlink(entry.path.name, dir_fd=fd)
            return 0
        if candidate.target.kind in {"thumbnails", "imager"}:
            self.unlink_desktop(candidate)
            return 0
        if candidate.target.kind in ARTIFACT_KINDS:
            self.unlink_artifact(candidate)
            return 0
        # Remove unrelated package-manager configuration from the child, and
        # avoid writing npm logs outside the selected cache.
        env = dict(os.environ)
        if candidate.target.kind == "npm":
            env = {k: v for k, v in env.items() if not k.lower().startswith("npm_config_")}
            # npm rejects loading the same file as both user and global config.
            with tempfile.TemporaryDirectory(prefix="workstation-tidy-npm-") as directory:
                for name in ("user", "global"):
                    path = Path(directory) / name
                    path.touch()
                    env[f"NPM_CONFIG_{name.upper()}CONFIG"] = str(path)
                return run_command(command, cwd=Path(directory), env=env).returncode
        result = run_command(command, cwd=candidate.target.path.parent, env=env)
        return result.returncode

    @staticmethod
    def unlink_desktop(candidate: Candidate) -> None:
        path = candidate.target.path
        root = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

        def unlink_tree(fd: int, device: int) -> None:
            for name in os.listdir(fd):
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if entry.st_dev != device or entry.st_uid != os.getuid():
                    raise TidyError("Cache ownership or filesystem changed")
                if stat.S_ISDIR(entry.st_mode):
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        unlink_tree(child, device)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(entry.st_mode):
                    allowed = (
                        name == "lastdownload.cache"
                        if candidate.target.kind == "imager"
                        else name.endswith(".png")
                    )
                    if not allowed:
                        raise TidyError("Unexpected cache file appeared; stopped")
                    os.unlink(name, dir_fd=fd)
                else:
                    raise TidyError("Cache entry changed; stopped")

        try:
            info = os.fstat(root)
            if (info.st_dev, info.st_ino) != candidate.identity:
                raise TidyError("Cache directory identity changed")
            if candidate.target.kind == "imager":
                # Keep OS-list metadata; only the downloaded image is selected.
                try:
                    entry = os.stat("lastdownload.cache", dir_fd=root, follow_symlinks=False)
                except FileNotFoundError:
                    return
                if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.getuid():
                    raise TidyError("Imager cache file changed; stopped")
                os.unlink("lastdownload.cache", dir_fd=root)
            else:
                unlink_tree(root, info.st_dev)
        finally:
            os.close(root)

    @staticmethod
    def unlink_artifact(candidate: Candidate) -> None:
        """Remove an artifact tree, unlinking symlinks without following them."""
        path = candidate.target.path
        root = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)

        def unlink_tree(fd: int, device: int) -> None:
            for name in os.listdir(fd):
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if entry.st_uid != os.getuid():
                    raise TidyError("Artifact ownership changed")
                if stat.S_ISLNK(entry.st_mode):
                    os.unlink(name, dir_fd=fd)
                    continue
                if entry.st_dev != device:
                    raise TidyError("Artifact filesystem changed")
                if stat.S_ISDIR(entry.st_mode):
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        unlink_tree(child, device)
                    finally:
                        os.close(child)
                    os.rmdir(name, dir_fd=fd)
                elif stat.S_ISREG(entry.st_mode):
                    os.unlink(name, dir_fd=fd)
                else:
                    raise TidyError("Special file present; cleanup stopped")

        try:
            info = os.fstat(root)
            if (info.st_dev, info.st_ino) != candidate.identity:
                raise TidyError("Artifact directory identity changed")
            unlink_tree(root, info.st_dev)
        finally:
            os.close(root)
        try:
            os.rmdir(path)
        except OSError as exc:
            raise TidyError(
                f"Artifact directory could not be removed: {exc.strerror or exc}"
            ) from exc

    @staticmethod
    def has_payload(target: Target) -> bool:
        if not target.path.exists():
            return False
        if target.kind in ARTIFACT_KINDS:
            try:
                return any(target.path.iterdir())
            except OSError:
                return True
        if target.kind == "imager":
            return os.path.lexists(target.path / "lastdownload.cache")
        ignored = {"CACHEDIR.TAG", ".lock", ".gitignore"}
        for current, dirs, files in os.walk(target.path, followlinks=False):
            if target.kind == "pip" and Path(current) == target.path:
                dirs[:] = [d for d in dirs if d != "selfcheck"]
            if any(name not in ignored for name in files):
                return True
            if any((Path(current) / d).is_symlink() for d in dirs):
                return True
        return False
