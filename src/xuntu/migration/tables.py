"""Every SQLite table xuntu creates: who owns it, which module makes it, and whether an
xuntu-backup@1 bundle and a peer pulling a category carry its rows (#37).

tests/test_schema_registry.py scans src/xuntu for table definitions and fails on one missing
here, so whether a new table travels is decided before it ships. It also checks the bundle flags
against what the domains in `registry.DOMAINS` actually export, and the peer flags against what
`keep_only` leaves in a partial bundle. A table that stays on this machine says why in `note`.
"""

from __future__ import annotations

from typing import NamedTuple


class TablePolicy(NamedTuple):
    owner_module: str  # reads and writes the rows
    schema_source: str  # holds the CREATE statement
    in_migration_bundle: bool  # an xuntu-backup@1 bundle carries the rows
    in_peer_sync: bool  # a peer pulling a category receives them
    note: str = ""


#: Rows that travel inside each paper's own file (data/knowledge.sqlite3), not in db/tables.json.
CARRIED_AS_FILES = frozenset({"graph"})

_PER_MACHINE = "per-installation counter or state; an import bumps or keeps its own"

TABLES: dict[str, TablePolicy] = {
    # Papers and how they are filed
    "papers": TablePolicy("xuntu.library.paper_store", "xuntu.main", True, True),
    "library_instance": TablePolicy(
        "xuntu.main",
        "xuntu.main",
        False,
        False,
        "names this data directory to its pages (#50); an import keeps the target's own",
    ),
    "collections": TablePolicy(
        "xuntu.library.organization", "xuntu.library.organization", True, True
    ),
    "local_memberships": TablePolicy(
        "xuntu.library.organization", "xuntu.library.organization", True, True
    ),
    "paper_zotero_sources": TablePolicy(
        "xuntu.library.organization", "xuntu.library.organization", True, True
    ),
    "zotero_memberships": TablePolicy(
        "xuntu.library.organization", "xuntu.library.organization", True, True
    ),
    "organization_version": TablePolicy(
        "xuntu.library.organization", "xuntu.library.organization", False, False, _PER_MACHINE
    ),
    # The workbench
    **{
        name: TablePolicy("xuntu.knowledge.workbench_store", "xuntu.core.materials", True, True)
        for name in (
            "materials",
            "material_snapshots",
            "highlights",
            "anchors",
            "evidence_links",
            "atomic_units",
            "material_overviews",
            "claims",
            "argument_items",
            "comparisons",
            "relations",
            "canvas_layouts",
        )
    },
    "graph": TablePolicy(
        "xuntu.knowledge.note_graph",
        "xuntu.knowledge.note_graph",
        True,
        True,
        "the free-notes graph lives in each paper's data/knowledge.sqlite3 and travels as that file",
    ),
    # Across papers: a partial bundle takes a matrix only with all its papers (#39)
    "comparison_matrices": TablePolicy(
        "xuntu.knowledge.multi_paper", "xuntu.knowledge.multi_paper", True, True
    ),
    # Topic canvases across papers: a partial bundle takes the canvases filed in the picked
    # categories, whole, cards on papers left behind included (#51)
    **{
        name: TablePolicy(
            "xuntu.knowledge.topic_spaces", "xuntu.core.schema_migrations", True, True
        )
        for name in ("topic_spaces", "topic_space_frames", "topic_space_items", "topic_space_edges")
    },
    # What the reader put on a paper
    **{
        name: TablePolicy("xuntu.reader.figure_editor", "xuntu.reader.figure_editor", True, True)
        for name in ("formula_overrides", "image_annotations", "material_curation")
    },
    "pdf_ink_strokes": TablePolicy(
        "xuntu.reader.figure_editor", "xuntu.reader.figure_editor", True, True
    ),
    "latex_macros": TablePolicy("xuntu.reader.latex_macros", "xuntu.reader.latex_macros", True, True),
    "verdict_grades": TablePolicy(
        "xuntu.library.paper_critique", "xuntu.library.paper_critique", True, True
    ),
    "review_checks": TablePolicy(
        "xuntu.knowledge.critique_review", "xuntu.knowledge.critique_review", True, True
    ),
    "paper_verdicts": TablePolicy(
        "xuntu.library.paper_critique", "xuntu.library.paper_critique", True, True
    ),
    "paper_problems": TablePolicy(
        "xuntu.library.paper_critique", "xuntu.library.paper_critique", True, True
    ),
    "paper_conversations": TablePolicy(
        "xuntu.library.paper_conversations", "xuntu.library.paper_conversations", True, True
    ),
    "paper_conversation_links": TablePolicy(
        "xuntu.library.paper_conversations", "xuntu.library.paper_conversations", True, True
    ),
    "reading_positions": TablePolicy(
        "xuntu.reader.reading_positions", "xuntu.core.schema_migrations", True, True
    ),
    "reading_events": TablePolicy(
        "xuntu.core.reading_events", "xuntu.core.reading_events", True, True
    ),
    "reading_time": TablePolicy("xuntu.core.reading_time", "xuntu.core.reading_time", True, True),
    "reading_time_origin": TablePolicy(
        "xuntu.core.reading_time",
        "xuntu.core.reading_time",
        False,
        False,
        "which installation this is: each one names itself; its counts travel under that name",
    ),
    # Custom fields
    **{
        name: TablePolicy("xuntu.library.custom_fields", "xuntu.core.schema_migrations", True, True)
        for name in (
            "field_groups",
            "field_definitions",
            "venue_aliases",
            "field_lookup_rules",
            "paper_field_values",
        )
    },
    "custom_fields_version": TablePolicy(
        "xuntu.library.custom_fields", "xuntu.core.schema_migrations", False, False, _PER_MACHINE
    ),
    # Subscriptions: a whole-library bundle takes them, a pulled category does not
    **{
        name: TablePolicy("xuntu.library.rss.store", "xuntu.library.rss.store", True, False)
        for name in ("rss_feeds", "rss_scheduler_state", "rss_entries")
    },
    # 寻之 (table names are the compatibility contract of AGENTS.md §3)
    **{
        name: TablePolicy("xuntu.agent.pi_agent", "xuntu.agent.pi_agent", True, True)
        for name in ("agent_sessions", "agent_messages", "agent_proposals")
    },
    # Stays on this machine
    "sync_received": TablePolicy(
        "xuntu.migration_sync",
        "xuntu.migration_sync",
        False,
        False,
        "this side's memory of the last exchange; a bundle shows it as sync_base, never stores it",
    ),
    "application_settings": TablePolicy(
        "xuntu.core.settings",
        "xuntu.core.settings",
        False,
        False,
        "only the portable keys travel, as db/portable_settings.json; paths and keys never do",
    ),
    "appearance_backgrounds": TablePolicy(
        "xuntu.core.appearance_backgrounds",
        "xuntu.core.appearance_backgrounds",
        False,
        False,
        "wallpapers are this machine's look, files included",
    ),
    "xunzhi_memory": TablePolicy(
        "xuntu.core.xunzhi_memory",
        "xuntu.core.xunzhi_memory",
        False,
        False,
        "what 寻之 mentioned to this reader on this machine (docs/architecture.md)",
    ),
    **{
        name: TablePolicy(
            "xuntu.core.usage_stats",
            "xuntu.core.usage_stats",
            False,
            False,
            "local usage statistics: never leave this machine unless exported on purpose",
        )
        for name in ("usage_counts", "usage_errors", "usage_events", "usage_prefs")
    },
    "save_receipts": TablePolicy(
        "xuntu.core.save_receipts",
        "xuntu.core.save_receipts",
        False,
        False,
        "which saves this machine took from its open pages; they mean nothing on another",
    ),
    "schema_migrations": TablePolicy(
        "xuntu.core.schema_migrations",
        "xuntu.core.schema_migrations",
        False,
        False,
        "which migrations this database ran",
    ),
    **{
        name: TablePolicy(
            "xuntu.library.search_index",
            "xuntu.library.search_index",
            False,
            False,
            "search index, rebuilt from the papers",
        )
        for name in ("paper_search_state", "paper_search_fts")
    },
    "parse_jobs": TablePolicy(
        "xuntu.parsing.parse_jobs",
        "xuntu.parsing.parse_jobs",
        False,
        False,
        "a job runs where it was queued; an exported paper is ready or imported",
    ),
    "paper_review_suggestions": TablePolicy(
        "xuntu.knowledge.critique_review",
        "xuntu.knowledge.critique_review",
        False,
        False,
        "a model's candidates, not yet the reader's judgement; an adopted one travels as a problem",
    ),
}
