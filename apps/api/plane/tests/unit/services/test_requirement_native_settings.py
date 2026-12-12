# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import importlib.util
import json
import multiprocessing
import os
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.unit


@pytest.fixture
def native_service(monkeypatch):
    # JSON is a YAML subset; the real Hermes YAML library is exercised in the native runtime.
    monkeypatch.setitem(
        sys.modules,
        "hermes_yaml",
        SimpleNamespace(safe_load=json.loads, safe_dump=lambda value, **_kwargs: json.dumps(value)),
    )
    monkeypatch.setenv("PLANE_HERMES_TOKEN", "test-token-which-is-not-a-real-secret")
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    monkeypatch.syspath_prepend(str(root / "deployments/enterprise/hermes"))
    spec = importlib.util.spec_from_file_location(
        "plane_native_service_test", root / "deployments/enterprise/hermes/service.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_run_rejects_memory_that_differs_from_the_project_snapshot(native_service):
    digest = "a" * 64
    native_service.verify_memory_snapshot({"memory": digest}, {"memory": digest}, {"sha256": digest, "size": 3})
    native_service.verify_memory_snapshot({"memory": None}, {"memory": None}, None)
    for before, after, observed in (
        ({"memory": digest}, {"memory": "b" * 64}, {"sha256": digest, "size": 3}),
        ({"memory": digest}, {"memory": digest}, {"sha256": "b" * 64, "size": 3}),
        ({"memory": digest}, {"memory": digest}, {"sha256": digest, "size": True}),
        ({"memory": None}, {"memory": None}, {"sha256": digest, "size": 3}),
    ):
        with pytest.raises(ValueError, match="native_file_changed"):
            native_service.verify_memory_snapshot(before, after, observed)


def test_project_home_cleans_only_abandoned_staged_memory(native_service, tmp_path, monkeypatch):
    from staged_memory import StagedMemory

    class Store:
        def __init__(self, **_options):
            pass

        def load_from_disk(self):
            pass

    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    project_id = str(uuid.uuid4())
    with native_service.project_home(project_id) as home:
        active = StagedMemory(home, uuid.uuid4(), "active", Store)
        active.__enter__()

    def crash():
        orphan = StagedMemory(home, uuid.uuid4(), "orphan", Store)
        orphan.__enter__()
        os._exit(0)

    process = multiprocessing.get_context("fork").Process(target=crash)
    process.start()
    process.join(timeout=10)
    assert process.exitcode == 0
    root = home / ".plane-memory-staging"
    unknown = root / "unknown"
    unknown.mkdir()
    with native_service.project_home(project_id):
        assert active.directory.exists() and unknown.exists()
        assert len(list(root.iterdir())) == 2
    active.__exit__(None, None, None)
    assert unknown.exists()


def test_model_probe_uses_saved_revision_and_returns_no_credentials(native_service, tmp_path, monkeypatch):
    config = b'{"model":{"default":"example"}}'
    env = b"PLANE_HERMES_API_KEY=private-test-value\n"
    (tmp_path / "config.yaml").write_bytes(config)
    (tmp_path / ".env").write_bytes(env)
    revision = native_service.model_revision(config, env)
    seen = []
    monkeypatch.setattr(
        native_service,
        "probe_saved_model",
        lambda home, version: seen.append((home, version)) or {"connected": True, "model_revision": version},
    )
    with pytest.raises(ValueError, match="native_file_changed"):
        native_service.handle_settings(tmp_path, {"action": "test_model", "revision": "stale"})
    result = native_service.handle_settings(tmp_path, {"action": "test_model", "revision": revision})
    assert result == {"connected": True, "model_revision": revision}
    assert seen == [(tmp_path, revision)] and "private-test-value" not in json.dumps(result)


def test_model_probe_subprocess_has_bounded_output_and_timeout(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "AUDITED", {})
    monkeypatch.setattr(native_service, "SOURCE", tmp_path)
    calls = []
    process = SimpleNamespace(returncode=0, communicate=lambda **kwargs: (b'{"connected": true}', b""))
    monkeypatch.setattr(
        native_service.subprocess,
        "Popen",
        lambda *args, **kwargs: calls.append((args, kwargs)) or process,
    )
    assert native_service.probe_saved_model(tmp_path, "revision") == {"connected": True, "model_revision": "revision"}
    assert calls[0][1]["env"]["HERMES_HOME"] == str(tmp_path)
    process.communicate = lambda **kwargs: (b'{"connected": 1}', b"")
    with pytest.raises(ValueError, match="model_probe_failed"):
        native_service.probe_saved_model(tmp_path, "revision")
    process.communicate = lambda **kwargs: (b"x" * 1025, b"")
    with pytest.raises(ValueError, match="model_probe_failed"):
        native_service.probe_saved_model(tmp_path, "revision")
    killed = []
    process.pid = 42

    def timeout_once(**kwargs):
        if kwargs:
            raise native_service.subprocess.TimeoutExpired("probe", 25)
        return b"", b""

    process.communicate = timeout_once
    monkeypatch.setattr(native_service.os, "killpg", lambda pid, signal: killed.append((pid, signal)))
    with pytest.raises(ValueError, match="model_probe_timeout"):
        native_service.probe_saved_model(tmp_path, "revision")
    assert killed == [(42, native_service.signal.SIGKILL)]


def test_disabled_memory_is_not_read_even_during_run_snapshot(native_service, tmp_path, monkeypatch):
    (tmp_path / "SOUL.md").write_text("soul")
    (tmp_path / "skills").mkdir()
    (tmp_path / "memories").mkdir()
    (tmp_path / "memories/MEMORY.md").symlink_to(tmp_path / "must-not-be-read")
    policy = {
        "version": 1,
        "tools": {"skills": False, "project_source_read": False, "memory": False},
        "disabled_skills": [],
        "history": [],
    }
    monkeypatch.setattr(native_service, "AUDITED", {})
    monkeypatch.setattr(native_service, "SOURCE", tmp_path)
    monkeypatch.setattr(native_service, "tool_policy", lambda _home: policy)
    process = SimpleNamespace(
        returncode=0,
        communicate=lambda *_args, **_kwargs: (
            json.dumps({"result": {}, "runtime": {"project_memory": None}}).encode(),
            b"",
        ),
    )
    monkeypatch.setattr(native_service.subprocess, "Popen", lambda *_args, **_kwargs: process)
    result = native_service.run_agent(tmp_path, {"project_id": str(uuid.uuid4())})
    assert result["runtime"]["native_files"]["before"]["memory"] is None
    assert result["runtime"]["native_files"]["after"]["memory"] is None


@pytest.mark.parametrize("component", ["home", "memories", "skills", "project-skill", "memory-file", "lock"])
def test_project_home_rejects_symlinks_without_touching_external_files(
    native_service, tmp_path, monkeypatch, component
):
    root = tmp_path / "data"
    monkeypatch.setattr(native_service, "ROOT", root)
    project_id = str(uuid.uuid4())
    home = root / "projects" / project_id
    external = tmp_path / "external"
    external.mkdir()
    marker = external / "marker"
    marker.write_text("keep")
    home.parent.mkdir(parents=True)
    if component == "home":
        home.symlink_to(external, target_is_directory=True)
    else:
        home.mkdir()
        if component in {"memories", "skills"}:
            (home / component).symlink_to(external, target_is_directory=True)
        elif component == "project-skill":
            (home / "skills").mkdir()
            (home / "skills" / native_service.PROJECT_SKILL).symlink_to(external, target_is_directory=True)
        elif component == "memory-file":
            (home / "memories").mkdir()
            (home / "memories/MEMORY.md").symlink_to(marker)
        else:
            (home / ".lock").symlink_to(marker)
    with pytest.raises(ValueError, match="invalid_native_file"):
        with native_service.project_home(project_id):
            pytest.fail("unsafe project home must not open")
    assert marker.read_text() == "keep"
    assert sorted(path.name for path in external.iterdir()) == ["marker"]


def test_model_update_preserves_other_native_settings_and_rejects_stale_edits(native_service, tmp_path):
    (tmp_path / "memories").mkdir()
    (tmp_path / "skills").mkdir()
    (tmp_path / "SOUL.md").write_text("soul")
    (tmp_path / "memories/MEMORY.md").write_text("memory")
    original = {
        "model": {"default": "old", "provider": "custom"},
        "skills": {"enabled": True},
        "memory": {"memory_char_limit": 1234},
    }
    (tmp_path / "config.yaml").write_text(json.dumps(original))
    (tmp_path / ".env").write_text("OTHER_KEY=retain-me\n")
    settings = native_service.handle_settings(tmp_path, {"action": "read"})
    payload = {
        "action": "write_model",
        "model": "new",
        "base_url": "https://example.test/v1",
        "api_key": "fake-key",
        "revision": settings["model_revision"],
        "max_iterations": "12",
        "max_tool_calls": "18",
        "timeout_seconds": "90",
    }
    updated = native_service.handle_settings(tmp_path, payload)
    saved = json.loads((tmp_path / "config.yaml").read_text())
    assert saved["skills"] == original["skills"]
    assert saved["memory"] == original["memory"]
    assert saved["plane_runtime"] == {"max_iterations": 12, "max_tool_calls": 18, "timeout_seconds": 90}
    assert updated["runtime_limits"] == saved["plane_runtime"]
    assert "OTHER_KEY=retain-me" in (tmp_path / ".env").read_text()
    assert updated["model_revision"] != settings["model_revision"]
    with pytest.raises(ValueError, match="native_file_changed"):
        native_service.handle_settings(tmp_path, payload)


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_iterations": "0"},
        {"max_iterations": "41"},
        {"max_iterations": True},
        {"max_tool_calls": "101"},
        {"timeout_seconds": "301"},
        {"timeout_seconds": "9"},
        {"timeout_seconds": "1.5"},
    ],
)
def test_runtime_limits_reject_invalid_values(native_service, overrides):
    with pytest.raises(ValueError, match="invalid_model_configuration"):
        native_service.runtime_limits({}, overrides)


