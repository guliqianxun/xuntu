from copy import deepcopy

import pytest
from pydantic import ValidationError

from xuntu.knowledge.knowledge_types import Anchor, Note, Qualifier, Revision, Statement


def test_knowledge_contracts_and_revision_roundtrip():
    note = Note(
        id="n1",
        revision_id="r1",
        document_id="paper",
        kind="question",
        body="Does this setting apply to all datasets?",
    )
    revision = Revision(
        id="r1",
        record_type="note",
        record_id="n1",
        payload=note,
        actor={"id": "user", "kind": "human"},
        created_at="2026-09-26T10:00:00+08:00",
    )
    assert Revision.model_validate_json(revision.model_dump_json()) == revision
    for change in (
        {"record_id": "wrong"},
        {"record_type": "entity"},
        {"parent_revision_id": "r1"},
        {"created_at": "2026-09-26T10:00:00"},
    ):
        with pytest.raises(ValidationError):
            Revision.model_validate(revision.model_dump() | change)

    anchor = dict(
        id="a1",
        document_id="paper",
        snapshot_id="snapshot",
        block_id="b1",
        quote="MSE",
        start=0,
        end=3,
        page=1,
        rects=[[0, 0, 0.5, 0.5]],
    )
    assert Anchor(**anchor).end == 3
    for change in ({"end": 4}, {"page": 0}, {"rects": [[0.5, 0, 0.2, 1]]}):
        with pytest.raises(ValidationError):
            Anchor(**(anchor | change))
    evidence = [{"block_id": "b1", "quote": "SimVP does not use RNN"}]
    data = dict(
        id="s1",
        revision_id="s-r1",
        text="SimVP does not use RNN",
        subject_id="simvp",
        predicate="USES_METHOD",
        object={"entity_id": "rnn"},
        polarity="negative",
        evidence=evidence,
        derived_from=[{"record_id": "n1", "revision_id": "r1"}],
        review_state="accepted",
        reviewed_by={"id": "user", "kind": "human"},
    )
    assert Statement(**data).polarity == "negative"
    for change in (
        {"evidence": []},
        {"derived_from": []},
        {"epistemic_status": "hypothesis"},
        {"reviewed_by": {"id": "model", "kind": "model"}},
        {"epistemic_status": "inferred"},
        {"object": {"entity_id": "rnn", "value": 1}},
        {"object": {"value": float("nan")}},
    ):
        with pytest.raises(ValidationError):
            Statement(**(deepcopy(data) | change))
    assert Qualifier(name="split", status="missing", reason="Not reported").value is None
    with pytest.raises(ValidationError):
        Qualifier(name="split", status="missing", value="test", reason="Not reported")


def test_argument_roles_are_independent_of_domain_labels():
    from xuntu.knowledge.knowledge_types import Assertion, ContextNote

    quote = {"block_id": "history-p1", "quote": "The letters show regular trade."}
    assertion = Assertion(
        text="The letters support the existence of regular trade.",
        evidence=[quote],
        argument_roles=["evidence"],
    )
    note = ContextNote(
        target_id="letters",
        anchor=quote,
        label="RESEARCH_OBJECT",
        role_evidence=[],
        statements=[assertion],
        conditions=[],
        uncertainties=[],
    )
    assert note.role is None
    assert note.statements[0].argument_roles == ["evidence"]
    with pytest.raises(ValidationError):
        Assertion(text="A claim", evidence=[quote], argument_roles=["training_loss"])
