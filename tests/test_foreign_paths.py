"""A data directory brought from another system (#72): a library path this one cannot have is read
as not set. It stops nothing, and the saved value stays, for the way back."""

import io
import json
import logging
import os
import zipfile
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from xuntu import main
from xuntu.core.settings import RuntimeSettings, SettingsChange, SettingsStore

FOREIGN = "/library" if os.name == "nt" else "C:\\library"
FOREIGN_DB = FOREIGN + ("/zotero.sqlite" if os.name == "nt" else "\\zotero.sqlite")
LOGGER = "xuntu.core.settings"


@pytest.fixture
def moved(tmp_path, monkeypatch):
    """A library whose saved paths are the other system's, not started yet."""
    (tmp_path / "data").mkdir()
    (tmp_path / "library").mkdir()
    monkeypatch.setattr(main, "DATA", tmp_path / "data")
    monkeypatch.setattr(main, "LIBRARY", tmp_path / "library")
    monkeypatch.setattr(main.SETTINGS, "_ignored", set(), raising=False)
    main.init_db()
    with closing(main.connect()) as db, db:
        values = json.loads(db.execute("SELECT value FROM application_settings").fetchone()[0])
        values.update(library_path=FOREIGN, zotero_database=FOREIGN_DB, vlm_model="kept")
        db.execute("UPDATE application_settings SET value = ?", (json.dumps(values),))
        db.execute("INSERT INTO papers VALUES ('synthetic', '{\"id\": \"synthetic\"}')")
        db.execute("INSERT INTO collections VALUES ('z1', 'Synthetic', NULL, 'zotero', 'src')")
        db.execute("INSERT INTO zotero_memberships VALUES ('src', 'a1', 'z1')")
        db.execute("INSERT INTO paper_zotero_sources VALUES ('synthetic', 'src', 'a1')")
    return tmp_path


def library() -> list:
    tables = ("papers", "collections", "zotero_memberships", "paper_zotero_sources")
    with closing(main.connect()) as db:
        return [[tuple(row) for row in db.execute(f"SELECT * FROM {name}")] for name in tables]


def stored() -> tuple:
    with closing(main.connect()) as db:
        return tuple(db.execute("SELECT version, value FROM application_settings").fetchone())


def test_starts_with_the_paths_unset_and_leaves_them_saved(moved):
    before, papers = stored(), library()
    with TestClient(main.app) as client:
        for path in (
            "/api/settings",
            "/api/agent/capabilities",
            "/api/format-plugins",
            "/api/app-info",
        ):
            assert client.get(path).status_code == 200, path
        values = client.get("/api/settings").json()["values"]
        assert (values["library_path"], values["zotero_database"]) == ("", "")
        assert values["vlm_model"] == "kept"
        status = client.get("/api/library").json()["status"]
        assert status["disabled"] is True
        assert status["error"] is None
        bundle = client.get("/api/migration/export", params={"scope": "metadata"})
        assert bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
            portable = json.loads(archive.read("db/portable_settings.json"))
        assert portable["vlm_model"] == "kept"
        imported = client.post(
            "/api/migration/import",
            content=bundle.content,
            headers={"Content-Type": "application/zip"},
        )
        assert imported.status_code == 200, imported.text
    assert stored() == before
    assert library() == papers, "the scan with no library removes nothing"


def test_a_new_path_takes_effect_once_saved(moved):
    with TestClient(main.app) as client:
        now = client.get("/api/settings").json()
        values = {**now["values"], "library_path": str(moved / "library")}
        saved = client.put("/api/settings", json={"version": now["version"], "values": values})
        assert saved.status_code == 200, saved.text
        assert (
            client.get("/api/settings").json()["values"]["library_path"] == values["library_path"]
        )
        assert "disabled" not in client.get("/api/library").json()["status"]


def test_says_once_which_setting_it_ignored_but_not_the_path(moved, caplog):
    store = SettingsStore(main.connect)
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        store.read()
        store.read()
    lines = [record.getMessage() for record in caplog.records if record.name == LOGGER]
    assert len(lines) == 2
    assert "library_path" in lines[0]
    assert "zotero_database" in lines[1]
    assert not any(FOREIGN in line for line in lines)


def test_paths_of_this_system_are_read_as_saved_without_a_word(moved, caplog):
    store = SettingsStore(main.connect)
    store.save(
        SettingsChange(version=1, values=RuntimeSettings(library_path=str(moved / "library")))
    )
    with caplog.at_level(logging.DEBUG, logger=LOGGER):
        assert store.read()["values"]["library_path"] == str((moved / "library").resolve())
    assert [record for record in caplog.records if record.name == LOGGER] == []


def test_other_broken_settings_are_not_hidden(moved):
    with closing(main.connect()) as db, db:
        values = {**json.loads(stored()[1]), "vlm_timeout": 1}
        db.execute("UPDATE application_settings SET value = ?", (json.dumps(values),))
    with pytest.raises(ValueError, match="vlm_timeout"):
        SettingsStore(main.connect).read()
