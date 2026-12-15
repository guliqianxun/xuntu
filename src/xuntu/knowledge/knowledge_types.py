"""Shared knowledge contracts. Persistence and extraction belong in their callers.

Citation and ResearchField retain the existing source-evidence representation.
Cross-record references and revision concurrency must be checked at save time.
"""

from typing import Annotated, Literal

from pydantic import (
    AwareDatetime,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    model_validator,
)

from xuntu.knowledge.research import Citation, Record, ResearchField

Id = Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")]
Text = Annotated[str, Field(min_length=1, pattern=r"\S")]
Label = Literal["RESEARCH_OBJECT", "TASK", "METHOD", "DATASET", "SCOPE", "METRIC"]
# Argument functions follow Turabian; these describe propositions, not entity names.
Role = Literal["claim", "reason", "evidence", "warrant", "acknowledgment", "response"]
# Retained for existing SimVP proposals; not a universal research vocabulary.
DomainRole = Literal[
    "proposed_method",
    "component",
    "training_loss",
    "evaluation_metric",
    "comparison_method",
    "prior_work",
    "not_used",
    "dataset",
    "experimental_condition",
    "bibliographic_mention",
    "uncertain",
]
Status = Literal["candidate", "accepted", "rejected", "archived"]


class Actor(Record):
    id: Id
    kind: Literal["human", "model", "import"]


class Versioned(Record):
    id: Id
    revision_id: Id


class Document(Versioned):
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    snapshot_id: Id
    title: Text
    authors: list[Text] = Field(default_factory=list)
    year: int | None = Field(default=None, ge=1, le=9999)
    venue: Text | None = None
    metadata_evidence: list[Citation] = Field(default_factory=list)


class Anchor(Citation):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    id: Id
    document_id: Id
    snapshot_id: Id
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    page: int = Field(ge=1)
    rects: tuple[tuple[float, float, float, float], ...] = ()

    @model_validator(mode="after")
    def location(self):
        if not self.quote.strip() or self.end - self.start != len(self.quote):
            raise ValueError("Anchor offsets must span the exact Unicode quote")
        if any(not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1) for x1, y1, x2, y2 in self.rects):
            raise ValueError("Anchor rectangles must be normalized top-left page coordinates")
        return self


class Mention(Versioned):
    anchor_id: Id
    native_annotation_id: Id | None = None
    entity_id: Id | None = None
    label: Label | None = None
    role: DomainRole | None = None
    classification_evidence: list[Citation] = Field(default_factory=list)
    status: Status = "candidate"


class Entity(Versioned):
    name: Text
    aliases: list[Text] = Field(default_factory=list)
    kind: Literal["Method", "Dataset", "Metric", "Task", "Concept"] | None = None
    mention_ids: list[Id] = Field(default_factory=list)
    status: Status = "candidate"


class Qualifier(ResearchField):
    name: Text


class RevisionRef(Record):
    record_id: Id
    revision_id: Id


class ManualSample(Record):
    """A reader's structured example; not a canonical research entity or fact."""

    kind: Literal["term", "fact"]
    entity_type: (
        Literal[
            "Method",
            "Dataset",
            "Metric",
            "Task",
            "Concept",
            "Experiment",
            "Configuration",
            "Condition",
            "Value",
            "Figure",
            "Table",
        ]
        | None
    ) = None
    attribution: Literal["reported", "inferred", "question"] = "reported"
    reason: str = ""
    conditions: str = ""
    uncertainties: str = ""
    term_refs: list[RevisionRef] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def sample_contract(self):
        if (self.kind == "term") != (self.entity_type is not None):
            raise ValueError("Term samples require an entity type; fact samples must not have one")
        if self.kind == "term" and self.term_refs:
            raise ValueError("Term samples cannot reference other terms")
        if self.attribution == "inferred" and not self.reason.strip():
            raise ValueError("Inferred samples require a reason")
        references = {}
        for ref in self.term_refs:
            previous = references.get(ref.record_id)
            if previous and previous.revision_id != ref.revision_id:
                raise ValueError("A sample cannot reference multiple revisions of one term")
            references[ref.record_id] = ref
        self.term_refs = list(references.values())
        return self


class Note(Versioned):
    document_id: Id
    mention_ids: list[Id] = Field(default_factory=list)
    entity_ids: list[Id] = Field(default_factory=list)
    anchor_ids: list[Id] = Field(default_factory=list)
    kind: Literal["context", "observation", "question", "correction", "boundary"]
    body: Text
    qualifiers: list[Qualifier] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    argument_roles: list[Role] = Field(default_factory=list)
    status: Literal["draft", "reviewed", "archived"] = "draft"
    sample: ManualSample | None = None

    @model_validator(mode="after")
    def sample_kind(self):
        if (
            self.sample
            and self.kind != {"term": "context", "fact": "observation"}[self.sample.kind]
        ):
            raise ValueError("Term samples use context notes; fact samples use observation notes")
        return self


class ObjectRef(Record):
    entity_id: Id


class Scalar(Record):
    value: Text | StrictBool | StrictInt | StrictFloat
    unit: Text | None = None


