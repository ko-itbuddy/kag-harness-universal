"""Standardized DB-first AnswerPacket schema, Markdown renderer, and AI-response validator.

Only imports from `PURE_STDLIB` so it stays valid inside `kagkit/domain/`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from kagkit.domain.addresses import address_note
from kagkit.domain.alignment import asks_for_code
from kagkit.domain.decision import OPEN, REPLACED, doubt_about, is_open, place, stands_beside
from kagkit.domain.decision import describe as describe_decision
from kagkit.domain.imported import imported_from
from kagkit.domain.links import render_links
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import MODEL, PERSON, REFUTED, TOOL_CHECKED
from kagkit.domain.not_seen import NO_TEXT, MissingTexts, reason_in_korean
from kagkit.domain.record_date import RecordDate, describe_record_korean
from kagkit.domain.names import is_written_in
from kagkit.domain.read_from import read_from
from kagkit.domain.source_state import ENDED_MARK, of_ended_only, said_of_rows
from kagkit.domain.redaction import mask_tree, mask_values
from kagkit.domain.relation_values import in_words
from kagkit.domain.signatures import signature_of
from kagkit.domain.can_it_be_text import lines_of_asked, steps_in
from kagkit.domain.reach_text import lines_of_breaks, with_ended_ends
from kagkit.domain.relations import edges_in, ids_in, ids_on_lines, items_in, kind_was_found, lines_of_relations, with_ended
from kagkit.domain.source_date import CHANGED, SourceDate, day_of, describe_korean
from kagkit.domain.shown_groups import Beside, lines_beside
from kagkit.domain.writer_rules import attrs_of
from kagkit.domain.told import address, cell as _cell, cell_code as _code, cell_note, in_text, inert, joined, one_line, plain, quotation, starts_line, to_copy, told_in_json, web_address


NOT_CURRENT = ("changed", "gone", "unchecked")
ROWS = 20  # of the table; what belongs to the name asked for (1a) is never cut
FRONT_ROWS = 5  # with their excerpts before all others, so that a tool that cuts the text takes what is less sure
OTHER_RELATIONS = 5  # of the rows beside it: they stand before the excerpts, which say more
EXCERPT_LINES, ALL_EXCERPTS = 40, 160  # lines of one passage and of all
UNSURE_EXCERPTS = 40  # of all, when no row is sure to answer and somebody looks in the originals next
ALL_ROWS = "--all-rows"
NEXT_PAGE = "다음 쪽:"  # begins the line of `about` that holds a command
TABLE_HEAD = (
        "| 신뢰도 | ID (타입) | 출처 (Repo/Space) | 위치 (파일:라인/조항/노드) | 원본 링크 | 버전·커밋 해시 | 요약 |",
        "|---|---|---|---|---|---|---|",
)


@dataclass(frozen=True)
class EvidencePin:
    source: str
    kind: str
    locator: str
    version: str
    origin_url: str = ""
    stated_url: str = ""  # what the document itself gives as its link; nobody has checked it
    excerpt: str = ""
    drift_status: str = "same"
    superseded_by: str = ""
    read_error: str = ""
    when: SourceDate = SourceDate()
    kb: str = ""  # the KB that has the row
    read_from: str = ""  # `<repository>@<branch>`, where the packet does not say it of all code evidence
    running: str = ""  # the mark of evidence that is not, or may not be, on the running branch
    against: str = ""  # what it was compared with, or why nobody can say

    def __post_init__(self) -> None:
        for name in ("source", "locator", "read_from", "stated_url", "origin_url", "read_error", "against"):  # the rows themselves are masked where they are found
            object.__setattr__(self, name, mask_values(getattr(self, name)))

    def to_dict(self) -> dict[str, str]:
        return {
            "kb": self.kb,
            "source": self.source,
            **({"read_from": self.read_from} if self.read_from else {}),
            "kind": self.kind,
            "locator": self.locator,
            "version": self.version,
            "origin_url": self.origin_url,
            "stated_url": self.stated_url,
            "excerpt": self.excerpt,
            "drift_status": self.drift_status,
            "superseded_by": self.superseded_by,
            "read_error": self.read_error,
            **({"running_branch": self.running, "compared_with": self.against} if self.running else {}),
            **self.when.to_dict(),
        }


@dataclass(frozen=True)
class CitedFact:
    id: str
    node_type: str
    label: str
    summary: str
    confidence: str
    evidence: tuple[EvidencePin, ...] = ()
    confirmed_by: str = ""  # model | person, for a confirmed row
    no_source: bool = False  # confirmed, and it cites nothing
    written: RecordDate = RecordDate()
    found_by: tuple[str, ...] = ()  # the unreviewed everyday words that alone led to it (only for a lead)
    weak: bool = False  # it holds only a part of the question
    holds: tuple[str, ...] = ()  # of a row that does not hold the whole question: the words that it holds
    lacks: tuple[str, ...] = ()  # and those that it does not
    same_heading: int = 0  # of a passage found by its heading alone: how many others below that heading are not shown
    same_file: int = 0  # of the last shown passage of a file: how many others of it answer too and are not shown
    decision: Mapping[str, Any] | None = None  # how it stands, for a decision
    undecided: tuple[str, ...] = ()  # for a passage: the open decisions that brought it
    unknown: tuple[str, ...] = ()  # fields of the filter that this row has no value for
    kb: str = ""
    in_answer: bool = False  # of a lead: it also stands among the facts, beside another row
    several_definitions: str = ""  # its name has several in the file, and their callers are listed together
    signature: str = ""  # of a function whose signature was read: `Price.of(int cents): Price`
    fields: Mapping[str, Any] | None = None  # of a row of a list: what its declared fields hold

    @property
    def is_open(self) -> bool:
        return is_open(self.decision)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kb": self.kb,
            "id": self.id,
            "type": self.node_type,
            "label": self.label,
            "summary": self.summary,
            **({"signature": self.signature} if self.signature else {}),
            **({"fields": dict(self.fields)} if self.fields is not None else {}),
            "confidence": self.confidence,
            **({"confirmed_by": self.confirmed_by} if self.confirmed_by else {}),
            **({"no_source": True} if self.no_source else {}),
            **self.written.to_dict(),
            "found_by": list(self.found_by),
            "weak": self.weak,
            **({"same_heading": self.same_heading} if self.same_heading else {}),
            **({"same_file": self.same_file} if self.same_file else {}),
            **({"holds": list(self.holds), "lacks": list(self.lacks)} if self.holds else {}),
            "decision": {k: v for k, v in self.decision.items() if k != "authority"} if self.decision else None,
            **({"undecided": list(self.undecided)} if self.undecided else {}),
            **({"unknown": list(self.unknown)} if self.unknown else {}),
            **({"in_answer": True} if self.in_answer else {}),
            **({"several_definitions": self.several_definitions} if self.several_definitions else {}),
            "evidence": [e.to_dict() for e in self.evidence],
        }


@dataclass(frozen=True)
class AnswerPacket:
    question: str
    kb: str
    synced_at: str
    store_fingerprint: str
    sync_mode: str
    sync_fetched: tuple[str, ...]
    facts: tuple[CitedFact, ...]
    edges: tuple[dict[str, str], ...]
    warnings: tuple[str, ...] = ()
    unverified_badge: str = "미확인"
    counts: tuple[dict[str, Any], ...] = ()
    drifts: tuple[dict[str, Any], ...] = ()
    stale: tuple[dict[str, str], ...] = ()
    unchecked: tuple[dict[str, str], ...] = ()  # nobody could look at the original now; it may be as it was
    gone: int = 0
    missing_text: MissingTexts = MissingTexts()  # passages that this answer could not search
    answered_at: str = ""
    about: tuple[str, ...] = ()  # what was searched and read; no warning
    ended: tuple[tuple[str, str], ...] = ()  # (source, what is said behind it on each of its rows)
    result: str = "found"  # or "weak", "nothing", "undecided"
    missing: tuple[str, ...] = ()  # words of the question that can be a name and are nowhere in this KB
    stands: tuple[Mapping[str, Any], ...] = ()  # `words` and the places they are `in`, when no place holds them all
    near: tuple[str, ...] = ()  # known words to ask again with, when nothing was found
    left_out: int = 0  # matches that hold too little of the question to be shown
    leads: tuple[CitedFact, ...] = ()  # rows that only unreviewed everyday words lead to: no part of the answer
    leads_left_out: int = 0
    edges_left_out: int = 0  # relations beyond the limit of the pack
    relations: tuple[Mapping[str, Any], ...] = ()  # of what the question calls by name: all of them, in no other count
    breaks: tuple[Mapping[str, Any], ...] = ()  # of a question about a change: see domain/reach_text.py
    values: tuple[Mapping[str, Any], ...] = ()  # of a question about an empty value: see domain/can_it_be_text.py
    found: frozenset[str] = frozenset()  # the facts that the question itself found; the others stand beside one of them
    filter: tuple[Mapping[str, Any], ...] = ()  # the conditions of a filtered search, what matched them, and where the next page starts
    beside: Beside = Beside()  # calculated groups that rows of the answer are in: no evidence, and nothing to cite
    kbs: tuple[Mapping[str, str], ...] = ()  # name, id and visibility; the first is the KB that answers
    links: tuple[Mapping[str, Any], ...] = ()  # items of other KBs: no facts of this one, and in no count
    links_left_out: int = 0
    read_from: str = ""  # `<repository>@<branch>` when all code evidence has the same one
    parts: Mapping[str, int] = field(default_factory=dict)  # passages and facts with a word of the question: how many, and how many are not shown

    def _about_in_json(self) -> list[str]:
        """JSON writes a quote and a backslash in another way than a shell reads them: no command to copy with such a value."""
        odd = any(set("'\"\\`") & set(str(one.get("next") or "")) for one in self.filter)
        return [f"{NEXT_PAGE} filter 의 next 값 다음부터" if odd and line.startswith(NEXT_PAGE) else line for line in self.about]

    def to_dict(self) -> dict[str, Any]:
        return {**told_in_json(self._as_stored()), "question": self.question}

    def _as_stored(self) -> dict[str, Any]:
        return {
            "schema_version": 3,
            "question": self.question,
            "answered_at": self.answered_at,
            **({"missing_text": self.missing_text.to_dict()} if self.missing_text else {}),
            "kb": self.kb,
            "kbs": [dict(k) for k in self.kbs],
            "sync": {
                "mode": self.sync_mode,
                "synced_at": self.synced_at,
                "store_fingerprint": self.store_fingerprint,
                "fetched_sources": list(self.sync_fetched),
            },
            **({"read_from": self.read_from} if self.read_from else {}),
            "facts": [f.to_dict() for f in self.facts],
            "undecided": [f.id for f in self.facts if f.is_open],
            "edges": [dict(e) for e in self.edges],
            "counts": [dict(c) for c in self.counts],
            "drifts": [dict(d) for d in self.drifts],
            "stale": [dict(s) for s in self.stale],
            "unchecked": [dict(s) for s in self.unchecked],
            "gone": self.gone,
            "warnings": list(self.warnings),
            "about": self._about_in_json(),
            "result": self.result,
            "missing": list(self.missing),
            **({"stands": [dict(one) for one in self.stands]} if self.stands else {}),
            "near": list(self.near),
            "left_out": self.left_out,
            "leads": [f.to_dict() for f in self.leads],
            "leads_left_out": self.leads_left_out,
            "edges_left_out": self.edges_left_out,
            "relations": [dict(r) for r in self.relations],
            **({"breaks": [dict(one) for one in self.breaks]} if self.breaks else {}),
            **({"values": [dict(one) for one in self.values]} if self.values else {}),
            **({"filter": [dict(f) for f in self.filter]} if self.filter else {}),
            **self.beside.to_dict(),
            "links": [{**x, "url": web_address(str(x.get("url") or ""))} for x in self.links],
            "links_left_out": self.links_left_out,
            **({"parts": dict(self.parts)} if self.parts else {}),
            "unverified_badge": self.unverified_badge,
        }


def extract_version_and_locator(
    kind: str, locator: dict[str, Any], anchor: dict[str, Any]
) -> tuple[str, str]:
    """Build deterministic human-readable `(locator_str, version_pin)` from raw evidence JSON."""
    if kind == "code":
        path = str(locator.get("path") or "")
        line = locator.get("line")
        line_end = locator.get("line_end")
        if line is not None and line_end is not None:
            loc_str = f"{path}:{line}-{line_end}"
        elif line is not None:
            loc_str = f"{path}:{line}"
        else:
            loc_str = path
        commit = str(anchor.get("commit") or "")[:12]
        blob = str(anchor.get("blob_sha") or "")[:12]
        parts = []
        if commit:
            parts.append(f"git:{commit}")
        if blob:
            parts.append(f"blob:{blob}")
        return loc_str or "code:?", " ".join(parts) if parts else "sha:?"

    if kind in ("doc", "doc_lines", LESSONS):
        doc_id = str(locator.get("doc_id") or "")
        section = str(locator.get("section") or "root")
        para = locator.get("paragraph", 1) if kind == "doc" else locator.get("line", 1)
        loc_str = f"{doc_id}#{section}:{para}"
        rev = str(anchor.get("revision") or "")
        sha = str(anchor.get("sha256") or "")[:12]
        if rev:
            return loc_str, f"rev:{rev} (sha:{sha})" if sha else f"rev:{rev}"
        return loc_str, f"sha:{sha}" if sha else "sha:?"

    if kind == "law":
        act = str(locator.get("act") or "")
        article = str(locator.get("article") or "")
        loc_str = f"{act} {article}".strip()
        eff = str(anchor.get("effective_from") or "")
        ver = str(anchor.get("version") or "v1")
        sha = str(anchor.get("sha256") or "")[:12]
        return loc_str or "law:?", f"effective:{eff}@{ver} (sha:{sha})" if eff else f"@{ver} (sha:{sha})"

    if kind == "design":
        fk = str(locator.get("file_key") or "")
        nid = str(locator.get("node_id") or "")
        pid = str(locator.get("page_id") or "")
        tkey = str(locator.get("ticket_key") or "")
        uid = str(locator.get("unit_id") or anchor.get("unit_id") or "unit")
        if fk and nid:
            loc_str = f"figma:{fk}/{nid}"
        elif pid:
            loc_str = f"confluence:{pid}"
        elif tkey:
            loc_str = f"jira:{tkey}"
        else:
            loc_str = f"unit:{uid}"
        ver = str(anchor.get("version") or "v1")
        ver_tag = ver if ver.startswith("@") else f"@{ver}"
        img_sha = str(anchor.get("image_sha256") or "")[:12] or "none"
        doc_sha = str(anchor.get("sha256") or "")[:12] or "none"
        return loc_str, f"{ver_tag} (img:{img_sha}, sha:{doc_sha})"

    if kind == "paper":
        doi = str(locator.get("doi") or "")
        page = locator.get("page", "")
        para = locator.get("paragraph", "")
        loc_str = f"{doi} p.{page}:{para}".strip()
        ver = str(anchor.get("version") or "v1")
        sha = str(anchor.get("sha256") or "")[:12]
        return loc_str, f"@{ver} (sha:{sha})" if sha else f"@{ver}"

    if kind == "web":
        url = str(locator.get("url") or "")
        frag = str(locator.get("fragment") or "")[:40]
        loc_str = f"{url}#{frag}" if frag else url
        ret = str(anchor.get("retrieved_at") or "")
        sha = str(anchor.get("sha256") or "")[:12]
        return loc_str, f"retrieved:{ret} (sha:{sha})" if ret else f"sha:{sha}"

    return json.dumps(locator, ensure_ascii=False, sort_keys=True), json.dumps(
        anchor, ensure_ascii=False, sort_keys=True
    )


def extract_origin_url(
    kind: str, locator: dict[str, Any], anchor: dict[str, Any] | None = None
) -> str:
    anc = anchor or {}
    if kind == "design":
        url = str(locator.get("origin_url") or anc.get("origin_url") or "").strip()
        if url:
            return url
        fk = str(locator.get("file_key") or "").strip()
        nid = str(locator.get("node_id") or "").strip()
        if fk and nid:
            return f"https://www.figma.com/design/{fk}?node-id={nid.replace(':', '-')}"
        return ""
    if kind == "web":
        return str(locator.get("url") or "").strip()
    return str(locator.get("origin_url") or anc.get("origin_url") or "").strip()


def _infer_chunk_kind(
    ch: Mapping[str, Any],
    loc_obj: dict[str, Any],
    adapter_by_kind: dict[str, str],
    source_kind_by_name: dict[str, str],
) -> str:
    src_name = str(ch.get("source") or "")
    skind = source_kind_by_name.get(src_name, "")
    if skind and skind in adapter_by_kind:
        return adapter_by_kind[skind]
    if "act" in loc_obj and "article" in loc_obj:
        return "law"
    if "unit_id" in loc_obj:
        return "design"
    if "path" in loc_obj:
        return "code"
    if "doi" in loc_obj:
        return "paper"
    if "url" in loc_obj:
        return "web"
    return "doc"


@dataclass
class _Packing:
    """What the facts and relations of one packet are made from; `origins` collects where its code evidence is read from."""

    ev_by_key: Mapping[str, list[dict[str, Any]]]
    adapter_by_kind: dict[str, str]
    source_kinds: dict[str, str]
    edge_by_key: Mapping[tuple[str, str, str], dict[str, Any]]
    excerpts: Mapping[tuple[str, int], str]
    errors: Mapping[tuple[str, int], str]
    drifts: Mapping[tuple[str, int], tuple[str, str]]
    dates: Mapping[tuple[str, int], SourceDate]
    records: Mapping[str, RecordDate]
    stated: Mapping[tuple[str, int], str]
    decisions: Mapping[str, Any]
    repositories: Mapping[str, str]
    home: str
    running: Mapping[tuple[str, int], tuple[str, str]] = field(default_factory=dict)  # evidence that is not on the running branch
    origins: set[str] = field(default_factory=set)

    def origin_of(self, source: object, kind: str, anchor: Mapping[str, Any]) -> str:
        if kind != "code":
            return ""
        found = mask_values(read_from(str(source), anchor, self.repositories))
        self.origins.add(found)
        return found

    def placed(self, ev: Mapping[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """(the adapter of this evidence, its locator, its anchor)."""
        return self.adapter_by_kind.get(str(ev["kind"]), str(ev["kind"])), json.loads(str(ev["locator_json"])), json.loads(str(ev["anchor_json"]))

    def edge(self, e: Mapping[str, Any]) -> dict[str, Any]:
        src, rel, dst = str(e.get("src")), str(e.get("rel")), str(e.get("dst"))
        erow = self.edge_by_key.get((src, rel, dst)) or {}
        rk = f"edge:{src}|{rel}|{dst}"
        info: dict[str, Any] = {
            "kb": self.home, "src": src, "rel": rel, "dst": dst,
            "confidence": str(erow.get("confidence") or "heuristic"), "origin": str(erow.get("origin") or ""),
        }
        evs = self.ev_by_key.get(rk, [])
        if info["confidence"] == "confirmed":
            info["confirmed_by"] = str(erow.get("confirmed_by") or MODEL)
            if not evs:
                info["no_source"] = True
        if erow.get("rests_on"):
            info["rests_on"] = list(erow["rests_on"])
        info |= self.records.get(rk, RecordDate()).to_dict()
        if beside := stands_beside(info, self.decisions):
            info["decisions"] = beside.strip()
        if e.get("undecided"):
            info["undecided"] = list(e["undecided"])
        info |= {name: True for name in ("two_way", "no_reason") if e.get(name)}
        if e.get("several_definitions"):
            info["several_definitions"] = str(e["several_definitions"])
        if values := in_words(erow):
            info["values"] = values
        if evs:
            first, number = evs[0], (rk, int(evs[0].get("seq") or 0))
            kind, locator, anchor = self.placed(first)
            said, version = extract_version_and_locator(kind, locator, anchor)
            info |= {"source": mask_values(str(first["source"])), "locator": mask_values(said), "version": version}
            if origin := self.origin_of(first["source"], kind, anchor):
                info["read_from"] = origin
            info |= self.dates.get(number, SourceDate()).to_dict()
            if tool := imported_from(evs):
                info["imported_from"] = mask_values(tool)
            if (status := self.drifts.get(number, ("same", ""))[0]) in NOT_CURRENT:
                info["drift_status"] = status
            if number in self.running:
                info["running_branch"], info["compared_with"] = self.running[number][0], mask_values(self.running[number][1])
        return info

    def pin(self, source: object, kind: str, locator: dict[str, Any], anchor: dict[str, Any], number: tuple[str, int], excerpt: str) -> EvidencePin:
        said, version = extract_version_and_locator(kind, locator, anchor)
        origin = web_address(extract_origin_url(kind, locator, anchor))
        status, newer = self.drifts.get(number, ("same", ""))
        running, against = self.running.get(number, ("", ""))
        return EvidencePin(
            running=running, against=against,
            source=str(source or ""), kind=kind, locator=said, version=version, origin_url=origin,
            stated_url="" if origin else self.stated.get(number, ""), excerpt="" if status in NOT_CURRENT else excerpt,
            drift_status=status, superseded_by=newer if status == "superseded" else "", read_error=self.errors.get(number, ""),
            when=self.dates.get(number, SourceDate()), kb=self.home, read_from=self.origin_of(source, kind, anchor),
        )

    def fact(self, n: Mapping[str, Any]) -> CitedFact:
        nid = str(n["id"])
        rk = f"node:{nid}"
        pins = []
        for ev in self.ev_by_key.get(rk, []):
            number = (rk, int(ev.get("seq") or 0))
            pins.append(self.pin(ev["source"], *self.placed(ev), number, self.excerpts.get(number, "")))
        return CitedFact(
            id=nid,
            node_type=str(n.get("type") or ""),
            label=str(n.get("label") or ""),
            summary=str(n.get("summary") or ""),
            confidence=str(n.get("confidence") or "heuristic"),
            evidence=tuple(pins),
            confirmed_by=str(n.get("confirmed_by") or MODEL) if n.get("confidence") == "confirmed" else "",
            no_source=n.get("confidence") == "confirmed" and not pins,
            found_by=tuple(n.get("found_by") or ()),
            weak=bool(n.get("weak")),
            unknown=tuple(n.get("unknown") or ()),
            holds=tuple(n.get("holds") or ()),
            lacks=tuple(n.get("lacks") or ()),
            decision=self.decisions.get(nid) or n.get("decision"),
            written=self.records.get(rk, RecordDate()),
            in_answer=bool(n.get("in_answer")),
            several_definitions=str(n.get("several_definitions") or ""),
            signature=signature_of(n),
            kb=self.home,
        )

    def passage(self, ch: Mapping[str, Any], cid: str, rows: Sequence[CitedFact]) -> CitedFact | None:
        """The passage as a fact of its own; None when one of `rows` that is not weak brings its text."""
        locator = json.loads(str(ch.get("locator_json") or "{}"))
        anchor = json.loads(str(ch.get("anchor_json") or "{}"))
        kind = _infer_chunk_kind(ch, locator, self.adapter_by_kind, self.source_kinds)
        said = extract_version_and_locator(kind, locator, anchor)[0]
        if any(ev.source == ch.get("source") and ev.locator == said and ev.excerpt for f in rows if not f.weak for ev in f.evidence):
            return None
        text = str(ch.get("text") or "")
        pin = self.pin(ch.get("source"), kind, locator, anchor, (cid, 0), text[:400])
        return CitedFact(
            id=cid,
            node_type="chunk",
            kb=self.home,
            weak=bool(ch.get("weak")),
            holds=tuple(ch.get("holds") or ()),
            lacks=tuple(ch.get("lacks") or ()),
            same_heading=int(ch.get("same_heading") or 0),
            same_file=int(ch.get("same_file") or 0),
            unknown=tuple(ch.get("unknown") or ()),
            undecided=tuple(ch.get("undecided") or ()),
            label=str(ch.get("source") or ""),
            summary=NO_TEXT if ch.get("text") is None else text.splitlines()[0][:120] if text else "",
            confidence="heuristic",
            written=self.records.get(f"chunk:{cid}", RecordDate()),
            evidence=(replace(pin, superseded_by="", read_error=NO_TEXT) if ch.get("text") is None else replace(pin, superseded_by=""),),
        )


def _among_the_rows(rows: list[CitedFact], passages: list[CitedFact], asked_for: set[str], question: str, adapter_by_kind: Mapping[str, str]) -> list[CitedFact]:
    """The passages behind the rows that the question itself found, before those that are only beside them."""
    first = sum(1 for f in rows if f.id in asked_for)
    line, code = rows[:first], asks_for_code(question)

    def gives_way(row: CitedFact, passage: CitedFact) -> bool:
        """Code that nobody confirmed and that holds no word more than the passage; without `holds` it is all of them."""
        if code or passage.weak or row.confidence == "confirmed" or not row.evidence:
            return False
        if any(adapter_by_kind.get(ev.kind, ev.kind) != "code" for ev in row.evidence):
            return False
        return row.weak or not passage.holds or bool(row.holds) and set(row.holds) <= set(passage.holds)

    for passage in reversed(passages):
        at = next((i for i in range(len(line), 0, -1) if line[i - 1].node_type != "chunk" and not gives_way(line[i - 1], passage)), 0)
        line.insert(at, passage)
    return [*line, *rows[first:]]


@dataclass
class _Parts:
    """What the steps of a bundle come to, each thing once."""

    facts: list[CitedFact] = field(default_factory=list)
    edges: dict[tuple[str, str, str], dict[str, Any]] = field(default_factory=dict)
    counts: list[dict[str, Any]] = field(default_factory=list)
    drifts: list[dict[str, Any]] = field(default_factory=list)
    asked_for: set[str] = field(default_factory=set)  # rows that a search found, not only as a neighbour


def _may_stand(passage: Mapping[str, Any], rows: bool) -> bool:
    """Where a step before it found `rows`, a passage is part of the answer only when it is told to stand beside them."""
    return bool(passage.get("chunk_id")) and (not rows or bool(passage.get("beside")))


def passages_in_answer(bundle: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The passages that an answer can show, for who has to read something about each of them."""
    found: list[Mapping[str, Any]] = []
    rows = False
    for data in bundle.values():
        if data.get("kind") in ("nodes", "graph"):
            rows = rows or any(n.get("id") for n in data.get("items", []))
        elif data.get("kind") == "chunks":
            found += [ch for ch in data.get("items", []) if _may_stand(ch, rows)]
            rows = rows or bool(found)
    return found


