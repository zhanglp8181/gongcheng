# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
import json
import os
from unittest import mock

import pytest
from django.db import transaction
from rest_framework.test import APIClient

from plane.app.services.requirements.agent_memory_io import NativeMemoryError
from plane.app.services.requirements.agent_memory_state import project_memory_revision, record_admin_edit_locked
from plane.bgtasks.tasks import retry_project_memory_projections, run_requirement_analysis
from plane.db.models import ProjectAgentMemory, ProjectMember, RequirementRun, User, WorkspaceMember
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow
from plane.tests.unit.services.test_requirement_native_settings import native_service as _shared_native_service


_memory_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)
_native_service = pytest.fixture(name="native_service")(_shared_native_service.__wrapped__)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@pytest.fixture
def native_bridge(native_service, tmp_path, monkeypatch):
    """Use the real native history implementation with isolated temporary files."""
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    monkeypatch.setenv("PLANE_HERMES_URL", "http://hermes")

    def request(project_id, payload):
        with native_service.project_home(str(project_id), wait=False) as home:
            return native_service.handle_settings(home, payload)

    def read(project_id):
        return request(project_id, {"action": "read_file", "kind": "memory"})

    def write(project_id, content, revision, actor_id):
        return request(
            project_id,
            {"action": "write_file", "kind": "memory", "content": content, "revision": revision, "actor_id": actor_id},
        )

    def forward(_url, **kwargs):
        payload = kwargs["json"]
        return mock.Mock(status_code=200, json=lambda: request(payload["project_id"], payload))

    monkeypatch.setattr("plane.app.views.requirement.read_native_memory", read)
    monkeypatch.setattr("plane.app.views.requirement.write_native_memory", write)
    monkeypatch.setattr("plane.app.views.requirement.requests.post", forward)
    monkeypatch.setattr("plane.bgtasks.tasks.read_native_memory", read)
    monkeypatch.setattr("plane.bgtasks.tasks.write_native_memory", write)
    return read, write, request


