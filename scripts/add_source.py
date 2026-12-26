"""CLI: uv run scripts/add_source.py NAME LOCATION --kind KIND [--branch main] [--move] [--kb DIR]
     uv run scripts/add_source.py NAME --address [--kb DIR]   keep the address of its repository, or take it out

A code source with files that define tables, whose settings have no `ddl`, gets a note with the command that names the
schema. Only the names of the files are listed for it.

Where the repository of a source can be fetched is kept with it (domain/repository.py). A knowledge base that does not
state that it is private keeps it only when `--address` found, at the server and without a login, that anyone can read it.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("add_source", packages=True)  # before an import that such a Python cannot do

from kagkit.domain.model import SourceUnreachableError  # noqa: E402
from kagkit.domain.disclosure import PEER_EVIDENCE, PEER_KIND  # noqa: E402
from kagkit.adapters.own_source import folders_of  # noqa: E402
from kagkit.adapters.seen_kbs import repository_of  # noqa: E402
from kagkit.adapters.vcs.public_remote import AnonymousQuestion  # noqa: E402
from kagkit.adapters.vcs.submodules import placed_in  # noqa: E402
from kagkit.adapters.vcs.trust import in_powershell, may_read, outside_fact, quoted, remember  # noqa: E402
from kagkit.application.definition_files_uc import Found, definition_files  # noqa: E402
from kagkit.application.gateway import record_row  # noqa: E402
from kagkit.application.source_address_uc import place_to_keep  # noqa: E402
from kagkit.application.sources import resolve_source  # noqa: E402
from kagkit.domain.lesson_files import LESSONS  # noqa: E402
from kagkit.domain.pack_schema import Pack  # noqa: E402
from kagkit.domain.repository import READ_FROM_A_FOLDER, REPOSITORY, repository_in  # noqa: E402
from kagkit.domain.source_state import ENDED, RUNNING  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._wiring import (
    KBContext,
    add_kb_option,
    closes_snapshots,
    load_kb_context,
    make_vcs_by_kind,
    packs_that_know,
    say_what_is_left_out,
)

# An address of a repository or page: https://host/x, ssh://host/x, git@host:x. Not a drive (C:/x).
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.-]+://|[^/\\\s]+@[^/\\\s]+:")
_TO_FILL = {"schema": "<schema>", "dialect": "<mysql or postgres>"}  # a person knows them; they are not guessed


def _tables_note(ctx: KBContext, args: argparse.Namespace, row: dict, given: dict) -> None:
    """Say that files define tables which are not read, and the command that has them read. No file is opened."""
    try:
        src = resolve_source(row, str(ctx.kb_dir), ctx.fs)
        vcs = make_vcs_by_kind()["code"]
        found = definition_files(vcs.list_files(src, vcs.head(src)))
    except (Exception, SourceUnreachableError):  # noqa: BLE001 - the row is written; a source that cannot be listed gets no note
        return

    def said(what: str, files: Found) -> str:
        more = f" and {files.more} more folder(s)" if files.more else ""
        return f"{files.count} {what} in {one_line(', '.join(files.folders))}{more}"

    kinds = (("SQL file(s)", found.sql), ("Laravel migration(s)", found.migrations))
    if not (seen := ", ".join(said(what, files) for what, files in kinds if files.count)):
        return
    branch = f" --branch {quoted(args.branch)}" if args.branch else ""
    settings = json.dumps(given | {"ddl": _TO_FILL}, ensure_ascii=False)
    shell = in_powershell(args.name, args.location, args.branch or "", settings, args.kb)
    print(f"note: {seen}. Their tables are NOT read until the schema is named{shell}:\n"
          f"  uv run scripts/add_source.py {quoted(args.name)} {quoted(args.location)} --kind {quoted(args.kind)}{branch} "
          f"--settings {quoted(settings)} --kb {quoted(args.kb)}")


def _stored_sources(ctx: KBContext, name: str) -> list[dict[str, Any]]:
    """The stored rows of the sources of this name."""
    with ctx.codec.look(str(ctx.dump_dir), "source") as unit:
        return unit.find("source", name=name)


def _same_place(ctx: KBContext, stored: str, given: str) -> bool:
    if any(place.startswith(("http://", "https://")) for place in (stored, given)):
        return stored == given
    return Path(ctx.fs.resolve_path(str(ctx.kb_dir), stored)) == Path(ctx.fs.resolve_path(str(ctx.kb_dir), given))


def _address(ctx: KBContext, name: str) -> int:
    row = next((s for s in _stored_sources(ctx, name) if s["kind"] != PEER_KIND), None)
    if row is None:
        print(f"FAIL add_source this knowledge base has no source {name!r}", file=sys.stderr)
        return 1
    if ctx.pack.evidence_kinds[row["kind"]].adapter not in READ_FROM_A_FOLDER:
        print(f"FAIL add_source {name!r} is not read from a repository", file=sys.stderr)
        return 1
    folder = folders_of(ctx.kb_dir, [row]).get(name)
    if folder is None:
        print(f"FAIL add_source the folder of {name!r} is not on this machine or not accepted yet; nothing was changed", file=sys.stderr)
        return 1
    before = repository_in(row)
    place, why = place_to_keep(ctx.cfg.identity, *repository_of(folder), before, AnonymousQuestion())
    if place != before:
        settings = {k: v for k, v in json.loads(row["settings_json"] or "{}").items() if k != REPOSITORY} | ({REPOSITORY: place} if place else {})
        res = record_row(ctx.codec, str(ctx.dump_dir), ctx.pack, ctx.check_rows, "source", {**row, "settings_json": json.dumps(settings, ensure_ascii=False, sort_keys=True)})
        if not res.ok:
            print(f"FAIL add_source {res.error}", file=sys.stderr)
            return 1
    if place:
        print(f"ok add_source {name} address={place['address']}{'' if place != before else ' (it says that already)'}")
        return 0
    print(f"FAIL add_source {name}: no address is kept{', the one that was there is taken out' if before else ''}: {why}", file=sys.stderr)
    return 1


def _add_what_is_kept(ctx: KBContext, args: argparse.Namespace, settings: dict[str, Any], known: Mapping[str, Any], folder: Path) -> str:
    """Add to `settings` the address of the repository, and what was recorded once and stays until it is given again.

    Returns why the address is not kept, or "".
    """
    why, before = "", json.loads(known.get("settings_json") or "{}")
    if ctx.pack.evidence_kinds[args.kind].adapter in READ_FROM_A_FOLDER:
        address, top = repository_of(folder)
        place, why = place_to_keep(ctx.cfg.identity, address, top, repository_in(known), None)
        why = why if address else ""
        settings |= {REPOSITORY: place} if place else {}
        if placed := placed_in(folder):
            settings["submodule_path"] = placed[1].relative_to(placed[0]).as_posix()
    for key, value in ((RUNNING, args.running_branch), (ENDED, args.ended)):
        value = before.get(key) if value is None and key not in settings else value
        if value:
            settings[key] = value
        elif value == "":
            settings.pop(key, None)
    return why


def _why_not_this_kind(pack: Pack, kind: str) -> str:
    if kind not in pack.evidence_kinds or kind in (PEER_KIND, PEER_EVIDENCE):  # those are for link.py
        return f"kind {kind!r} not allowed by pack {pack.name!r}{packs_that_know('evidence_kinds', kind)}"
    # Naming a file here would be no yes to following what stands in it.
    return "a file of lessons is registered by the work log, which asks a person first" if kind == LESSONS else ""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Register a source in the KB.")
    parser.add_argument("name", help="Source identifier")
    parser.add_argument("location", nargs="?", type=os.path.expanduser, help="Path of a local folder (relative to kb dir or absolute); a code source is a clone. Web page snapshots take a URL")
    parser.add_argument("--kind", help="Evidence kind allowed by the pack")
    parser.add_argument("--address", action="store_true", help="only look again where the repository of this registered source can be fetched, and keep that or take it out")
    parser.add_argument("--move", action="store_true", help="read this registered source from another folder from now on; its rows stay")
    parser.add_argument("--branch", default=None, help="Main branch name for git sources")
    parser.add_argument("--running-branch", default=None, help="The branch that runs in production; answers say when another one is read. Kept until given again; '' takes it out")
    parser.add_argument("--ended", default=None, metavar="YYYY-MM-DD", help="The day the service of this source ended; answers mark its rows. Kept until given again; '' takes it out")
    parser.add_argument("--settings", default="{}", help="Optional JSON settings object")
    add_kb_option(parser)
    return parser


@closes_snapshots("add_source")
def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.address and (args.location or args.kind or args.branch or args.settings != "{}" or args.running_branch is not None or args.ended is not None):
        parser.error("--address takes only the name of a registered source")
    if not args.address and not (args.location and args.kind):
        parser.error("a location and --kind are required")

    try:
        ctx = load_kb_context(args.kb, sources="skip")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL add_source {exc}", file=sys.stderr)
        return 1

    if args.address:
        return _address(ctx, args.name)

    if args.name.lower().startswith("kb."):
        print("FAIL add_source names that begin with kb. are kept for other knowledge bases; choose another name", file=sys.stderr)
        return 1

    if refused := _why_not_this_kind(ctx.pack, args.kind):
        print(f"FAIL add_source {refused}", file=sys.stderr)
        return 1

    if ctx.pack.evidence_kinds[args.kind].adapter in READ_FROM_A_FOLDER and _ADDRESS.match(args.location.strip(" '\"")):
        # The address is not repeated: it can hold a token.
        print(
            f"FAIL add_source {args.name!r}: a {args.kind} source is read from a folder on this machine, not from an address. "
            f"Clone it and name the clone{in_powershell(args.name, args.kb)}:\n  git clone <address> <folder>\n"
            f"  uv run scripts/add_source.py {quoted(args.name)} <folder> --kind {args.kind} --kb {quoted(args.kb)}\n"
            f"A relative <folder> in the second command starts at the KB folder.",
            file=sys.stderr,
        )
        return 1

    resolved = Path(args.location)
    if not args.location.startswith(("http://", "https://")):
        resolved = Path(ctx.fs.resolve_path(str(ctx.kb_dir), args.location))
        if not resolved.exists():
            # Not repeated when it could be an address: that can hold a token.
            named = "" if any(mark in args.location for mark in ("@", ":/", "?")) else f": {args.location}"
            print(f"FAIL add_source {args.name!r}: no such folder or file{named}", file=sys.stderr)
            return 1

    try:
        settings_obj = json.loads(args.settings)
    except ValueError as exc:
        print(f"FAIL add_source invalid --settings JSON: {exc}", file=sys.stderr)
        return 2
    if isinstance(settings_obj, dict) and REPOSITORY in settings_obj:
        print(f"FAIL add_source {REPOSITORY!r} may not stand in --settings: it is read from the folder", file=sys.stderr)
        return 2

    if args.ended:
        try:
            date.fromisoformat(args.ended)
        except ValueError:
            print("FAIL add_source --ended takes a day such as 2026-03-31, or '' to take it out", file=sys.stderr)
            return 2

    known: Mapping[str, Any] = next(iter(_stored_sources(ctx, args.name)), {})
    if known and not args.move and not _same_place(ctx, str(known["location"]), args.location):
        print(f"FAIL add_source the source {args.name!r} is registered already, at {one_line(known['location'])}; nothing was changed. If its folder is "
              "another one now, give the same command with --move; for another source choose another name", file=sys.stderr)
        return 1
    given = dict(settings_obj) if isinstance(settings_obj, dict) else {}
    why = ""
    if isinstance(settings_obj, dict):  # else the checks refuse it
        why = _add_what_is_kept(ctx, args, settings_obj, known, resolved)

    row = {
        "name": args.name,
        "kind": args.kind,
        "location": args.location.replace("\\", "/"),
        "main_branch": args.branch,
        "settings_json": json.dumps(settings_obj, ensure_ascii=False, sort_keys=True),
    }
    res = record_row(ctx.codec, str(ctx.dump_dir), ctx.pack, ctx.check_rows, "source", row)
    if not res.ok:
        print(f"FAIL add_source {res.error}", file=sys.stderr)
        return 1
    if not args.location.startswith(("http://", "https://")) and not may_read(ctx.kb_dir, resolved):
        remember(resolved, outside_fact(ctx.kb_dir))  # named here by the user, not by a KB they received
    print(f"ok add_source {args.name} kind={args.kind} location={row['location']}")
    if not args.location.startswith(("http://", "https://")):
        say_what_is_left_out(args.name, ctx.kb_dir, resolved, args.branch)
    if placed := placed_in(resolved):
        outer, inner = placed
        print(f"note: this folder is in the submodule at {one_line(inner.relative_to(outer).as_posix())!r} of {one_line(str(outer))}; "
              "the commit that repository pins is read, not the newest of the submodule")
    if why:
        print(f"note: the address of its repository is not kept: {why}. This looks, and keeps it if it is: "
              f"uv run scripts/add_source.py {quoted(args.name)} --address --kb {quoted(args.kb)}")
    if ctx.pack.evidence_kinds[args.kind].adapter == "code" and "ddl" not in given:
        _tables_note(ctx, args, row, given)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
