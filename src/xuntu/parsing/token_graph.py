"""Source text for the token-first research graph.

The API only provides verified PDF text. Token, mention and relation creation
is explicit in the web client, so a PDF layout block is never a graph node.
"""

from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pypdf import PdfReader

from xuntu.core.paper_types import PaperRecord
from xuntu.core.source_pdf import SourceIntegrityError, open_verified_pdf


def create_token_source_router(
    *, data_root: Callable[[], Path], get_paper: Callable[[str], PaperRecord]
) -> APIRouter:
    router = APIRouter(prefix="/api/papers/{ident}")

    @router.get("/token-source")
    def token_source(ident: str):
        paper = get_paper(ident)
        if paper.get("id") != ident:
            raise HTTPException(409, "论文标识与保存记录不一致")
        try:
            with open_verified_pdf(data_root(), paper) as source:
                document = PdfReader(source)
                pages = [
                    {"page": index + 1, "text": pdf_page.extract_text() or ""}
                    for index, pdf_page in enumerate(document.pages)
                ]
        except SourceIntegrityError as error:
            raise HTTPException(409, str(error)) from error
        return {"paper_id": ident, "source_sha256": paper["sha256"], "pages": pages}

    return router