def endpoint(workspace, project):
    return f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/agent-settings/"


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_admin_edit_is_committed_then_projected_with_native_history(
    session_client, workspace, workflow, create_user, native_bridge
):
    project = workflow[0]
    read, write, request = native_bridge
    write(project.id, "original", digest(""), str(create_user.id))
    response = session_client.post(
        endpoint(workspace, project),
        {"action": "write_file", "kind": "memory", "revision": digest("original"), "content": "updated"},
        format="json",
    )
    assert response.status_code == 200 and response.data == {"content": "updated", "revision": digest("updated")}
    state = ProjectAgentMemory.objects.get(project=project)
    assert state.projection_state == "synced" and state.sha256 == digest("updated")
    revision = state.revisions.get(generation=2)
    assert revision.source == "admin" and revision.actor_id_snapshot == str(create_user.id)
    assert read(project.id)["content"] == "updated"
    history = request(project.id, {"action": "file_history", "kind": "memory"})
    assert [item["revision"] for item in history["entries"]].count(digest("updated")) == 1
    assert any(item["revision"] == digest("original") for item in history["entries"])


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_lost_write_acknowledgement_recovers_without_duplicate_history(
    session_client, workspace, workflow, create_user, native_bridge, monkeypatch
):
    project = workflow[0]
    read, write, request = native_bridge
    write(project.id, "original", digest(""), str(create_user.id))

    def write_then_disconnect(*args):
        write(*args)
        raise NativeMemoryError("hermes_unavailable")

    monkeypatch.setattr("plane.app.views.requirement.write_native_memory", write_then_disconnect)
    url = endpoint(workspace, project)
    response = session_client.post(
        url,
        {"action": "write_file", "kind": "memory", "revision": digest("original"), "content": "updated"},
        format="json",
    )
    assert response.status_code == 409 and response.data["error"] == "memory_saved_pending"
    assert read(project.id)["content"] == "updated"
    state = ProjectAgentMemory.objects.get(project=project)
    assert state.projection_state == "pending"
    fetched = session_client.post(url, {"action": "read_file", "kind": "memory"}, format="json")
    assert fetched.status_code == 200 and fetched.data["content"] == "updated"
    state.refresh_from_db()
    assert state.projection_state == "synced"
    history = request(project.id, {"action": "file_history", "kind": "memory"})
    assert [item["revision"] for item in history["entries"]].count(digest("updated")) == 1


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_unavailable_projection_blocks_reads_until_background_retry(
    session_client, workspace, workflow, native_bridge, monkeypatch
):
    project = workflow[0]
    read, _, _ = native_bridge
    monkeypatch.setattr(
        "plane.app.views.requirement.write_native_memory",
        lambda *_args: (_ for _ in ()).throw(NativeMemoryError("hermes_unavailable")),
    )
    url = endpoint(workspace, project)
    response = session_client.post(
        url, {"action": "write_file", "kind": "memory", "revision": digest(""), "content": "pending"}, format="json"
    )
    assert response.status_code == 409 and response.data["error"] == "memory_saved_pending"
    assert read(project.id)["content"] == ""
    response = session_client.post(url, {"action": "read_file", "kind": "memory"}, format="json")
    assert response.status_code == 409 and response.data["error"] == "memory_projection_pending"
    retry_project_memory_projections()
    assert read(project.id)["content"] == "pending"
    assert ProjectAgentMemory.objects.get(project=project).projection_state == "synced"
    assert (
        session_client.post(url, {"action": "read_file", "kind": "memory"}, format="json").data["content"] == "pending"
    )


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_external_change_is_not_overwritten_and_conflict_is_durable(
    session_client, workspace, workflow, create_user, native_bridge
):
    project = workflow[0]
    read, write, _ = native_bridge
    url = endpoint(workspace, project)
    assert session_client.post(url, {"action": "read_file", "kind": "memory"}, format="json").status_code == 200
    write(project.id, "outside edit", digest(""), str(create_user.id))
    response = session_client.post(
        url, {"action": "write_file", "kind": "memory", "revision": digest(""), "content": "overwrite"}, format="json"
    )
    assert response.status_code == 409 and response.data["error"] == "memory_projection_conflict"
    assert read(project.id)["content"] == "outside edit"
    state = ProjectAgentMemory.objects.get(project=project)
    assert state.projection_state == "conflict" and state.content == ""
    assert state.revisions.get(generation=1).observed_sha256 == digest("outside edit")


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("choice", ["saved", "native"])
def test_admin_can_compare_and_resolve_a_conflict_without_losing_either_version(
    session_client, workspace, workflow, create_user, native_bridge, choice
):
    project = workflow[0]
    read, write, request = native_bridge
    url = endpoint(workspace, project)
    assert session_client.post(url, {"action": "read_file", "kind": "memory"}, format="json").status_code == 200
    write(project.id, "external one", digest(""), str(create_user.id))
    assert session_client.post(url, {"action": "read_file", "kind": "memory"}, format="json").data["error"] == (
        "memory_projection_conflict"
    )
    compare = session_client.post(url, {"action": "inspect_memory_conflict"}, format="json")
    assert compare.status_code == 200
    assert compare.data["saved"]["content"] == "" and compare.data["native"]["content"] == "external one"
    write(project.id, "external two", digest("external one"), str(create_user.id))
    resolution = {
        "action": "resolve_memory_conflict",
        "choice": choice,
        "revision": compare.data["saved"]["revision"],
        "native_revision": compare.data["native"]["revision"],
    }
    stale = session_client.post(url, resolution, format="json")
    assert stale.status_code == 409 and stale.data["error"] == "memory_version_changed"
    assert read(project.id)["content"] == "external two"
    compare = session_client.post(url, {"action": "inspect_memory_conflict"}, format="json")
    resolution["native_revision"] = compare.data["native"]["revision"]
    member = User.objects.create(email="memory-other@example.test", username="memory-other")
    WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
    ProjectMember.objects.create(project=project, member=member, role=15)
    session_client.force_authenticate(user=member)
    assert session_client.post(url, {"action": "inspect_memory_conflict"}, format="json").status_code == 403
    assert session_client.post(url, resolution, format="json").status_code == 403
    session_client.force_authenticate(user=create_user)
    resolved = session_client.post(url, resolution, format="json")
    expected = "" if choice == "saved" else "external two"
    assert resolved.status_code == 200 and resolved.data["content"] == expected
    assert read(project.id)["content"] == expected
    state = ProjectAgentMemory.objects.get(project=project)
    assert state.projection_state == "synced" and state.revisions.get(generation=2).source == "resolve_" + choice
    assert state.revisions.get(generation=1).content == ""
    if choice == "saved":
        history = request(project.id, {"action": "file_history", "kind": "memory"})
        assert any(item["revision"] == digest("external two") for item in history["entries"])
    else:
        assert state.revisions.get(generation=2).content == "external two"


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_pending_memory_prevents_new_analysis_before_any_model_call(workflow, create_user, native_bridge, monkeypatch):
    project, _, _, requirement, previous, _ = workflow
    read, _, _ = native_bridge
    monkeypatch.setattr("plane.bgtasks.tasks.native_memory_enabled", lambda _project_id: True)
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    from plane.app.services.requirements.agent_memory_state import bootstrap_memory

    bootstrap_memory(project.id, "", digest(""))
    with transaction.atomic():
        record_admin_edit_locked(project.id, create_user.id, digest(""), "not yet projected")
    with mock.patch("plane.bgtasks.tasks.requests.post") as post:
        run_requirement_analysis(str(run.id))
    run.refresh_from_db()
    assert run.status == "failed" and run.error_code == "memory_projection_pending"
    assert not run.proposals.exists() and not post.called and read(project.id)["content"] == ""


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_memory_changed_during_analysis_rejects_results(workflow, create_user, native_bridge, monkeypatch):
    project, _, module, requirement, previous, _ = workflow
    read, write, _ = native_bridge
    monkeypatch.setattr("plane.bgtasks.tasks.native_memory_enabled", lambda _project_id: True)
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    result = {
        "result": {
            "items": [
                {
                    "draft_key": "F1",
                    "title": "Show source",
                    "description": "Show source",
                    "module_id": str(module.id),
                    "source_refs": [{"locator": "line:1", "text": "Show the source."}],
                    "acceptance_criteria": ["Visible source"],
                    "dependency_keys": [],
                    "open_questions": [],
                }
            ],
            "open_questions": [],
        },
        "runtime": {
            "project_memory": {"sha256": digest(""), "size": 0},
            "native_files": {"before": {"memory": digest("")}, "after": {"memory": digest("")}},
        },
    }

    def changed_while_analyzing(*_args, **_kwargs):
        with transaction.atomic():
            record_admin_edit_locked(project.id, create_user.id, digest(""), "new version")
        memory = ProjectAgentMemory.objects.get(project=project)
        assert project_memory_revision(memory.id, read, write) == "synced"
        return json.dumps(result).encode()

    with mock.patch("plane.bgtasks.tasks.requests.post") as post:
        response = post.return_value.__enter__.return_value
        response.status_code = 200
        response.raw.read.side_effect = changed_while_analyzing
        run_requirement_analysis(str(run.id))
    run.refresh_from_db()
    assert run.status == "failed" and run.error_code == "memory_version_changed"
    assert not run.proposals.exists() and read(project.id)["content"] == "new version"


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_disabled_memory_is_not_read_by_analysis(workflow, create_user, native_bridge, monkeypatch):
    project, _, module, requirement, previous, _ = workflow
    monkeypatch.setattr("plane.bgtasks.tasks.native_memory_enabled", lambda _project_id: False)
    monkeypatch.setattr(
        "plane.bgtasks.tasks.read_native_memory", lambda _project_id: pytest.fail("disabled memory must not be read")
    )
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    result = {
        "result": {
            "items": [
                {
                    "draft_key": "F1",
                    "title": "Show source",
                    "description": "Show source",
                    "module_id": str(module.id),
                    "source_refs": [{"locator": "line:1", "text": "Show the source."}],
                    "acceptance_criteria": ["Visible source"],
                    "dependency_keys": [],
                    "open_questions": [],
                }
            ],
            "open_questions": [],
        },
        "runtime": {},
    }
    with mock.patch("plane.bgtasks.tasks.requests.post") as post:
        response = post.return_value.__enter__.return_value
        response.status_code = 200
        response.raw.read.return_value = json.dumps(result).encode()
        run_requirement_analysis(str(run.id))
        assert post.call_args.kwargs["json"]["expected_memory_enabled"] is False
    run.refresh_from_db()
    assert run.status == "completed" and run.proposals.count() == 1
    assert not ProjectAgentMemory.objects.filter(project=project).exists()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scenario", ["success", "no_access", "bad_result", "bad_hash", "revoked", "cancelled"])
