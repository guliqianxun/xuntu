"""Local note graph: atomic revisions, shared outline nodes, reviewed merges."""

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import Field

from xuntu.knowledge.knowledge_types import Actor, MergeProposal, Note, NoteLink, Revision
from xuntu.knowledge.research import Record, resolve_citations
from xuntu.reader import pdf_annotations
from xuntu.reader.annotations import LOCK, folder
from xuntu.reader.machine_text_verification import (
    publish_verification_records,
    validate_machine_annotations,
)
from xuntu.reader.pdf_anchor_policy import excerpt_identity, pin_annotation
from xuntu.reader.reader_workspace import ReaderWorkspace, experiment_workspace

router = APIRouter(prefix="/api/annotations/{project}/knowledge")
ACTIVE = {"proposed", "accepted"}
HIERARCHY = {"part_of", "refines"}


def token():
    return uuid.uuid4().hex


def empty():
    return {
        "version": 0,
        "notes": {},
        "links": {},
        "revisions": {},
        "merges": {},
        "anchors": {},
        "sources": [],
    }


def transaction(path, operation=None):
    # whole-project JSON in one SQLite row; normalize tables when graph size warrants it.
    with closing(sqlite3.connect(path / "data/knowledge.sqlite3", timeout=15)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS graph (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)"
        )
        db.commit()
        try:
            db.execute("BEGIN IMMEDIATE" if operation else "BEGIN")
            row = db.execute("SELECT payload FROM graph WHERE id=1").fetchone()
            state = json.loads(row[0]) if row else empty()
            if operation:
                before = json.dumps(state, sort_keys=True)
                result = operation(state)
                if json.dumps(state, sort_keys=True) != before:
                    state["version"] += 1
                    db.execute(
                        "INSERT INTO graph VALUES (1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
                        (json.dumps(state, ensure_ascii=False),),
                    )
            else:
                result = None
            db.commit()
            return state, result
        except Exception:
            db.rollback()
            raise


def require(condition, message, code=422):
    if not condition:
        raise HTTPException(code, message)


def current(state, ref, kind):
    item = state[kind].get(ref["record_id"])
    require(
        item is not None and item["revision_id"] == ref["revision_id"],
        "Referenced revision changed or is missing; reload before continuing",
        409,
    )
    return item


def dependencies(link):
    return [link["source"], link["target"], *link["scope_refs"]]


def append(state, item, kind, actor, reason, inputs=()):
    data = item.model_dump(mode="json")
    table = "notes" if kind == "note" else "links"
    previous = state[table].get(item.id)
    require(
        item.id not in state["links" if table == "notes" else "notes"],
        "Record ID already has another type",
    )
    require(item.revision_id not in state["revisions"], "Revision ID has already been used", 409)
    rev = Revision(
        id=item.revision_id,
        record_type=kind,
        record_id=item.id,
        parent_revision_id=previous["revision_id"] if previous else None,
        payload=item,
        actor=actor,
        created_at=datetime.now(timezone.utc),
        reason=reason,
        input_revision_ids=list(inputs),
    )
    state["revisions"][rev.id] = rev.model_dump(mode="json")
    state[table][item.id] = data


def invalidate(state, actor):
    changed = True
    while changed:
        changed = False
        for link in list(state["links"].values()):
            if link["review_state"] not in ACTIVE:
                continue
            for ref in dependencies(link):
                item = state["notes"].get(ref["record_id"]) or state["links"].get(ref["record_id"])
                if (
                    not item
                    or item["revision_id"] != ref["revision_id"]
                    or item.get("status") == "archived"
                    or item.get("review_state") not in (None, *ACTIVE)
                ):
                    append(
                        state,
                        NoteLink(**(link | {"revision_id": token(), "review_state": "stale"})),
                        "link",
                        actor,
                        "Dependency changed",
                    )
                    changed = True
                    break


