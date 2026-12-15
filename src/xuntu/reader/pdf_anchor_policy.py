"""Identity of a saved PDF excerpt, independent of mutable reader decoration."""

import hashlib
import json
from copy import deepcopy
from typing import Any


def excerpt_identity(annotation: dict[str, Any]) -> dict[str, Any]:
    """Fields whose change means the reader is showing a different excerpt."""
    identity = {
        "type": annotation.get("type"),
        "text": annotation.get("text", ""),
        "position": annotation.get("position"),
    }
    # Preserve old IDs exactly. Machine text provenance is evidence identity,
    # not decoration; validation of that provenance belongs to the write path.
    if "xuntu_text_source" in annotation:
        identity["xuntu_text_source"] = deepcopy(annotation["xuntu_text_source"])
    return identity


def pin_annotation(annotation: dict[str, Any], source_sha256: str) -> tuple[str, dict[str, Any]]:
    """Copy a native annotation under an immutable, source-specific identity."""
    identity = {
        **excerpt_identity(annotation),
        "native_annotation_id": annotation["id"],
        "source_sha256": source_sha256,
    }
    encoded = json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()
    anchor_id = "pdf-anchor:" + hashlib.sha256(encoded).hexdigest()
    snapshot = deepcopy(annotation)
    snapshot.update(native_annotation_id=annotation["id"], source_sha256=source_sha256)
    return anchor_id, snapshot