def _parts_of(bundle: Mapping[str, Any], packing: _Packing, question: str) -> _Parts:
    out, seen = _Parts(), set[str]()
    for data in bundle.values():
        kind, items = data.get("kind"), data.get("items", [])
        if kind in ("nodes", "graph"):
            for n in items:
                if (nid := str(n.get("id") or "")) and nid not in seen:
                    seen.add(nid)
                    out.facts.append(packing.fact(n))
                    if kind == "nodes":
                        out.asked_for.add(nid)
        for e in items if kind == "edges" else data.get("edges", []) if kind in ("nodes", "graph") else ():
            key = (str(e.get("src")), str(e.get("rel")), str(e.get("dst")))
            if key not in out.edges:
                out.edges[key] = packing.edge(e)
        if kind == "counts":
            out.counts.extend(dict(c) for c in items)
        elif kind == "drifts":
            out.drifts.extend(dict(d) for d in items)
        elif kind == "chunks":
            rows, passages = out.facts, list[CitedFact]()
            for ch in items:
                cid = str(ch.get("chunk_id") or "")
                if cid in seen or not _may_stand(ch, bool(rows)):
                    continue
                seen.add(cid)
                if passage := packing.passage(ch, cid, rows):
                    passages.append(passage)
            out.facts = _among_the_rows(rows, passages, out.asked_for, question, packing.adapter_by_kind)
    return out