def validate_graph(state):
    parents = {}
    for link in state["links"].values():
        if link["review_state"] not in ACTIVE:
            continue
        source = current(state, link["source"], "notes")
        target = current(
            state, link["target"], "notes" if link["target"]["kind"] == "note" else "links"
        )
        require(
            source["status"] != "archived" and target.get("status") != "archived",
            "Archived note cannot be linked",
        )
        if link["relation"] == "qualifies":
            require(source["kind"] == "boundary", "A qualifies link must start at a boundary note")
        if link["relation"] == "warrants":
            require(
                target["relation"] == "supports" and target["review_state"] in ACTIVE,
                "A warrant must target an active support link",
            )
        for ref in link["scope_refs"]:
            boundary = current(state, ref, "notes")
            require(
                boundary["kind"] == "boundary" and boundary["status"] != "archived",
                "Scope must reference a live boundary note",
            )
        if link["relation"] in HIERARCHY:
            parents.setdefault(source["id"], []).append(target["id"])
    # Iterative traversal also handles deep imported outlines without recursion errors.
    visiting, complete = set(), set()
    for root in parents:
        stack = [(root, False)]
        while stack:
            node, leaving = stack.pop()
            if leaving:
                visiting.remove(node)
                complete.add(node)
            elif node not in complete:
                require(node not in visiting, "Nesting would create a cycle")
                visiting.add(node)
                stack.append((node, True))
                stack.extend((parent, False) for parent in parents.get(node, []))


def attach_pdf_anchors(
    path: Path | ReaderWorkspace,
    state: dict[str, Any],
    notes: list[Note],
    native_anchor_ids: dict[str, list[str]],
    preserve_legacy_anchors: bool = False,
    expected_pdf_revision: str | None = None,
) -> None:
    """Resolve attachment requests once; saved note IDs always refer to snapshots.

    Legacy notes may still use their native annotation ID as a snapshot key.
    Keep those references intact. Explicit native attachments are separate so
    selecting a changed highlight cannot accidentally reuse a legacy snapshot.
    """
    workspace = as_workspace(path)
    directory = workspace.directory
    require(
        set(native_anchor_ids) <= {note.id for note in notes},
        "PDF attachments must belong to a submitted note",
    )
    available = {}
    source_sha256 = ""
    needs_native = any(native_anchor_ids.values()) or any(
        ident not in state["anchors"]
        or (
            not preserve_legacy_anchors
            and note.id not in state["notes"]
            and "native_annotation_id" not in state["anchors"][ident]
        )
        for note in notes
        for ident in note.anchor_ids
    )
    if needs_native and (directory / "data/pdf_annotations.json").exists():
        with LOCK:
            info, _ = workspace.read_pdf_source()
            document, revision, _ = pdf_annotations.read(directory, info)
            require(
                expected_pdf_revision is None or expected_pdf_revision == revision,
                "PDF annotations changed in another window; reload before attaching evidence",
                409,
            )
            source_sha256 = document["source_sha256"]
            require(
                not state.get("source_sha256") or state["source_sha256"] == source_sha256,
                "PDF annotations and parsed sources belong to different versions",
                409,
            )
            available = {annotation["id"]: annotation for annotation in document["annotations"]}
            requested = {ident for ids in native_anchor_ids.values() for ident in ids}
            requested.update(
                ident
                for note in notes
                for ident in note.anchor_ids
                if ident not in state["anchors"]
            )
            require(requested <= available.keys(), "Unknown PDF annotation anchor")
            receipts = validate_machine_annotations(
                workspace,
                document,
                [available[ident] for ident in sorted(requested)],
                source_sha256,
            )
            # Only new native attachments pass this boundary. Fixed historical
            # anchors remain readable independently of the current parse result.
            publish_verification_records(directory, receipts)

    def pin(native_id: str) -> str:
        require(native_id in available, "Unknown PDF annotation anchor")
        anchor_id, snapshot = pin_annotation(available[native_id], source_sha256)
        state["anchors"].setdefault(anchor_id, snapshot)
        return anchor_id

    for note in notes:
        anchors = []
        for ident in note.anchor_ids:
            saved = state["anchors"].get(ident)
            if saved is not None:
                # Old clients used one ID for two meanings. Refuse a new note's
                # ambiguous request; the explicit attachment field resolves it.
                native = available.get(ident)
                require(
                    not (
                        not preserve_legacy_anchors
                        and note.id not in state["notes"]
                        and native
                        and excerpt_identity(saved) != excerpt_identity(native)
                    ),
                    "Legacy anchor differs from the current highlight; use native_anchor_ids to attach the current version",
                    409,
                )
                anchors.append(ident)
            else:
                anchors.append(pin(ident))
        anchors.extend(pin(ident) for ident in native_anchor_ids.get(note.id, []))
        note.anchor_ids = list(dict.fromkeys(anchors))


