"""Filesystem adapter implementing WorkspaceFS."""

from __future__ import annotations

import json
import re
import os
import shutil
import tempfile
import threading
import tomllib
from contextlib import suppress
from collections.abc import Callable, Sequence
from os.path import exists, isdir, isfile  # those of Path stop with an error below a closed folder
from pathlib import Path
from typing import Any

from kagkit.adapters.system.any_link import is_link
from kagkit.adapters.cache._paths import NO_WRITING, default_cache_dir, kept_name
from kagkit.adapters.system.file_lock import take_lock
from kagkit.adapters.system.may_open import can_enter, can_list
from kagkit.adapters.peers import identity_lines
from kagkit.adapters.vcs.inside import KB_FOLDERS, inside, refuse_kb_link
from kagkit.adapters.vcs.trust import in_powershell, quoted, shown
from kagkit.adapters.yaml_text import read_kag_yaml
from kagkit.domain.layer_rules import REQUIRED_LAYERS
from kagkit.domain.model import KBConfig




def is_closed(place: Path) -> bool:
    """True when this folder or file is there, or may be there, and the permissions keep this user out. It is not gone."""
    try:
        place.stat()
    except PermissionError:  # a folder above is closed
        return True
    except (OSError, ValueError):
        return False
    return not within_reach(place)


def within_reach(place: Path) -> bool:
    """False when nothing in this folder or file can be read here: it is away, or neither listing nor entering it is allowed.

    A folder that allows one of the two is within reach: what it hides may decide how the rest is to be read.
    """
    try:
        place.stat()
        return can_list(place) or can_enter(place) if place.is_dir() else os.access(place, os.R_OK) or os.access(place, os.X_OK)
    except (OSError, ValueError):
        return False


def is_here(place: Path) -> bool:
    """A folder or a file within reach. A named pipe or a device in its place is none."""
    return within_reach(place) and (place.is_dir() or place.is_file())


def is_empty(place: Path) -> bool:
    """A folder that can be listed and holds nothing at all: what is left of a disk that is not connected looks like this."""
    try:
        with os.scandir(place) as entries:
            return next(entries, None) is None
    except (OSError, ValueError):
        return False


def pack_line(packs: Sequence[str]) -> str:
    """How `kb.toml` names its packs: one as a plain string, which every version reads."""
    return f'pack = "{packs[0]}"' if len(packs) == 1 else f"pack = {json.dumps(list(packs), ensure_ascii=False)}"


_PACK_LINE = re.compile(r"""^pack[ \t]*=[ \t]*(?:"[^"\n]*"|'[^'\n]*'|\[[^\]]*\])""", re.MULTILINE)


def with_packs(text: str, packs: Sequence[str]) -> str:
    """`kb.toml` with other packs and every other character as it was. ValueError when that cannot be done safely."""
    line = pack_line(packs)
    changed, count = _PACK_LINE.subn(lambda _: line, text, count=1)
    before, after = tomllib.loads(text), tomllib.loads(changed) if count else {}
    if after != {**before, **tomllib.loads(line)}:
        raise ValueError(f"kb.toml: the line `pack = ...` is written in a way that is not changed here; write this yourself: {line}")
    return changed


