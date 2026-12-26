"""Opt-in local auto-commit for chosen document folders, with zero hook/signing bypass.

The switch lives solely on this computer (`settings_dir() / "auto-commit.toml"`), never in
any git-tracked file. Candidate files are read ONCE into memory; the exact bytes scanned for
secrets and key patterns are written with `git hash-object -w --stdin` into a temporary
`GIT_INDEX_FILE`, so checked bytes and committed bytes are identical and pre-staged files
outside the folder are never touched. Never pushes.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

from kagkit.adapters.vcs.trust import settings_dir
from kagkit.domain import key_files, redaction

_CONFIG_NAME = "auto-commit.toml"
_IN_PROGRESS = ("MERGE_HEAD", "REBASE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD", "BISECT_LOG")
_DOC_SUFFIXES = frozenset({".md", ".markdown", ".txt", ".rst", ".adoc", ".org"})
_MAX_FILE_BYTES = 1_048_576
_TOML_ESCAPE = str.maketrans({"\x5c": "\x5c\x5c", '"': '\x5c"'})


@dataclass(frozen=True)
class AutoCommitResult:
    """Outcome of one folder auto-commit attempt."""

    committed: bool
    commit: str = ""
    files: tuple[str, ...] = ()
    skipped: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    reason: str = ""


def _config_path() -> Path:
    return settings_dir() / _CONFIG_NAME


def _read_entries() -> list[tuple[str, str]]:
    try:
        data = tomllib.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    raw = data.get("folders")
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, str]] = []
    for item in raw:
        if (
            isinstance(item, dict)
            and item.get("enabled") is True
            and isinstance(item.get("repo"), str)
            and isinstance(item.get("folder"), str)
        ):
            out.append((str(Path(item["repo"]).resolve()), str(Path(item["folder"]).resolve())))
    return out


def _write_entries(entries: list[tuple[str, str]]) -> None:
    target = _config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    blocks = []
    for repo, folder in sorted(set(entries)):
        r_esc = repo.translate(_TOML_ESCAPE)
        f_esc = folder.translate(_TOML_ESCAPE)
        blocks.append(f'[[folders]]\nrepo = "{r_esc}"\nfolder = "{f_esc}"\nenabled = true\n')
    fd, tmp_name = tempfile.mkstemp(prefix=".auto-commit-", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("\n".join(blocks))
        os.replace(tmp_name, target)
    except OSError:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def is_auto_commit_enabled(repo: Path | str, folder: Path | str) -> bool:
    """True only when this computer explicitly enabled auto-commit for `(repo, folder)`."""
    key = (str(Path(repo).resolve()), str(Path(folder).resolve()))
    return key in _read_entries()


def set_auto_commit(repo: Path | str, folder: Path | str, enabled: bool) -> None:
    """Enable or disable local auto-commit for `(repo, folder)` on this computer."""
    key = (str(Path(repo).resolve()), str(Path(folder).resolve()))
    current = set(_read_entries())
    if enabled:
        current.add(key)
    else:
        current.discard(key)
    _write_entries(sorted(current))


def list_auto_commit() -> list[tuple[str, str]]:
    """Sorted `(repo, folder)` pairs enabled for local auto-commit."""
    return sorted(set(_read_entries()))


def _git(repo: Path, args: list[str], *, env: dict[str, str] | None = None, input_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    run_env = os.environ.copy() if env is None else env
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=run_env,
        input=input_bytes,
        capture_output=True,
        check=False,
    )


def _git_dir(repo: Path) -> Path | None:
    dot_git = repo / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        try:
            text = dot_git.read_text(encoding="utf-8").strip()
        except OSError:
            return None
        if text.startswith("gitdir:"):
            raw = text[len("gitdir:"):].strip()
            candidate = Path(raw)
            return candidate if candidate.is_absolute() else (repo / candidate).resolve()
    return None


def _active_hook(repo: Path, git_dir: Path) -> str:
    custom = _git(repo, ["config", "--get", "core.hooksPath"]).stdout.decode("utf-8", "replace").strip()
    hooks_dir = (Path(custom) if Path(custom).is_absolute() else repo / custom) if custom else git_dir / "hooks"
    for name in ("pre-commit", "commit-msg"):
        hook = hooks_dir / name
        if hook.is_file() and os.access(hook, os.X_OK):
            return name
    return ""


def _requires_signing(repo: Path) -> bool:
    cp = _git(repo, ["config", "--get", "--bool", "commit.gpgsign"])
    return cp.returncode == 0 and cp.stdout.decode("utf-8", "replace").strip().lower() == "true"


def _safety_stop(repo: Path) -> tuple[str, str, str]:
    """Return `(branch, head_sha, stop_reason)`."""
    git_dir = _git_dir(repo)
    if git_dir is None:
        return "", "", "auto-commit skipped: cannot locate git metadata"
    for marker in _IN_PROGRESS:
        if (git_dir / marker).exists():
            return "", "", f"auto-commit skipped: repository has {marker} in progress"
    br = _git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = br.stdout.decode("utf-8", "replace").strip()
    if br.returncode != 0 or not branch:
        return "", "", "auto-commit skipped: repository is not on a branch (detached HEAD)"
    head_cp = _git(repo, ["rev-parse", "--verify", "--quiet", "HEAD"])
    head_sha = head_cp.stdout.decode("utf-8", "replace").strip()
    if head_cp.returncode != 0 or not head_sha:
        return "", "", "auto-commit skipped: repository has no initial commit yet"
    if hook := _active_hook(repo, git_dir):
        return "", "", f"auto-commit skipped: active {hook} hook is configured; commit manually"
    if _requires_signing(repo):
        return "", "", "auto-commit skipped: repository requires commit signing (commit.gpgsign=true)"
    return branch, head_sha, ""


def _status_entries(repo: Path, rel_folder: str) -> tuple[list[str], list[str]]:
    """Return `(candidate_paths, deleted_paths)` strictly inside `rel_folder`."""
    cp = _git(repo, ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--", rel_folder])
    if cp.returncode != 0:
        return [], []
    candidates: list[str] = []
    deleted: list[str] = []
    parts = cp.stdout.decode("utf-8", "surrogateescape").split("\0")
    idx = 0
    while idx < len(parts):
        entry = parts[idx]
        idx += 1
        if len(entry) < 4:
            continue
        code, rel = entry[:2], entry[3:]
        if "R" in code or "C" in code:
            idx += 1
        if "D" in code:
            deleted.append(rel)
            continue
        candidates.append(rel)
    return candidates, deleted


def _scan_candidates(
    repo: Path,
    folder: Path,
    candidates: list[str],
) -> tuple[list[tuple[str, bytes]], list[str], str]:
    """Read and inspect candidate documents once. Returns `(approved, skipped, stop_reason)`."""
    repo_root = repo.resolve()
    folder_root = folder.resolve()
    approved: list[tuple[str, bytes]] = []
    skipped: list[str] = []
    for rel in sorted(set(candidates)):
        full = repo_root / rel
        if full.is_symlink():
            skipped.append(rel)
            continue
        try:
            resolved = full.resolve()
        except OSError:
            skipped.append(rel)
            continue
        if not resolved.is_file() or not resolved.is_relative_to(folder_root) or not resolved.is_relative_to(repo_root):
            skipped.append(rel)
            continue
        if key_files.named(rel):
            return [], skipped, f"auto-commit stopped: refused key/secret file {rel}"
        if resolved.suffix.lower() not in _DOC_SUFFIXES:
            skipped.append(rel)
            continue
        if _git(repo, ["check-ignore", "-q", "--", rel]).returncode == 0:
            skipped.append(rel)
            continue
        try:
            data = resolved.read_bytes()
        except OSError:
            skipped.append(rel)
            continue
        if len(data) > _MAX_FILE_BYTES:
            skipped.append(rel)
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            skipped.append(rel)
            continue
        if redaction.find_values(text, code=False):
            return [], skipped, f"auto-commit stopped: potential secret found in {rel}"
        approved.append((rel, data))
    return approved, skipped, ""


def _commit_blobs(repo: Path, branch: str, head_sha: str, approved: list[tuple[str, bytes]]) -> tuple[str, str]:
    """Write exact verified bytes via temp `GIT_INDEX_FILE` and advance `refs/heads/<branch>`."""
    with tempfile.TemporaryDirectory(prefix="anc-autocommit-") as tmp:
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = str(Path(tmp) / "index")
        if _git(repo, ["read-tree", head_sha], env=env).returncode != 0:
            return "", "could not initialize temporary git index"
        committed_names: list[str] = []
        for rel, data in approved:
            hashed = _git(repo, ["hash-object", "-w", "--stdin"], env=env, input_bytes=data)
            oid = hashed.stdout.decode("utf-8", "replace").strip()
            if hashed.returncode != 0 or not oid:
                return "", f"could not store verified object for {rel}"
            upd = _git(repo, ["update-index", "--add", "--cacheinfo", f"100644,{oid},{rel}"], env=env)
            if upd.returncode != 0:
                return "", f"could not stage verified object for {rel}"
            committed_names.append(rel)
        tree_cp = _git(repo, ["write-tree"], env=env)
        new_tree = tree_cp.stdout.decode("utf-8", "replace").strip()
        head_tree = _git(repo, ["rev-parse", f"{head_sha}^{{tree}}"]).stdout.decode("utf-8", "replace").strip()
        if tree_cp.returncode != 0 or not new_tree:
            return "", "could not write git tree"
        if new_tree == head_tree:
            return "", ""
        body_lines = "\n".join(f"- {name}" for name in committed_names)
        msg = f"docs: auto-commit by AnchorWiki\n\nFiles:\n{body_lines}\n"
        made = _git(repo, ["commit-tree", new_tree, "-p", head_sha, "-m", msg], env=env)
        new_sha = made.stdout.decode("utf-8", "replace").strip()
        if made.returncode != 0 or not new_sha:
            return "", made.stderr.decode("utf-8", "replace").strip() or "could not create commit"
        moved = _git(repo, ["update-ref", f"refs/heads/{branch}", new_sha, head_sha])
        if moved.returncode != 0:
            return "", "branch moved during auto-commit; nothing was overwritten"
        return new_sha, ""


def auto_commit_folder(repo: Path | str, folder: Path | str) -> AutoCommitResult:
    """Commit approved document changes inside `folder` locally when enabled on this computer."""
    repo_path = Path(repo).resolve()
    folder_path = Path(folder).resolve()
    if not is_auto_commit_enabled(repo_path, folder_path):
        return AutoCommitResult(False, reason="auto-commit is disabled for this folder on this computer")
    try:
        rel_folder = folder_path.relative_to(repo_path).as_posix()
    except ValueError:
        return AutoCommitResult(False, reason="folder is outside the repository root")
    branch, head_sha, stop = _safety_stop(repo_path)
    if stop:
        return AutoCommitResult(False, reason=stop)
    candidates, deleted = _status_entries(repo_path, rel_folder)
    approved, skipped, scan_stop = _scan_candidates(repo_path, folder_path, candidates)
    if scan_stop:
        return AutoCommitResult(False, skipped=tuple(skipped), deleted=tuple(deleted), reason=scan_stop)
    if not approved:
        return AutoCommitResult(False, skipped=tuple(skipped), deleted=tuple(deleted))
    commit_sha, err = _commit_blobs(repo_path, branch, head_sha, approved)
    if err:
        return AutoCommitResult(False, skipped=tuple(skipped), deleted=tuple(deleted), reason=err)
    if not commit_sha:
        return AutoCommitResult(False, skipped=tuple(skipped), deleted=tuple(deleted))
    return AutoCommitResult(
        True,
        commit=commit_sha,
        files=tuple(rel for rel, _ in approved),
        skipped=tuple(skipped),
        deleted=tuple(deleted),
    )


__all__ = [
    "AutoCommitResult",
    "auto_commit_folder",
    "is_auto_commit_enabled",
    "list_auto_commit",
    "set_auto_commit",
]
