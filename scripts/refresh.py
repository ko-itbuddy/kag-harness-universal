"""CLI: uv run scripts/refresh.py [--kb DIR]"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("refresh", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.vcs.trust import quoted  # noqa: E402
from kagkit.application.documents_uc import follow_documents  # noqa: E402
from kagkit.application.refresh_uc import refresh_evidence, unread_originals  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._wiring import (  # noqa: E402
    add_kb_option,
    closes_snapshots,
    load_kb_context,
    make_evidence_adapters,
    make_vcs_by_kind,
    report_refused,
    with_fetch_line,
)


@closes_snapshots("refresh")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Re-anchor moved evidence and downgrade changed/gone rows.")
    add_kb_option(parser)
    args = parser.parse_args(argv)

    try:
        ctx = load_kb_context(args.kb)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL refresh {exc}", file=sys.stderr)
        return 1

    vcs = make_vcs_by_kind(ctx.kb_dir)
    followed = follow_documents(
        ctx.fs, ctx.codec, ctx.clock, ctx.pack, ctx.check_rows, vcs["doc"], vcs["code"],
        kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir))
    for old, new in sorted(followed.renamed.items()):
        print(one_line(f"  renamed {old} -> {new}"))
    for key in followed.deleted:
        print(one_line(f"  deleted, its document is gone: {key}"))
    for error in followed.errors:
        print(one_line(f"WARN {error}"))
    for name, (gone, had) in followed.stopped.items():
        print(one_line(f"WARN source {name!r}: {gone} of its {had} documents are gone at once; nothing was deleted. If that is right: "
                       f"uv run scripts/update.py --kb {quoted(str(ctx.kb_dir))} --let-documents-go {quoted(name)}"))
    only = None
    if followed.stopped:
        with ctx.codec.look(str(ctx.dump_dir), "source") as unit:
            only = [str(s["name"]) for s in unit.find("source") if s["name"] not in followed.stopped]
    res = refresh_evidence(
        ctx.fs,
        ctx.codec,
        ctx.clock,
        ctx.pack,
        make_evidence_adapters(ctx.kb_dir),
        kb_dir=str(ctx.kb_dir),
        dump_dir=str(ctx.dump_dir),
        code_vcs=vcs["code"],
        only=only,
    )
    if not res.ok:
        for err in res.errors:
            print(f"FAIL refresh {with_fetch_line(err, ctx.kb_dir)}", file=sys.stderr)
        return res.exit_code
    print(
        f"{'FAIL' if res.refused else 'ok'} refresh moved={res.moved} downgraded={len(res.downgraded)} "
        f"superseded={len(res.superseded)} skipped_docs={len(res.skipped_docs or [])} "
        f"refetched_docs={len(res.refetched_docs or [])} refused={len(res.refused)}"
    )
    for item in res.downgraded:
        print(one_line(f"  review_needed {item}"))
    for item in res.superseded:
        print(one_line(f"  superseded {item}"))
    away, unseen = ctx.away(), ctx.unseen()
    for name, (count, reason) in res.unchecked.items():
        if name not in unseen:
            print(one_line(f"WARN source {name!r}: {count} piece(s) of evidence were not compared: {reason}"))
    unread = unread_originals(ctx.fs, ctx.codec, ctx.pack, make_vcs_by_kind(ctx.kb_dir), kb_dir=str(ctx.kb_dir), dump_dir=str(ctx.dump_dir))
    for (name, place), why in unread.items():
        if name not in unseen:
            print(f"WARN source {name!r}: {one_line(place)} cannot be read: {why}. What was read from it before stays")
    for name, reason in unseen.items():
        print(f"WARN {ctx.not_checked(name, reason, away.get(name, ''))}")
    return report_refused(res.refused)


if __name__ == "__main__":
    raise SystemExit(main())