def as_workspace(path: Path | ReaderWorkspace) -> ReaderWorkspace:
    """Retain direct legacy command callers while accepting an explicit context."""
    return (
        path
        if isinstance(path, ReaderWorkspace)
        else experiment_workspace(path, pdf_annotations.source)
    )


def refresh_sources(workspace: ReaderWorkspace, state: dict[str, Any]) -> None:
    """Append immutable parser units; a later parse never overwrites cited text."""
    if state["sources"] and not workspace.incremental_sources:
        return
    incoming = workspace.read_text_sources()
    if incoming is None:
        return
    require(
        not state.get("source_sha256") or state["source_sha256"] == incoming.source_sha256,
        "Notes and parsed sources belong to different PDF versions",
        409,
    )
    existing = {source["id"]: source for source in state["sources"]}
    for source in incoming.records:
        prior = existing.get(source["id"])
        require(prior is None or prior == source, "A fixed source ID cannot be overwritten", 409)
        if prior is None:
            state["sources"].append(source)
            existing[source["id"]] = source
    state["source_sha256"] = incoming.source_sha256


def attach_sources(
    path: Path | ReaderWorkspace,
    state: dict[str, Any],
    notes: list[Note],
    native_anchor_ids: dict[str, list[str]] | None = None,
    preserve_legacy_anchors: bool = False,
    expected_pdf_revision: str | None = None,
) -> None:
    workspace = as_workspace(path)
    refresh_sources(workspace, state)
    attach_pdf_anchors(
        workspace,
        state,
        notes,
        native_anchor_ids or {},
        preserve_legacy_anchors,
        expected_pdf_revision,
    )
    for note in notes:
        require(note.document_id == workspace.document_id, "Note belongs to a different document")
        # Canonical entities/mentions are not yet persisted by this endpoint.
        require(
            not note.entity_ids and not note.mention_ids,
            "Use source anchors until canonical entity storage is connected",
        )
        citations = [*note.citations, *(c for q in note.qualifiers for c in q.evidence)]
        require(
            all(q.object_id is None for q in note.qualifiers),
            "Qualifier object references require canonical entity storage",
        )
        try:
            resolve_citations(citations, state["sources"], set())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc


def outline(state):
    """Return an adjacency outline; clients expand lazily and mark repeated IDs as references."""
    nodes = {k: v for k, v in state["notes"].items() if v["status"] != "archived"}
    children, nested = {}, set()
    for link in sorted(state["links"].values(), key=lambda e: (e["position"], e["id"])):
        if link["review_state"] in ACTIVE and link["relation"] in HIERARCHY:
            children.setdefault(link["target"]["record_id"], []).append(
                {"note_id": link["source"]["record_id"], "link_id": link["id"]}
            )
            nested.add(link["source"]["record_id"])
    return {"roots": sorted(set(nodes) - nested), "children": children}


def sample_health(state: dict) -> dict:
    """Describe current review validity without rewriting pinned sample revisions."""
    notes, anchors = state.get("notes", {}), state.get("anchors", {})

    def evidence_reasons(note):
        reasons = []
        if note.get("status") == "reviewed" and not note.get("anchor_ids"):
            reasons.append("missing_evidence")
        for ident in note.get("anchor_ids", []):
            anchor = anchors.get(ident)
            if anchor is None:
                reasons.append("anchor_missing")
            elif (
                not state.get("source_sha256")
                or anchor.get("source_sha256") != state["source_sha256"]
            ):
                reasons.append("source_mismatch")
        return reasons

    result = {}
    for ident, note in notes.items():
        sample = note.get("sample")
        if not sample:
            continue
        reasons = evidence_reasons(note)
        for ref in sample.get("term_refs", []):
            term = notes.get(ref["record_id"])
            if term is None:
                reasons.append("term_missing")
                continue
            if not term.get("sample") or term["sample"]["kind"] != "term":
                reasons.append("term_not_sample")
            if term["document_id"] != note["document_id"]:
                reasons.append("term_document_mismatch")
            if term["revision_id"] != ref["revision_id"]:
                reasons.append("term_revision_changed")
            if term["status"] == "archived":
                reasons.append("term_archived")
            elif term["status"] != "reviewed":
                reasons.append("term_unreviewed")
            if evidence_reasons(term):
                reasons.append("term_evidence_invalid")
        reasons = list(dict.fromkeys(reasons))
        result[ident] = {
            "stale": bool(reasons),
            "reasons": reasons,
            "review_current": note["status"] == "reviewed" and not reasons,
        }
    return result