def build_answer_packet(
    *,
    question: str,
    kb: str,
    bundle: dict[str, Any],
    ev_by_key: dict[str, list[dict[str, Any]]],
    adapter_by_kind: dict[str, str],
    source_kind_by_name: dict[str, str] | None = None,
    edge_by_key: dict[tuple[str, str, str], dict[str, Any]] | None = None,
    excerpt_by_ev: dict[tuple[str, int], str] | None = None,
    error_by_ev: dict[tuple[str, int], str] | None = None,
    drift_by_ev: Mapping[tuple[str, int], tuple[str, str]] | None = None,
    synced_at: str = "",
    store_fingerprint: str = "",
    sync_mode: str = "manual",
    sync_fetched: list[str] | None = None,
    warnings: list[str] | None = None,
    unverified_badge: str = "미확인",
    stale: list[dict[str, str]] | None = None,
    unchecked: list[dict[str, str]] | None = None,
    gone: int = 0,
    date_by_ev: Mapping[tuple[str, int], SourceDate] | None = None,
    record_by_key: Mapping[str, RecordDate] | None = None,
    answered_at: str = "",
    decisions: Mapping[str, Mapping[str, Any]] | None = None,
    leads: Sequence[dict[str, Any]] = (),
    kbs: Sequence[Mapping[str, str]] = (),
    stated_by_ev: Mapping[tuple[str, int], str] | None = None,
    repositories: Mapping[str, str] | None = None,
    running_by_ev: Mapping[tuple[str, int], tuple[str, str]] | None = None,
) -> AnswerPacket:
    home = str(kbs[0].get("name") or "") if kbs else ""
    packing = _Packing(
        ev_by_key, adapter_by_kind, source_kind_by_name or {}, edge_by_key or {}, excerpt_by_ev or {}, error_by_ev or {},
        {} if drift_by_ev is None else drift_by_ev, date_by_ev or {}, record_by_key or {}, stated_by_ev or {},
        {} if decisions is None else decisions, repositories or {}, home, running_by_ev or {},
    )
    parts = _parts_of(bundle, packing, question)
    facts, edges = sorted(parts.facts, key=lambda f: (f.weak, place(f.decision))), list(parts.edges.values())
    led = [packing.fact(n) for n in leads]
    everywhere = packing.origins.pop() if len(packing.origins) == 1 else ""
    if everywhere:  # said once, at the top
        facts, led = ([replace(f, evidence=tuple(replace(ev, read_from="") for ev in f.evidence)) for f in some] for some in (facts, led))
        for edge in edges:
            edge.pop("read_from", None)
    return AnswerPacket(
        read_from=everywhere,
        question=question,
        kb=kb,
        synced_at=synced_at,
        store_fingerprint=store_fingerprint,
        sync_mode=sync_mode,
        sync_fetched=tuple(sync_fetched or []),
        facts=tuple(facts),
        edges=tuple(edges),
        warnings=tuple(warnings or []),
        unverified_badge=unverified_badge,
        counts=tuple({"kb": home, **c} for c in parts.counts),
        drifts=tuple({"kb": home, **d} for d in parts.drifts),
        stale=tuple({"kb": home, **s} for s in stale or []),
        unchecked=tuple({"kb": home, **s} for s in unchecked or []),
        gone=gone,
        answered_at=answered_at,
        leads=tuple(led),
        kbs=tuple(kbs),
        found=frozenset(parts.asked_for),
    )


