"""What the page asks for first is answered in these types (#94): `/api/papers`,
`/api/papers/{ident}` and `/api/bootstrap` declare them. The page writes its own down in
`apps/web/src/library/`; `tests/test_answers.py` compares the two, and these with real answers.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

from xuntu.core.paper_types import PublicPaperRecord

MatchedBy = Literal["issn", "venue_exact", "venue_alias"]
ValueType = Literal["single_select", "multi_select", "text", "number"]
DisplayMode = Literal["hidden", "detail_only", "row_meta", "row_badge"]
RuleMode = Literal["manual", "lookup_with_override"]
Tone = Literal["neutral", "accent", "ok", "warn", "danger", "info", "purple"]


class FieldValue(TypedDict):
    """A paper's value for one field. `manual_clear`: emptied by the user, the value is null."""

    value: str | int | float | list[str] | None
    source: Literal["manual", "manual_clear", "rule"]
    matched_by: NotRequired[MatchedBy]  # by which a rule found it


class VenueGroup(TypedDict):
    venue_key: str
    venue_label: str
    venue_text: str


class PaperExtras(VenueGroup):
    custom_fields: dict[str, FieldValue]
    tags: list[str]


class Grade(TypedDict):
    key: str
    seal: str
    label: str
    negative: bool
    reference_only: bool


class CritiqueSummary(TypedDict):
    verdict: str | None
    grade: Grade | None
    reason: str
    problem_count: int


class PaperWithFields(PublicPaperRecord, PaperExtras):
    """One paper."""


class ListedPaper(PaperWithFields):
    """A paper in the library list."""

    critique: CritiqueSummary | None


class Collection(TypedDict):
    id: str
    name: str
    parent_id: str | None
    source: str
    source_id: str | None


class Membership(TypedDict):
    paper_id: str
    collection_id: str


class Organization(TypedDict):
    version: int
    collections: list[Collection]
    memberships: list[Membership]


class FieldOption(TypedDict):
    key: str
    label: str
    order: int
    tone: Tone


class FieldDefinition(TypedDict):
    key: str
    label: str
    group_key: str | None
    value_type: ValueType
    allow_custom_values: bool
    options: list[FieldOption]
    display_mode: DisplayMode
    sortable: bool
    filterable: bool
    rule_mode: RuleMode
    source_field: str
    is_system: bool
    position: int
    archived: bool
    rule_count: int
    value_count: int


class FieldGroup(TypedDict):
    key: str
    name: str
    description: str
    position: int
    collapsed_default: bool


class CustomFieldSchema(TypedDict):
    version: int
    groups: list[FieldGroup]
    fields: list[FieldDefinition]
    alias_count: int
    limits: dict[str, int]


class Feed(TypedDict):
    id: str
    title: str
    feed_url: str
    site_url: str
    category: str
    source_kind: str
    refresh_interval_minutes: int
    next_refresh_at: float | None
    config_updated_at: float
    etag: str
    last_modified: str
    last_checked_at: float | None
    last_error: str | None
    include_keywords: str
    exclude_keywords: str
    unread_count: int
    total_count: int
    curated_count: int
    created_at: float
    updated_at: float


class Scheduler(TypedDict):
    enabled: bool
    default_interval_minutes: int
    last_run_at: float | None
    last_run_added: int
    last_run_errors: int
    configured_at: float
    next_due_at: float | None


class FeedsSummary(TypedDict):
    feeds: list[Feed]
    total_unread: int
    starred_count: int
    saved_count: int
    total_entries: int
    pending_follow_up_count: int
    due_follow_up_count: int
    scheduler: Scheduler


class Bootstrap(TypedDict):
    instance_id: str
    papers: list[ListedPaper]
    organization: Organization
    custom_fields: CustomFieldSchema
    rss_summary: FeedsSummary
    latex_macros: dict[str, str]