def validate_samples(path, state, notes, actor):
    """Validate against the whole proposed change, including newly attached evidence."""
    projected = {
        **state,
        "notes": {**state["notes"], **{note.id: note.model_dump(mode="json") for note in notes}},
    }
    digest = None
    for note in notes:
        previous_note = state["notes"].get(note.id, {})
        previous = previous_note.get("sample")
        require(
            not previous or (note.sample is not None and previous["kind"] == note.sample.kind),
            "A manual sample cannot be removed or change kind; reload with a sample-aware editor",
            409,
        )
        if note.sample is None:
            continue
        require(actor.kind == "human", "Manual samples require a human actor")
        archive_only = (
            previous
            and note.status == "archived"
            and {
                key: value
                for key, value in note.model_dump(mode="json").items()
                if key not in {"revision_id", "status"}
            }
            == {
                key: value
                for key, value in previous_note.items()
                if key not in {"revision_id", "status"}
            }
        )
        require(
            note.status != "reviewed" or bool(note.anchor_ids),
            "Reviewed manual samples require fixed PDF evidence",
        )
        if note.anchor_ids:
            if digest is None:
                info, _ = as_workspace(path).read_pdf_source()
                digest = info["pdf_sha256"]
            require(
                not state.get("source_sha256") or state["source_sha256"] == digest,
                "Manual samples belong to a different PDF version",
                409,
            )
            for ident in note.anchor_ids:
                require(
                    ident in state["anchors"]
                    and state["anchors"][ident].get("source_sha256") == digest,
                    "Manual sample evidence belongs to a different PDF version",
                    409,
                )
            state["source_sha256"] = projected["source_sha256"] = digest
        for ref in () if archive_only else note.sample.term_refs:
            term = current(projected, ref.model_dump(), "notes")
            require(
                term["document_id"] == note.document_id
                and term.get("sample") is not None
                and term["sample"]["kind"] == "term"
                and term["status"] != "archived",
                "Sample references must point to live term samples in the same document",
            )
    health = sample_health(projected)
    for note in notes:
        if note.sample and note.status == "reviewed":
            require(
                health[note.id]["review_current"],
                "Reviewed samples require current, reviewed term dependencies and valid evidence",
            )


def graph_view(state):
    return {**state, "outline": outline(state), "sample_health": sample_health(state)}


def reader_view(state: dict, history: str | None = None) -> dict:
    """Project saved evidence without discovering or serializing the entire parse.

    Current records retain their fixed citations, anchors, and referenced sample
    revisions. Older revisions are fetched explicitly; storage and exports keep
    the complete graph, including every historical source.
    """
    if history is not None:
        require(history in state["notes"] or history in state["links"], "Record not found", 404)
    counts: dict[str, int] = {}
    revisions = {}
    for ident, revision in state["revisions"].items():
        record = revision["record_id"]
        counts[record] = counts.get(record, 0) + 1
        if record == history:
            revisions[ident] = revision

    def revision_refs(value):
        if isinstance(value, dict):
            if "record_id" in value and "revision_id" in value:
                yield value["revision_id"]
            yield from value.get("input_revision_ids", [])
            for child in value.values():
                yield from revision_refs(child)
        elif isinstance(value, list):
            for child in value:
                yield from revision_refs(child)

    pending = list(revision_refs([state["notes"], state["links"], state["merges"], revisions]))
    visited = set()
    while pending:
        ident = pending.pop()
        if ident in visited:
            continue
        visited.add(ident)
        revision = state["revisions"].get(ident)
        if revision is not None:
            revisions[ident] = revision
            pending.extend(revision_refs(revision))

    sources, anchors = set(), set()

    def evidence_refs(value):
        if isinstance(value, dict):
            if isinstance(value.get("block_id"), str):
                sources.add(value["block_id"])
            anchors.update(value.get("anchor_ids", []))
            for child in value.values():
                evidence_refs(child)
        elif isinstance(value, list):
            for child in value:
                evidence_refs(child)

    evidence_refs([state["notes"], state["links"], state["merges"], revisions])
    by_id = {source["id"]: source for source in state["sources"]}
    pending = list(sources)
    while pending:
        parent = by_id.get(pending.pop(), {}).get("parent_id")
        if parent and parent not in sources:
            sources.add(parent)
            pending.append(parent)
    return {
        **state,
        "view": "reader",
        "revisions": revisions,
        "revision_counts": counts,
        "history_record_id": history,
        "sources": [source for source in state["sources"] if source["id"] in sources],
        "anchors": {
            ident: anchor for ident, anchor in state["anchors"].items() if ident in anchors
        },
    }


