"""Read-only deployment information for the application settings panel."""

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter


def _detect_local_zotero() -> tuple[str, str]:
    """Read-only probe of standard Zotero profile prefs.js and ~/Zotero."""
    raw_roots = [
        Path(os.getenv("APPDATA", "")) / "Zotero/Zotero/Profiles" if os.getenv("APPDATA") else None,
        Path.home() / "AppData/Roaming/Zotero/Zotero/Profiles",
        Path.home() / "Library/Application Support/Zotero/Profiles",
        Path.home() / ".zotero/zotero",
    ]
    seen_roots: set[Path] = set()
    profile_roots: list[Path] = []
    for candidate_root in raw_roots:
        if not candidate_root or not candidate_root.is_dir():
            continue
        resolved_root = candidate_root.resolve()
        if resolved_root not in seen_roots:
            seen_roots.add(resolved_root)
            profile_roots.append(resolved_root)
    data_dir: Path | None = None
    base_attachment_dir: Path | None = None
    pref_pattern = re.compile(r'user_pref\("([^"]+)",\s*("(?:[^"\\]|\\.)*")\);')
    for root in profile_roots:
        for prefs_file in sorted(root.glob("*/prefs.js")):
            try:
                raw = prefs_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            prefs: dict[str, str] = {}
            for key, literal in pref_pattern.findall(raw):
                if key in {"extensions.zotero.dataDir", "extensions.zotero.baseAttachmentPath"}:
                    try:
                        prefs[key] = json.loads(literal)
                    except ValueError:
                        pass
            candidate_data = (
                Path(prefs["extensions.zotero.dataDir"])
                if prefs.get("extensions.zotero.dataDir")
                else None
            )
            if candidate_data and (candidate_data / "zotero.sqlite").is_file():
                data_dir = candidate_data.resolve()
                if prefs.get("extensions.zotero.baseAttachmentPath"):
                    candidate_base = Path(prefs["extensions.zotero.baseAttachmentPath"])
                    if candidate_base.is_dir():
                        base_attachment_dir = candidate_base.resolve()
                break
        if data_dir is not None:
            break
    if data_dir is None:
        fallback = (Path.home() / "Zotero").resolve()
        if (fallback / "zotero.sqlite").is_file():
            data_dir = fallback
    if data_dir is None:
        return "", ""
    library_dir = base_attachment_dir or data_dir
    database_file = str(data_dir / "zotero.sqlite") if base_attachment_dir else ""
    return str(library_dir), database_file


def create_app_info_router(
    *, data_root: Callable[[], Path], library_root: Callable[[], Path], version: str, settings=None
) -> APIRouter:
    router = APIRouter(prefix="/api")

    @router.get("/app-info")
    def app_info():
        data = data_root()
        values = settings.read()["values"] if settings else None
        library = (
            (Path(values["library_path"]) if values["library_path"] else None)
            if values
            else library_root()
        )
        explicit_db = (
            values["zotero_database"] if values else os.getenv("XUNTU_ZOTERO_DB", "").strip()
        )
        database = (
            Path(explicit_db).expanduser().resolve()
            if explicit_db
            else library / "zotero.sqlite"
            if library
            else None
        )
        zotero_available = bool(database and database.is_file())
        detected_library, detected_db = ("", "") if zotero_available else _detect_local_zotero()
        return {
            "name": "xuntu",
            "version": version,
            "license": "MIT",
            "account_mode": "local",
            "paths": {
                "data": str(data),
                "library": str(library) if library else "",
                "library_available": bool(library and library.is_dir()),
                "zotero_database": str(database) if database else "",
                "zotero_database_available": zotero_available,
                "detected_zotero_directory": detected_library,
                "detected_zotero_database": detected_db,
            },
            "parsing": {
                "native_engine": "PDF.js",
                "retained_machine_engine": "MinerU",
                "new_jobs_enabled": bool(
                    values
                    and values.get("vlm_model")
                    and (values.get("vlm_provider") != "openai_compatible" or values.get("vlm_url"))
                ),
                "service_provider": "local_vlm",
            },
        }

    return router