NO_REASON = " [무슨 관계인지 정해지지 않음]", " [what relation it is was never said]"  # of a link that is no ground for a statement


def grade_badge(item: Mapping[str, Any], unverified_badge: str = "미확인") -> str:
    """The grade as shown; a confirmed row says who confirmed it, and without a record that is a model.

    A model had nothing to check a row against that cites nothing: that one is shown as unconfirmed. So is a link of which nobody said
    the reason: what was confirmed is only that somebody wrote it.
    """
    confidence = item.get("confidence")
    if item.get("no_reason") and confidence == "confirmed":
        return f"[heuristic:{unverified_badge}]"
    if confidence == "confirmed" and item.get("no_source") and item.get("confirmed_by") != PERSON:
        return f"[heuristic:{unverified_badge}]"
    if confidence == "confirmed":
        return f"[confirmed:{item.get('confirmed_by') or MODEL}]"
    return f"[{confidence}]" if confidence in (TOOL_CHECKED, REFUTED) else f"[heuristic:{unverified_badge}]"


def _source_note(item: Mapping[str, Any]) -> str:
    """Said of a confirmed row or relation that cites nothing."""
    if not item.get("no_source"):
        return ""
    if item.get("confirmed_by") == PERSON:
        return " **[근거 없음: 사람이 맞다고 했고, 출처는 적혀 있지 않음]**"
    return " **[근거 없음: 모델의 검토만으로는 확인된 것이 아님]**"


def _notes(fact: CitedFact) -> str:
    """What a reader must know about the row and how it was found."""
    out = _source_note({"no_source": fact.no_source, "confirmed_by": fact.confirmed_by})
    out += f" **[undecided: {_cell(', '.join(fact.undecided))}]**" if fact.undecided else ""
    out += f" **[{_cell(fact.several_definitions)}]**" if fact.several_definitions else ""
    if fact.unknown:
        out += f" **[기록 안 됨: {_cell(', '.join(fact.unknown))}]**"
    if fact.found_by:
        out += f" **[검토 안 된 일상어로만 찾음: {_cell(', '.join(fact.found_by))}]**"
    if fact.in_answer:
        out += " **[위의 표에도 있음: 다른 행의 이웃으로]**"
    if fact.same_heading:
        out += f" **[제목으로 찾음: 같은 제목 아래 {fact.same_heading}개 더 있음]**"
    if fact.same_file:
        out += f" **[이 파일에 {fact.same_file}개 더 있음]**"
    if held := _cell(", ".join(fact.holds)):
        if not fact.weak:
            return f"{out} [맞는 낱말: {held}]"
        rest = f", {_cell(fact.lacks[0])} 없음" if len(fact.holds) + len(fact.lacks) == 2 else ""
        return f"{out} **[weak: 질문의 일부만 맞음. {held} 있음{rest}]**"
    return f"{out} **[weak: 질문의 일부만 맞음]**" if fact.weak else out


def _signature(fact: CitedFact) -> str:
    return f" `{_code(fact.signature)}`" if fact.signature else ""


def _cell_mark(fact: CitedFact) -> str:
    return f" {cell_note(describe_decision(fact.decision))}" if fact.decision else ""


def marks(fact: CitedFact) -> str:
    """All that a row says beside its grade, for a line that shows neither the table nor the excerpt."""
    status = sorted({ev.drift_status for ev in fact.evidence} & {*NOT_CURRENT, "superseded"})
    return "".join(f" **[{one}]**" for one in status) + _cell_mark(fact) + _notes(fact)


def why_unchecked(entries: Sequence[Mapping[str, str]], korean: bool) -> str:
    """The different reasons why originals could not be looked at, the first three of them."""
    why = list(dict.fromkeys(str(e["detail"]) for e in entries))
    said = [in_text(one_line(reason_in_korean(w) if korean else w)) for w in why[:3]]
    more = len(why) - 3
    return "; ".join(said) + ((f" 외 {more}가지" if korean else f" and {more} more") if more > 0 else "")


