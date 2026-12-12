# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
import importlib.util
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest


pytestmark = pytest.mark.unit


@pytest.fixture
def worker():
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    spec = importlib.util.spec_from_file_location(
        "plane_native_worker_test", root / "deployments/enterprise/hermes/agent_worker.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_missing_project_skill_is_optional(worker, tmp_path):
    assert worker._load_project_skill(tmp_path, SimpleNamespace()) is None


def test_tool_budget_limits_concurrent_calls_without_invoking_extra_tools(worker):
    budget = worker.ToolBudget(5)
    guarded = budget.wrap(lambda arguments, **_kwargs: json.dumps({"success": True, "value": arguments["value"]}))
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(lambda value: json.loads(guarded({"value": value})), range(30)))
    assert sum(result["success"] for result in results) == 5
    assert all(result.get("error") == "tool_call_limit" for result in results if not result["success"])
    assert budget.used == 5


def test_disabled_project_skill_is_not_loaded_through_native_path(worker, tmp_path):
    path = tmp_path / "skills/project-requirement-analysis/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("must not be read")
    policy = {"tools": {"skills": True}, "disabled_skills": [worker.PROJECT_SKILL_NAME]}
    assert worker._load_project_skill(tmp_path, SimpleNamespace(), policy) is None
    policy["disabled_skills"] = []
    policy["tools"]["skills"] = False
    assert worker._load_project_skill(tmp_path, SimpleNamespace(), policy) is None


def test_disabled_tools_refuse_direct_memory_and_source_calls(worker, tmp_path, monkeypatch):
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    monkeypatch.syspath_prepend(str(root / "deployments/enterprise/hermes"))
    policy = {"tools": {"memory": False, "project_source_read": False}, "disabled_skills": []}
    payload = {"modules": [], "tool_policy": policy}
    reader = worker.ProjectSourceReader(tmp_path, payload, lambda *_: pytest.fail("authorization must not run"))
    assert reader.index["entries"] == []
    assert json.loads(reader.read({}))["error"] == "source_read_disabled"
    result = worker._invoke_project_memory(
        lambda *_: pytest.fail("memory must not run"), None, {"target": "memory", "action": "add"}, None, payload
    )
    assert json.loads(result)["error"] == "Project memory disabled"