class Change(Record):
    base_version: int = Field(ge=0)
    actor: Actor
    notes: list[Note] = Field(default_factory=list, max_length=100)
    links: list[NoteLink] = Field(default_factory=list, max_length=200)
    native_anchor_ids: dict[str, list[str]] = Field(default_factory=dict, max_length=100)
    pdf_revision: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def apply_change(path, state, body, preserve_legacy_anchors=False):
    require(
        state["version"] == body.base_version, "Notes changed in another window; reload first", 409
    )
    ids = [x.id for x in [*body.notes, *body.links]]
    require(len(ids) == len(set(ids)), "Duplicate record in change")
    attach_sources(
        path,
        state,
        body.notes,
        body.native_anchor_ids,
        preserve_legacy_anchors,
        body.pdf_revision,
    )
    validate_samples(path, state, body.notes, body.actor)
    for note in body.notes:
        require(
            note.status != "reviewed" or body.actor.kind == "human", "Review requires a human actor"
        )
        append(
            state,
            note,
            "note",
            body.actor,
            "Note saved",
            inputs=[ref.revision_id for ref in note.sample.term_refs] if note.sample else (),
        )
    for link in body.links:
        if link.review_state == "accepted":
            require(
                body.actor.kind == "human" and link.reviewed_by == body.actor,
                "Reviewer must be the saving human actor",
            )
        append(state, link, "link", body.actor, "Link saved")
    # Validate submitted active links before invalidating older ones; no silent stale saves.
    for link in body.links:
        if link.review_state in ACTIVE:
            current(state, link.source.model_dump(), "notes")
            current(
                state, link.target.model_dump(), "notes" if link.target.kind == "note" else "links"
            )
            for ref in link.scope_refs:
                current(state, ref.model_dump(), "notes")
    invalidate(state, body.actor)
    validate_graph(state)
    for merge in state["merges"].values():
        if (
            merge["proposal"]["state"] == "proposed"
            and merge["base_version"] != state["version"] + 1
        ):
            merge["proposal"]["state"] = "stale"


