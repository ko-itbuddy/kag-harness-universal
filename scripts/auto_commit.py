"""CLI: uv run scripts/auto_commit.py {on|off|status|run} --repo DIR --folder DIR

Opt-in local auto-commit for documents in a chosen folder (off by default, stored per computer).
Never pushes, never bypasses hooks or commit signing, and never touches staged files outside the folder.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("auto_commit")

from kagkit.adapters.vcs.auto_commit import (  # noqa: E402
    auto_commit_folder,
    is_auto_commit_enabled,
    list_auto_commit,
    set_auto_commit,
)
from scripts._output import plain_output  # noqa: E402
from scripts._terminal import somebody_sees, somebody_there  # noqa: E402


@plain_output()
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="anc auto_commit", description="Manage opt-in local auto-commit for a document folder.")
    parser.add_argument("action", choices=("on", "off", "status", "run"))
    parser.add_argument("--repo", help="Git repository root folder")
    parser.add_argument("--folder", help="Document folder inside --repo")
    args = parser.parse_args(argv)

    if args.action == "status" and not (args.repo and args.folder):
        entries = list_auto_commit()
        if not entries:
            print("auto-commit: none enabled")
        for repo, folder in entries:
            print(f"auto-commit: on repo={repo} folder={folder}")
        return 0
    if not (args.repo and args.folder):
        print("FAIL auto_commit requires --repo and --folder", file=sys.stderr)
        return 2
    repo, folder = Path(args.repo), Path(args.folder)
    if args.action == "status":
        print(f"auto-commit: {'on' if is_auto_commit_enabled(repo, folder) else 'off'} ({folder})")
        return 0
    if args.action == "on":
        if not (somebody_there() and somebody_sees()):
            print("FAIL auto-commit can only be enabled by a person in a terminal window.", file=sys.stderr)
            return 4
        set_auto_commit(repo, folder, True)
        print(f"ok auto-commit on ({folder})")
        return 0
    if args.action == "off":
        set_auto_commit(repo, folder, False)
        print(f"ok auto-commit off ({folder})")
        return 0
    result = auto_commit_folder(repo, folder)
    for gone in result.deleted:
        print(f"note deleted file left uncommitted: {gone}")
    if result.committed:
        print(f"ok auto-commit {result.commit[:7]} files={', '.join(result.files)}")
        return 0
    if result.reason:
        print(f"note {result.reason}", file=sys.stderr)
        return 1
    print("ok auto-commit nothing to commit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
