"""Thin CLI driving adapter: uv run scripts/answer.py [--kb FOLDER|NAME ... | --every-kb] [--sync auto|always|manual] [--format markdown|json] QUESTION"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import unicodedata
from dataclasses import asdict
from pathlib import Path
from typing import Any, TextIO

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("answer", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.cache.passing_folder import passing_folder  # noqa: E402
from kagkit.adapters.fs import LocalFS, is_here  # noqa: E402
from kagkit.adapters.program import as_commands_for, program_line  # noqa: E402
from kagkit.adapters.vcs.running_branch import files_on  # noqa: E402
from kagkit.adapters.which_kb import ChosenKB  # noqa: E402
from kagkit.application.answer_uc import (  # noqa: E402
    AnswerOutcome,
    about_others,
    completed,
    produce_answer,
)
from kagkit.application.config_uc import load_effective_kag_config  # noqa: E402
from kagkit.application.part_files_uc import remove_old_parts, write_parts  # noqa: E402
from kagkit.application.places_uc import MOST_LINES, look_up  # noqa: E402
from kagkit.application.sources import own_sources, resolve_source  # noqa: E402
from kagkit.application.view_uc import open_view, refresh_stamp  # noqa: E402
from kagkit.domain.answer_lines import LOOK  # noqa: E402, F401 - said by the command
from kagkit.domain.answer_schema import (  # noqa: E402
    render_answer_markdown,
    validate_ai_response_against_packet,
    validate_ai_response_markdown,
)
from kagkit.domain.filters import FilterError, Page, Where  # noqa: E402
from kagkit.domain.freshness import sync_mode_of  # noqa: E402
from kagkit.domain.key_files import named  # noqa: E402
from kagkit.domain.logical_form import QueryPlan  # noqa: E402
from kagkit.domain.not_seen import ClosedByName  # noqa: E402
from kagkit.domain.redaction import mask_output, mask_values  # noqa: E402
from kagkit.domain.short_answer import LEAST, fit  # noqa: E402
from kagkit.domain.shown_groups import list_table  # noqa: E402
from kagkit.domain.steps import count, step  # noqa: E402
from kagkit.domain.told import one_line, quotation, told  # noqa: E402
from scripts._filters import (  # noqa: E402
    add_filter_options,
    as_of_today,
    deleted_of,
    deleted_table,
    groups_of,
    plan_of,
    search_of,
    wants_deleted,
)
from scripts._parts import add_part_options, check_part_options, in_parts  # noqa: E402
from scripts._several import Kept, answer_several, names_of  # noqa: E402
from scripts._values import asked_values  # noqa: E402
from scripts._wiring import (  # noqa: E402
    KBContext,
    add_kb_option,
    cache_or_none,
    closes_snapshots,
    kb_or_exit,
    load_kb_context,
    make_evidence_adapters,
    make_history,
    make_vcs_by_kind,
    make_view,
    originals_of,
    with_fetch_line,
)


def _folders(ctx: KBContext) -> dict[str, Path]:
    """Where the originals lie on this computer, for somebody who looks there."""
    with ctx.codec.look(str(ctx.dump_dir), "source") as unit:
        rows = own_sources(unit.find("source"))
    places = {str(r["name"]): (ctx.kb_dir / str(r["location"])).resolve() for r in rows if not str(r["location"]).startswith(("http://", "https://"))}
    return {name: place for name, place in places.items() if is_here(place)}


def _fitted(whole: str, most: int, ctx: KBContext) -> str:
    whole = mask_output(whole)  # the file does not go through the output, which masks
    if len(whole.encode("utf-8", "surrogateescape")) <= most:
        return whole
    name = hashlib.sha256(whole.encode("utf-8", "surrogateescape")).hexdigest()[:10]
    try:
        (path,) = write_parts(ctx.fs, ctx.clock, str(ctx.kb_dir), name, [whole.rstrip("\n")])
    except OSError as exc:
        print(f"WARN answer the whole answer could not be written to a file, so it stands here: {one_line(exc)}", file=sys.stderr)
        return whole
    return fit(whole, path, most)


def _places(places: list[str], ctx: KBContext, badge: str, as_json: bool) -> int:
    folders = _folders(ctx)
    with ctx.codec.look(str(ctx.dump_dir), "source") as unit:
        sources = {str(r["name"]): resolve_source(r, str(ctx.kb_dir), ctx.fs) for r in own_sources(unit.find("source"))}

    def in_folder(name: str, path: str) -> str | None:
        file = folders[name] / path if name in folders else None
        if file is None or not file.is_file():
            return None
        if part := named(path) or named(file.resolve().relative_to(folders[name]).as_posix()):
            raise ClosedByName(part)
        return file.read_text(encoding="utf-8", errors="replace")

    found, dropped = look_up(places, sources, make_vcs_by_kind(ctx.kb_dir), in_folder)
    if as_json:
        print(json.dumps({"places": [asdict(f) | {"text": told(f.text), "badge": f"heuristic:{badge}", "found_by": "model"} for f in found],
                          "dropped": [{"place": told(d.place), "why": d.why} for d in dropped]}, ensure_ascii=False, indent=2))
        return 0 if found else 1
    print(f"원본에서 찾은 곳 {len(found) + len(dropped)}개 중 {len(found)}개. AI가 찾았고 아무도 검토하지 않았습니다. 위키에 적힌 사실이 아닙니다.")
    for f in found:
        moved = " (이 컴퓨터의 폴더에서는 다른 줄에 있음)" if f.moved else ""
        print(f"\n- `[heuristic:{badge}]` `{one_line(f.source)}` `{one_line(f.path)}:{f.line}-{f.end}` (`{f.version}`){moved}:")
        print("\n".join(quotation(f.text, MOST_LINES, "  ")))
    if dropped:
        print(f"\n뺀 곳 {len(dropped)}개 (left out):")
        print("\n".join(f"- `{one_line(d.place)}`: {d.why}" for d in dropped))
    return 0 if found else 1


@closes_snapshots("answer")
def main(argv: list[str] | None = None, *, asked: bool = False, show_program: bool = True) -> int:
    parser = argparse.ArgumentParser(
        description="Emit a standardized DB-first AnswerPacket (Markdown table with origin links or JSON)."
    )
    parser.add_argument("question", nargs="?", default=None, help="Question text")
    parser.add_argument("--plan", default=None, help="Optional logical-form JSON plan")
    add_kb_option(parser, may_default=True, required=False, several=True, what="KB folder, or a name on your list; more than once to ask several")
    parser.add_argument("--every-kb", action="store_true", help="Ask every KB of your list (peers.py list), one after the other")
    parser.add_argument("--sync", default=None, choices=["auto", "always", "manual"])
    parser.add_argument("--format", dest="fmt", default=None, choices=["markdown", "json"])
    parser.add_argument("--no-align", action="store_true")
    parser.add_argument("--include-stale", action="store_true", help="List changed/gone items in the tables, labelled")
    parser.add_argument("--include-refuted", action="store_true", help="List what review refuted in the tables, marked [refuted]")
    parser.add_argument("--validate-file", default=None, help="Validate an AI reply Markdown file")
    parser.add_argument("--against", default=None, help="Optional AnswerPacket JSON file to cross-check --validate-file")
    parser.add_argument("--all-rows", action="store_true", help="Every row and relation that was found, also those that fit less (Markdown; JSON always holds them)")
    parser.add_argument("--all-warnings", action="store_true", help="show the warnings about rows that the answer does not show, too")
    parser.add_argument("--max-bytes", type=int, metavar="N", help="Print at most N bytes: the best rows. The whole answer goes to a file of which the lines are named; it is deleted after six hours")
    parser.add_argument("--place", action="append", metavar="SOURCE:PATH:LINE-LINE", help="Print these lines of an original as answers read it; once for each place that somebody found by looking there")
    add_part_options(parser)
    add_filter_options(parser)
    args = parser.parse_args(argv)
    if args.question:  # text copied on macOS can hold Korean syllables in pieces
        args.question = unicodedata.normalize("NFC", args.question)
        count("question", len(args.question))

    if args.max_bytes is not None and args.max_bytes < LEAST:
        print(f"FAIL answer the byte limit has to be {LEAST} bytes or more", file=sys.stderr)
        return 2
    if args.max_bytes is not None and args.fmt == "json":
        print("FAIL answer --max-bytes cannot be used with --format json: JSON is never shortened", file=sys.stderr)
        return 2

    try:
        names = names_of(args)
        if names is not None:
            code = answer_several(args, names, _answer, _fitted)
            if asked and show_program:
                print(program_line(ROOT), file=sys.stderr if args.fmt == "json" else sys.stdout)
            return code
    except (FilterError, ValueError) as exc:
        print(f"FAIL answer {mask_values(str(exc))}", file=sys.stderr)
        return 2
    if getattr(args, "kbs", None):
        args.kb = kb_or_exit("answer", args.kb)

    if args.validate_file:
        return _validate_file(args)

    kb = args.kb if isinstance(args.kb, ChosenKB) else kb_or_exit("answer", None, may_default=True)
    return _answer(args, kb, asked=asked, show_program=show_program)


def _validate_file(args: argparse.Namespace) -> int:
    fp = Path(args.validate_file)
    if not fp.is_file():
        print(f"FAIL answer validate file not found: {one_line(fp)}", file=sys.stderr)
        return 2
    try:
        md_text = fp.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"FAIL answer validate {one_line(fp)} cannot be read as text: {one_line(exc)}", file=sys.stderr)
        return 2
    if args.against:
        ap = Path(args.against)
        if not ap.is_file():
            print(f"FAIL answer validate --against file not found: {one_line(ap)}", file=sys.stderr)
            return 2
        try:
            pkt_data = json.loads(ap.read_text(encoding="utf-8"))
            if not isinstance(pkt_data, dict) or not isinstance(pkt_data.get("facts"), list):
                raise ValueError("it has no list of facts")
            ok, errs = validate_ai_response_against_packet(md_text, pkt_data)
        except (OSError, ValueError, RecursionError, AttributeError, KeyError, TypeError) as exc:
            print(f"FAIL answer validate the packet is no answer in JSON, as `answer.py --format json` writes it: {one_line(ap)}: {one_line(exc)}", file=sys.stderr)
            return 2
    else:
        badge = "미확인"
        req_loc = True
        req_ver = True
        try:
            cfg_v, cfg_errs = load_effective_kag_config(
                LocalFS(ROOT),
                str(ROOT / "kag.yaml"),
                str(Path(args.kb).resolve() / "kag.yaml"),
            )
            if cfg_errs:
                for e in cfg_errs:
                    print(f"FAIL answer config {e}", file=sys.stderr)
                return 2
            badge = str(cfg_v["answer"]["unverified_badge"])
            req_loc = bool(cfg_v["answer"]["require_locator"])
            req_ver = bool(cfg_v["answer"]["require_commit_or_version"])
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL answer config {exc}", file=sys.stderr)
            return 2
        ok, errs = validate_ai_response_markdown(
            md_text,
            unverified_badge=badge,
            require_locator=req_loc,
            require_commit_or_version=req_ver,
        )
    if not ok:
        for e in errs:
            print(f"FAIL answer validate {e}", file=sys.stderr)
        return 1
    print("ok answer validate")
    return 0


def _answer(args: argparse.Namespace, kb: ChosenKB, kept: Kept | None = None, *, asked: bool = False, show_program: bool = True) -> int:
    """The answer of one KB: printed, or left in `kept` for an answer of several."""
    try:
        ctx = load_kb_context(kb)
        cfg, cfg_errs = load_effective_kag_config(ctx.fs, str(ROOT / "kag.yaml"), str(ctx.kb_dir / "kag.yaml"))
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL answer {exc}", file=sys.stderr)
        return 1
    if cfg_errs:
        for e in cfg_errs:
            print(f"FAIL answer config {e}", file=sys.stderr)
        return 2

    if ctx.snapshotted and args.sync == "manual":
        print("FAIL answer --sync manual cannot skip the re-check of git sources with an origin", file=sys.stderr)
        return 2

    as_json = (args.fmt or str(cfg["answer"]["default_format"])) == "json"
    beside = sys.stderr if as_json else sys.stdout  # JSON stays whole
    if asked or kb.why not in ("", "--kb"):
        print(f"KB: {kb.label}{f' ({kb.why})' if kb.why else ''}", file=beside)

    if kept is None and args.max_bytes is not None and args.max_bytes < LEAST:
        print(f"FAIL answer the byte limit has to be {LEAST} bytes or more", file=sys.stderr)
        return 2
    if kept is None and args.max_bytes is not None and as_json:
        print("FAIL answer --max-bytes cannot be used with --format json: JSON is never shortened", file=sys.stderr)
        return 2

    if args.place:
        return _places(args.place, ctx, str(cfg["answer"]["unverified_badge"]), as_json)

    try:
        check_part_options(args)
        if wants_deleted(args):
            gone = deleted_of(args, ctx)
            print(json.dumps({"deleted": gone.to_dict()}, ensure_ascii=False, indent=2) if as_json else deleted_table(gone, args, ctx))
            if asked and show_program:
                print(program_line(ROOT), file=beside)
            return 0
        listing, _, where, page = search_of(args, ctx)
    except FilterError as exc:
        print(f"FAIL answer {mask_values(str(exc))}", file=sys.stderr)
        return 2
    try:
        remove_old_parts(ctx.fs, ctx.clock, str(ctx.kb_dir))
    except OSError as exc:
        print(f"WARN answer files of an earlier reading in parts could not be deleted: {one_line(exc)}", file=sys.stderr)
    try:
        plan = plan_of(args, ctx.pack)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL answer invalid plan: {mask_values(str(exc))}", file=sys.stderr)
        return 2

    mode = sync_mode_of(args.sync, str(cfg["sync"]["mode"]), bool(ctx.snapshotted))
    with passing_folder("kag-view-") as view_dir:
        made = make_view(ctx.cfg, ctx.kb_dir, view_dir)
        if listing or args.in_parts:
            return _without_answer(args, ctx, cfg, kb.label, where, mode, made, beside, as_json, asked, show_program)
        res = _produced(args, ctx, cfg, kb.label, where, page, plan, mode, made)

    if not res.ok or res.packet is None:
        for e in res.errors:
            print(f"FAIL answer {with_fetch_line(e, ctx.kb_dir)}", file=sys.stderr)
        return res.exit_code
    packet, warning = completed(
        res.packet, fs=ctx.fs, clock=ctx.clock, cfg=ctx.cfg, kb_dir=str(ctx.kb_dir), ended=ctx.ended_marks(), keep=kept is None,
        result=res.result, where=where, page=page, folders=lambda: _folders(ctx),
    )
    if warning:
        print(f"WARN answer {warning}", file=sys.stderr)
    if kept is not None:
        kept.packet, kept.ctx = packet, ctx
        return 0
    if as_json:
        print(json.dumps(packet.to_dict(), ensure_ascii=False, indent=2))
    else:
        whole = as_commands_for(ROOT, render_answer_markdown(packet, args.all_rows))
        print(_fitted(whole, args.max_bytes, ctx) if args.max_bytes else whole, end="")
    if asked and show_program:
        print(program_line(ROOT), file=beside)
    return 0


def _without_answer(
    args: argparse.Namespace, ctx: KBContext, cfg: Any, label: str, where: Where, mode: str, made: tuple[Any, Any, Any],
    beside: TextIO, as_json: bool, asked: bool, show_program: bool = True,
) -> int:
    """A calculated group, or the passages in parts: printed from the view."""
    stores, view_cache, notes = made
    vcs_by_kind = make_vcs_by_kind(ctx.kb_dir)
    kb_dir, dump_dir = str(ctx.kb_dir), str(ctx.dump_dir)
    _, errors = refresh_stamp(ctx.fs, ctx.codec, ctx.clock, vcs_by_kind, kb_dir=kb_dir, dump_dir=dump_dir, mode=mode, ttl_seconds=int(cfg["sync"]["ttl_seconds"]))
    view = None
    if not errors:
        with step("read"):
            view, errors = open_view(
                ctx.fs, ctx.codec, ctx.clock, ctx.pack, vcs_by_kind, make_evidence_adapters(ctx.kb_dir), kb_dir=kb_dir, dump_dir=dump_dir,
                stores=stores, notes=notes, cache=view_cache, latest_sources=ctx.snapshotted, history=make_history(), peers=ctx.peers)
    if view is None:
        print("\n".join(f"FAIL answer {e}" for e in errors), file=sys.stderr)
        return 1
    if not as_of_today(args, ctx, view):
        return 0
    for line in about_others(view):
        print(line, file=beside)
    try:
        if args.in_parts:
            said = in_parts(args, ctx, view, where, ctx.clock.now(), label, str(cfg["answer"]["unverified_badge"]), as_json)
            if said.text:
                print(said.text)
            if said.error:
                print(f"FAIL answer {mask_values(said.error)}", file=sys.stderr)
            if asked and show_program:
                print(program_line(ROOT), file=beside)
            return said.code
        members = groups_of(args, ctx, view)
    except FilterError as exc:
        print(f"FAIL answer {mask_values(str(exc))}", file=sys.stderr)
        return 2
    print(json.dumps({"group_of": members.to_dict()}, ensure_ascii=False, indent=2) if as_json else list_table(members))
    if asked and show_program:
        print(program_line(ROOT), file=beside)
    return 0


def _produced(
    args: argparse.Namespace, ctx: KBContext, cfg: Any, label: str, where: Where, page: Page | None, plan: QueryPlan | None, mode: str,
    made: tuple[Any, Any, Any],
) -> AnswerOutcome:
    stores, view_cache, notes = made
    return produce_answer(
        include_stale=args.include_stale,
        where=where,
        page=page,
        grouper=ctx.cfg.grouper,
        values=lambda: asked_values(ctx),
        include_refuted=args.include_refuted or "refuted" in where.reviewed,  # otherwise no refuted row is in the view
        all_warnings=args.all_warnings,
        peers=ctx.peers,
        folders=ctx.folders,
        originals=originals_of(ctx.folders),
        latest_sources=ctx.snapshotted,
        files_on=files_on,
        history=make_history(),
        notes=ctx.notes,
        own_reader=ctx.cfg.own_reader,
        about=lambda: tuple(f"{name}: {line}" for name, line in zip(("읽은 원본", "읽지 못한 원본"), ctx.age(), strict=True) if line),
        fs=ctx.fs,
        codec=ctx.codec,
        stores=stores,
        findings=notes,
        view_cache=view_cache,
        clock=ctx.clock,
        pack=ctx.pack,
        vcs_by_kind=make_vcs_by_kind(ctx.kb_dir),
        evidence_adapters=make_evidence_adapters(ctx.kb_dir),
        kb_label=label,
        kb_dir=str(ctx.kb_dir),
        dump_dir=str(ctx.dump_dir),
        question=args.question,
        plan=plan,
        use_alignment=not args.no_align,
        cache=cache_or_none(ctx.cfg.cache),
        sync_mode=mode,
        ttl_seconds=int(cfg["sync"]["ttl_seconds"]),
        unverified_badge=str(cfg["answer"]["unverified_badge"]),
    )


if __name__ == "__main__":
    raise SystemExit(main())