def merge_checks(state, proposal):
    notes = [current(state, r.model_dump(), "notes") for r in proposal.inputs]
    require(all(n["status"] != "archived" for n in notes), "Cannot merge archived notes")
    require(
        not any(n.get("sample") for n in notes)
        and not (proposal.preview and proposal.preview.sample),
        "Manual samples need explicit individual review and cannot use ordinary note merging",
    )
    require(
        proposal.classification == "duplicate" and proposal.preview is not None,
        "Only reviewed duplicate proposals produce a merged note; keep refinement/conflict notes separate",
    )
    require(proposal.preview.id not in state["notes"], "Merged note must have a new ID")
    require(proposal.preview.status == "draft", "A merge preview must remain a draft")
    require(
        proposal.preview.revision_id not in state["revisions"],
        "Merge revision ID is already used",
        409,
    )
    require(
        proposal.boundary_comparison
        and all(b.result == "equal" for b in proposal.boundary_comparison),
        "Merge needs an explicit equal-scope review; unknown or different boundaries cannot merge",
    )
    qualifiers = notes[0]["qualifiers"]
    require(
        all(n["qualifiers"] == qualifiers for n in notes)
        and proposal.preview.model_dump(mode="json")["qualifiers"] == qualifiers,
        "Structured boundaries must match and be preserved",
    )
    require(
        all(q["status"] != "missing" for q in qualifiers),
        "Missing scope cannot establish equivalence",
    )
    require(
        set(proposal.preview.anchor_ids) >= {a for n in notes for a in n["anchor_ids"]},
        "Merge must preserve source anchors",
    )
    # Keep original citations on the original notes; the preview must not claim pooled support.
    require(
        not proposal.preview.citations,
        "Keep citations on original notes; use provenance links from the merged note",
    )
    input_ids = {n["id"] for n in notes}
    affected = {
        link["id"]: link
        for link in state["links"].values()
        if link["review_state"] in ACTIVE
        and any(r["record_id"] in input_ids for r in dependencies(link))
    }
    actions = {a.link.record_id: a for a in proposal.link_actions}
    require(
        len(actions) == len(proposal.link_actions) and set(actions) == set(affected),
        "Preview must account for every affected link",
    )
    for action in actions.values():
        current(state, action.link.model_dump(), "links")
        # First merge implementation retains evidence/boundary associations on original notes.
        require(
            action.action == "retain",
            "This demo retains original links; rewiring requires a separate reviewed link edit",
        )
    boundaries = []
    for note in notes:
        refs = {
            (link["source"]["record_id"], link["source"]["revision_id"])
            for link in affected.values()
            if link["relation"] == "qualifies" and link["target"]["record_id"] == note["id"]
        }
        # Explicit relationship scopes also constrain the proposed equivalence.
        refs.update(
            (r["record_id"], r["revision_id"])
            for link in affected.values()
            if note["id"] in {link["source"]["record_id"], link["target"]["record_id"]}
            for r in link["scope_refs"]
        )
        boundaries.append(refs)
    require(
        all(refs == boundaries[0] for refs in boundaries),
        "Linked boundaries differ; retain separate claims",
    )
    for record_id, revision_id in boundaries[0]:
        boundary = current(state, {"record_id": record_id, "revision_id": revision_id}, "notes")
        require(
            boundary["kind"] == "boundary"
            and all(q["status"] != "missing" for q in boundary["qualifiers"]),
            "Unresolved boundary prevents equivalence",
        )
    origins = {
        link.source.record_id
        for link in proposal.preview_links
        if link.relation == "part_of"
        and link.target.record_id == proposal.preview.id
        and link.target.revision_id == proposal.preview.revision_id
    }
    require(origins >= input_ids, "Merged note must retain each original as a provenance child")
    carried = {
        (link.source.record_id, link.source.revision_id)
        for link in proposal.preview_links
        if link.relation == "qualifies"
    }
    require(carried == boundaries[0], "Preview must explicitly preserve every linked boundary")
    require(
        len(proposal.preview_links) == len(input_ids) + len(carried)
        and len({link.id for link in proposal.preview_links}) == len(proposal.preview_links),
        "Preview must contain one provenance link per original and one link per shared boundary",
    )
    for link in proposal.preview_links:
        require(
            link.id not in state["links"]
            and link.id not in state["notes"]
            and link.revision_id not in state["revisions"],
            "Merge cannot overwrite an existing record",
            409,
        )
        require(
            link.relation in {"part_of", "qualifies"}
            and link.review_state == "proposed"
            and not link.scope_refs
            and link.target.record_id == proposal.preview.id
            and link.target.revision_id == proposal.preview.revision_id,
            "Merge links must preserve provenance or shared boundaries on the new draft",
        )
        current(state, link.source.model_dump(), "notes")
    return notes


class Propose(Record):
    base_version: int = Field(ge=0)
    proposal: MergeProposal


class Decision(Record):
    base_version: int = Field(ge=0)
    actor: Actor
    action: str = Field(pattern=r"^(accept|reject|undo)$")


@router.get("")
def load(project: str):
    state, _ = transaction(folder(project))
    return graph_view(state)


def load_workspace(
    workspace: ReaderWorkspace, *, lightweight: bool = False, history: str | None = None
) -> dict:
    workspace.prepare_storage()
    state, _ = transaction(workspace.directory)
    # Expose newly available units without changing the editable graph version.
    # The next graph write persists this union alongside any citations it uses.
    if lightweight:
        info, _ = workspace.read_pdf_source()
        require(
            not state.get("source_sha256") or state["source_sha256"] == info["pdf_sha256"],
            "Notes and PDF belong to different versions",
            409,
        )
        state["source_sha256"] = info["pdf_sha256"]
        state = reader_view(state, history)
    else:
        refresh_sources(workspace, state)
    return graph_view(state)


@router.put("")
def save(project: str, body: Change):
    return save_workspace(as_workspace(folder(project)), body)


def save_workspace(workspace: ReaderWorkspace, body: Change) -> dict:
    workspace.prepare_storage()
    state, _ = transaction(workspace.directory, lambda state: apply_change(workspace, state, body))
    return graph_view(state)


