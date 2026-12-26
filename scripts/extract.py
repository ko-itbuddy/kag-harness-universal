"""CLI: uv run scripts/extract.py [--source NAME] [--kb DIR]"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("extract", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.slow_files import telling_slow_files  # noqa: E402
from kagkit.application.extract_uc import extract_sources  # noqa: E402
from kagkit.domain.model import SourceUnreachableError  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._wiring import (  # noqa: E402
    add_kb_option,
    closes_snapshots,
    drawn_again_now,
    load_kb_context,
    make_code_analyzers,
    make_evidence_adapters,
    make_vcs_by_kind,
    report_refused,
    with_fetch_line,
)

_PARTS_AT_MOST = 20


@closes_snapshots("extract")
@telling_slow_files("extract")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract heuristic nodes/edges/evidence using pack rules.")
    parser.add_argument("--source", default=None, help="Limit extraction to one source name")
    add_kb_option(parser)
    args = parser.parse_args(argv)

    try:
        ctx = load_kb_context(args.kb)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL extract {exc}", file=sys.stderr)
        return 1

    try:
        res = extract_sources(
            ctx.fs,
            ctx.codec,
            ctx.clock,
            ctx.pack,
            make_vcs_by_kind(ctx.kb_dir),
            make_evidence_adapters(ctx.kb_dir),
            analyzers=make_code_analyzers(ctx.pack),
            kb_dir=str(ctx.kb_dir),
            dump_dir=str(ctx.dump_dir),
            source_filter=args.source,
        )
    except SourceUnreachableError:
        raise
    except RuntimeError as exc:  # git cannot read the folder of a source
        print(one_line(f"FAIL extract {exc}"), file=sys.stderr)
        return 1
    for name, file, why in res.unread:
        print(one_line(f"FAIL extract source {name!r}: {file} cannot be read: {why}. What was read from it before stays"), file=sys.stderr)
    for name, code_file in res.without_code.items():
        why = f"pack {ctx.pack.name!r} has no extractor for code, so {code_file} and other code is NOT read; facts may cite it" if code_file else (
            "read whole, it holds no program code, so there is nothing to extract")
        print(one_line(f"source {name!r}: {why}"))
    for name in res.tables_only:
        print(one_line(f"source {name!r}: read whole, it holds no program code; map.py reads its table definitions"))
    if res.ok and res.nothing_matched and res.tables_only:
        return 0
    if res.ok and res.nothing_matched:
        print("ok extract nothing to do: rows come from code, laws and designs, and these sources hold documents. ingest.py stores their passages, and record.py records facts")
        return 0
    if not res.ok:
        for err in res.errors:
            print(f"FAIL extract {with_fetch_line(err, ctx.kb_dir)}", file=sys.stderr)
        return res.exit_code
    status = "FAIL" if res.refused or res.unread else "ok"
    print(
        f"{status} extract nodes={res.nodes_written} edges={res.edges_written} refused={len(res.refused)}"
        f" unresolved={res.unresolved} redefined={res.redefined} unparsed={len(res.unparsed)}"
        f" downgraded={len(res.downgraded)} stranded={len(res.stranded)}"
    )
    for item in res.dropped:
        print(one_line(f"dropped (it was read from another file): {item}"))
    shown_in: dict[str, list[str]] = {}
    for screen, part in res.parts_not_stored:
        shown_in.setdefault(part, []).append(screen)
    for part, screens in list(shown_in.items())[:_PARTS_AT_MOST]:
        more = f" and {len(screens) - 1} more" if len(screens) > 1 else ""
        print(one_line(f"open {part}: {screens[0]}{more} shows this component, and it is not stored; connect.py figma stores it"))
    if len(shown_in) > _PARTS_AT_MOST:
        print(f"open: {len(shown_in) - _PARTS_AT_MOST} more components that are shown and not stored")
    for label, items in (("unparsed", res.unparsed), ("downgraded", res.downgraded), ("stranded", res.stranded)):
        for item in items:
            print(one_line(f"{label}: {item}"))
    if res.stranded:
        print("hint: the file moved? uv run scripts/migrate.py --ids --resolve-path <source>:<old>=<new> --apply")
    for line in drawn_again_now(ctx):
        print(f"WARN extract {line}")
    return report_refused(res.refused) or int(bool(res.unread))


if __name__ == "__main__":
    raise SystemExit(main())
