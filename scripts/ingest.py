"""CLI: uv run scripts/ingest.py [--source NAME] [--kb DIR]

A new source without any text is named and is no error.
Exit codes: 0 = done, 1 = something was refused or could not be read, a document holds personal data and is not stored,
or the command failed; what is printed says which,
4 = the folder of a source is away, closed or emptied, or its origin cannot be reached; its pieces stay,
5 = a source that gave pieces before gives none now, whatever else failed. Its pieces stay, the other sources are stored."""

from __future__ import annotations

import argparse
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("ingest", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.lsp.pool import LocalServers  # noqa: E402
from kagkit.adapters.slow_files import telling_slow_files  # noqa: E402
from kagkit.application.ingest_uc import ingest_sources  # noqa: E402
from kagkit.domain.not_seen import FOLDER_CLOSED  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._copies import tell_cleared  # noqa: E402
from scripts._wiring import (  # noqa: E402
    add_kb_option,
    closes_snapshots,
    load_kb_context,
    make_evidence_adapters,
    make_vcs_by_kind,
    report_refused,
    tell_personal,
    GIVES_NONE_NOW,
    SOURCE_NOT_READ,
    exit_4,
)


@closes_snapshots("ingest")
@telling_slow_files("ingest")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Chunk registered KB sources into dumps/chunk.")
    parser.add_argument("--source", default=None, help="Limit ingestion to one source name")
    add_kb_option(parser)
    args = parser.parse_args(argv)

    try:
        ctx = load_kb_context(args.kb)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL ingest {exc}", file=sys.stderr)
        return 1

    with closing(LocalServers()) as servers:  # none starts before there is code to ask about
        res = ingest_sources(
            ctx.fs,
            ctx.codec,
            ctx.pack,
            make_vcs_by_kind(ctx.kb_dir),
            make_evidence_adapters(ctx.kb_dir, servers=servers),
            kb_dir=str(ctx.kb_dir),
            dump_dir=str(ctx.dump_dir),
            source_filter=args.source,
        )
    for line in res.told:
        print(f"note ingest: {one_line(line)}")
    if not res.ok:
        report_refused(res.refused)
        for err in res.errors:
            print(f"FAIL ingest {err}", file=sys.stderr)
        return 1
    for name in res.without_text:
        print(f"source {name!r}: no text was found in it. If there should be some, look at its folder and at the kind it was added with")
    for name, had in res.lost.items():
        print(f"FAIL ingest source {name!r} gave {had} piece(s) before and gives none now; they stay as they were. Look at its folder. If its text was deleted for good, update.py takes them out", file=sys.stderr)
    unseen = ctx.unseen() if res.away else {}
    for name, had in res.away.items():
        print(f"FAIL ingest source {name!r} was not read: {unseen.get(name, FOLDER_CLOSED)}. The {had} piece(s) read before stay", file=sys.stderr)
    for (name, place), why in res.unread.items():
        print(f"FAIL ingest source {name!r}: {one_line(place)} cannot be read: {why}. What was read from it before stays", file=sys.stderr)
    tell_personal(res.personal)
    tell_cleared(ctx, "ingest", res.gone, res.held)
    print(f"{'FAIL' if res.refused or res.lost or res.away or res.unread or res.personal else 'ok'} ingest chunks={res.chunks_written} refused={len(res.refused)}")
    refused = report_refused(res.refused)
    if res.away and not res.lost:
        return exit_4(SOURCE_NOT_READ)
    return GIVES_NONE_NOW if res.lost else refused or int(bool(res.unread or res.personal))


if __name__ == "__main__":
    raise SystemExit(main())
