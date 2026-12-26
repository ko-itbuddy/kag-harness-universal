"""CLI: uv run scripts/sync.py once|plan|watch|schedule|config [--kb DIR] ..."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import sys
import time
from os.path import isdir  # those of Path stop with an error below a closed folder
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts._python import stop_if_too_old  # noqa: E402

stop_if_too_old("sync", packages=True)  # before an import that such a Python cannot do

from kagkit.adapters.fs import LocalFS, is_closed  # noqa: E402
from kagkit.adapters.system.on_path import on_path  # noqa: E402
from kagkit.adapters.vcs.questions import open_questions, refusal  # noqa: E402
from kagkit.adapters.vcs.trust import Question  # noqa: E402
from kagkit.application.config_uc import explain_kag_config, load_effective_kag_config  # noqa: E402
from kagkit.application.sources import source_place  # noqa: E402
from kagkit.application.sync_uc import plan_sync_kb, sync_kb  # noqa: E402
from kagkit.domain.redaction import holds_value  # noqa: E402
from kagkit.domain import shell_words  # noqa: E402
from kagkit.domain.lesson_files import LESSONS  # noqa: E402
from kagkit.domain.model import SourceUnreachableError  # noqa: E402
from kagkit.domain.not_seen import FOLDER_CLOSED  # noqa: E402
from kagkit.domain.shell_words import quoted  # noqa: E402
from kagkit.domain.told import one_line  # noqa: E402
from scripts._copies import tell_cleared  # noqa: E402
from scripts._wiring import (  # noqa: E402
    KBContext,
    add_kb_option,
    close_snapshots,
    closes_snapshots,
    load_kb_context,
    make_evidence_adapters,
    make_vcs_by_kind,
    tell_personal,
)


def load_effective_yaml(kb_dir: Path) -> dict:
    fs = LocalFS(ROOT)
    cfg, errs = load_effective_kag_config(fs, str(ROOT / "kag.yaml"), str(kb_dir / "kag.yaml"))
    if errs:
        raise ValueError("; ".join(errs))
    return cfg


def _refused_sources(ctx: KBContext) -> tuple[dict[str, str], str]:
    """Sources that no command would open, with the reason, and one message for all that wait for the user.
    Nothing is fetched to find out."""
    vcs = make_vcs_by_kind()["code"]
    refused: dict[str, str] = {}
    waiting: dict[str, Question] = {}
    vcs.tracked(str(ctx.kb_dir))  # the KB's own repository: refused, it ends the command
    with ctx.codec.look(str(ctx.dump_dir), "source") as unit:
        stored = unit.find("source")
    for raw in stored:
        if str(raw["location"]).startswith(("http://", "https://")):
            continue
        named = [ctx.kb_dir / str(raw["location"])]
        lessons = raw["kind"] == LESSONS
        if asked := open_questions(ctx.kb_dir, [], lessons=named) if lessons else open_questions(ctx.kb_dir, named):
            refused[str(raw["name"])] = "you have not accepted it on this machine yet"
            waiting |= {q.line: q for q in asked}
            continue
        place = Path(source_place(raw, str(ctx.kb_dir), ctx.fs))
        if is_closed(place):
            refused[str(raw["name"])] = FOLDER_CLOSED
            continue
        if lessons:
            continue
        try:
            vcs.tracked(str(place if isdir(place) else place.parent))
        except SourceUnreachableError as exc:
            refused[str(raw["name"])] = str(exc)
        except PermissionError:  # it may be listed, but git cannot start in it
            refused[str(raw["name"])] = FOLDER_CLOSED
    return refused, refusal(ctx.kb_dir, list(waiting.values())) if waiting else ""


def _run_once(args: argparse.Namespace) -> int:
    ctx = load_kb_context(args.kb)
    cfg = load_effective_yaml(ctx.kb_dir)
    sync_cfg = cfg["sync"]
    mode = args.mode or sync_cfg["mode"]
    ttl = args.ttl_seconds if args.ttl_seconds is not None else int(sync_cfg["ttl_seconds"])
    if ctx.snapshotted:
        if mode == "manual" and args.mode == "manual":
            print("FAIL sync --mode manual cannot skip the re-check of git sources with an origin", file=sys.stderr)
            return 2
        mode = "always"
    res = sync_kb(
        ctx.fs,
        ctx.codec,
        ctx.store,
        ctx.clock,
        ctx.pack,
        make_vcs_by_kind(ctx.kb_dir),
        make_evidence_adapters(ctx.kb_dir),
        kb_dir=str(ctx.kb_dir),
        dump_dir=str(ctx.dump_dir),
        mode=mode,
        ttl_seconds=ttl,
        latest_sources=ctx.snapshotted,
        auto_refresh=bool(sync_cfg["auto_refresh_on_drift"]),
        auto_rebuild=bool(sync_cfg["rebuild_on_drift"]),
    )
    tell_personal(res.personal)
    tell_cleared(ctx, "sync")
    away, unseen = ctx.away(), ctx.unseen()
    for name, reason in unseen.items():
        print(f"WARN {ctx.not_checked(name, reason, away.get(name, ''))}", file=sys.stderr)
    payload = {
        "ok": res.ok,
        "mode": res.mode,
        "fetched_sources": res.fetched_sources,
        "moved": res.moved,
        "downgraded": res.downgraded,
        "superseded": res.superseded,
        "rebuilt": res.rebuilt,
        "store_fingerprint": res.store_fingerprint,
        "synced_at": res.synced_at,
        "errors": res.errors,
        "refused": [r.format() for r in res.refused],
        "not_stored": [
            {"source": source, "document": document, "kind": kind}
            for source, document, kind in dict.fromkeys((source, document, kind) for source, document, _, kind in res.personal)
        ],
        "not_checked": [{"source": name, "reason": reason} for name, reason in unseen.items()],
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return res.exit_code


def _can_be_copied(folder: str) -> bool:
    """The commands stand in JSON, which writes a quote and a backslash in another way than a shell reads them.
    cron ends a command at a percent sign, and what keeps it from that is a backslash.
    On Windows a backslash stands in every path, and a doubled one names the same folder."""
    return folder.isprintable() and not holds_value(folder) and not set(folder) & set("'\"%" if shell_words.on_windows else "'\"%\\")


def _for_systemd(text: str) -> str:
    """One argument of an ExecStart line, where $ stands for something and is written twice to mean itself.
    In single quotes, because JSON writes double ones in another way; no folder that is printed here has one."""
    for mark, spelled in (("\\", "\\\\"), ("$", "$$")):
        text = text.replace(mark, spelled)
    return "'" + text + "'"


# How often cron can start something at even distances: minutes -> its five fields.
_CRON = {
    1: "* * * * *", **{minutes: f"*/{minutes} * * * *" for minutes in range(2, 60) if 60 % minutes == 0},
    60: "0 * * * *", **{60 * hours: f"0 */{hours} * * *" for hours in range(2, 24) if 24 % hours == 0}, 1440: "0 0 * * *",
}


def _schedules(minutes: int, root: str, kb: str) -> dict[str, str]:
    """What to paste for each program that starts something again and again. A command that one of them starts stands
    in no folder and finds only the programs of the system, so the folder and the place of uv are written out."""
    uv, sec = on_path(os.environ.get("UV") or "uv") or on_path("uv") or "uv", minutes * 60
    if not _can_be_copied(uv):
        uv = "uv"
    near = min(_CRON, key=lambda one: (abs(one - minutes), one))
    label = f"anchorwiki.sync.{hashlib.sha256(kb.encode()).hexdigest()[:8]}"
    log, place = str(Path.home() / "Library" / "Logs" / f"{label}.log"), f"~/Library/LaunchAgents/{label}.plist"
    job = {
        "Label": label, "ProgramArguments": [uv, "run", "scripts/sync.py", "once", "--kb", kb, "--mode", "always"],
        "WorkingDirectory": root, "StartInterval": sec, "StandardOutPath": log, "StandardErrorPath": log,
    }
    # In one line, and without the declarations: JSON would write a line end and their double quotes in another way.
    lines = plistlib.dumps(job, sort_keys=False).decode().splitlines()
    plist = "".join(line.strip() for line in lines if not line.startswith(("<?xml", "<!DOCTYPE"))).replace('"', "'")
    cron = {"cron": f"{_CRON[near]} cd {quoted(root)} && {quoted(uv)} run scripts/sync.py once --kb {quoted(kb)} --mode always"}
    if near != minutes:
        cron["cron_note"] = f"cron cannot start something every {minutes} minutes; this line does it every {near} minutes"
    return {
        "herdr_core": f"hc run --bg --name kag-sync --cwd {quoted(root)} uv run scripts/sync.py watch --kb {quoted(kb)} --interval {sec}",
        **cron,
        "linux_systemd_user_exec": f"ExecStart={_for_systemd(uv)} run --directory {_for_systemd(root)} scripts/sync.py once --kb {_for_systemd(kb)} --mode always",
        "linux_systemd_user_timer": f"OnUnitActiveSec={minutes}min",
        "macos_launchd_file": place,
        "macos_launchd_text": plist,
        "macos_launchd_start": f"launchctl bootstrap gui/$(id -u) {place}",
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Static zero-AI sync (git hashes, doc revisions, drift checks, SQLite rebuild)."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_once = sub.add_parser("once", help="Run static sync once.")
    add_kb_option(p_once)
    p_once.add_argument("--mode", default=None, choices=["auto_before_io", "always", "ttl", "periodic", "manual"])
    p_once.add_argument("--ttl-seconds", type=int, default=None)

    p_plan = sub.add_parser("plan", help="Read-only per-source sync plan (0 writes, 0 AI calls).")
    add_kb_option(p_plan)
    p_plan.add_argument("--mode", default=None, choices=["auto_before_io", "always", "ttl", "periodic", "manual"])
    p_plan.add_argument("--json", action="store_true", dest="as_json")

    p_watch = sub.add_parser("watch", help="Run periodic static sync loop.")
    add_kb_option(p_watch)
    p_watch.add_argument("--interval", type=int, default=None, help="Interval in seconds")
    p_watch.add_argument("--max-runs", type=int, default=0, help="Stop after N runs (0 = infinite)")

    p_sched = sub.add_parser("schedule", help="Print ready-to-use periodic sync recipes.")
    add_kb_option(p_sched)
    p_sched.add_argument("--every-minutes", type=int, default=5)

    p_cfg = sub.add_parser("config", help="Validate and print effective merged kag.yaml.")
    add_kb_option(p_cfg, required=False)
    p_cfg.add_argument("--explain", action="store_true", help="Show layer origin per dotted setting.")
    return parser


def _config(args: argparse.Namespace) -> int:
    fs = LocalFS(ROOT)
    kb_dir = Path(args.kb).resolve()
    try:
        if args.explain:
            explained, errs = explain_kag_config(
                fs,
                str(ROOT / "kag.yaml"),
                str(kb_dir / "kag.yaml"),
                dict(os.environ),
            )
            if errs:
                for e in errs:
                    print(f"FAIL sync config {e}", file=sys.stderr)
                return 1
            print(json.dumps(explained, ensure_ascii=False, indent=2, sort_keys=True))
            return 0
        cfg = load_effective_yaml(kb_dir)
    except ValueError as exc:
        print(f"FAIL sync config {exc}", file=sys.stderr)
        return 1
    print(json.dumps(cfg, ensure_ascii=False, indent=2))
    return 0


def _plan(args: argparse.Namespace) -> int:
    try:
        ctx = load_kb_context(args.kb, sources="skip")
        cfg = load_effective_yaml(ctx.kb_dir)
        refused, waiting = _refused_sources(ctx)
        plan = plan_sync_kb(
            ctx.fs,
            ctx.codec,
            ctx.store,
            ctx.clock,
            ctx.pack,
            kb_dir=str(ctx.kb_dir),
            dump_dir=str(ctx.dump_dir),
            mode=args.mode or str(cfg["sync"]["mode"]),
            ttl_seconds=int(cfg["sync"]["ttl_seconds"]),
            refused=refused,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL sync plan {exc}", file=sys.stderr)
        return 1
    if args.as_json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print(f"{'SOURCE':<18} {'KIND':<8} {'LAST_FETCHED':<28} {'ACTION'}")
        for row in plan["sources"]:
            print(one_line(f"{row['source']:<18} {row['kind']:<8} {row['last_fetched']:<28} {row['action']}"))
        print(f"store_fp={plan['store_fingerprint']} expected_fp={plan['expected_fingerprint']} needs_rebuild={plan['needs_rebuild']}")
    for name, why in refused.items():
        print(f"FAIL sync plan source {name!r}: {why}", file=sys.stderr)
    if waiting:
        print(waiting, file=sys.stderr)
    return 4 if refused else 0


def _schedule(args: argparse.Namespace) -> int:
    kb_abs = str(Path(args.kb).resolve())
    if args.every_minutes < 1:
        print(f"FAIL sync schedule {args.every_minutes} minutes: it has to be 1 or more", file=sys.stderr)
        return 1
    if not (_can_be_copied(str(ROOT)) and _can_be_copied(kb_abs)):
        print("FAIL sync schedule a folder name has a quote, a percent sign, a backslash, a character that cannot be shown or a key, so no command can be printed for it: rename the folder first", file=sys.stderr)
        return 1
    print(json.dumps(_schedules(args.every_minutes, str(ROOT), kb_abs), ensure_ascii=False, indent=2))
    return 0


def _watch(args: argparse.Namespace) -> int:
    try:
        cfg = load_effective_yaml(Path(args.kb).resolve())
        interval = args.interval if args.interval is not None else int(cfg["sync"]["periodic_interval_seconds"])
        runs = 0
        while True:
            runs += 1
            ns = argparse.Namespace(kb=args.kb, mode="always", ttl_seconds=0)
            try:
                rc = _run_once(ns)
            except SourceUnreachableError as exc:
                print(f"FAIL sync watch {exc}", file=sys.stderr)
                rc = 4
            finally:
                close_snapshots()
            if args.max_runs and runs >= args.max_runs:
                return rc
            time.sleep(max(1, interval))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL sync watch {exc}", file=sys.stderr)
        return 1


@closes_snapshots("sync")
def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "config":
        return _config(args)

    if args.cmd == "plan":
        return _plan(args)

    if args.cmd == "schedule":
        return _schedule(args)

    if args.cmd == "once":
        try:
            return _run_once(args)
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL sync once {exc}", file=sys.stderr)
            return 1

    if args.cmd == "watch":
        return _watch(args)

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
