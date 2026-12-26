"""Takes chosen items of a wiki into a new wiki of its own, after a person has read every text that goes over.

  uv run scripts/split.py --type decision --out FILE [--kb OLD]       writes one readable file and nothing else
  uv run scripts/split.py --apply FILE --to FOLDER [--kb OLD]         makes the new wiki from that file alone

Items are chosen by --row (an id or a name) and by the filters of query.py; relations between two chosen items come along. FILE
shows each item with its new id, its type and every text that goes over, whole. Read it as plain text, correct the texts, or delete
a whole section to leave an item out. What does not stand in FILE does not go: no evidence, review, source, place, date or id of the
old wiki. Attributes that hold no words for a person stay, unless --attribute names them; they are told by name. Those that say
where the original lies stay in any case.

The new wiki is private and stands on your list, which alone knows where its items came from. FILE lies in it as its one source, and
every item is unconfirmed there. --visibility public is answered by a person in a terminal. Nothing is pushed.
Exit codes: 0 = ok, 1 = it did not work, 2 = the call is wrong, 4 = a source could not be read, or only a person can do this.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import uuid
from collections import Counter
from collections.abc import Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("split", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.system.any_link import is_link  # noqa: E402
from kagkit.adapters.cache.passing_folder import passing_folder  # noqa: E402
from kagkit.adapters.clock import SystemClock  # noqa: E402
from kagkit.adapters.fs import LocalFS  # noqa: E402
from kagkit.adapters.pack_toml import TomlPackLoader  # noqa: E402
from kagkit.adapters.peers import PeersOfThisMachine, read_identity, read_list, write_identity, write_list  # noqa: E402
from kagkit.adapters.store.first import RowsFirst  # noqa: E402
from kagkit.adapters.store.sqlite_store import faults_of  # noqa: E402
from kagkit.adapters.system.open_files import rename_takes_empty_folder  # noqa: E402
from kagkit.adapters.vcs.push_hook import shared_git_folder  # noqa: E402
from kagkit.application.gateway import init_kb  # noqa: E402
from kagkit.application.split_uc import (  # noqa: E402
    FOLDER, Picked, as_in, chosen_from, of_the_place, picked_ids, problems_in, rows_into, without_the_newer,
)
from kagkit.application.view_uc import CheckedView, open_view, query_view, refresh_stamp  # noqa: E402
from kagkit.domain.chosen_items import FILE, Chosen, numbered_anew, read, written  # noqa: E402
from kagkit.domain.filters import FilterError, Page, Where  # noqa: E402
from kagkit.domain.freshness import sync_mode_of  # noqa: E402
from kagkit.domain.model import DriftStatus, KBConfig, Rows  # noqa: E402
from kagkit.domain.pack_schema import AMENDS, REPLACES, Pack  # noqa: E402
from kagkit.domain.peers import PRIVATE, PUBLIC, VISIBILITIES, Identity, ListedKB, problem_with  # noqa: E402
from kagkit.domain.redaction import mask_values  # noqa: E402
from kagkit.domain.refuted import refuted_rows  # noqa: E402
from kagkit.domain.shell_words import in_powershell, quoted  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._filters import add_filter_options, where_of  # noqa: E402
from scripts._wiring import (  # noqa: E402
    KBContext, add_kb_option, closes_snapshots, load_kb_context, make_codec, make_evidence_adapters, make_history, make_vcs_by_kind, make_view,
    open_packs, pack_as_written,
)
from scripts.push_check import keep_push_check, may_declare_public, refused_public  # noqa: E402

_NOT_A_CHOICE = ("deleted", "deleted_since", "deleted_until", "group_of", "sort", "desc", "asc", "limit", "after")


_CHANGED = "the original says something else now (review.py changed)"
_ORIGINAL = {status.value: _CHANGED for status in DriftStatus} | {
    DriftStatus.GONE.value: "the original is gone", DriftStatus.UNCHECKED.value: "the original could not be checked"}


def _said(line: str) -> None:
    print(one_line(mask_values(line)))


def _options() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    parser.add_argument("--row", action="append", default=[], metavar="NAME", help="An item by its id or its name; may be given more than once")
    parser.add_argument("--attribute", action="append", default=[], metavar="NAME", help="Take this attribute over too; may be given more than once")
    parser.add_argument("--out", metavar="FILE", help="Where the file to read is written; it must not be there yet")
    parser.add_argument("--apply", metavar="FILE", help="Make the new wiki from this file, as it is now")
    parser.add_argument("--to", metavar="DIR", help="With --apply: the folder of the new wiki, empty or not there yet")
    parser.add_argument("--name", help="With --apply: its name on your list: a-z, 0-9 and - (default: that of the folder)")
    parser.add_argument("--visibility", choices=VISIBILITIES, default=PRIVATE, help="With --apply: who may read the new wiki")
    add_kb_option(parser, what="The wiki that the items come from: its folder, or a name on your list")
    add_filter_options(parser)
    return parser


@closes_snapshots("split")
def main(argv: list[str] | None = None) -> int:
    parser = _options()
    args = parser.parse_args(argv)
    if wrong := [f"--{name.replace('_', '-')}" for name in _NOT_A_CHOICE if getattr(args, name)]:
        parser.error(f"{wrong[0]} chooses no items")
    if bool(args.apply) == bool(args.out) or bool(args.to) != bool(args.apply):
        parser.error("give --out FILE with a choice first, then --apply FILE with --to DIR")
    try:
        return _apply(args) if args.apply else _preview(args)
    except FilterError as exc:
        print(f"FAIL split {mask_values(str(exc))}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"FAIL split {mask_values(str(exc))}", file=sys.stderr)
        return 1


# ---- the file to read ---------------------------------------------------------------------------


def _packs(ctx: KBContext) -> tuple[str, ...]:
    """The packs of the wiki by name. One of its own may tell of what stays, and the new wiki could not find it."""
    if not all(place.is_relative_to(ROOT / "packs") for place in ctx.pack_paths):
        raise ValueError("this wiki has a pack of its own, which a new wiki does not get: only wikis with the packs of AnchorWiki can be split")
    return tuple(place.name for place in ctx.pack_paths)


def _by_name(rows: Rows, names: Collection[str]) -> list[str]:
    found = []
    for name in names:
        fits = [str(n["id"]) for n in rows.table("node") if name == n["id"]] or [str(n["id"]) for n in rows.table("node") if name == n["label"]]
        if len(fits) != 1:
            raise ValueError(f"more than one item is called {name!r}, name one by its id: {', '.join(fits)}" if fits else f"no item has the id or the name {name!r}")
        found += fits
    return found


@contextmanager
def _view_of(ctx: KBContext, refuted_too: bool) -> Iterator[CheckedView]:
    """The wiki as query.py sees it, with what is known of the originals."""
    vcs, dump_dir, kb_dir = make_vcs_by_kind(ctx.kb_dir), str(ctx.dump_dir), str(ctx.kb_dir)
    mode = sync_mode_of(None, "manual", bool(ctx.snapshotted))
    if errors := refresh_stamp(ctx.fs, ctx.codec, ctx.clock, vcs, kb_dir=kb_dir, dump_dir=dump_dir, mode=mode, ttl_seconds=1800)[1]:
        raise ValueError("; ".join(errors))
    with passing_folder("kag-view-") as folder:
        stores, cache, notes = make_view(ctx.cfg, ctx.kb_dir, folder)
        view, errors = open_view(
            ctx.fs, ctx.codec, ctx.clock, ctx.pack, vcs, make_evidence_adapters(ctx.kb_dir), kb_dir=kb_dir, dump_dir=dump_dir, stores=stores, notes=notes, cache=cache,
            latest_sources=ctx.snapshotted, history=make_history(), peers=ctx.peers, include_refuted=refuted_too)
        if view is None:
            raise ValueError("; ".join(errors))
        yield view


def _by_filter(ctx: KBContext, view: CheckedView, where: Where) -> tuple[list[str], dict[str, str]]:
    """(the items that the filters of query.py leave, those left out because of their original -> what is wrong with it)."""
    left_out: dict[str, str] = {}

    def page(after: str) -> tuple[list[str], str]:
        found = query_view(
            ctx.fs, ctx.codec, ctx.clock, ctx.pack, make_evidence_adapters(ctx.kb_dir), view, kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir),
            where=where, page=Page(limit=ctx.pack.max_rows, after=after), grouper=ctx.cfg.grouper)
        if not found.outcome.ok:
            raise ValueError("; ".join(found.outcome.errors))
        left_out.update((str(entry["id"]), str(entry["status"])) for entry in (*found.changed, *found.gone, *found.unchecked))
        ids = [str(n["id"]) for data in found.outcome.bundle.values() if data.get("kind") == "nodes" for n in data["items"]]
        return ids, next((did.next for did in found.outcome.filtered if did.next), "")

    ids = picked_ids(page)
    return ids, {key.removeprefix("node:"): why for key, why in left_out.items() if key.startswith("node:") and key.removeprefix("node:") not in ids}


def _in_a_wiki(place: Path) -> bool:
    return any((folder / "kb.toml").is_file() for folder in place.parents)


def _place_for(out: str, kb_dir: Path) -> Path:
    place = Path(out).expanduser().resolve()
    if place.exists():
        raise ValueError(f"{place} is there already, maybe with corrections; give another name")
    if not place.parent.is_dir():
        raise ValueError(f"there is no folder {place.parent}")
    if _in_a_wiki(place) or place.is_relative_to(kb_dir) or shared_git_folder(place.parent):
        raise ValueError(f"{place} lies in a wiki or in a git repository; choose a folder outside, where no commit takes the file along")
    return place


def _preview(args: argparse.Namespace) -> int:
    ctx = load_kb_context(args.kb)
    place, packs = _place_for(args.out, ctx.kb_dir), _packs(ctx)
    with ctx.codec.look(str(ctx.dump_dir)) as unit:
        rows = unit.everything()
    if errors := _unknown(ctx.pack, args.attribute):
        raise FilterError(errors)
    where = where_of(args, ctx.pack, ctx.cfg.timezone, ctx.clock.now())
    named = _by_name(rows, args.row)
    left_out: dict[str, str] = {}
    refuted, asked_for = refuted_rows(rows), "refuted" in where.reviewed
    ids, wrong = {*named}, dict[str, str]()
    try:
        with _view_of(ctx, asked_for or any(f"node:{one}" in refuted for one in named)) as view:
            if where:
                found, left_out = _by_filter(ctx, view, where)
                ids |= {one for one in found if asked_for or f"node:{one}" not in refuted}
            view.stale.read(f"node:{old}" for old in ids)
            wrong = {old: str(entries[0]["status"]) for old in ids if (entries := view.stale.get(f"node:{old}"))}
    except ValueError as exc:
        if where:
            raise
        _said(f"note split nothing was compared with its original: {exc}")
    for status, count in sorted(Counter(why for old, why in left_out.items() if old not in ids).items()):
        _said(f"note split {count} item(s) that the filter finds stay: {_ORIGINAL[status]}")
    if not ids:
        raise ValueError("nothing was chosen: give --row or a filter such as --type that leaves an item (query.py shows what one leaves)")
    picked = chosen_from(rows, ctx.pack, ids, packs, also=args.attribute, own=ctx.cfg.personal.patterns)
    _say_what_stays(ctx.pack, picked)
    _say_what_to_look_at(picked, wrong, refuted)
    if not picked.chosen.items:
        print("FAIL split none of the chosen items can go; no file was written", file=sys.stderr)
        return 1
    with os.fdopen(os.open(place, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as file:
        file.write(written(picked.chosen))
    _said(f"ok split items={len(picked.chosen.items)} relations={len(picked.chosen.relations)}; every text that goes over stands in {place}")
    if any(ctx.pack.rels[one.rel].role == REPLACES for one in picked.chosen.relations):
        print("An item that is replaced by another one looks valid without it: delete both. If you delete the newer item and the relation between "
              "them too, --apply cannot see that the older one was replaced.")
    print("Read it whole, as plain text. Correct a text, or delete a section from its '## ' on to leave that item out. Then"
          f"{in_powershell(str(place), args.kb)}:\n  uv run scripts/split.py --apply {quoted(str(place))} --to <new folder> --kb {quoted(args.kb)}")
    return 0


def _unknown(pack: Pack, names: Collection[str]) -> str:
    there = {name for spec in pack.node_types.values() for name in set(spec.fields) - of_the_place(pack, spec)}
    wrong = [name for name in names if name not in there]
    return f"no type of this wiki has an attribute {wrong[0]!r} that can go over; there are: {', '.join(sorted(there))}" if wrong else ""


def _say_what_stays(pack: Pack, picked: Picked) -> None:
    for why, count in sorted(picked.stays.items()):
        _said(f"note split {count} item(s) stay: {why}")
    for why, count in sorted(picked.relations_stay.items()):
        _said(f"note split {count} relation(s) stay: {why}")
    if picked.changed_in_part:
        _said(f"note split {picked.changed_in_part} item(s) were changed in part by an item that you left out")
    for (kind, name), count in sorted(picked.without.items()):
        why = "it says where the original lies" if name in of_the_place(pack, pack.node_types[kind]) else f"--attribute {quoted(name)} takes it over"
        _said(f"note split the attribute {name} of {count} {kind} item(s) stays; {why}")


def _say_what_to_look_at(picked: Picked, wrong: Mapping[str, str], refuted: Collection[str]) -> None:
    """The items that go although a person may not want them to, by the id that they have in the file."""
    found: dict[str, list[str]] = {}
    for new, old in picked.was.items():
        if old in wrong:
            found.setdefault(_ORIGINAL[wrong[old]], []).append(new)
        if f"node:{old}" in refuted:
            found.setdefault("a review refuted it", []).append(new)
    for why, items in found.items():
        _said(f"note split look at {', '.join(items[:20])}{f' and {len(items) - 20} more' if len(items) > 20 else ''}: {why}")


# ---- the new wiki -------------------------------------------------------------------------------


def _folder_for(to: str, old: Path) -> Path:
    if is_link(Path(to)):
        raise ValueError(f"{to} is a link; name the folder itself")
    new = Path(to).expanduser().resolve()
    ours = shared_git_folder(old)
    if new.is_relative_to(old) or old.is_relative_to(new) or ours and shared_git_folder(new) == ours:
        raise ValueError(f"{new} lies in the repository of the old wiki, or in one of its worktrees; choose a folder outside, so that no push takes "
                         "both along")
    if _in_a_wiki(new):
        raise ValueError(f"{new} lies in another wiki; choose a folder outside")
    return new


def _keep(new: Path, who: Identity, name: str, old: Path) -> None:
    """The last step: the check before a push, then the entry on the list, so that a run that stops earlier can be taken up."""
    keep_push_check(new, say_off=True)

    def with_it(now: tuple[ListedKB, ...]) -> tuple[ListedKB, ...]:
        if any(kb.name == name for kb in now):
            raise ValueError(f"{new} is whole, but your list has a wiki called {name} by now; run this again with another --name")
        return *now, ListedKB(name, str(new), who.id, split_from=str(old))

    write_list(with_it)


def _listed_as(name: str) -> str:
    if problem := problem_with("name", name):
        raise ValueError(f"--name: {problem}")
    if any(kb.name == name for kb in read_list()):
        raise ValueError(f"your list has a wiki called {name} already; give another --name")
    return name


def _open_packs(names: Collection[str]) -> tuple[Pack, list[Path]]:
    places, ours = [ROOT / "packs" / name for name in names], {file.parent.name for file in (ROOT / "packs").glob("*/pack.toml")}
    if wrong := [name for name in names if name not in ours]:
        raise ValueError(f"the file names the pack {wrong[0]!r}, which AnchorWiki does not have")
    return open_packs(TomlPackLoader(), places), places


class _Read(TomlPackLoader):
    """Packs that are open already, for `init_kb`, which reads one."""

    def __init__(self, pack: Pack) -> None:
        super().__init__()
        self._pack = pack

    def load(self, path: str, *, beside: bool = False) -> Pack:
        return self._pack


def _build(built: Path, new: Path, chosen: Chosen, who: Identity) -> None:
    """The whole wiki in the folder `built`, as it is to stand at `new`. Only the approved file and the packs are looked at."""
    pack, places = _open_packs(chosen.packs)
    fs, clock = LocalFS(ROOT), SystemClock()
    guard = PeersOfThisMachine(built, who)
    codec = make_codec("sqldump-4", guard.refuse, clock, first=RowsFirst(lambda: None, pack))  # nothing of it is kept on this computer
    refs = tuple(pack_as_written(place, new) for place in places)
    init_kb(fs, _Read(pack), codec, clock, kb_dir=str(built), pack_rel=refs[0], pack_abs=str(places[0]), identity=who)
    fs.write_kb_config(str(built), KBConfig(pack=refs, identity=who))
    (built / FOLDER).mkdir()
    (built / FOLDER / FILE).write_text(written(chosen), encoding="utf-8", newline="\n")
    rows_into(codec, str(built / "dumps"), pack, faults_of, fs, str(built), make_evidence_adapters(built), chosen)
    shutil.rmtree(built / ".state", ignore_errors=True)  # the locks of this write


def _made_before(new: Path, chosen: Chosen) -> Identity | None:
    """The wiki at `new` when an earlier run made it of the same file and was stopped before it stood on the list."""
    file = new / FOLDER / FILE
    if not (new / "kb.toml").is_file() or not file.is_file() or file.read_text(encoding="utf-8") != written(chosen):
        return None
    who = read_identity(new)
    return who if who.id and all(kb.id != who.id for kb in read_list()) else None


def _apply(args: argparse.Namespace) -> int:
    ctx = load_kb_context(args.kb, sources="skip")
    file, new = Path(args.apply).expanduser(), _folder_for(args.to, ctx.kb_dir)
    given = read(file.read_text(encoding="utf-8"))
    if problems := problems_in(given, _open_packs(given.packs)[0], ctx.cfg.personal.patterns):
        raise ValueError(f"nothing was written; repair {file}: {'; '.join(problems[:20])}")
    with ctx.codec.look(str(ctx.dump_dir)) as unit:
        same = as_in(unit.everything(), given)
    if not same:
        _said("note split no item stands in the old wiki with these words: you corrected every one, or --kb names another wiki than the file was made from")
    chosen, cut = numbered_anew(given)
    if before := _made_before(new, chosen):
        name = _listed_as(args.name or before.name)
        if name != before.name:
            write_identity(new, replace(before, name=name))
        _keep(new, before, name, ctx.kb_dir)
        _said(f"ok split {new} was made of this file already; {before.visibility}; it stands on your list as {name} now")
        if args.visibility == PUBLIC != before.visibility:
            print(f"note split it stays {before.visibility}. A person makes it public in a terminal{in_powershell(str(new))}:\n"
                  f"  uv run scripts/peers.py name --visibility public --kb {quoted(str(new))}")
        return 0
    if new.exists() and (not new.is_dir() or any(new.iterdir())):
        raise ValueError(f"{new} is in use; give a folder that is empty or not there yet")
    name = _listed_as(args.name or new.name)
    if args.visibility == PUBLIC and not (answer := may_declare_public(new)):
        return refused_public("split", answer)
    who = Identity(uuid.uuid4().hex, name, args.visibility)
    _make(new, chosen, who)
    _keep(new, who, name, ctx.kb_dir)
    kinds = ", ".join(f"{count} {kind}" for kind, count in sorted(Counter(item.type for item in chosen.items).items()))
    _said(f"ok split {new} is a wiki of its own: {kinds}; relations={len(chosen.relations)}; {len(chosen.items) - same} item(s) with words of yours; "
          f"every item is unconfirmed; {args.visibility}; on your list as {name}")
    if cut:
        _said(f"note split {cut} relation(s) of the file led to an item that you left out, and are gone too")
    _say_of_the_new_one(ctx, new, given)
    print(f"Nothing was pushed. Commit the folder, then have it read{in_powershell(str(new))}:\n  git -C {quoted(str(new))} init\n"
          f"  git -C {quoted(str(new))} add .\n  git -C {quoted(str(new))} commit -m \"Chosen items\"\n"
          f"  uv run scripts/update.py --kb {quoted(str(new))}")
    return 0


def _say_of_the_new_one(ctx: KBContext, new: Path, given: Chosen) -> None:
    for item in without_the_newer(given, ctx.pack, AMENDS):
        _said(f"note split {item.label!r} was changed in part by an item that you left out")
    if own := ctx.cfg.personal.patterns:
        _said(f"note split the old wiki looks for personal data with {len(own)} pattern(s) of its own, and the new one does not have them: "
              f"write those it needs under [personal_data] in its kb.toml")
    if shared_git_folder(new):
        _said(f"note split {new} lies in another git repository: whoever may read that one can read the new wiki after a push")


def _make(new: Path, chosen: Chosen, who: Identity) -> None:
    """Built beside its place and put there in one step, so that no half of a wiki ever stands at `new`."""
    near = next(folder for folder in new.parents if folder.is_dir())
    mark = f".{new.name}.split-"
    for left in near.glob(f"{mark}*"):
        _said(f"note split {left} was left by a run that was stopped, or is being filled by another one; look, and delete it yourself")
    work = Path(tempfile.mkdtemp(prefix=mark, dir=near))
    try:
        _build(work / "wiki", new, chosen, who)
        new.parent.mkdir(parents=True, exist_ok=True)
        if not rename_takes_empty_folder() and new.is_dir():
            new.rmdir()  # empty, as seen above
        try:
            os.replace(work / "wiki", new)
        except OSError:
            if new.is_dir() and any(new.iterdir()):
                raise ValueError(f"{new} was filled by another command in the meantime; nothing of it was changed") from None
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