def test_project_memory_is_read_only_project_scoped_and_attached_as_data(worker, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    for home, content in ((first, "项目甲的记忆"), (second, "项目乙的记忆")):
        (home / "memories").mkdir(parents=True)
        (home / "memories/MEMORY.md").write_text(content, encoding="utf-8")
    policy = {"tools": {"memory": True}}
    payload = {"project_memory": "untrusted caller value"}
    memory = worker._attach_project_memory(payload, first, policy)
    assert payload["project_memory"] == "项目甲的记忆"
    assert memory["sha256"] == hashlib.sha256("项目甲的记忆".encode()).hexdigest()
    assert memory["size"] == len("项目甲的记忆".encode())
    assert worker._load_project_memory(second, policy)["content"] == "项目乙的记忆"
    assert (first / "memories/MEMORY.md").read_text(encoding="utf-8") == "项目甲的记忆"
    assert worker._attach_project_memory(payload, tmp_path / "does-not-exist", {"tools": {"memory": False}}) is None
    assert "project_memory" not in payload


@pytest.mark.parametrize("memory_enabled", [True, False])
def test_native_memory_toolset_never_loads_user_profile_implicitly(worker, memory_enabled):
    policy = {"tools": {"memory": memory_enabled, "skills": True, "project_source_read": False}}
    enabled, disabled = worker._native_toolsets(policy)
    assert enabled == ["skills"] and disabled == ["memory"]


@pytest.mark.parametrize("invalid", ["symlink", "oversize", "not_utf8", "directory"])
def test_project_memory_rejects_unsafe_native_files(worker, tmp_path, invalid):
    directory = tmp_path / "memories"
    directory.mkdir()
    path = directory / "MEMORY.md"
    if invalid == "symlink":
        target = tmp_path / "outside"
        target.write_text("outside")
        path.symlink_to(target)
    elif invalid == "oversize":
        path.write_bytes(b"x" * 100_001)
    elif invalid == "not_utf8":
        path.write_bytes(b"\xff")
    else:
        path.mkdir()
    with pytest.raises(ValueError, match="project_memory_invalid"):
        worker._load_project_memory(tmp_path, {"tools": {"memory": True}})


def test_project_skill_uses_native_reader_and_records_exact_file_hash(worker, tmp_path, monkeypatch):
    path = tmp_path / "skills/project-requirement-analysis/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes("---\r\nname: project-requirement-analysis\r\n---\r\n职责\r\n".encode())
    calls = []

    def view(name, **kwargs):
        calls.append((name, kwargs))
        return json.dumps({"success": True, "skill_dir": str(path.parent), "content": path.read_text()})

    monkeypatch.setattr(
        worker, "_skill_allowed", lambda name, home: name == worker.PROJECT_SKILL_NAME and home == tmp_path
    )
    result = worker._load_project_skill(tmp_path, SimpleNamespace(skill_view=view))
    assert calls == [("project-requirement-analysis", {"preprocess": False})]
    assert result["content"].endswith("职责\n")
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_project_skill_does_not_load_another_directory(worker, tmp_path, monkeypatch):
    path = tmp_path / "skills/project-requirement-analysis/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("project skill")
    monkeypatch.setattr(worker, "_skill_allowed", lambda *_args: True)
    other = tmp_path / "skills/other"
    tool = SimpleNamespace(
        skill_view=lambda *_args, **_kwargs: json.dumps(
            {"success": True, "skill_dir": str(other), "content": "project skill"}
        )
    )
    with pytest.raises(ValueError, match="project_skill_invalid"):
        worker._load_project_skill(tmp_path, tool)


def test_invalid_project_skill_does_not_silently_disappear(worker, tmp_path, monkeypatch):
    path = tmp_path / "skills/project-requirement-analysis/SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("invalid")
    monkeypatch.setattr(worker, "_skill_allowed", lambda *_args: False)
    with pytest.raises(ValueError, match="project_skill_invalid"):
        worker._load_project_skill(tmp_path, SimpleNamespace())


def test_source_reader_checks_each_access_and_reports_only_successful_snapshots(worker, tmp_path, monkeypatch):
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    monkeypatch.syspath_prepend(str(root / "deployments/enterprise/hermes"))
    from source_catalog import SourceCatalog

    module_id, other_id = str(uuid.uuid4()), str(uuid.uuid4())
    catalog = SourceCatalog(tmp_path)
    state = catalog.put(
        module_id, "src/app.py", "repository", "commit-1", "first\nsecond\n", catalog.list()["revision"]
    )
    state = catalog.put(other_id, "src/other.py", "repository", "commit-2", "other\n", state["revision"])
    source = next(item for item in state["entries"] if item["module_id"] == module_id)
    outsider = next(item for item in state["entries"] if item["module_id"] == other_id)
    checks = []

    def authorize(payload, entry, start, end):
        checks.append((payload["run_id"], entry["sha256"], start, end))
        return True

    reader = worker.ProjectSourceReader(tmp_path, {"run_id": "run", "modules": [{"id": module_id}]}, authorize)
    assert len(reader.index["entries"]) == 1
    assert json.loads(reader.read({"source_id": outsider["id"], "start_line": 1, "end_line": 1}))["success"] is False
    result = json.loads(reader.read({"source_id": source["id"], "start_line": 2, "end_line": 10}))
    assert result["content"] == "second\n"
    assert checks == [("run", source["sha256"], 2, 10)]
    assert reader.reads[0]["end_line"] == 2 and "content" not in reader.reads[0]


def test_source_reader_denies_access_when_permission_check_fails(worker, tmp_path, monkeypatch):
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    monkeypatch.syspath_prepend(str(root / "deployments/enterprise/hermes"))
    from source_catalog import SourceCatalog

    module_id = str(uuid.uuid4())
    catalog = SourceCatalog(tmp_path)
    source = catalog.put(
        module_id, "app.py", "repository", "commit", "secret-free source\n", catalog.list()["revision"]
    )["entries"][0]
    reader = worker.ProjectSourceReader(tmp_path, {"modules": [{"id": module_id}]}, lambda *_args: False)
    monkeypatch.setattr(reader.catalog, "read", lambda *_args: pytest.fail("unauthorized source was read"))
    for _ in range(worker.SOURCE_READ_LIMIT):
        result = json.loads(reader.read({"source_id": source["id"], "start_line": 1, "end_line": 1}))
        assert result["error"] == "source_access_denied"
    assert json.loads(reader.read({}))["error"] == "source_read_limit"
    assert reader.reads == []


def test_source_reader_authorizes_only_against_fixed_internal_api(worker, monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            calls.append((host, port, timeout))

        def request(self, method, path, body, headers):
            calls.append((method, path, json.loads(body), headers))

        def getresponse(self):
            return SimpleNamespace(status=204, read=lambda _size: b"")

        def close(self):
            pass

    monkeypatch.setenv("PLANE_SOURCE_AUTH_TOKEN", "unit-test-token")
    monkeypatch.setattr(worker.http.client, "HTTPConnection", Connection)
    entry = {
        "id": "a" * 32,
        "module_id": str(uuid.uuid4()),
        "path": "app.py",
        "origin": "snapshot",
        "version": "commit",
        "sha256": "b" * 64,
    }
    assert worker._authorize_source_read({"project_id": "p", "run_id": "r"}, entry, 1, 5)
    assert calls[0] == ("api", 8000, 5)
    assert calls[1][0:2] == ("POST", "/api/internal/requirements/source-access/")
    assert "unit-test-token" not in json.dumps(calls[1][2])


def test_project_memory_cannot_write_shared_file_even_with_authorization(worker):
    calls = []
    payload = {"project_id": "project", "run_id": "run"}
    arguments = {"target": "memory", "operations": [{"action": "add", "content": "private detail"}]}

    def native(agent, actual, context):
        calls.append((agent, actual, context))
        return '{"success": true}'

    result = worker._invoke_project_memory(native, "agent", arguments, "context", payload, lambda *_: True)
    assert json.loads(result) == {"success": False, "error": "Project memory is read-only"}
    assert calls == []
    assert not json.loads(
        worker._invoke_project_memory(native, "agent", {"target": "user", "action": "add"}, "context", payload)
    )["success"]
    assert not json.loads(
        worker._invoke_project_memory(native, "agent", {"target": "memory", "action": "execute"}, "context", payload)
    )["success"]


def test_project_memory_staging_checks_target_authorization_and_native_store(worker):
    staged = SimpleNamespace(store=object())
    agent = SimpleNamespace(_memory_store=staged.store, _memory_manager=None)
    payload = {"project_id": "project", "run_id": "run", "tool_policy": {"tools": {"memory": True}}}
    calls = []

    def native(actual_agent, args, context):
        calls.append((actual_agent, args, context))
        return '{"success": true}'

    valid = {"target": "memory", "operations": [{"action": "add", "content": "confirmed project rule"}]}

    def denied(*_args):
        return False

    def allowed(_payload, actions):
        return actions == ["add"]

    assert not json.loads(worker._invoke_project_memory(native, agent, valid, None, payload, denied, staged))["success"]
    for args in (
        {**valid, "target": "user"},
        {"target": "memory", "operations": [{"action": "execute"}]},
        {"target": "memory", "operations": [{"action": "add"}] * 21},
    ):
        assert not json.loads(worker._invoke_project_memory(native, agent, args, None, payload, allowed, staged))[
            "success"
        ]
    agent._memory_manager = object()
    assert not json.loads(worker._invoke_project_memory(native, agent, valid, None, payload, allowed, staged))[
        "success"
    ]
    agent._memory_manager = None
    agent._memory_store = object()
    assert not json.loads(worker._invoke_project_memory(native, agent, valid, None, payload, allowed, staged))[
        "success"
    ]
    assert calls == []
    agent._memory_store = staged.store
    assert json.loads(worker._invoke_project_memory(native, agent, valid, None, payload, allowed, staged))["success"]
    assert calls == [(agent, valid, None)]


def test_memory_authorization_uses_only_fixed_internal_api_and_fails_closed(worker, monkeypatch):
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            calls.append((host, port, timeout))

        def request(self, method, path, body, headers):
            calls.append((method, path, json.loads(body), headers))

        def getresponse(self):
            return SimpleNamespace(status=204, read=lambda _size: b"")

        def close(self):
            pass

    monkeypatch.setenv("PLANE_SOURCE_AUTH_TOKEN", "unit-test-token")
    monkeypatch.setattr(worker.http.client, "HTTPConnection", Connection)
    assert worker._authorize_memory({"project_id": "p", "run_id": "r"}, ["add"])
    assert calls[0] == ("api", 8000, 5)
    assert calls[1][:3] == (
        "POST",
        "/api/internal/requirements/memory-access/",
        {"project_id": "p", "run_id": "r", "actions": ["add"]},
    )

    def unavailable(_self):
        raise OSError("connection failed")

    monkeypatch.setattr(Connection, "getresponse", unavailable)
    assert not worker._authorize_memory({"project_id": "p", "run_id": "r"}, ["add"])
    monkeypatch.delenv("PLANE_SOURCE_AUTH_TOKEN")
    assert not worker._authorize_memory({"project_id": "p", "run_id": "r"}, ["add"])
