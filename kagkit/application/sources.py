"""The one place that turns a registered source into a place to read."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

from kagkit.domain.disclosure import PEER_KIND, own_sources as own_sources  # noqa: PLC0414
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import TABLE_ORDER, Rows, Source
from kagkit.ports.protocols import WorkspaceFS


def all_but(*needed: str) -> tuple[str, ...]:
    """For `load_all(without=...)`: every table that is not needed. `source` is the one that does not grow with the wiki."""
    return tuple(table for table in TABLE_ORDER if table not in needed)


def chosen_sources(rows: Rows, names: str | Collection[str] | None) -> list[dict[str, Any]]:
    """The sources of this KB itself, or those of them that are named."""
    sources = own_sources(rows.table("source"))
    if not names:
        return sources
    wanted = {names} if isinstance(names, str) else names
    return [s for s in sources if s["name"] in wanted]


def source_place(raw: Mapping[str, Any], kb_dir: str, fs: WorkspaceFS) -> str:
    """Where a source is read. Lessons are read as they lie on this computer, also where another source of the same folder is read as it was pushed."""
    location = str(raw["location"])
    return fs.place_here(kb_dir, location) if raw["kind"] == LESSONS else fs.resolve_path(kb_dir, location)


def resolve_source(raw: Mapping[str, Any], kb_dir: str, fs: WorkspaceFS) -> Source:
    if raw["kind"] == PEER_KIND:  # its empty location would be the folder of this KB itself
        raise ValueError(f"{raw['name']} is another knowledge base and has no folder to read as a source")
    location = str(raw["location"])
    return Source(
        name=str(raw["name"]),
        kind=str(raw["kind"]),
        location=location if location.startswith(("http://", "https://")) else source_place(raw, kb_dir, fs),
        main_branch=str(raw["main_branch"]) if raw.get("main_branch") is not None else None,
        settings_json=str(raw.get("settings_json") or "{}"),
    )
