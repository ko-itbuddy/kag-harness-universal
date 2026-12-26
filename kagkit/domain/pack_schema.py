"""Pure domain pack schema models and pack lint rules."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Container, Iterable

from kagkit.domain.asked_words import Asked
from kagkit.domain.disclosure import PEER_EVIDENCE, PEER_KIND, RESERVED
from kagkit.domain.lesson_files import LESSONS
from kagkit.domain.model import CORE_CONCEPT_RELS, PERSON, says_person
from kagkit.domain.path_pattern import fault_in

VALID_FIELD_TYPES: frozenset[str] = frozenset({"text", "int", "float", "bool", "date"})
VALID_EVIDENCE_ADAPTERS: frozenset[str] = frozenset({"code", "doc", "doc_lines", LESSONS, "law", "paper", "web", "design"})
VALID_TERM_RULE_KINDS: frozenset[str] = frozenset({"identifier_split", "title_words", "field_value"})
VALID_MIGRATION_OPS: frozenset[str] = frozenset(
    {
        "add_type",
        "add_field",
        "rename_field",
        "rename_type",
        "add_rel",
        "retire_type",
        "map_values",
    }
)
# "tool": only tools write it, or a hand that fills an open gap. "tool-only": never by hand.
VALID_WRITERS: frozenset[str] = frozenset({"", "tool", "tool-only"})
# What becomes of a row of this type when the document it was read from is gone: it stays and is reported, or goes with it.
KEEP, FOLLOW = "keep", "follow"
VALID_ORIGINALS: frozenset[str] = frozenset({KEEP, FOLLOW})
# Who may close a gap with this reason: `tool` means indexing or an analyzer has to change.
VALID_GAP_CLOSERS: frozenset[str] = frozenset({"model", "person", "tool"})
MIGRATION_NAME_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)$")
DECISION, REPLACES, SAME_SUBJECT, AMENDS = "decision", "replaces", "same-subject", "amends"
# What a type is, across domains. The catalogue of relations says which roles a relation joins.
ROLES = (
    "code", "door", "queue", "clock", "store", "data", "column", "group", "work", "text", "view", "rule", "duty", "penalty", DECISION, "option",
)
ANY = "*"
_DECISION_FIELDS = {
    "state": "text", "question": "text", "owner": "text", "default": "text", "decided_on": "date", "decided_by": "text",
}
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


@dataclass(frozen=True)
class FieldSpec:
    name: str
    field_type: str  # text | int | float | bool | date
    required: bool = True

    @staticmethod
    def parse(name: str, spec: str) -> "FieldSpec":
        raw = spec.strip()
        required = True
        if raw.endswith("?"):
            required = False
            raw = raw[:-1].strip()
        return FieldSpec(name=name, field_type=raw, required=required)


@dataclass(frozen=True)
class NodeTypeSpec:
    key: str
    label_ko: str
    fields: dict[str, FieldSpec] = field(default_factory=dict)
    writer: str = ""
    role: str = ""  # DECISION: rows with a state, see domain/decision.py
    part: str = ""  # `role`, or what the catalogue of relations says of a type with this name
    original: str = KEEP  # KEEP or FOLLOW
    readable: tuple[str, ...] = ()  # the fields whose text a person reads: `split.py` offers them, and no other by itself


@dataclass(frozen=True)
class Names:
    """What a list is called that is seen from one end of a relation."""

    ko: str
    en: str


TWO_WAY = "two"


@dataclass(frozen=True)
class RelationMeaning:
    """See domain/relation_catalogue.py. `src` is the end that acts, names or claims."""

    name: str
    purpose: str = ""
    means: str = ""
    way: str = "one"
    at_src: Names | None = None
    at_dst: Names | None = None
    between: tuple[tuple[str, str], ...] = ()  # pairs of roles
    writer: str = ""
    proof: str = ""  # "both": a quote for each end
    waits: str = ""  # the end that waits while the other one is not done
    follows: str = ""  # the end to look at when the other one changes
    stands_in: bool = False  # what comes to dst gets src: whoever uses dst breaks with src, the others that stand in for dst do not
    once: bool = False  # it leads from the thing that is asked about and no further
    under: str = ""  # the wider relation it belongs to
    asked: Asked = Asked()  # the words with which a question asks for it
    weak: bool = False  # says only that there is something
    now: dict[str, str] = field(default_factory=dict)  # role of the source, or ANY -> the name that is used instead
    fields: dict[str, FieldSpec] = field(default_factory=dict)
    nth: int = 10**6  # its place in the catalogue; one that only a pack names stands behind all of them

    def joins(self, src: str, dst: str) -> bool:
        return (src, dst) in self.between or (self.way == TWO_WAY and (dst, src) in self.between)


@dataclass(frozen=True)
class RelSpec:
    key: str
    label_ko: str
    src: tuple[str, ...]
    dst: tuple[str, ...]
    writer: str = ""
    role: str = ""  # REPLACES, AMENDS or SAME_SUBJECT, between decisions
    fields: dict[str, FieldSpec] = field(default_factory=dict)  # see domain/relation_values.py; none of them is required
    said: dict[str, Any] = field(default_factory=dict)  # what the pack itself says about the meaning
    own: RelationMeaning | None = None  # read from `said`
    asked: Asked = Asked()  # its words here: what the pack says and what the catalogue says of its name
    # What the catalogue says of this name, each for a role of the source or ANY. Ask `Pack.meaning`, never this.
    shared: tuple[tuple[str, RelationMeaning], ...] = ()
    # Of several packs read as one: the pairs of types that it joins, and who writes each. None: every `src` with every `dst`.
    pairs: dict[tuple[str, str], str] | None = None

    def allows(self, src: str, dst: str) -> bool:
        return src in self.src and dst in self.dst if self.pairs is None else (src, dst) in self.pairs


@dataclass(frozen=True)
class EvidenceKindSpec:
    key: str
    adapter: str
    node_types: tuple[str, ...] = ()
    locator_schema: dict[str, str] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    authority: int = 0  # of two decisions that conflict, the one with the higher number is shown first


@dataclass(frozen=True)
class ChunkerRule:
    name: str
    source_kind: str
    globs: tuple[str, ...]
    strategy: str  # markdown_sections | list_lines | lessons | code_symbols | law_articles | paper_paragraphs | web_sections


@dataclass(frozen=True)
class ExtractorRule:
    name: str
    source_kind: str
    globs: tuple[str, ...]
    node_type: str
    pattern: str
    kind: str  # symbol | call | import | article | regulation
    rel: str = ""
    attrs: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TermRuleSpec:
    kind: str  # identifier_split | title_words | field_value
    node_types: tuple[str, ...] = ()
    field_name: str = ""


@dataclass(frozen=True)
class TermSeed:
    term: str
    concept: str
    phrase: str = ""


@dataclass(frozen=True)
class MigrationStep:
    op: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MigrationSpec:
    version: str
    slug: str
    sha256: str
    steps: tuple[MigrationStep, ...] = ()


@dataclass(frozen=True)
class Pack:
    name: str
    version: str
    description_ko: str
    checklist_version: str
    max_steps: int
    max_rows: int
    node_types: dict[str, NodeTypeSpec]
    rels: dict[str, RelSpec]
    concept_rels: tuple[str, ...]
    evidence_kinds: dict[str, EvidenceKindSpec]
    chunkers: tuple[ChunkerRule, ...]
    extractors: tuple[ExtractorRule, ...]
    term_rules: tuple[TermRuleSpec, ...]
    term_seeds: tuple[TermSeed, ...]
    reviewer_md: str
    migrations: tuple[MigrationSpec, ...]
    has_examples: bool
    has_eval: bool
    raw_fingerprint: str = ""
    gap_reasons: dict[str, str] = field(default_factory=dict)  # reason code -> who may close it
    parts: tuple[Pack, ...] = ()  # the packs that were merged into this one, see domain/pack_merge.py
    only_a_person_refutes: bool = False  # what a tool checked or a person confirmed; a model still refutes the rest

    def all_concept_rels(self) -> frozenset[str]:
        return frozenset(CORE_CONCEPT_RELS) | frozenset(self.concept_rels)

    def adapter_of(self, kind: str) -> str:
        """The name of what reads this kind of evidence or source."""
        return self.evidence_kinds[kind].adapter if kind in self.evidence_kinds else kind

    def person_refutes(self, node_type: str | None) -> bool:
        """Whether only a person refutes a proven or confirmed row of this type: the pack that brings the type says so.

        A row that is no node, or whose type no pack brings, is protected as soon as one of the packs asks for it.
        """
        packs = self.parts or (self,)
        return any(p.only_a_person_refutes for p in [p for p in packs if node_type in p.node_types] or packs)

    def meaning(self, rel: str, src: str, dst: str) -> RelationMeaning | None:
        """What `rel` means between these two types. None: one-way, with the label of the pack and nothing else.

        The name alone does not decide: a relation of somebody's own may have a name of the catalogue by chance.
        """
        spec = self.rels.get(rel)
        if spec is None:
            return None
        a, b = (self.node_types[t].part if t in self.node_types else "" for t in (src, dst))
        fits = (meant for role, meant in spec.shared if role in (ANY, a) and meant.joins(a, b))
        return next(fits, spec.own)

    def two_way(self, rel: str, src: str, dst: str) -> bool:
        """Whether neither end of `rel` between these two types is the source of the other: it is drawn ↔."""
        meant = self.meaning(rel, src, dst)
        return meant is not None and meant.way == TWO_WAY


# The built-in rules alone, for who may not open the pack of a wiki yet.
NO_PACK = Pack("none", "0", "", "", 0, 0, {}, {}, (), {}, (), (), (), (), "", (), False, False)


def _unknown_types(label: str, named: Iterable[str], known: Container[str]) -> list[str]:
    return [f"{label} references unknown node type {key!r}" for key in named if key not in known]


def _role_errors(pack: Pack) -> list[str]:
    errors: list[str] = []
    decisions = {key for key, spec in pack.node_types.items() if spec.role == DECISION}
    for key, spec in sorted(pack.node_types.items()):
        if spec.role not in ("", *ROLES):
            errors.append(f"node type {key!r} has invalid role {spec.role!r}")
        if spec.role == DECISION:
            for name, wanted in _DECISION_FIELDS.items():
                given = spec.fields.get(name)
                if given is None or given.field_type != wanted or given.required:
                    errors.append(f"node type {key!r} with role {DECISION!r} needs the field {name} = \"{wanted}?\"")
    for key, rel in sorted(pack.rels.items()):
        if rel.role not in ("", REPLACES, AMENDS, SAME_SUBJECT):
            errors.append(f"relation {key!r} has invalid role {rel.role!r}")
        elif rel.role == AMENDS and {*rel.src} & decisions and {*rel.dst} & decisions:
            continue  # regulations are amended too, and a wiki may hold the packs of both
        elif rel.role and not {*rel.src, *rel.dst} <= decisions:
            errors.append(f"relation {key!r} with role {rel.role!r} may only join types with role {DECISION!r}")
    return errors


def lessons_fault(pack: Pack) -> str:
    """Before a pack is read, the name of the kind alone says that a person is asked in the words for lessons and that no git is started."""
    wrong = [key for key, spec in pack.evidence_kinds.items() if (key == LESSONS) != (spec.adapter == LESSONS)]
    return f"evidence kind {wrong[0]!r}: the kind {LESSONS!r} and the adapter {LESSONS!r} go together" if wrong else ""


def reserved_names(pack: Pack) -> list[str]:
    """Names of the pack that only links between knowledge bases may have."""
    names: list[tuple[str, Iterable[str]]] = [("node type", pack.node_types), ("relation", pack.rels), ("evidence kind", pack.evidence_kinds)]
    return [
        f"{what} {name!r}: names that begin with {RESERVED!r} are kept for links between knowledge bases; rename it in the pack"
        for what, known in names for name in known if name.startswith(RESERVED)
    ]


CHECKLIST_OF_A_PERSON = f"checklist_version in pack.toml may not be {PERSON!r}: a review that says so is one that a person gave. Write another value there, for example \"1\""


def _migration_errors(pack: Pack) -> list[str]:
    errors, numbers = [], []
    for mig in pack.migrations:
        if not re.match(r"^\d{4}$", mig.version):
            errors.append(f"migration version {mig.version!r} must be 4 digits")
            continue
        numbers.append(int(mig.version))
        errors += [f"migration {mig.version} has unknown op {step.op!r}" for step in mig.steps if step.op not in VALID_MIGRATION_OPS]
    if numbers and sorted(numbers) != (expected := list(range(1, len(numbers) + 1))):
        errors.append(f"migration numbering gap or duplicate: got {sorted(numbers)}, expected {expected}")
    return errors


def _head_errors(pack: Pack) -> list[str]:
    checks = (
        (not pack.name.strip(), "pack.name is empty"),
        (not pack.version.strip(), "pack.version is empty"),
        (says_person(pack.checklist_version), CHECKLIST_OF_A_PERSON),
        (not pack.description_ko.strip(), "pack.description_ko is empty"),
        (pack.max_steps < 1 or pack.max_rows < 1, "budget max_steps and max_rows must be >= 1"),
    )
    return [message for wrong, message in checks if wrong]


def _type_errors(pack: Pack) -> list[str]:
    errors = [] if pack.node_types else ["types.toml defines zero node types (empty input)"]
    for tkey, tspec in sorted(pack.node_types.items()):
        if not tspec.label_ko.strip():
            errors.append(f"node type {tkey!r} missing label_ko")
        if tspec.writer not in VALID_WRITERS:
            errors.append(f"node type {tkey!r} has invalid writer {tspec.writer!r}")
        if tspec.original not in VALID_ORIGINALS:
            errors.append(f"node type {tkey!r} has invalid original {tspec.original!r}: {KEEP!r} or {FOLLOW!r}")
        errors += [f"node type {tkey!r} says that {name!r} is readable, which is none of its fields" for name in tspec.readable if name not in tspec.fields]
        errors += [
            f"node type {tkey!r} field {fname!r} has invalid type {fspec.field_type!r}"
            for fname, fspec in sorted(tspec.fields.items()) if fspec.field_type not in VALID_FIELD_TYPES
        ]
    return errors


def _rel_errors(pack: Pack) -> list[str]:
    errors = [] if pack.rels else ["types.toml defines zero relations (empty input)"]
    for rkey, rspec in sorted(pack.rels.items()):
        if rspec.writer not in VALID_WRITERS:
            errors.append(f"relation {rkey!r} has invalid writer {rspec.writer!r}")
        errors += [
            f"relation {rkey!r} field {fname!r} must be one of {', '.join(f'{kind}?' for kind in sorted(VALID_FIELD_TYPES))}: no relation has to have it"
            for fname, fspec in sorted(rspec.fields.items()) if fspec.required or fspec.field_type not in VALID_FIELD_TYPES]
        errors += [f"relation {rkey!r} has empty {end} types" for end, named in (("src", rspec.src), ("dst", rspec.dst)) if not named]
        errors += _unknown_types(f"relation {rkey!r} src", rspec.src, pack.node_types)
        errors += _unknown_types(f"relation {rkey!r} dst", rspec.dst, pack.node_types)
    return errors + _word_errors(pack)


def _word_errors(pack: Pack) -> list[str]:
    """A word of a question that two relations of one pack claim would list both, whichever was meant."""
    errors: list[str] = []
    for part in pack.parts or (pack,):
        holders: dict[str, tuple[str, set[str]]] = {}
        for name, spec in sorted(part.rels.items()):
            one = {meant.name for _, meant in spec.shared} or {name}  # a retired name is the one in use
            for word in sorted(spec.asked.claimed()):
                first, theirs = holders.setdefault(word, (name, one))
                if not theirs & one:
                    errors.append(f"relations {first!r} and {name!r} both claim {word!r} in asked: take it from one, or list it in its shared")
    return errors


def _evidence_errors(pack: Pack) -> list[str]:
    errors = [] if pack.evidence_kinds else ["evidence.toml defines zero evidence kinds (empty input)"]
    for ekey, espec in sorted(pack.evidence_kinds.items()):
        if espec.adapter not in VALID_EVIDENCE_ADAPTERS and ekey not in (PEER_KIND, PEER_EVIDENCE):  # those are built in
            errors.append(f"evidence kind {ekey!r} has unknown adapter {espec.adapter!r}")
        errors += _unknown_types(f"evidence kind {ekey!r}", (t for t in espec.node_types if t != "*"), pack.node_types)
    return errors


def _rule_errors(pack: Pack) -> list[str]:
    """Chunkers, the file patterns of both kinds of rules, extractors and term rules."""
    errors = [] if pack.chunkers else ["extract.toml defines zero chunkers (empty input)"]
    for rule in pack.chunkers:
        adapters = {spec.adapter for key, spec in pack.evidence_kinds.items() if rule.source_kind in (key, spec.adapter)}
        errors += [
            f"chunker {rule.name!r}: the strategy {strategy!r} and the evidence adapter {adapter!r} go together; "
            f"{rule.source_kind!r} has {rule.strategy!r} with {', '.join(sorted(adapters))}"
            for strategy, adapter in (("list_lines", "doc_lines"), (LESSONS, LESSONS))
            if adapters and (rule.strategy == strategy) != (adapters == {adapter})]

    for what, pattern in [(f"{part} {rule.name!r}", g) for part, rules in (("chunker", pack.chunkers), ("extractor", pack.extractors))
                          for rule in rules for g in rule.globs]:
        if fault := fault_in(pattern):
            errors.append(f"{what}: the file pattern {pattern!r} cannot be used: {fault}")

    for ex in pack.extractors:
        errors += _unknown_types(f"extractor {ex.name!r}", (ex.node_type,), pack.node_types)
        if ex.rel and ex.rel not in pack.rels:
            errors.append(f"extractor {ex.name!r} references unknown rel {ex.rel!r}")
        try:
            re.compile(ex.pattern)
        except re.error as exc:
            errors.append(f"extractor {ex.name!r} has invalid regex: {exc}")

    for tr in pack.term_rules:
        if tr.kind not in VALID_TERM_RULE_KINDS:
            errors.append(f"term rule has invalid kind {tr.kind!r}")
        errors += _unknown_types(f"term rule {tr.kind!r}", (t for t in tr.node_types if t != "*"), pack.node_types)
    return errors


def lint_pack(pack: Pack) -> list[str]:
    """Validate a domain pack and return a list of human-readable errors."""
    errors = [*_head_errors(pack), *_type_errors(pack), *_rel_errors(pack), *_role_errors(pack)]
    errors += [
        f"gap reason {reason!r} has invalid closer {closer!r}"
        for reason, closer in sorted(pack.gap_reasons.items()) if closer not in VALID_GAP_CLOSERS
    ]
    errors += [*_evidence_errors(pack), *_rule_errors(pack)]
    if not pack.reviewer_md.strip():
        errors.append("reviewer.md is missing or empty")
    if not pack.migrations:
        errors.append("migrations/ has zero migration files (empty input)")
    for part in pack.parts or (pack,):
        errors.extend(_migration_errors(part))
        if part.term_seeds and not part.migrations:
            errors.append(f"pack {part.name!r}: terms.toml has seed words, and only a first change (migrations/0001_...toml) brings them into a KB")
    if not pack.has_examples:
        errors.append("examples/ directory missing or empty")
    if not pack.has_eval:
        errors.append("examples/eval.json missing")
    return errors


def lint_warnings(pack: Pack) -> list[str]:
    """Things that load fine but do not do what the pack author may expect."""
    return [
        f"extractor {r.name!r}: a regex call rule makes no connections (the pattern cannot confirm a target); "
        "for *.py files the syntax tree finds calls and the rule only names the relation, so drop 'pattern'"
        for r in pack.extractors
        if r.kind == "call" and r.pattern
    ]
