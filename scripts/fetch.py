"""CLI: uv run scripts/fetch.py [--kb DIR]"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("fetch", packages=True)  # before an import that such a Python cannot do

from kagkit.application.fetch_uc import fetch_sources  # noqa: E402
from scripts._wiring import add_kb_option, bring_missing_texts, closes_snapshots, load_kb_context, make_vcs_by_kind  # noqa: E402


@closes_snapshots("fetch")
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch all KB sources and update fetch-stamp.json.")
    add_kb_option(parser)
    args = parser.parse_args(argv)

    try:
        ctx = load_kb_context(args.kb)
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL fetch {exc}", file=sys.stderr)
        return 1

    res = fetch_sources(
        ctx.fs,
        ctx.codec,
        ctx.clock,
        make_vcs_by_kind(ctx.kb_dir),
        kb_dir=str(ctx.kb_dir),
        dump_dir=str(ctx.dump_dir),
    )
    if not res.ok:
        for err in res.errors:
            print(f"FAIL fetch {err}", file=sys.stderr)
        return 1
    bring_missing_texts(ctx, again=True)  # the originals may hold more of their history now
    summary = ", ".join(f"{k}={v[:7]}" for k, v in sorted(res.fetched.items()))
    print(f"ok fetch {summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