def test_project_skill_is_isolated_and_never_overwrites_existing_content(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    first, second = str(uuid.uuid4()), str(uuid.uuid4())
    with native_service.project_home(first) as home:
        skill = home / "skills/project-requirement-analysis/SKILL.md"
        assert skill.read_text() == native_service.DEFAULT_PROJECT_SKILL
        skill.write_text("first project custom boundaries")
    with native_service.project_home(first) as home:
        assert (home / "skills/project-requirement-analysis/SKILL.md").read_text() == "first project custom boundaries"
    with native_service.project_home(second) as home:
        assert (
            home / "skills/project-requirement-analysis/SKILL.md"
        ).read_text() == native_service.DEFAULT_PROJECT_SKILL


def test_tool_and_skill_policy_is_versioned_project_scoped_and_audited(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    actor, first, second = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    with native_service.project_home(first) as home:
        policy = native_service.tool_policy(home)
        assert all(policy["tools"].values())
        request = {
            "action": "write_policy",
            "kind": "tool",
            "name": "memory",
            "enabled": False,
            "actor_id": actor,
            "revision": native_service.policy_revision(policy),
        }
        result = native_service.handle_settings(home, request)
        assert result["policy"]["tools"]["memory"] is False
        assert result["policy"]["history"][-1]["actor_id"] == actor
        with pytest.raises(ValueError, match="native_file_changed"):
            native_service.handle_settings(home, request)
        skill = native_service.handle_settings(
            home,
            {
                "action": "write_policy",
                "kind": "skill",
                "name": native_service.PROJECT_SKILL,
                "enabled": False,
                "actor_id": actor,
                "revision": result["policy_revision"],
            },
        )
        assert native_service.PROJECT_SKILL in skill["policy"]["disabled_skills"]
        with pytest.raises(ValueError, match="invalid_tool_policy"):
            native_service.handle_settings(
                home,
                {
                    "action": "write_policy",
                    "kind": "tool",
                    "name": "arbitrary",
                    "enabled": True,
                    "actor_id": actor,
                    "revision": skill["policy_revision"],
                },
            )
        source = native_service.handle_settings(home, {"action": "read_tool", "name": "project_source_read"})
        assert "class ProjectSourceReader" in source["content"]
        with pytest.raises(ValueError, match="invalid_tool"):
            native_service.handle_settings(home, {"action": "read_tool", "name": "../../.env"})
    with native_service.project_home(second) as home:
        assert all(native_service.tool_policy(home)["tools"].values())
        assert native_service.tool_policy(home)["disabled_skills"] == []


def test_model_configuration_can_keep_existing_secret_without_revealing_it(native_service, tmp_path):
    (tmp_path / "memories").mkdir()
    (tmp_path / "skills").mkdir()
    (tmp_path / "SOUL.md").write_text("soul")
    (tmp_path / "memories/MEMORY.md").write_text("memory")
    (tmp_path / "config.yaml").write_text(
        json.dumps({"model": {"default": "old", "base_url": "https://old.test/v1", "key_env": "EXISTING_KEY"}})
    )
    (tmp_path / ".env").write_text("EXISTING_KEY=private-test-value\n")
    initial = native_service.handle_settings(tmp_path, {"action": "read"})
    assert initial["model_configured"] and "private-test-value" not in json.dumps(initial)
    updated = native_service.handle_settings(
        tmp_path,
        {
            "action": "write_model",
            "model": "new",
            "base_url": "https://new.test/v1",
            "api_key": "",
            "revision": initial["model_revision"],
        },
    )
    assert updated["model_configured"] and "private-test-value" not in json.dumps(updated)
    assert (tmp_path / ".env").read_text() == "EXISTING_KEY=private-test-value\n"
    assert json.loads((tmp_path / "config.yaml").read_text())["model"]["key_env"] == "EXISTING_KEY"


def test_native_skill_file_rejects_symlink_escape(native_service, tmp_path):
    (tmp_path / "skills").mkdir()
    outside = tmp_path.parent / f"outside-{uuid.uuid4()}"
    outside.mkdir()
    (outside / "SKILL.md").write_text("outside")
    (tmp_path / "skills" / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="invalid_native_file"):
        native_service.native_file(tmp_path, "skill", "escape")


def test_skill_reference_files_are_versioned_and_confined(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    with native_service.project_home(str(uuid.uuid4())) as home:
        skill = native_service.PROJECT_SKILL
        empty = native_service.handle_settings(
            home, {"action": "read_file", "kind": "skill", "name": skill, "path": "references/boundaries.md"}
        )
        update = {
            "action": "write_file",
            "kind": "skill",
            "name": skill,
            "path": "references/boundaries.md",
            "content": "Project-specific boundary",
            "revision": empty["revision"],
            "actor_id": str(uuid.uuid4()),
        }
        saved = native_service.handle_settings(home, update)
        assert saved["content"] == "Project-specific boundary"
        assert native_service.handle_settings(home, {"action": "skill_files", "name": skill})["files"] == [
            "references/boundaries.md"
        ]
        with pytest.raises(ValueError, match="native_file_changed"):
            native_service.handle_settings(home, update)
        for invalid in ("../.env", "references/../../.env", "references/code.py", "/etc/passwd"):
            with pytest.raises(ValueError, match="invalid_native_file"):
                native_service.native_file(home, "skill", skill, invalid)
        (home / "skills" / skill / "references" / "link.md").symlink_to(home / "SOUL.md")
        with pytest.raises(ValueError, match="invalid_native_file"):
            native_service.native_file(home, "skill", skill, "references/link.md")


def test_native_file_history_preserves_old_versions_and_allows_reviewed_restore(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    actor = str(uuid.uuid4())
    with native_service.project_home(str(uuid.uuid4())) as home:
        current = native_service.handle_settings(home, {"action": "read_file", "kind": "soul"})
        first = native_service.handle_settings(
            home,
            {
                "action": "write_file",
                "kind": "soul",
                "content": "First edit",
                "revision": current["revision"],
                "actor_id": actor,
            },
        )
        second = native_service.handle_settings(
            home,
            {
                "action": "write_file",
                "kind": "soul",
                "content": "Second edit",
                "revision": first["revision"],
                "actor_id": actor,
            },
        )
        with pytest.raises(ValueError, match="native_file_changed"):
            native_service.handle_settings(
                home,
                {
                    "action": "write_file",
                    "kind": "soul",
                    "content": "stale",
                    "revision": first["revision"],
                    "actor_id": actor,
                },
            )
        history = native_service.handle_settings(home, {"action": "file_history", "kind": "soul"})
        assert len(history["entries"]) == 3 and history["current_revision"] == second["revision"]
        assert history["entries"][0]["actor_id"] == actor
        assert "Second edit" not in json.dumps(history)
        previous = native_service.handle_settings(
            home, {"action": "read_file_history", "kind": "soul", "history_revision": first["revision"]}
        )
        assert previous["content"] == "First edit"
        restored = native_service.handle_settings(
            home,
            {
                "action": "write_file",
                "kind": "soul",
                "content": previous["content"],
                "revision": second["revision"],
                "actor_id": actor,
            },
        )
        assert restored["revision"] == first["revision"]
        assert len(native_service.handle_settings(home, {"action": "file_history", "kind": "soul"})["entries"]) == 4
    with native_service.project_home(str(uuid.uuid4())) as another:
        with pytest.raises(ValueError, match="native_history_not_found"):
            native_service.handle_settings(
                another, {"action": "read_file_history", "kind": "soul", "history_revision": first["revision"]}
            )


def test_native_file_history_recovers_interrupted_write_without_losing_old_content(
    native_service, tmp_path, monkeypatch
):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    actor = str(uuid.uuid4())
    with native_service.project_home(str(uuid.uuid4())) as home:
        path = home / "SOUL.md"
        before = native_service.file_value(path)
        real_write = native_service.write_atomic

        def fail_after_file_write(target, data):
            real_write(target, data)
            if target == path:
                raise OSError("simulated process interruption")

        monkeypatch.setattr(native_service, "write_atomic", fail_after_file_write)
        with pytest.raises(OSError, match="interruption"):
            native_service.handle_settings(
                home,
                {
                    "action": "write_file",
                    "kind": "soul",
                    "content": "After interruption",
                    "revision": before["revision"],
                    "actor_id": actor,
                },
            )
        monkeypatch.setattr(native_service, "write_atomic", real_write)
        history = native_service.handle_settings(home, {"action": "file_history", "kind": "soul"})
        assert len(history["entries"]) == 2 and history["entries"][0]["actor_id"] == actor
        original = native_service.handle_settings(
            home, {"action": "read_file_history", "kind": "soul", "history_revision": before["revision"]}
        )
        assert original["content"] == before["content"]


def test_native_file_history_does_not_report_an_edit_if_file_write_failed(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    with native_service.project_home(str(uuid.uuid4())) as home:
        path = home / "SOUL.md"
        before = native_service.file_value(path)
        real_write = native_service.write_atomic

        def fail_before_file_write(target, data):
            if target == path:
                raise OSError("simulated write failure")
            real_write(target, data)

        monkeypatch.setattr(native_service, "write_atomic", fail_before_file_write)
        with pytest.raises(OSError, match="write failure"):
            native_service.handle_settings(
                home,
                {
                    "action": "write_file",
                    "kind": "soul",
                    "content": "Not committed",
                    "revision": before["revision"],
                    "actor_id": str(uuid.uuid4()),
                },
            )
        monkeypatch.setattr(native_service, "write_atomic", real_write)
        history = native_service.handle_settings(home, {"action": "file_history", "kind": "soul"})
        assert len(history["entries"]) == 1 and history["entries"][0]["action"] == "initial"
        assert native_service.file_value(path) == before


def test_native_file_history_rejects_tampered_archive(native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    with native_service.project_home(str(uuid.uuid4())) as home:
        before = native_service.file_value(home / "SOUL.md")
        native_service.handle_settings(
            home,
            {
                "action": "write_file",
                "kind": "soul",
                "content": "After",
                "revision": before["revision"],
                "actor_id": str(uuid.uuid4()),
            },
        )
        archives = list((home / ".plane-file-history").rglob(before["revision"] + ".blob"))
        assert len(archives) == 1
        archives[0].write_text("tampered")
        with pytest.raises(ValueError, match="native_history_invalid"):
            native_service.handle_settings(
                home, {"action": "read_file_history", "kind": "soul", "history_revision": before["revision"]}
            )