def render_stale(entries: tuple[dict[str, str], ...] | list[dict[str, str]]) -> list[str]:
    """Recorded text next to current text, for evidence whose original changed."""
    lines: list[str] = []
    for s in entries:
        status = "could not check" if s["status"] == "unchecked" else s["status"]
        since = f" since {day}" if (day := day_of(s.get("outdated_since", ""))) else ""
        if not since and (day := day_of(s.get("outdated_noticed_at", ""))):
            since = f", first noticed {day}"
        lines.append(f"- `{_code(s['id'])}` **`{_code(s['locator'])}`** (`{_code(s['source'])}`, {status}{since})")
        lines.append("  - 기록 당시 (recorded):")
        lines.extend(quotation(s["recorded"], 6, "    ") if s["recorded"] else ["    (저장된 원문 없음)"])
        version = f" {_cell(s['current_version'])}" if s["current_version"] else ""
        lines.append(f"  - 현재 (current{version}):")
        lines.extend(quotation(s["current"], 6, "    ") if s["current"] else ["    (could not check: 지금 원문을 읽지 못함)"])
    return [" ".join(line.splitlines()) for line in lines]


def facts_in_tables(packet: AnswerPacket) -> list[CitedFact]:
    if not packet.relations:
        return list(packet.facts)
    return [f for f in packet.facts if f.id in packet.found or f.is_open or f.node_type == "chunk"]


def _holds_little(rows: Sequence[CitedFact]) -> bool:
    """Whether every row was found by its words and none holds more than a third of the words of the question."""
    return bool(rows) and all((f.holds or f.lacks) and 3 * len(f.holds) <= len(f.holds) + len(f.lacks) for f in rows)


def with_fields(facts: Sequence[CitedFact], bundle: Mapping[str, Any]) -> tuple[CitedFact, ...]:
    """The rows of a list with what their fields hold, so that another program need not ask for them one by one.
    Masked and marked like the other words of a row. A passage has no fields."""
    rows = {str(one.get("id")): one for step in bundle.values() for one in step.get("items", []) if "attrs_json" in one}

    def values(row: Mapping[str, Any]) -> dict[str, Any]:
        return {name: told_in_json(value, True) for name, value in mask_tree(attrs_of(row)).items()}

    return tuple(replace(fact, fields=values(rows[fact.id])) if fact.id in rows else fact for fact in facts)


def with_ended_callers(packet: AnswerPacket) -> AnswerPacket:
    """Each related item whose lines stand in the code of an ended service says so, as the rows of the table do.

    A row that rests on ended services alone stands below those in use.
    """
    ended = {name: mark for name, mark in packet.ended if mark.startswith(ENDED_MARK)}
    if not ended:
        return packet
    facts = tuple(sorted(packet.facts, key=lambda f: (f.weak, place(f.decision), of_ended_only((ev.source for ev in f.evidence), ended))))

    edges = tuple(sorted(({**e, "ended": ended[e["source"]]} if e.get("source") in ended else e for e in packet.edges), key=lambda e: "ended" in e))
    return replace(packet, facts=facts, relations=with_ended(packet.relations, ended), breaks=with_ended_ends(packet.breaks, ended), edges=edges)


def not_covered(packet: AnswerPacket) -> tuple[str, ...] | None:
    """None: the question found rows of its own, or the complete list of the name asked for is there. Otherwise somebody has to
    look in the originals: only weak rows, so many rows that none stands out, or a best row that holds a third of the question or less. A word that is nowhere is no reason by itself: it is
    often an everyday one beside a row that answers. The words are those of the question that no row holds."""
    rows = [f for f in packet.facts if not f.is_open]
    if packet.relations or not packet.question or packet.result not in ("nothing", "weak") and len(rows) <= ROWS and not _holds_little(rows):
        return None
    held = {word for f in rows for word in f.holds}
    return tuple(dict.fromkeys((*packet.missing, *(w for f in rows for w in f.lacks if w not in held))))


def shown_in_text(packet: AnswerPacket) -> set[str]:
    """`chunk:<id>` or `node:<id>` of all that the text of this answer names as a row of its own."""
    facts = (*facts_in_tables(packet), *packet.leads)
    return {f"{'chunk' if f.node_type == 'chunk' else 'node'}:{f.id}" for f in facts} | {f"node:{i}" for i in ids_on_lines(packet.relations)}


def _behind(mark: str) -> str:
    return f" **[{mark}]**" if mark else ""


def _not_running(packet: AnswerPacket) -> list[str]:
    """The top of the answer: which rows are not on the running branch, said once for each thing they were compared with."""
    rows: dict[tuple[str, str], dict[str, None]] = {}
    for fact in facts_in_tables(packet):
        for ev in fact.evidence:
            if ev.running:
                rows.setdefault((ev.running, ev.against), {})[fact.id] = None
    out = []
    for (mark, against), ids in rows.items():
        said, how = said_of_rows(mark, [f"`{_code(i)}`" for i in ids], _code(against) if "@" in against else _cell(against))
        out += [f"> **{said}** ({how})", ""]
    return out


