"""The settings panel reports actual startup paths without changing server configuration."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from xuntu.core.app_info import create_app_info_router


def test_app_info_is_read_only_and_reports_effective_paths(tmp_path, monkeypatch):
    data = tmp_path / "data"
    library = tmp_path / "library"
    monkeypatch.delenv("XUNTU_ZOTERO_DB", raising=False)
    monkeypatch.setenv("PRIVATE_API_TOKEN", "must-not-be-returned")
    app = FastAPI()
    app.include_router(
        create_app_info_router(
            data_root=lambda: data,
            library_root=lambda: library,
            version="0.1.0a1",
        )
    )
    with TestClient(app) as client:
        response = client.get("/api/app-info")
        assert response.status_code == 200
        value = response.json()
        assert value["version"] == "0.1.0a1"
        assert value["license"] == "MIT"
        assert value["paths"]["data"] == str(data)
        assert value["paths"]["library"] == str(library)
        assert value["paths"]["library_available"] is False
        assert value["paths"]["zotero_database"] == str(library / "zotero.sqlite")
        assert value["parsing"]["new_jobs_enabled"] is False
        assert "must-not-be-returned" not in response.text
        assert not data.exists() and not library.exists()
        assert client.put("/api/app-info", json={"data": "/tmp/other"}).status_code == 405

        library.mkdir()
        database = tmp_path / "metadata.sqlite"
        database.touch()
        monkeypatch.setenv("XUNTU_ZOTERO_DB", str(database))
        paths = client.get("/api/app-info").json()["paths"]
        assert paths["library_available"] is True
        assert paths["zotero_database"] == str(database)
        assert paths["zotero_database_available"] is True