@router.post("/merges")
def propose(project: str, body: Propose):
    return propose_workspace(as_workspace(folder(project)), body)


def propose_workspace(workspace: ReaderWorkspace, body: Propose) -> dict:
    workspace.prepare_storage()

    def operation(state):
        existing = state["merges"].get(body.proposal.id)
        if existing:
            require(
                existing["request"] == body.proposal.model_dump(mode="json"),
                "Operation ID reused for a different proposal",
                409,
            )
            return
        require(body.base_version == state["version"], "Graph changed; rebuild preview", 409)
        require(
            body.proposal.state == "proposed"
            and not body.proposal.result_revision_ids
            and body.proposal.reviewed_by is None,
            "Submit a new proposal, not a completed receipt",
        )
        merge_checks(state, body.proposal)
        attach_sources(workspace, state, [body.proposal.preview], preserve_legacy_anchors=True)
        state["merges"][body.proposal.id] = {
            "request": body.proposal.model_dump(mode="json"),
            "proposal": body.proposal.model_dump(mode="json"),
            "base_version": state["version"] + 1,
        }

    state, _ = transaction(workspace.directory, operation)
    return graph_view(state)


@router.post("/merges/{ident}")
def decide(project: str, ident: str, body: Decision):
    return decide_workspace(as_workspace(folder(project)), ident, body)


def decide_workspace(workspace: ReaderWorkspace, ident: str, body: Decision) -> dict:
    workspace.prepare_storage()

    def operation(state):
        require(body.actor.kind == "human", "Merge decisions require a human actor")
        receipt = state["merges"].get(ident)
        require(receipt is not None, "Merge proposal not found", 404)
        proposal = MergeProposal(**receipt["proposal"])
        if (body.action, proposal.state) in {
            ("accept", "applied"),
            ("reject", "rejected"),
            ("undo", "reverted"),
        }:
            return
        require(body.base_version == state["version"], "Graph changed; reload first", 409)
        if body.action == "reject":
            require(proposal.state in {"proposed", "stale"}, "Merge can no longer be rejected", 409)
            proposal.state = "rejected"
        elif body.action == "accept":
            require(
                proposal.state == "proposed" and receipt["base_version"] == state["version"],
                "Merge preview is stale",
                409,
            )
            merge_checks(state, proposal)
            before = set(state["revisions"])
            change = Change(
                base_version=state["version"],
                actor=body.actor,
                notes=[proposal.preview],
                links=proposal.preview_links,
            )
            apply_change(workspace, state, change, preserve_legacy_anchors=True)
            # Pin the merge's source versions without replacing original authorship.
            state["revisions"][proposal.preview.revision_id]["input_revision_ids"] = [
                r.revision_id for r in proposal.inputs
            ]
            proposal.result_revision_ids = sorted(set(state["revisions"]) - before)
            proposal.state = "applied"
        else:
            require(proposal.state == "applied", "Only an applied merge can be undone", 409)
            created = [state["revisions"][r] for r in proposal.result_revision_ids]
            for rev in created:
                table = "notes" if rev["record_type"] == "note" else "links"
                require(
                    state[table][rev["record_id"]]["revision_id"] == rev["id"],
                    "Merge result has subsequent edits; resolve them before undo",
                    409,
                )
            created_ids = {r["record_id"] for r in created}
            require(
                not any(
                    link["id"] not in created_ids
                    and link["review_state"] in ACTIVE
                    and any(r["record_id"] in created_ids for r in dependencies(link))
                    for link in state["links"].values()
                ),
                "Later links depend on this merge; resolve them before undo",
                409,
            )
            for rev in created:
                payload = rev["payload"] | {"revision_id": token()}
                if rev["record_type"] == "note":
                    append(
                        state,
                        Note(**(payload | {"status": "archived"})),
                        "note",
                        body.actor,
                        "Merge undone",
                    )
                else:
                    append(
                        state,
                        NoteLink(**(payload | {"review_state": "archived"})),
                        "link",
                        body.actor,
                        "Merge undone",
                    )
            proposal.state = "reverted"
        proposal.reviewed_by = body.actor
        receipt["proposal"] = proposal.model_dump(mode="json")

    state, _ = transaction(workspace.directory, operation)
    return graph_view(state)