class _Page:
    """One answer as it is written out: what several of its parts need."""

    def __init__(self, packet: AnswerPacket, all_rows: bool) -> None:
        self.packet, self.all_rows = packet, all_rows
        self.now = datetime.fromisoformat(packet.answered_at) if packet.answered_at else None
        self.has_any = bool(packet.facts or packet.edges or packet.relations or packet.counts or packet.drifts)
        self.ended = {name: f" ({_cell(mark)})" for name, mark in packet.ended}
        self.same_date, self.same_record = self._said_once()
        self.later: list[CitedFact] = []  # rows of the table that stand in 5a
        self.room = ALL_EXCERPTS  # lines of excerpts that may still be written

    def dated(self, when: SourceDate) -> str:
        return f" · {describe_korean(when, self.now)}" if self.now else ""

    def recorded(self, fact: CitedFact) -> str:
        return f" · {describe_record_korean(fact.written)}" if self.now else ""

    def _said_once(self) -> tuple[str, str]:
        """The date of the originals and that of the record, each when it is the same in every row of a longer table."""
        rows = [f for f in self.packet.facts if not f.is_open]
        if len(rows) < 3:
            return "", ""
        dates, records = {self.dated(ev.when) for f in rows for ev in f.evidence}, {self.recorded(f) for f in rows}
        return dates.pop() if len(dates) == 1 else "", records.pop() if len(records) == 1 else ""

    @staticmethod
    def where(ev: EvidencePin) -> str:
        return _code(f"{ev.read_from} {ev.locator}" if ev.read_from else ev.locator)

    @staticmethod
    def version_of(ev: EvidencePin) -> str:
        if ev.drift_status == "superseded":
            return f"{_code(ev.version)} [superseded -> {_code(ev.superseded_by)}]"
        return f"{_code(ev.version)} [{ev.drift_status}]" if ev.drift_status in NOT_CURRENT else _code(ev.version)

    def pinned(self, fact: CitedFact) -> str:
        """The evidence of a row outside the table, with its dates."""
        pins = ", ".join(f"`{self.where(ev)}` (`{self.version_of(ev)}`{self.dated(ev.when)}){_behind(ev.running)}" for ev in fact.evidence)
        return f"{pins or self.packet.unverified_badge}{self.recorded(fact)}"

    def badge(self, item: Mapping[str, Any]) -> str:
        return grade_badge(item, self.packet.unverified_badge)

    def table_lines(self, f: CitedFact) -> list[str]:
        badge = self.badge(f.to_dict())
        written = "" if self.same_record else self.recorded(f)
        said = f"{_cell(f.summary or f.label)}{_signature(f)}{_cell_mark(f)}{_notes(f)}{written} |"
        if not f.evidence:
            shown = badge if f.no_source and f.confirmed_by == PERSON else self.packet.unverified_badge
            return [f"| `{shown}` | `{_code(f.id)}` ({_cell(f.node_type)}) | - | - | - | - | {said}"]
        out = []
        for ev in f.evidence:
            origin_cell = f"[원본]({link})" if (link := address(ev.origin_url)) else f"[문서에 적힌 링크]({link}) (확인 안 함)" if (link := address(ev.stated_url)) else "-"
            out.append(
                f"| `{badge}` | `{_code(f.id)}` ({_cell(f.node_type)}) | `{_code(ev.source)}`{self.ended.get(ev.source, '')}{_behind(ev.running)} | "
                f"`{self.where(ev)}` | {origin_cell} | `{self.version_of(ev)}`{'' if self.same_date else self.dated(ev.when)} | {said}"
            )
        return out

    def excerpts(self, facts: Sequence[CitedFact]) -> list[str]:
        out: list[str] = []
        for f in facts:
            for ev in f.evidence:
                if ev.excerpt and ev.drift_status not in NOT_CURRENT:
                    out.append(f"- **`{self.where(ev)}`** (`{_code(ev.version)}`){_behind(ev.running)}{_cell_mark(f)}{_notes(f)}:")
                    most = max(6, min(EXCERPT_LINES, self.room))
                    out.extend(quotation(ev.excerpt, most, "  "))
                    if (long := len(ev.excerpt.splitlines())) > most:
                        out.append(f"  {long}줄 중 {most}줄입니다 (cut: {most} of {long} lines)")
                    self.room -= min(long, most)
                elif ev.read_error and ev.drift_status not in NOT_CURRENT:
                    out.append(f"- **`{self.where(ev)}`**: 읽기 오류 (`{_code(ev.read_error)}`)")
        return out

    def head(self) -> list[str]:
        packet = self.packet
        pages = iter([str(f["next"]) for f in packet.filter if f.get("next")])

        def about(line: str) -> str:
            """The id in a command to copy stays as it is."""
            if not line.startswith(NEXT_PAGE) or not (after := next(pages, "")):
                return plain(line)
            return f"{NEXT_PAGE} {to_copy('--after', after, 'JSON 답의 filter 에 있는 next 값 다음부터')}"

        out = [f"# AnchorWiki 응답: {packet.question}" if packet.question else "# AnchorWiki 응답", ""]
        if packet.missing_text:
            out += [f"> {packet.missing_text.in_korean(packet.kb)}", ""]
        out += _not_running(packet)
        if packet.stale or packet.gone:
            out += [f"> **원본이 바뀌었습니다 (the original has changed): {len(packet.stale) + packet.gone}건.** 바뀐 항목은 4b 를 확인하세요.", ""]
        if packet.unchecked:
            out += [f"> **원본을 확인하지 못했습니다 (could not be checked): {len(packet.unchecked)}건.** 이유: {why_unchecked(packet.unchecked, korean=True)}. 그동안 바뀌었는지는 모릅니다. 4d 를 확인하세요.", ""]
        drifted = len(packet.stale) + packet.gone or sum(1 for d in packet.drifts if d.get('status') not in ('same', 'unchecked'))
        out += [
            "## 1. 핵심 결과 (DB Query Summary)",
            f"- KB: `{_code(packet.kb)}` | 지문: `{packet.store_fingerprint or 'unknown'}`",
            f"- 동기화: `mode={_code(packet.sync_mode)}` | 시각: `{_code(packet.synced_at) or 'n/a'}` | 갱신 소스: `{_code(', '.join(packet.sync_fetched)) or 'none(fresh)'}`",
            f"- 조회 건수: 근거 사실 **{len(packet.facts)}건**, 관계 경로 **{len(packet.edges)}건**, 집계 **{len(packet.counts)}건**, 드리프트 **{drifted}건**",
            *([f"- 코드 근거의 저장소@브랜치: `{_code(packet.read_from)}`"] if packet.read_from else []),
            *(f"- {about(line)}" for line in packet.about),
        ]
        if packet.relations:
            out += ["", "## 1a. 물은 이름의 관계 (Direct relations of the name asked for: all of them)", *lines_of_relations(packet.relations, self.badge, korean=True)]
        if packet.breaks:
            out += ["", "## 1b. 지우거나 바꾸면 깨질 수 있는 곳, 몇 단계 떨어져 있든 (What may break, however many steps away)", *lines_of_breaks(packet.breaks, self.badge, korean=True)]
        if packet.values:
            out += ["", "## 1c. 값이 비면 (What becomes of the empty value, and whether it can be)", *lines_of_asked(packet.values, self.badge, korean=True)]
        return out

    def table(self) -> list[str]:
        """Section 2 and 2a. The rows that are left for 5a are noted."""
        packet, badge = self.packet, self.packet.unverified_badge
        out = ["", "## 2. 근거 명세표 (Provenance Table)"]
        if self.same_date or self.same_record:
            out += [f"모든 행{self.same_date}{self.same_record}", ""]
        out += TABLE_HEAD
        # Beside a name with a complete list: what the question found, and apart from it what only shares words. The list has the rows beside the name.
        shown = facts_in_tables(packet)
        word_matches = [f for f in shown if f.weak and not f.is_open] if packet.relations else []
        if not packet.facts:
            said = "노드 행은 없으며 아래 관계 경로/집계/드리프트 결과를 확인하세요." if self.has_any else f"일치하는 근거를 찾지 못했습니다 ({badge})."
            out.append(f"| `{badge}` | - | - | - | - | - | {said} |")
        else:
            if all(f.is_open for f in packet.facts):
                out.append("| - | - | - | - | - | - | 정해진 내용은 없습니다. 아직 정해지지 않은 것은 2b 를 확인하세요. |")
            rows = [f for f in shown if not f.is_open and f not in word_matches]
            kept = rows if self.all_rows else rows[:ROWS]
            self.later = kept[FRONT_ROWS:]
            out += [line for f in kept[:FRONT_ROWS] for line in self.table_lines(f)]
            if self.later:
                out += ["", f"다음 {len(self.later)}행은 5a 에 있습니다 (the next {len(self.later)} row(s) stand in 5a)"]
            if left := len(rows) - len(kept):
                out += ["", f"가장 잘 맞는 {len(kept)}행입니다. 덜 맞는 {left}행은 같은 명령에 `{ALL_ROWS}` 를 붙이면 나옵니다 (left out: {left} row(s), {ALL_ROWS} shows them)"]
        if beside := len(packet.facts) - len(shown):
            out += ["", f"행 {beside}건은 이 표에 없습니다: 물은 이름과 바로 이어진 것은 1a 에 모두 있고, 전체는 `--format json` 의 facts 에 있습니다."]
        if word_matches:
            out += ["", "## 2a. 낱말만 겹치는 것 (Only shares words with the question, may be about something else)", *TABLE_HEAD]
            out += [line for f in word_matches for line in self.table_lines(f)]
        return out

    def undecided(self) -> list[str]:
        waiting = [(f, f.decision) for f in self.packet.facts if f.is_open and f.decision]
        out = ["", "## 2b. 아직 정해지지 않은 것 (Not Decided Yet, no basis for a statement of fact)"] if waiting else []
        for f, decision in waiting:
            until = f"그때까지 쓰는 것: {_cell(decision['default'])}" if decision["default"] else "그때까지 쓰는 것 없음 (nothing is in use)"
            out.append(
                f"- `[open]` `{self.badge(f.to_dict())}` `{_code(f.id)}`: {_cell(decision['question'] or f.label)}"
                f" — 정할 사람: {_cell(decision['owner'])}. {until}. 근거: {self.pinned(f)}{doubt_about(decision)}{_notes(f)}")
        return out

    def edge_line(self, e: Mapping[str, Any]) -> str:
        when = SourceDate(*(e.get(k, "") for k in ("source_date", "date_precision", "date_unknown_reason", "date_meaning")))
        extra = f" ({_cell(' '.join(filter(None, (e.get('read_from'), e['locator']))))} @ {_cell(e['version'])}{self.dated(when)})" if e.get("locator") else ""
        mark = f" [{e['drift_status']}]" if e.get("drift_status") else ""
        written = f" · {describe_record_korean(RecordDate.from_dict(e))}" if self.now else ""
        undecided = f" **[undecided: {_cell(', '.join(e['undecided']))}]**" if e.get("undecided") else ""
        several = f" **[{_cell(e['several_definitions'])}]**" if e.get("several_definitions") else ""
        several += f" [옮겨 옴: {_cell(e['imported_from'])}]" if e.get("imported_from") else ""
        rel = f"`{_code(e['rel'])}`"
        several += f" [{_cell(e['values'])}]" if e.get("values") else ""
        return f"- `{self.badge(e)}` `{_code(e['src'])}` {joined(rel, e.get('two_way'))} `{_code(e['dst'])}`{NO_REASON[0] if e.get('no_reason') else ''}{several}{extra}{_source_note(e)}{written}{inert(address_note(e))}{' ' + inert(e['decisions']) if e.get('decisions') else ''}{mark}{_behind(str(e.get('running_branch') or ''))}{_behind(_cell(e.get('ended', '')))}{undecided}"

    def relations(self, unsure: bool) -> list[str]:
        packet = self.packet
        out = ["", "## 3. 관계 경로 (Cross-Repo / Graph Edges)"]
        # The list above has those of the name. Of the others only what is related to these is shown, and nothing when one kind was asked for.
        listed, one_kind = edges_in(packet.relations), kind_was_found(packet.relations)
        edges = [e for e in packet.edges if (e["src"], e["rel"], e["dst"]) not in listed]
        beyond = max(0, packet.edges_left_out - max(0, len(listed) - (len(packet.edges) - len(edges))))  # the lists can hold more than was searched
        shown = edges
        if packet.relations:
            near = ids_in(packet.relations)
            shown = [] if one_kind else [e for e in edges if near & {e["src"], e["dst"]}]
            out.append("- 물은 이름의 관계는 1a 에 모두 있습니다" + (". 아래는 거기 있는 것들의 다른 관계입니다" if shown else ""))
        if not self.all_rows:
            shown = [] if unsure else shown[:OTHER_RELATIONS]  # relations of rows that may not belong to the question
        if not packet.edges and not packet.relations:
            return [*out, "- 연결된 관계 경로 없음"]
        out += [self.edge_line(e) for e in shown]
        if more := len(edges) - len(shown) + beyond:
            out.append(f"- 다른 행들의 관계 {more}건은 적지 않음 (left out: {more} relation(s) of other rows)" if packet.relations
                       else f"- 관계 {more}건 더 있음 (left out: {more} more relation(s))" + ("" if len(edges) == len(shown) else f". 같은 명령에 `{ALL_ROWS}`"))
        return out

    def beside_the_answer(self) -> list[str]:
        """Sections 3a to 3c: links to other knowledge bases, counts, drift."""
        packet, out = self.packet, list[str]()
        if packet.links:
            out += ["", "## 3a. 다른 지식 베이스로 이어진 항목 (Linked in other knowledge bases, in no count above)", *render_links(packet.links, packet.links_left_out)]
        if packet.counts:
            out += ["", "## 3b. 집계 결과 (Counts)"]
            out += [f"- `{_code(str(c['group']))}`: **{c['count']}**" if "group" in c else f"- total: **{c.get('count', 0)}**" for c in packet.counts]
        if packet.drifts:
            out += ["", "## 3c. 드리프트 점검 (Drift)"]
            out += [f"- `{d.get('status')}` `{_code(str(d.get('citation')))}` ({_cell(str(d.get('detail')))})" for d in packet.drifts]
        return out

    def originals(self) -> list[str]:
        """Sections 4 to 4d, and what the dates mean."""
        packet = self.packet
        behind = {id(f) for f in self.later}
        front = self.excerpts([f for f in packet.facts if id(f) not in behind])
        out = ["", "## 4. 원문 발췌 (Verified Excerpts)", *(front or ["- 발췌 본문 없음 (`answer.py --place '<근거 위치>'` 로 볼 수 있음)"])]
        if packet.stale or packet.gone:
            out += ["", "## 4b. 바뀐 원본 (Changed Originals, not verified)", *render_stale(packet.stale)]
            if packet.gone:
                out.append(f"- gone: 원본이 사라진 항목 {packet.gone}건 (`--include-stale` 로 표시)")
        if groups := lines_beside(packet.beside, korean=True):
            out += ["", "## 4c. 계산된 묶음 (근거 아님, calculated groups, not evidence)", *(f"- {line}" for line in groups)]
        if packet.unchecked:
            out += ["", "## 4d. 확인하지 못한 원본 (Could Not Be Checked, not verified)", *render_stale(packet.unchecked)]
        dates = [ev.when for f in (*packet.facts, *packet.leads) for ev in f.evidence]
        if any(d.at and d.meaning == CHANGED for d in dates) or any(e.get("source_date") for e in packet.edges):
            out += ["", "날짜는 인용한 줄을 이 저장소에서 마지막으로 바꾼 커밋의 날짜입니다. 다른 곳에서 복사해 온 내용은 더 오래됐을 수 있습니다."]
        return out

    def notes(self) -> list[str]:
        """Section 5: the warnings, and what the grades of the answer mean."""
        packet = self.packet
        out = ["", "## 5. 미확인 · 주의사항 (Unverified / Drift Notes)", *(f"- {starts_line(w)}" for w in packet.warnings)]
        if not self.has_any:
            if not packet.warnings:
                out.append(f"- 검색 결과가 없어 본 질문의 답은 **{packet.unverified_badge}** 상태입니다.")
            return out
        relations = [*packet.edges, *items_in(packet.relations), *(end for one in packet.breaks for end in one["ends"]), *steps_in(packet.values)]
        grades = {f.confidence for f in packet.facts} | {e.get("confidence", "heuristic") for e in relations}
        if TOOL_CHECKED in grades:
            out.append(f"- `[{TOOL_CHECKED}]` 행은 분석 도구가 코드에서 찾은 것입니다. 같은 커밋에서 다시 돌리면 같은 결과가 나오지만, 독립 검토를 거친 것은 아닙니다.")
        confirmed = [x for x in (*(f.to_dict() for f in packet.facts), *relations) if x.get("confidence") == "confirmed"]
        bare = [x for x in confirmed if x.get("no_source")]
        if any(x.get("confirmed_by") != PERSON and not x.get("no_source") for x in confirmed):
            out.append("- `[confirmed:model]` 행은 다른 모델이 근거와 대조해 통과시킨 것이고, 사람이 확인한 것은 아닙니다.")
        if len({f.node_type == "chunk" for f in packet.facts}) > 1:
            out.append("- `(chunk)` 행은 원본 문서의 구절을 그대로 옮긴 것이고, 검토한 사실이 아닙니다.")
        if any(e.get("rests_on") for e in relations):
            out.append("- `[address ...]` 가 붙은 관계는 도구가 이었지만, 그 주소가 어느 서버인지는 사람이 확인하지 않았습니다.")
        if any(x.get("confirmed_by") == PERSON for x in confirmed):
            out.append("- `[confirmed:person]` 행은 사람이 직접 확인한 것입니다.")
        if any(x.get("confirmed_by") == PERSON for x in bare):
            out.append("- `[confirmed:person]` 가운데 \"근거 없음\"이 붙은 행은 사람이 맞다고 했지만 출처가 적혀 있지 않습니다. 인용할 때 그렇게 밝히세요.")
        if grades - {"confirmed", TOOL_CHECKED} or any(x.get("confirmed_by") != PERSON for x in bare):
            out.append(f"- `[heuristic:{packet.unverified_badge}]` 행은 아직 `kb-reviewer`의 독립 검토·승격 전이므로 확정 근거로 단정하지 마세요.")
        elif TOOL_CHECKED not in grades and not bare and not packet.warnings:
            out.append("- 조회된 모든 근거 행이 `confirmed` 상태이며 최신 커밋/버전 해시와 연결되어 있습니다.")
        return out

    def behind_the_answer(self) -> list[str]:
        """Sections 5a and 6, and how much more holds a word of the question."""
        packet, out = self.packet, list[str]()
        if self.later:
            out += ["", "## 5a. 그다음 행 (Further rows, a less good match than those of 2)", *TABLE_HEAD,
                    *(line for f in self.later for line in self.table_lines(f)), "", *self.excerpts(self.later)]
        if packet.leads:
            total = len(packet.leads) + packet.leads_left_out
            out += ["", f"## 6. 답이 아닌 단서: 검토 안 된 일상어로만 찾은 행 (Leads, {len(packet.leads)} of {total})",
                    "- 따로 표시한 행이 아니면 위의 답과 건수에 들어 있지 않습니다. 질문과 관계있는 내용인지 먼저 확인하세요."]
            out += [f"- `{self.badge(f.to_dict())}` `{_code(f.id)}` {_cell(f.summary or f.label)} — {self.pinned(f)}{' **[undecided: 아직 정해지지 않음]**' if f.is_open else ''}{_cell_mark(f)}{_notes(f)}" for f in packet.leads]
        if packet.parts:
            hold, cut, every = packet.parts["hold_a_word"], packet.parts["not_shown"], packet.parts["not_shown_with_every_word"]
            if cut == hold and facts_in_tables(packet):
                lead = f"- 위에 보인 행과 별도로 질문의 낱말이 든 문단과 적어 둔 사실 {cut}개가 여기 없습니다. "
            else:
                lead = f"- 질문의 낱말이 든 문단과 적어 둔 사실은 모두 {hold}개이고, 그 가운데 {cut}개는 여기 없습니다. "
            out += ["", lead + (
                f"없는 것 가운데 {every}개는 질문의 낱말을 모두 담고 있습니다. 같은 명령에 `--in-parts`를 붙여 나눠 읽으세요 (read in parts: {every} that hold every word of the question are left out)."
                if every else "모두 읽으려면 같은 명령에 `--in-parts`를 붙이세요.")]
        return out


