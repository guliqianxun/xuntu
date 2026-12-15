"""Research objects are interpretations with citations, not parser chunks."""

from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    model_validator,
)


# Human records and model proposals share this policy. Fields still define
# coercion and domain rules; the domain must not depend on the extraction adapter.
class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Citation(BaseModel):
    block_id: str = Field(min_length=1, max_length=500)
    quote: str = Field(min_length=1, max_length=12000)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=1)


class ResearchField(BaseModel):
    """One value or object reference, grounded independently of the object's note."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    value: StrictStr | StrictInt | StrictFloat | StrictBool | None = None
    object_id: str | None = Field(default=None, min_length=1, max_length=100)
    unit: str | None = Field(default=None, max_length=80)
    status: Literal["reported", "inferred", "missing"] = "reported"
    reason: str = Field(default="", max_length=1500)
    evidence: list[Citation] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def grounded(self):
        if self.status == "missing":
            if (
                self.value is not None
                or self.object_id is not None
                or self.unit is not None
                or self.evidence
            ):
                raise ValueError("缺失字段不能同时填写数值、对象、单位或证据")
            if not self.reason.strip():
                raise ValueError("请说明缺少什么信息")
        else:
            if (self.value is None) == (self.object_id is None) or not self.evidence:
                raise ValueError("每个字段需提供一个值或对象引用，以及独立出处")
            if isinstance(self.value, str) and not self.value.strip():
                raise ValueError("空字符串不是已报告的值，请标记缺失")
            if self.status == "inferred" and not self.reason.strip():
                raise ValueError("系统推断需说明推断依据")
        return self


class ResearchObject(Citation):
    kind: Literal[
        "Claim",
        "Method",
        "Result",
        "Experiment",
        "Evaluation",
        "Dataset",
        "Metric",
        "Limitation",
        "Problem",
        "Configuration",
        "Condition",
        "Value",
        "Figure",
        "Table",
    ]
    title: str = Field(default="", max_length=240)
    note: str = Field(default="", max_length=4000)
    citations: list[Citation] = Field(default_factory=list, max_length=12)
    verified: bool = False
    source: Literal["human", "assistant_curated"] = "human"
    fields: dict[str, ResearchField] = Field(default_factory=dict, max_length=60)

    @model_validator(mode="after")
    def field_contract(self):
        if any(not key.strip() or len(key) > 80 for key in self.fields):
            raise ValueError("字段名称无效")
        required = {
            "Result": {"method", "evaluation", "value"},
            "Evaluation": {"experiment", "metric"},
        }.get(self.kind, set())
        if self.fields and not required.issubset(self.fields):
            raise ValueError(
                f"结构化 {self.kind} 需明确填写或标记缺失：{', '.join(sorted(required))}"
            )
        number = self.fields.get("value") if self.kind == "Result" else None
        if (
            number
            and number.status != "missing"
            and (isinstance(number.value, bool) or not isinstance(number.value, (int, float)))
        ):
            raise ValueError("结果数值应为有限数字；原始写法保留在证据中")
        return self


class ResearchObjectUpdate(ResearchObject):
    """An edit must identify the exact version the caller has read."""

    expected_revision: int = Field(ge=1, strict=True)


RELATION_KINDS = {
    "SUPPORTED_BY": ("Claim", "Result"),
    "FROM_EXPERIMENT": ("Result", "Experiment"),
    "USES_DATASET": ("Experiment", "Dataset"),
    "USES_METRIC": ("Experiment", "Metric"),
    "USES_METHOD": ("Experiment", "Method"),
    "QUALIFIED_BY": ("Claim", "Limitation"),
    "SUBSET_OF": ("Dataset", "Dataset"),
    "HAS_CONFIGURATION": ("*", "Configuration"),
    # Referencing and evaluation can connect several scientific object kinds.
    # Endpoint identity and rationale are checked; this is not a truth judgment.
    "EVALUATES": ("*", "*"),
    "REFERS_TO": ("*", "*"),
}


class Relation(BaseModel):
    source: str = Field(min_length=1, max_length=100)
    target: str = Field(min_length=1, max_length=100)
    type: Literal[
        "SUPPORTED_BY",
        "FROM_EXPERIMENT",
        "USES_DATASET",
        "USES_METRIC",
        "USES_METHOD",
        "QUALIFIED_BY",
        "SUBSET_OF",
        "HAS_CONFIGURATION",
        "EVALUATES",
        "REFERS_TO",
    ]
    rationale: str = Field(min_length=1, max_length=1500)
    origin: Literal["human", "assistant_curated"] = "human"


class BlockReview(BaseModel):
    block_id: str = Field(min_length=1, max_length=500)
    issue: Literal["wrong_kind", "table_structure", "text_error", "missing_context"]
    note: str = Field(min_length=1, max_length=1500)


def resolve_citations(
    citations: list[Citation],
    blocks: list[dict],
    flagged: set[str],
    existing: list[dict] | None = None,
) -> list[dict]:
    by_id = {b["id"]: b for b in blocks}
    result = []
    for citation in citations:
        block = by_id.get(citation.block_id)
        if not citation.quote.strip() or not block or citation.quote not in block["text"]:
            raise ValueError("每条引用必须是同一论文中有效片段的连续原文")
        start, end = citation.start, citation.end
        if (start is None) != (end is None):
            raise ValueError("引用起止位置需要一起提供")
        if start is None:
            start = block["text"].find(citation.quote)
            if block["text"].find(citation.quote, start + 1) >= 0:
                raise ValueError("同一片段中有重复引用，请提供明确的字符起止位置")
            end = start + len(citation.quote)
        if not 0 <= start < end <= len(block["text"]) or block["text"][start:end] != citation.quote:
            raise ValueError("引用起止位置与原文不一致")
        unchanged = any(
            (prior["block_id"], prior["quote"]) == (citation.block_id, citation.quote)
            and (
                (prior.get("start"), prior.get("end")) == (start, end)
                # Older records kept only the top-level quote. Recover its
                # offsets only when the source has exactly one occurrence.
                or (
                    prior.get("start") is None
                    and prior.get("end") is None
                    and block["text"].find(citation.quote) == start
                    and block["text"].find(citation.quote, start + 1) == -1
                )
            )
            for prior in existing or []
        )
        ancestors = {block["id"]}
        parent_id = block.get("parent_id")
        while parent_id and parent_id not in ancestors:
            ancestors.add(parent_id)
            parent_id = by_id.get(parent_id, {}).get("parent_id")
        if ancestors & flagged and not unchanged:
            raise ValueError("该片段已标记解析问题，请先核对并解除标记，或选择其他原文")
        boxes = [
            s["bbox"]
            for s in block.get("spans", [])
            if s["bbox"] and s["end"] > start and s["start"] < end
        ]
        bbox = (
            [
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            ]
            if boxes
            else block["bbox"]
        )
        result.append(
            {
                **citation.model_dump(),
                "start": start,
                "end": end,
                "page": block["page"],
                "bbox": bbox,
                "parent_id": block.get("parent_id"),
                "snapshot_id": block.get("snapshot_id"),
                "source_kind": block["kind"],
            }
        )
    return result


def validate_citations(
    body: ResearchObject, blocks: list[dict], flagged: set[str], existing: list[dict] | None = None
) -> list[dict]:
    return resolve_citations(
        [
            Citation(block_id=body.block_id, quote=body.quote, start=body.start, end=body.end),
            *body.citations,
        ],
        blocks,
        flagged,
        existing,
    )


def validate_field_links(objects: list[dict]):
    by_id = {obj["id"]: obj for obj in objects}
    roles = {
        "method": "Method",
        "evaluation": "Evaluation",
        "experiment": "Experiment",
        "metric": "Metric",
        "dataset": "Dataset",
    }
    for obj in objects:
        for key, field in obj.get("fields", {}).items():
            if field["status"] == "missing":
                continue
            target_id = field.get("object_id")
            if target_id and (target_id not in by_id or target_id == obj["id"]):
                raise ValueError("字段引用必须指向同一论文中存在的其他对象")
            if key in roles and (not target_id or by_id[target_id]["kind"] != roles[key]):
                raise ValueError(f"{key} 字段需要引用 {roles[key]} 对象")


def validate_relation(body: Relation, objects: list[dict]):
    by_id = {obj["id"]: obj for obj in objects}
    source, target = by_id.get(body.source), by_id.get(body.target)
    if not source or not target:
        raise ValueError("关联两端必须是同一论文中存在的科研对象")
    if body.source == body.target:
        raise ValueError("关联必须指向不同的科研对象")
    expected_source, expected_target = RELATION_KINDS[body.type]
    if (expected_source != "*" and source["kind"] != expected_source) or (
        expected_target != "*" and target["kind"] != expected_target
    ):
        raise ValueError("关系类型与对象类型不匹配")
    if not body.rationale.strip():
        raise ValueError("请说明关联依据；连线本身不证明论断成立")
