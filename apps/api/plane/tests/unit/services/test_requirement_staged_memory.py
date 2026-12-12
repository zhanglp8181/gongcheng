# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
import importlib.util
import multiprocessing
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest


@pytest.fixture
def staged_module():
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    spec = importlib.util.spec_from_file_location(
        "plane_staged_memory_test", root / "deployments/enterprise/hermes/staged_memory.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeStore:
    def __init__(self, **options):
        self.options = options

    def load_from_disk(self):
        self.loaded = self._path_for("memory").read_text(encoding="utf-8")


@pytest.mark.unit
def test_staging_preserves_formal_memory_and_cleans_up(staged_module, tmp_path):
    formal = tmp_path / "memories/MEMORY.md"
    formal.parent.mkdir()
    formal.write_text("正式记忆", encoding="utf-8")
    with staged_module.StagedMemory(tmp_path, uuid.uuid4(), "正式记忆", FakeStore) as staged:
        directory = staged.directory
        assert staged.store.loaded == "正式记忆"
        assert staged.store.options["user_profile_enabled"] is False
        assert staged.candidate()["changed"] is False
        staged._path_for("memory").write_text("候选内容", encoding="utf-8")
        candidate = staged.candidate()
        assert candidate["content"] == "候选内容" and candidate["changed"] is True
        assert candidate["base_sha256"] == hashlib.sha256("正式记忆".encode()).hexdigest()
        assert formal.read_text(encoding="utf-8") == "正式记忆"
    assert not directory.exists()
    assert formal.read_text(encoding="utf-8") == "正式记忆"


@pytest.mark.unit
def test_staging_concurrent_runs_are_independent(staged_module, tmp_path):
    from threading import Barrier

    barrier = Barrier(2)
    run_id = uuid.uuid4()

    def stage(content):
        with staged_module.StagedMemory(tmp_path, run_id, content, FakeStore) as candidate:
            barrier.wait(timeout=5)
            candidate._path_for("memory").write_text(content + " updated")
            barrier.wait(timeout=5)
            return candidate.directory, candidate.candidate()["content"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(stage, ("first", "second")))
    assert results[0][0] != results[1][0]
    assert [value for _, value in results] == ["first updated", "second updated"]
    assert all(not path.exists() for path, _ in results)


@pytest.mark.unit
def test_staging_rejects_bad_output_and_cleans_up_after_failure(staged_module, tmp_path):
    external = tmp_path / "external"
    external.write_text("untouched")
    with pytest.raises(RuntimeError, match="abort"):
        with staged_module.StagedMemory(tmp_path, uuid.uuid4(), "original", FakeStore) as staged:
            directory = staged.directory
            path = staged._path_for("memory")
            path.unlink()
            path.symlink_to(external)
            with pytest.raises(ValueError, match="invalid_staged_memory"):
                staged.candidate()
            raise RuntimeError("abort")
    assert not directory.exists() and external.read_text() == "untouched"
    with pytest.raises(ValueError, match="invalid_staged_memory"):
        staged_module.StagedMemory(tmp_path, uuid.uuid4(), "x" * 100_001, FakeStore)


@pytest.mark.unit
def test_orphan_recovery_preserves_active_and_unknown_directories(staged_module, tmp_path):
    with staged_module.StagedMemory(tmp_path, uuid.uuid4(), "active", FakeStore) as active:
        result = staged_module.cleanup_orphaned_stages(tmp_path)
        assert result == {"removed": 0, "active": 1, "unknown": 0}
        assert active._path_for("memory").read_text() == "active"

    def crash():
        stage = staged_module.StagedMemory(tmp_path, uuid.uuid4(), "orphan", FakeStore)
        stage.__enter__()
        os._exit(0)

    process = multiprocessing.get_context("fork").Process(target=crash)
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0
    root = tmp_path / ".plane-memory-staging"
    unknown = root / "do-not-delete"
    unknown.mkdir()
    (unknown / "marker").write_text("preserved")
    assert len([path for path in root.iterdir() if path != unknown]) == 1
    result = staged_module.cleanup_orphaned_stages(tmp_path)
    assert result == {"removed": 1, "active": 0, "unknown": 1}
    assert (unknown / "marker").read_text() == "preserved"
