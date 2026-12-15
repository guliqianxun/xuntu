"""Generate a reproducible 15-page paper with 8,969 parser sources, no private data.

Usage: python tests/reader_performance_fixture.py /tmp/xuntu-reader-benchmark
Then start uvicorn with XUNTU_DATA pointing at that directory.
"""

import hashlib
import json
import os
import sys
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


def create(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    os.environ["XUNTU_DATA"] = str(root)
    os.environ["XUNTU_LIBRARY"] = str(root / "empty-library")
    from xuntu import main
    from xuntu.library.paper_store import PaperStore

    main.init_db()
    store = PaperStore(root, main.connect)
    with store.temporary_snapshot() as path:
        writer = PdfWriter()
        font = writer._add_object(
            DictionaryObject(
                {
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }
            )
        )
        for number in range(15):
            page = writer.add_blank_page(width=600, height=800)
            page[NameObject("/Resources")] = DictionaryObject(
                {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
            )
            stream = DecodedStreamObject()
            stream.set_data(
                f"BT /F1 18 Tf 50 700 Td (Synthetic evidence page {number + 1}) Tj ET\n".encode()
                + b"% synthetic padding\n" * 7350
            )
            page[NameObject("/Contents")] = writer._add_object(stream)
        writer.write(path)
        paper = store.import_snapshot(path, {"title": "Reader performance fixture"})
    structure = {
        "schema": "metrail-source@1",
        "source_sha256": paper["sha256"],
        "page_base": 0,
        "offset_unit": "unicode_codepoint",
        "coordinates": "pdf_points_top_left",
        "pages": [],
    }
    for page in range(15):
        count = 596 if page < 14 else 595
        structure["pages"].append(
            {
                "index": page,
                "width": 600,
                "height": 800,
                "tables": [],
                "text_layers": [
                    {
                        "id": f"layer-{page}",
                        "text": "word " * count,
                        "units": [
                            {
                                "id": f"word-{page}-{word}",
                                "kind": "word",
                                "text": "word",
                                "start": word * 5,
                                "end": word * 5 + 4,
                            }
                            for word in range(count)
                        ],
                    }
                ],
            }
        )
    snapshot = hashlib.sha256(json.dumps(structure, sort_keys=True).encode()).hexdigest()
    structure["snapshot_id"] = snapshot
    raw_structure = json.dumps(structure).encode()
    raw = b"\n".join(
        json.dumps({"id": f"block-{i}", "page": i, "text": "Synthetic evidence"}).encode()
        for i in range(15)
    )
    artifact_sha = hashlib.sha256(raw).hexdigest()
    artifact = f"metrail-{artifact_sha}.jsonl"
    structure_name = f"structure-{snapshot}.json"
    directory = root / paper["id"]
    (directory / artifact).write_bytes(raw)
    (directory / structure_name).write_bytes(raw_structure)
    paper.update(
        state="ready",
        parser_provider="metrail",
        parse_artifact=artifact,
        structure_snapshot=snapshot,
        parse_provenance={
            "provider": "metrail",
            "source_sha256": paper["sha256"],
            "artifact_sha256": artifact_sha,
            "structure_sha256": hashlib.sha256(raw_structure).hexdigest(),
            "structure_file": structure_name,
            "backend": "fixture",
        },
    )
    with main.connect() as db:
        db.execute("UPDATE papers SET payload=? WHERE id=?", (json.dumps(paper), paper["id"]))
    print(
        json.dumps(
            {
                "paper_id": paper["id"],
                "pages": 15,
                "bytes": (directory / "source.pdf").stat().st_size,
                "sources": 8969,
            }
        )
    )


if __name__ == "__main__":
    create(Path(sys.argv[1]).resolve())