class LocalFS:
    def __init__(self, repo_root: Path | None = None, redirects: dict[str, str] | None = None) -> None:
        self.redirects = redirects or {}
        self.repo_root = (repo_root or Path(__file__).resolve().parents[2]).resolve()

    def read_text(self, path: str) -> str:
        return Path(path).read_text(encoding="utf-8")

    def write_text(self, path: str, text: str) -> None:
        target = Path(path)
        if target.is_symlink():
            raise ValueError(f"{target} is a link; not writing to what it points at")
        target.parent.mkdir(parents=True, exist_ok=True)
        normalized = text.replace("\r\n", "\n")
        target.write_text(normalized, encoding="utf-8", newline="\n")

    def exists(self, path: str) -> bool:
        return exists(path)

    def is_dir(self, path: str) -> bool:
        return isdir(path)

    def is_empty(self, path: str) -> bool:
        return is_empty(Path(path))

    def can_be_read(self, path: str) -> bool:
        """A folder that can be listed, or a file that can be opened. Nothing else is opened: a named pipe would wait for ever."""
        place = Path(path)
        try:
            if not place.is_dir() and not place.is_file():
                return False
            with os.scandir(place) if place.is_dir() else place.open("rb"):
                return True
        except OSError:
            return False

    def mkdir(self, path: str) -> None:
        Path(path).mkdir(parents=True, exist_ok=True)

    def list_files(self, root: str, pattern: str = "*") -> list[str]:
        base = Path(root)
        if not exists(base):
            return []
        if isfile(base):
            return [str(base)]
        return sorted(
            str(p)
            for p in inside(base, base.rglob(pattern))
            if p.is_file() and "__pycache__" not in p.parts
        )

    def read_kb_config(self, kb_dir: str) -> KBConfig:
        for name in KB_FOLDERS:
            refuse_kb_link(Path(kb_dir), name)
        cfg_path = Path(kb_dir) / "kb.toml"
        try:
            text = cfg_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise FileNotFoundError(
                f"there is no knowledge base in {shown(kb_dir, 300)}: it holds no kb.toml. To make one there: "
                f"uv run scripts/init.py --pack <pack> --kb {quoted(kb_dir)}{in_powershell(kb_dir)}"
            ) from None
        from kagkit.adapters.store.kb_toml import kb_config  # a command without the packages still starts, and says so

        return kb_config(tomllib.loads(text), cfg_path)

    def write_kb_config(self, kb_dir: str, cfg: KBConfig) -> None:
        content = (
            f"{pack_line(cfg.pack)}\n"
            f'store = "{cfg.store}"\n'
            f'codec = "{cfg.codec}"\n'
            f'cache = "{cfg.cache}"\n'
        )
        if cfg.refresh:  # JSON writes a line of printable characters as TOML reads it
            content += f"refresh = {json.dumps(cfg.refresh, ensure_ascii=False)}\n"
        if cfg.team:
            content += "team = true\n"
        if cfg.identity.id:
            content += f"\n[kb]\n{identity_lines(cfg.identity)}"
        self.write_text(str(Path(kb_dir) / "kb.toml"), content)

    def read_json(self, path: str) -> Any:
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def read_yaml(self, path: str) -> dict[str, Any]:
        return read_kag_yaml(self.read_text(path), path)

    def write_json(self, path: str, data: Any) -> None:
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self.replace_text(path, text)

    def write_note(self, kb_dir: str, name: str, data: Any) -> None:
        """A file in `.state` of the KB, or in the cache folder of the user where the KB can only be read."""
        try:
            self.write_json(str(Path(kb_dir) / ".state" / name), data)
        except OSError as exc:
            if exc.errno not in NO_WRITING:
                raise
            own = self._own_note(kb_dir, name)
            own.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.write_json(str(own), data)

    def read_notes(self, kb_dir: str, name: str) -> list[Any]:
        """What both places hold of it. One that is not there, or is no JSON, is left out."""
        found = []
        for path in (Path(kb_dir) / ".state" / name, self._own_note(kb_dir, name)):
            with suppress(OSError, ValueError):
                found.append(self.read_json(str(path)))
        return found

    @staticmethod
    def _own_note(kb_dir: str, name: str) -> Path:
        return default_cache_dir() / "notes" / kept_name(Path(kb_dir)) / name

    def replace_text(self, path: str, text: str) -> None:
        """Write through a temporary file and a rename: the old content or the new, never half."""
        temporary = f"{path}.{os.getpid()}-{threading.get_ident()}.tmp"  # two writers must not share one
        try:
            self.write_text(temporary, text)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def create_private(self, path: str, data: bytes) -> bool:
        """A new file for this user alone, in a folder for this user alone. False: there is one already."""
        target = Path(path)
        target.parent.mkdir(mode=0o700, exist_ok=True)
        try:
            handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        except FileExistsError:
            return False
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        return True

    def exchange_bytes(self, path: str, before: bytes, after: bytes) -> bool:
        """Replace a file that still holds `before`, keeping who may read it. False: it changed, and is left alone."""
        target = Path(path)
        if target.is_symlink():
            raise ValueError(f"{target} is a link; not writing to what it points at")
        handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".", suffix=".tmp")
        try:
            with os.fdopen(handle, "wb") as out:
                out.write(after)
            os.chmod(temporary, target.stat().st_mode & 0o777)
            if target.read_bytes() != before:
                return False
            os.replace(temporary, target)
            return True
        finally:
            Path(temporary).unlink(missing_ok=True)

    def change_private(self, path: str, change: Callable[[str], str]) -> None:
        """Replace a file that only this user may read by `change` of its text; one writer at a time."""
        target = Path(path)
        target.parent.parent.mkdir(parents=True, exist_ok=True)
        target.parent.mkdir(mode=0o700, exist_ok=True)
        if is_link(target.parent):
            raise OSError(f"{target.parent} is a link; not writing to what it points at")
        target.parent.chmod(0o700)
        with os.fdopen(os.open(target.parent / ".lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600), "r+b") as lock:  # closing it unlocks
            take_lock(lock)
            try:
                before = target.read_text(encoding="utf-8")
            except (FileNotFoundError, UnicodeDecodeError):
                before = ""
            handle, temporary = tempfile.mkstemp(dir=target.parent, suffix=".tmp")  # 0600
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
                    out.write(change(before))
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)

    def resolve_path(self, base: str, rel: str) -> str:
        p = Path(rel)
        resolved = str(p.resolve() if p.is_absolute() else (Path(base) / p).resolve())
        return self.redirects.get(resolved, resolved)

    def place_here(self, base: str, rel: str) -> str:
        return os.path.abspath(Path(base) / rel)

    def join_path(self, *parts: str) -> str:
        return str(Path(*parts))

    def load_layer_sources(self) -> dict[str, dict[str, str]]:
        layer_dirs = {
            "domain": self.repo_root / "kagkit" / "domain",
            "ports": self.repo_root / "kagkit" / "ports",
            "application": self.repo_root / "kagkit" / "application",
            "adapters": self.repo_root / "kagkit" / "adapters",
            "scripts": self.repo_root / "scripts",
        }
        result: dict[str, dict[str, str]] = {}
        for layer in REQUIRED_LAYERS:
            folder = layer_dirs[layer]
            modules: dict[str, str] = {}
            if folder.is_dir():
                for py_file in sorted(folder.rglob("*.py")):
                    if "__pycache__" in py_file.parts:
                        continue
                    text = py_file.read_text(encoding="utf-8")
                    if py_file.name == "__init__.py" and not text.strip():
                        continue
                    rel = py_file.relative_to(folder).as_posix()
                    modules[rel] = text
            result[layer] = modules
        return result

    def load_agent_src(self) -> dict[str, str]:
        root = self.repo_root / "agent-src"
        out: dict[str, str] = {}
        if not root.is_dir():
            return out
        for f in sorted(root.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                rel = f.relative_to(root).as_posix()
                out[rel] = f.read_text(encoding="utf-8")
        # Include repo-root `.skillignore` when present so skillshare profiles control projections.
        skillignore = self.repo_root / ".skillignore"
        if skillignore.is_file():
            out[".skillignore"] = skillignore.read_text(encoding="utf-8")
        return out

    def read_projected_files(self, paths: list[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        for rel in paths:
            p = self.repo_root / rel
            if p.is_file():
                out[rel] = p.read_text(encoding="utf-8")
        return out

    def write_projected_file(self, rel_path: str, text: str) -> None:
        self.write_text(str((self.repo_root / rel_path).resolve()), text)

    def list_projected_skill_files(self) -> list[str]:
        skill_roots = (
            ".claude/skills",
            ".agents/skills",
            ".gemini/skills",
            "skills",
        )
        found: list[str] = []
        for base_rel in skill_roots:
            base = self.repo_root / base_rel
            if not base.is_dir():
                continue
            for p in sorted(base.glob("*/SKILL.md")):
                if p.is_file():
                    found.append(p.relative_to(self.repo_root).as_posix())
        return sorted(set(found))

    def read_bytes(self, path: str) -> bytes:
        return Path(path).read_bytes()

    def remove_tree(self, path: str) -> None:
        target = Path(path)
        if target.is_dir():
            shutil.rmtree(target)