def render_answer_markdown(packet: AnswerPacket, all_rows: bool = False) -> str:
    page = _Page(packet, all_rows)
    unsure = not all_rows and not_covered(packet) is not None
    head, table = page.head(), page.table()  # the table notes the rows that the parts below leave for 5a
    if unsure:
        page.room = UNSURE_EXCERPTS
    lines = [*head, *table, *page.undecided(), *page.relations(unsure), *page.beside_the_answer(), *page.originals(), *page.notes(), *page.behind_the_answer()]
    # A name or a label with a line end must not look like a line of this answer.
    return "\n".join(" ".join(line.splitlines()) for line in lines) + "\n"


_BADGE_RE = re.compile(r"(\[confirmed(?::model|:person)?\]|\[tool-checked\]|\[refuted\]|\[heuristic:[^\]]+\]|미확인)")
_VERSION_PIN_RE = re.compile(
    r"(git:[0-9a-f]{7,}|rev:[^\s`|)]+|effective:\d{4}-\d{2}-\d{2}|@v?[A-Za-z0-9._-]+|sha:[0-9a-f]{7,}|img:[0-9a-f]{7,})"
)
# `desk@main fees.py:12`: a branch moves on, so it is no version of the text.
_READ_FROM_RE = re.compile(r"(?<![^\s`|(*])[^\s`|(*:@]+@[^\s`|]+ (?=[^\s`|]*:\d)")


