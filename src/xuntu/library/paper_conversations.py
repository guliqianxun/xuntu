"""Kept conversations: an exchange with 「寻之」 the reader kept on a document.

It sits beside the reader's annotations and is placed the way a note is: free, about the whole
document, until the reader links it to one or more highlights. The question and the answer, like
the quote and place of a linked highlight, are copied from the stored
messages on the server, never taken from the client, so the note outlives the chat session it came
from. It is a record of how the reader got to a view, not evidence for it: nothing here enters the
search index or any 「寻之」 tool, so a model never cites its own earlier answer back.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import closing
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from xuntu.core.paper_types import PaperRecord
from xuntu.library.paper_critique import quote_and_place
from xuntu.library.paper_hierarchy import table_exists

CONVERSATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_conversations (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    question TEXT NOT NULL,
    answer TEXT NOT NULL,
    model_label TEXT NOT NULL DEFAULT '',
    pages_here INTEGER NOT NULL DEFAULT 0,
    asked_at REAL NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE (paper_id, message_id)
);
CREATE TABLE IF NOT EXISTS paper_conversation_links (
    conversation_id TEXT NOT NULL,
    highlight_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    quote TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    PRIMARY KEY (conversation_id, highlight_id)
);
"""


def ensure_tables(db: sqlite3.Connection) -> None:
    db.executescript(CONVERSATIONS_SCHEMA)


def kept_conversations(db: sqlite3.Connection, paper_id: str) -> list[dict[str, Any]]:
    links: dict[str, list[dict[str, Any]]] = {}
    for conversation_id, highlight_id, quote, location in db.execute(
        "SELECT conversation_id, highlight_id, quote, location FROM paper_conversation_links"
        " WHERE paper_id = ? ORDER BY created_at, highlight_id",
        (paper_id,),
    ).fetchall():
        links.setdefault(conversation_id, []).append(
            {
                "highlight_id": highlight_id,
                "quote": quote,
                "location": location,
                # The highlight may have been deleted since: the copied quote stays, the jump
                # does not.
                "anchored": quote_and_place(db, paper_id, highlight_id) is not None,
            }
        )
    rows = db.execute(
        "SELECT id, message_id, question, answer, model_label, pages_here, asked_at"
        " FROM paper_conversations WHERE paper_id = ? ORDER BY asked_at, id",
        (paper_id,),
    )
    return [
        {
            "id": row[0],
            "message_id": row[1],
            "question": row[2],
            "answer": row[3],
            "model_label": row[4],
            "pages_here": bool(row[5]),
            "asked_at": row[6],
            # Empty: free, about the whole document.
            "links": links.get(row[0], []),
        }
        for row in rows
    ]


def _exchange(db: sqlite3.Connection, message_id: str) -> tuple[sqlite3.Row, sqlite3.Row]:
    """The answer with this id and the question it answered."""
    # 「寻之」 makes its tables on first use.
    answer = (
        table_exists(db, "agent_messages")
        and db.execute(
            "SELECT session_id, content, cited_papers_json, model_label, created_at"
            " FROM agent_messages WHERE id = ? AND role = 'assistant'",
            (message_id,),
        ).fetchone()
    )
    question = (
        answer
        and db.execute(
            "SELECT content, created_at FROM agent_messages"
            " WHERE session_id = ? AND role = 'user' AND created_at <= ?"
            " ORDER BY created_at DESC LIMIT 1",
            (answer["session_id"], answer["created_at"]),
        ).fetchone()
    )
    if not answer or not question:
        raise HTTPException(404, "这条回答已不在对话记录里，请刷新后重试")
    return question, answer


class KeepBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: str = Field(min_length=1, max_length=128)


class LinkBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    highlight_id: str = Field(min_length=1, max_length=128)


def create_conversations_router(
    *, connect: Callable[[], sqlite3.Connection], get_paper: Callable[[str], PaperRecord]
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}/conversations")

    @router.get("")
    def list_kept(ident: str):
        get_paper(ident)
        with closing(connect()) as db:
            return kept_conversations(db, ident)

    @router.post("", status_code=201)
    def keep(ident: str, body: KeepBody):
        """Keeps one answer, with its question, on this document. Keeping it again changes nothing."""
        get_paper(ident)
        with closing(connect()) as db, db:
            question, answer = _exchange(db, body.message_id)
            cited = {card.get("id") for card in json.loads(answer["cited_papers_json"] or "[]")}
            db.execute(
                "INSERT OR IGNORE INTO paper_conversations (id, paper_id, message_id, question,"
                " answer, model_label, pages_here, asked_at, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    uuid.uuid4().hex,
                    ident,
                    body.message_id,
                    question["content"],
                    answer["content"],
                    answer["model_label"],
                    # [p.4] can only be followed when no other document could be meant.
                    cited <= {ident},
                    question["created_at"],
                    time.time(),
                ),
            )
            return kept_conversations(db, ident)

    @router.delete("/{conversation_id}")
    def drop(ident: str, conversation_id: str):
        get_paper(ident)
        with closing(connect()) as db, db:
            db.execute(
                "DELETE FROM paper_conversations WHERE id = ? AND paper_id = ?",
                (conversation_id, ident),
            )
            db.execute(
                "DELETE FROM paper_conversation_links WHERE conversation_id = ? AND paper_id = ?",
                (conversation_id, ident),
            )
            return kept_conversations(db, ident)

    @router.post("/{conversation_id}/links")
    def link(ident: str, conversation_id: str, body: LinkBody):
        """Links the exchange to one more highlight. Linking the same one again changes nothing."""
        get_paper(ident)
        with closing(connect()) as db, db:
            if not db.execute(
                "SELECT 1 FROM paper_conversations WHERE id = ? AND paper_id = ?",
                (conversation_id, ident),
            ).fetchone():
                raise HTTPException(404, "这段对话已不在这篇文档里，请刷新后重试")
            highlight = quote_and_place(db, ident, body.highlight_id)
            if highlight is None:
                raise HTTPException(409, "找不到这条高亮：请等高亮保存完成后再关联")
            db.execute(
                "INSERT OR IGNORE INTO paper_conversation_links"
                " (conversation_id, highlight_id, paper_id, quote, location, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (conversation_id, body.highlight_id, ident, *highlight, time.time()),
            )
            return kept_conversations(db, ident)

    @router.delete("/{conversation_id}/links")
    def unlink(ident: str, conversation_id: str, highlight_id: str):
        get_paper(ident)
        with closing(connect()) as db, db:
            db.execute(
                "DELETE FROM paper_conversation_links"
                " WHERE conversation_id = ? AND highlight_id = ? AND paper_id = ?",
                (conversation_id, highlight_id, ident),
            )
            return kept_conversations(db, ident)

    return router
