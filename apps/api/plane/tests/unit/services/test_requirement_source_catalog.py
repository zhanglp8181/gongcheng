# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.unit


@pytest.fixture
def catalog_module():
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    spec = importlib.util.spec_from_file_location(
        "plane_source_catalog_test", root / "deployments/enterprise/hermes/source_catalog.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_source_snapshot_is_project_scoped_versioned_and_read_in_bounded_ranges(catalog_module, tmp_path):
    first = catalog_module.SourceCatalog(tmp_path / "project-a")
    other = catalog_module.SourceCatalog(tmp_path / "project-b")
    module_id, other_module = str(uuid.uuid4()), str(uuid.uuid4())
    initial = first.list()
    content = "def query():\n    return 'village'\n# final\n"
    saved = first.put(module_id, "src/query.py", "test-container", "sha256:image-123", content, initial["revision"])
    entry = saved["entries"][0]
    assert entry["sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert other.list()["entries"] == []
    assert first.list([other_module])["entries"] == []
    with pytest.raises(ValueError, match="source_not_found"):
        first.read(entry["id"], [other_module], 1, 2)
    excerpt = first.read(entry["id"], [module_id], 2, 2)
    assert excerpt["content"] == "    return 'village'\n"
    assert (excerpt["start_line"], excerpt["end_line"], excerpt["total_lines"]) == (2, 2, 3)
    updated = first.put(module_id, "src/query.py", "test-container", "sha256:image-456", "updated\n", saved["revision"])
    assert updated["entries"][0]["sha256"] != entry["sha256"]
    assert (first.blobs / entry["sha256"]).read_bytes() == content.encode()
    with pytest.raises(ValueError, match="source_catalog_changed"):
        first.remove(entry["id"], saved["revision"])
    assert first.remove(entry["id"], updated["revision"])["entries"] == []
    assert (first.blobs / entry["sha256"]).exists()


@pytest.mark.parametrize(
    "path", ["../secret.py", "/etc/passwd.py", "src/../secret.py", "src//a.py", ".env.py", "secrets/a.py", "app.key"]
)
def test_source_path_cannot_escape_or_target_credentials(catalog_module, tmp_path, path):
    catalog = catalog_module.SourceCatalog(tmp_path)
    with pytest.raises(ValueError, match="invalid_source_path"):
        catalog.put(str(uuid.uuid4()), path, "repository", "commit", "ok\n", catalog.list()["revision"])


@pytest.mark.parametrize("content", ["password = 'hardcoded-password'\n", "-----BEGIN PRIVATE KEY-----\n", "\0"])
def test_source_snapshot_rejects_obvious_secrets_and_binary(catalog_module, tmp_path, content):
    catalog = catalog_module.SourceCatalog(tmp_path)
    with pytest.raises(ValueError, match="invalid_source_content"):
        catalog.put(str(uuid.uuid4()), "app.py", "repository", "commit", content, catalog.list()["revision"])


def test_source_metadata_cannot_embed_credentials_in_a_url(catalog_module, tmp_path):
    catalog = catalog_module.SourceCatalog(tmp_path)
    with pytest.raises(ValueError, match="invalid_source_metadata"):
        catalog.put(
            str(uuid.uuid4()),
            "app.py",
            "https://user:password@example.test/repo",
            "commit",
            "ok\n",
            catalog.list()["revision"],
        )


@pytest.mark.parametrize("start,end", [(0, 1), (2, 1), (True, 2), (1, 122), ("1", 2)])
def test_source_reads_reject_invalid_or_excessive_ranges(catalog_module, tmp_path, start, end):
    catalog = catalog_module.SourceCatalog(tmp_path)
    module_id = str(uuid.uuid4())
    saved = catalog.put(module_id, "app.py", "repository", "commit", "content\n", catalog.list()["revision"])
    with pytest.raises(ValueError, match="invalid_source_range"):
        catalog.read(saved["entries"][0]["id"], [module_id], start, end)


def test_source_snapshot_detects_tampering_and_symlinks(catalog_module, tmp_path):
    catalog = catalog_module.SourceCatalog(tmp_path)
    module_id = str(uuid.uuid4())
    entry = catalog.put(module_id, "app.py", "repository", "commit", "original\n", catalog.list()["revision"])[
        "entries"
    ][0]
    blob = catalog.blobs / entry["sha256"]
    blob.write_text("modified")
    with pytest.raises(ValueError, match="source_blob_changed"):
        catalog.read(entry["id"], [module_id], 1, 1)
    blob.unlink()
    blob.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError, match="source_blob_changed"):
        catalog.read(entry["id"], [module_id], 1, 1)


def test_source_storage_and_slice_limits(catalog_module, tmp_path, monkeypatch):
    catalog = catalog_module.SourceCatalog(tmp_path)
    module_id = str(uuid.uuid4())
    monkeypatch.setattr(catalog_module, "MAX_ARCHIVE_BYTES", 20)
    monkeypatch.setattr(catalog_module, "MAX_SLICE_BYTES", 4)
    saved = catalog.put(module_id, "app.py", "repository", "commit", "123456\n", catalog.list()["revision"])
    with pytest.raises(ValueError, match="source_slice_too_large"):
        catalog.read(saved["entries"][0]["id"], [module_id], 1, 1)
    with pytest.raises(ValueError, match="source_archive_full"):
        catalog.put(module_id, "other.py", "repository", "commit", "x" * 15, saved["revision"])


def test_settings_fail_promptly_when_project_has_a_running_analysis(tmp_path, monkeypatch):
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    hermes = root / "deployments/enterprise/hermes"
    monkeypatch.syspath_prepend(str(hermes))
    monkeypatch.setitem(sys.modules, "hermes_yaml", SimpleNamespace())
    spec = importlib.util.spec_from_file_location("plane_hermes_service_test", hermes / "service.py")
    service = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(service)
    monkeypatch.setattr(service, "ROOT", tmp_path)
    project_id = str(uuid.uuid4())
    with service.project_home(project_id):
        with pytest.raises(ValueError, match="project_busy"):
            with service.project_home(project_id, wait=False):
                pytest.fail("settings must not wait and write after the caller times out")