def test_candidate_and_analysis_commit_together_only_after_validation(
    workflow, create_user, native_bridge, monkeypatch, scenario
):
    project, membership, module, requirement, previous, _ = workflow
    read, write, _ = native_bridge
    monkeypatch.setenv("PLANE_AGENT_MEMORY_WRITES_ENABLED", "1")
    monkeypatch.setattr("plane.bgtasks.tasks.native_memory_enabled", lambda _project_id: True)
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    candidate = "A stable confirmed project convention."
    result = {
        "result": {
            "items": [
                {
                    "draft_key": "F1",
                    "title": "Show source",
                    "description": "Show source",
                    "module_id": str(module.id),
                    "source_refs": [{"locator": "line:1", "text": "Show the source."}],
                    "acceptance_criteria": ["Visible source"],
                    "dependency_keys": [],
                    "open_questions": [],
                }
            ],
            "open_questions": [],
        },
        "runtime": {
            "project_memory": {"sha256": digest(""), "size": 0},
            "native_files": {"before": {"memory": digest("")}, "after": {"memory": digest("")}},
            "memory_candidate": {
                "content": candidate,
                "base_sha256": digest(""),
                "sha256": digest(candidate),
                "changed": True,
            },
        },
    }
    if scenario == "bad_result":
        result["result"]["items"] = []
    if scenario == "bad_hash":
        result["runtime"]["memory_candidate"]["sha256"] = "0" * 64

    def model_response(*_args, **_kwargs):
        if scenario != "no_access":
            response = APIClient().post(
                "/api/internal/requirements/memory-access/",
                {"project_id": str(project.id), "run_id": str(run.id), "actions": ["add"]},
                format="json",
                HTTP_AUTHORIZATION="Bearer " + os.environ["PLANE_HERMES_TOKEN"],
            )
            assert response.status_code == 204
        if scenario == "revoked":
            membership.is_active = False
            membership.save(update_fields=["is_active"])
        if scenario == "cancelled":
            RequirementRun.objects.filter(id=run.id).update(status="failed", error_code="analysis_timeout")
        return json.dumps(result).encode()

    with mock.patch("plane.bgtasks.tasks.requests.post") as post:
        with mock.patch("plane.bgtasks.tasks.retry_project_memory_projections.delay") as schedule:
            response = post.return_value.__enter__.return_value
            response.status_code = 200
            response.raw.read.side_effect = model_response
            run_requirement_analysis(str(run.id))
            assert post.call_args.kwargs["json"]["allow_memory_write"] is True
            assert schedule.called is (scenario == "success")
    run.refresh_from_db()
    state = ProjectAgentMemory.objects.get(project=project)
    if scenario == "success":
        assert run.status == "completed" and run.proposals.count() == 1
        assert state.content == candidate and state.projection_state == "pending"
        assert state.revisions.get(run=run).source == "agent"
        assert read(project.id)["content"] == ""
        assert project_memory_revision(state.id, read, write) == "synced"
        assert read(project.id)["content"] == candidate
        assert candidate not in json.dumps(run.runtime_info)
    else:
        assert run.status == "failed" and not run.proposals.exists()
        assert (
            state.content == "" and state.projection_state == "synced" and not state.revisions.filter(run=run).exists()
        )
        assert read(project.id)["content"] == ""