def _names_version(text: str) -> bool:
    return _VERSION_PIN_RE.search(_READ_FROM_RE.sub("", text)) is not None


# Whether a text holds a place at all. Each part begins at one point of a word only, so the time grows with the length of a line.
_LOCATOR_RE = re.compile(
    r"(?<=[A-Za-z0-9_./-])\.[A-Za-z0-9]+:\d"  # path/file.py:12
    r"|(?<![^\s`:])(?:(?<=:)|[^\s`:])[^\s`:#]*#[^\s`:]+:\d"  # file#name:12
    r"|figma:(?:(?!figma:)[^/\s`])*(?:(?<!figma:)|figma:)/[^\s`]"  # figma:key/node, begun at the last figma: that has a key
    r"|confluence:\d|jira:[A-Z][A-Z0-9_]*-\d|unit:[A-Za-z0-9_.-]|제\d+조"
)
_EXTERNAL_FIGMA_RE = re.compile(r"\bfigma:([A-Za-z0-9_-]+)/[^\s`|)]+", re.IGNORECASE)
_EXTERNAL_JIRA_RE = re.compile(r"\bjira:([A-Za-z][A-Za-z0-9_]*-\d+)(?![A-Za-z0-9_])", re.IGNORECASE)
_EXTERNAL_REF_RE = re.compile(r"\b(?:figma:|confluence:|jira:)", re.IGNORECASE)
_HTTP_LINK_RE = re.compile(r"https?://\S+")


def validate_ai_response_markdown(
    md_text: str,
    *,
    unverified_badge: str = "미확인",
    require_locator: bool = True,
    require_commit_or_version: bool = True,
) -> tuple[bool, list[str]]:
    """Verify an AI-generated reply complies with the standardized provenance format."""
    errors: list[str] = []
    if not md_text.strip():
        return False, ["empty response"]
    has_badge = bool(_BADGE_RE.search(md_text)) or (
        bool(unverified_badge) and unverified_badge in md_text
    )
    if not has_badge:
        errors.append(
            f"missing confidence badge ([confirmed:model] / [confirmed:person] / [{TOOL_CHECKED}] / [heuristic:{unverified_badge}] / {unverified_badge})"
        )
    no_results = "일치하는 근거를 찾지 못했습니다" in md_text or "관계 경로/집계/드리프트 결과를 확인하세요" in md_text
    if require_commit_or_version and not no_results:
        if not _names_version(md_text):
            errors.append("missing commit/version pin (git:/rev:/effective:/@v/sha:)")
    if require_locator and ("[confirmed" in md_text or f"[{TOOL_CHECKED}]" in md_text) and not _LOCATOR_RE.search(md_text):
        errors.append("confirmed citation requires a concrete locator (path:line, doc#sec:para, figma:/confluence:/jira:/제N조)")

    urls = _HTTP_LINK_RE.findall(md_text)
    if _EXTERNAL_REF_RE.search(md_text) and not urls:
        errors.append("figma/confluence/jira citation requires an http(s) origin_url link")
    else:
        for fk in _EXTERNAL_FIGMA_RE.findall(md_text):
            if not any(fk in u for u in urls):
                errors.append(f"figma:{fk} citation missing matching figma.com origin_url containing {fk!r}")
        for key in _EXTERNAL_JIRA_RE.findall(md_text):
            up = key.upper()
            if not any(re.search(rf"/browse/{re.escape(up)}(?:[/?#)|\]]|$)", u, re.IGNORECASE) for u in urls):
                errors.append(f"jira:{up} citation missing matching /browse/{up} origin_url")

    return len(errors) == 0, errors


def validate_ai_response_against_packet(
    md_text: str,
    packet_data: dict[str, Any],
) -> tuple[bool, list[str]]:
    """Cross-check an AI Markdown response against the exact DB-first AnswerPacket JSON."""
    badge = str(packet_data.get("unverified_badge") or "미확인")
    stated = [*(packet_data.get("facts") or []), *(packet_data.get("edges") or [])]
    # Nothing in this answer has a source, and a person confirmed some of it: there is no version or place to ask for.
    unsourced = any(x.get("no_source") and x.get("confirmed_by") == PERSON for x in stated) and not any(
        x.get("evidence") or x.get("version") for x in stated)
    ok, errors = validate_ai_response_markdown(
        md_text, unverified_badge=badge, require_locator=not unsourced, require_commit_or_version=not unsourced)
    facts_by_id = {str(f.get("id")): f for key in ("leads", "facts") for f in packet_data.get(key) or []}
    for nid, fact in facts_by_id.items():
        state = (fact.get("decision") or {}).get("state")
        about = "\n".join(line for line in md_text.splitlines() if is_written_in(nid, line))
        if about and state == OPEN and not re.search(r"(?<![A-Za-z0-9_])open(?![A-Za-z0-9_])|undecided|not decided|미정|정해지지 않|정하지 않", about):
            errors.append(f"decision {nid!r} is not taken yet; say so where it is cited, it is no basis for a statement of fact")
        if about and state == REPLACED and not re.search(r"replaced|대체|바뀌기 전|예전|옛", about):
            errors.append(f"decision {nid!r} was replaced by {fact['decision']['replaced_by']!r}; say so where it is cited")
    for nid in re.findall(r"`\[[^\]`]+\]`\s*\|\s*`((?:cluster|grouping)\.[^`]+)`", md_text):
        if nid.strip() not in facts_by_id:
            errors.append(f"{nid!r} is a calculated group and no evidence; cite its members")
    ends = [end for one in packet_data.get("breaks") or [] for end in one["ends"]]
    related = {(str(i["id"]), str(i["confidence"])) for i in (*items_in(packet_data.get("relations") or []), *ends)}
    related |= {(str(step["by"]), str(step["confidence"])) for step in steps_in(packet_data.get("values") or [])}
    listed = {str(e.get(end)) for e in packet_data.get("edges") or [] for end in ("src", "dst")} | set(facts_by_id) | {nid for nid, _ in related}
    grouped = {str(m) for g in packet_data.get("groups") or [] for m in g.get("members") or []} - listed
    for nid in re.findall(r"`\[[^\]`]+\]`\s*\|\s*`([^`]+)`", md_text):
        if nid.strip() in grouped:
            errors.append(f"{nid.strip()!r}: only a calculated group names it, and that is no evidence; ask for it, then cite that answer")
    for link in packet_data.get("links") or []:
        nid = str(link.get("item"))
        if link.get("usable") or nid in facts_by_id:
            continue
        for line in md_text.splitlines():
            if is_written_in(nid, line) and not re.search(
                r"미확인|확인하지 (?:못|않)|바뀌|바뀜|없음|없어|사라|사실로 쓰지|not checked|not looked at|changed|gone|not there|unverified", line, re.IGNORECASE
            ):
                errors.append(f"{nid!r} of {link.get('kb')} is {link.get('status')!r} and no basis for a statement of fact; say so where it is cited")
                break
    for m in re.finditer(r"`\[(confirmed|tool-checked)(?::(\w+))?\]`\s*\|\s*`([^`]+)`", md_text):
        grade, by, nid = m.group(1), m.group(2) or "", m.group(3).strip()
        fact = facts_by_id.get(nid)
        if fact is None and (nid, grade) in related:
            continue
        if fact is None:
            errors.append(f"cited {grade} node {nid!r} not present in AnswerPacket")
            continue
        if fact.get("confidence") != grade:
            errors.append(f"node {nid!r} is {fact.get('confidence')!r} in AnswerPacket, not {grade}")
            continue
        if by != (fact.get("confirmed_by") or by):
            errors.append(f"node {nid!r} is confirmed by a {fact['confirmed_by']} in AnswerPacket; write [confirmed:{fact['confirmed_by']}]")
        if fact.get("no_source") and fact.get("confirmed_by") != PERSON:
            errors.append(f"node {nid!r} has no source, and a model's review alone confirms nothing; write [heuristic:{badge}]")
        elif fact.get("no_source") and not any(
            nid in line and re.search(r"근거(?:가|는)? 없|출처(?:가|는)? (?:없|적혀 있지 않)|no source", line) for line in md_text.splitlines()
        ):
            errors.append(f"node {nid!r} was confirmed by a person without a source; say that no source is given where it is cited")
        evs = fact.get("evidence") or []
        if evs and not any(str(e.get("version") or "").split(" ")[0] in md_text for e in evs if e.get("version")):
            errors.append(f"node {nid!r} missing matching version pin from AnswerPacket")
        for ev in evs:
            if ev.get("drift_status") == "superseded" and not any(
                tok in md_text.lower() for tok in ("superseded", "구판", "개정", "대체")
            ):
                errors.append(f"node {nid!r} cites superseded evidence without noting superseded/구판/개정")
                break
    return len(errors) == 0, errors