class Statement(Versioned):
    text: Text
    argument_roles: list[Role] = Field(default_factory=list)
    subject_id: Id
    predicate: Literal[
        "USES_METHOD",
        "USES_DATASET",
        "USES_METRIC",
        "FROM_EXPERIMENT",
        "SUPPORTED_BY",
        "QUALIFIED_BY",
        "USES_LOSS",
        "TRAINED_ON",
        "EVALUATED_ON",
        "HAS_COMPONENT",
    ]
    object: ObjectRef | Scalar
    polarity: Literal["positive", "negative"] = "positive"
    epistemic_status: Literal["reported", "inferred", "hypothesis"] = "reported"
    reason: Text | None = None
    qualifiers: list[Qualifier] = Field(default_factory=list)
    evidence: list[Citation] = Field(default_factory=list)
    derived_from: list[RevisionRef] = Field(default_factory=list)
    review_state: Literal["proposed", "accepted", "rejected", "stale", "archived"] = "proposed"
    reviewed_by: Actor | None = None

    @model_validator(mode="after")
    def acceptance(self):
        if self.epistemic_status == "inferred" and (not self.reason or not self.evidence):
            raise ValueError("Inferences require a reason and evidence")
        if self.review_state == "accepted":
            if self.epistemic_status == "hypothesis":
                raise ValueError("Hypotheses cannot enter the accepted fact graph")
            if not self.evidence or not self.derived_from:
                raise ValueError("Accepted statements require evidence and pinned dependencies")
            if not self.reviewed_by or self.reviewed_by.kind != "human":
                raise ValueError("Acceptance requires a human reviewer")
        return self


class LinkTarget(RevisionRef):
    kind: Literal["note", "link"] = "note"


class NoteLink(Versioned):
    source: RevisionRef
    target: LinkTarget
    relation: Literal[
        "part_of", "refines", "supports", "qualifies", "challenges", "responds_to", "warrants"
    ]
    role: Role | None = None
    position: int = Field(default=0, ge=0)
    rationale: Text
    scope_refs: list[RevisionRef] = Field(default_factory=list)
    review_state: Literal["proposed", "accepted", "rejected", "stale", "archived"] = "proposed"
    reviewed_by: Actor | None = None

    @model_validator(mode="after")
    def endpoints(self):
        if self.source.record_id == self.target.record_id:
            raise ValueError("A note cannot link to itself")
        if (self.relation == "warrants") != (self.target.kind == "link"):
            raise ValueError("Only warrants targets a support link")
        if self.relation == "warrants" and self.role != "warrant":
            raise ValueError("A warrant link requires the warrant role")
        if self.review_state == "accepted" and (
            not self.reviewed_by or self.reviewed_by.kind != "human"
        ):
            raise ValueError("Link acceptance requires a human reviewer")
        return self


class BoundaryComparison(Record):
    name: Text
    result: Literal["equal", "narrower", "different", "unknown"]
    rationale: Text


class LinkAction(Record):
    link: RevisionRef
    action: Literal["retain", "archive", "replace"]
    replacement: NoteLink | None = None

    @model_validator(mode="after")
    def replacement_required(self):
        if (self.action == "replace") != (self.replacement is not None):
            raise ValueError("Only replace requires a replacement link")
        return self


class MergeProposal(Record):
    id: Id
    inputs: list[RevisionRef] = Field(min_length=2)
    classification: Literal["duplicate", "refinement", "related", "conflict", "uncertain"]
    rationale: Text
    preview: Note | None = None
    preview_links: list[NoteLink] = Field(default_factory=list)
    boundary_comparison: list[BoundaryComparison] = Field(default_factory=list)
    link_actions: list[LinkAction] = Field(default_factory=list)
    actor: Actor
    created_at: AwareDatetime
    state: Literal["proposed", "applied", "rejected", "stale", "reverted"] = "proposed"
    reviewed_by: Actor | None = None
    result_revision_ids: list[Id] = Field(default_factory=list)

    @model_validator(mode="after")
    def unique_inputs(self):
        if len({r.record_id for r in self.inputs}) != len(self.inputs):
            raise ValueError("A merge needs distinct source notes")
        return self


class Revision(Record):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    schema_version: Literal["knowledge-1.0"] = "knowledge-1.0"
    id: Id
    record_type: Literal["document", "mention", "entity", "note", "statement", "link"]
    record_id: Id
    parent_revision_id: Id | None = None
    payload: Document | Mention | Entity | Note | Statement | NoteLink
    actor: Actor
    created_at: AwareDatetime
    reason: Text | None = None
    input_revision_ids: list[Id] = Field(default_factory=list)
    run_id: Id | None = None

    @model_validator(mode="after")
    def identity(self):
        expected = {
            "document": Document,
            "mention": Mention,
            "entity": Entity,
            "note": Note,
            "statement": Statement,
            "link": NoteLink,
        }[self.record_type]
        if not isinstance(self.payload, expected):
            raise ValueError("Revision payload does not match record_type")
        if self.payload.id != self.record_id or self.payload.revision_id != self.id:
            raise ValueError("Revision identity does not match payload")
        if self.parent_revision_id == self.id:
            raise ValueError("A revision cannot be its own parent")
        return self


# Extraction proposals preserve their existing wire format; they are not saved Notes.
class Assertion(Record):
    argument_roles: list[Role] = Field(default_factory=list)
    text: str = Field(min_length=1, max_length=2000)
    evidence: list[Citation] = Field(min_length=1, max_length=8)


class ContextNote(Record):
    target_id: str
    anchor: Citation
    label: Label
    role: DomainRole | None = None
    role_evidence: list[Citation] = Field(default_factory=list, max_length=8)
    statements: list[Assertion] = Field(min_length=1, max_length=8)
    conditions: list[Assertion] = Field(max_length=12)
    uncertainties: list[str] = Field(max_length=8)

    @model_validator(mode="after")
    def domain_evidence(self):
        if self.role is not None and not self.role_evidence:
            raise ValueError("A domain role requires source evidence")
        return self


class ContextNotes(Record):
    notes: list[ContextNote]
