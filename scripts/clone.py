"""CLI: anc clone <address> [--name NAME]    a team wiki into ~/anchorwiki/<name>, and onto your list

The wiki is the kb/ folder of the repository, or its top. Cloning accepts nothing for you: where the wiki asks to read
something that needs your word, `anc trust` asks you as always."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("clone", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.vcs.git_env import run_git  # noqa: E402
from kagkit.adapters.vcs.trust import shown  # noqa: E402
from kagkit.adapters.which_kb import kb_of_folder  # noqa: E402
from kagkit.domain.peers import problem_with  # noqa: E402
from scripts import peers  # noqa: E402
from scripts._output import plain_output  # noqa: E402


def _name_of(address: str) -> str:
    """The last part of the address, without `.git`; also of `user@host:folder/name.git`."""
    last = address.replace("\\", "/").rstrip("/").replace(":", "/").split("/")[-1]
    return last.removesuffix(".git")


def _cloned(address: str, name: str) -> Path:
    if problem := problem_with("name", name):
        raise ValueError(f"{problem}; give one with --name")
    home = Path.home() / "anchorwiki"
    target = home / name
    if target.exists() or target.is_symlink():
        raise ValueError(f"{target} is there already; give another --name")
    if Path(address).is_dir():  # git is started in ~/anchorwiki, where a relative folder would be another one
        address = str(Path(address).resolve())
    home.mkdir(exist_ok=True)
    done = run_git(home, ["clone", "--quiet", address, str(target)])
    if done.returncode:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise ValueError(f"git could not clone it: {shown(said[-1] if said else done.returncode, 300)}")
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("address", help="the address of the git repository of the wiki")
    parser.add_argument("--name", help="the folder in ~/anchorwiki; else the last part of the address")
    args = parser.parse_args(argv)
    with plain_output():
        try:
            target = _cloned(args.address, args.name or _name_of(args.address))
        except (OSError, ValueError) as exc:
            print(f"FAIL clone {exc}", file=sys.stderr)
            return 1
        print(f"ok clone {target}")
        kb = kb_of_folder(target)
        if not kb:
            print(f"FAIL clone there is no kb.toml in kb/ or at the top of {target}, so nothing was put on your list", file=sys.stderr)
            return 1
    return peers.main(["add", kb])


if __name__ == "__main__":
    raise SystemExit(main())
