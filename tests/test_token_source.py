import hashlib

import pytest
from fastapi import HTTPException
from pypdf import PdfWriter

from xuntu.parsing.token_graph import create_token_source_router


def test_token_source_reads_verified_pdf_and_rejects_changed_source(tmp_path):
    paper_dir = tmp_path / "paper"
    paper_dir.mkdir()
    pdf = paper_dir / "source.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    with pdf.open("wb") as stream:
        writer.write(stream)
    paper = {"id": "paper", "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()}
    router = create_token_source_router(data_root=lambda: tmp_path, get_paper=lambda ident: paper)
    source = router.routes[0].endpoint
    result = source("paper")
    assert result == {
        "paper_id": "paper",
        "source_sha256": paper["sha256"],
        "pages": [{"page": 1, "text": ""}],
    }

    pdf.write_bytes(pdf.read_bytes() + b"changed")
    with pytest.raises(HTTPException) as error:
        source("paper")
    assert error.value.status_code == 409

    wrong_router = create_token_source_router(
        data_root=lambda: tmp_path, get_paper=lambda ident: {**paper, "id": "another"}
    )
    with pytest.raises(HTTPException) as identity_error:
        wrong_router.routes[0].endpoint("paper")
    assert identity_error.value.status_code == 409
