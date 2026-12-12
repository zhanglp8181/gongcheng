# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from django.db import close_old_connections, transaction

from plane.app.services.requirements.agent_memory_state import (
    MemoryStateError,
    acknowledge_projection,
    bootstrap_memory,
    mark_projection_conflict,
    project_memory_revision,
    projection_decision,
    record_admin_edit_locked,
    record_agent_candidate_locked,
)
from plane.db.models import ProjectAgentMemory, ProjectAgentMemoryRevision, ProjectMember, User, WorkspaceMember
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow
from plane.tests.unit.services.test_requirement_native_settings import native_service as _shared_native_service

_memory_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)
_native_service = pytest.fixture(name="native_service")(_shared_native_service.__wrapped__)


def digest(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


@pytest.fixture
def running(workflow):
    run = workflow[4]
    run.status = "running"
    run.save(update_fields=["status"], disable_auto_set_user=True)
    return run


@pytest.mark.contract
@pytest.mark.django_db
def test_bootstrap_preserves_original_and_rejects_external_drift(workflow):
    project = workflow[0]
    with pytest.raises(MemoryStateError, match="memory_source_changed"):
        bootstrap_memory(project.id, "original", "0" * 64)
    state, created = bootstrap_memory(project.id, "original", digest("original"))
    assert created and state.content == "original" and state.revisions.count() == 1
    same, created = bootstrap_memory(project.id, "original", digest("original"))
    assert not created and same.id == state.id
    with pytest.raises(MemoryStateError, match="memory_source_changed"):
        bootstrap_memory(project.id, "outside edit", digest("outside edit"))
    state.refresh_from_db()
    assert state.content == "original" and state.revisions.count() == 1


@pytest.mark.contract
@pytest.mark.django_db
def test_candidate_rolls_back_with_analysis_and_projection_ack_is_idempotent(workflow, running):
    state, _ = bootstrap_memory(workflow[0].id, "original", digest("original"))
    with pytest.raises(RuntimeError, match="analysis failed"):
        with transaction.atomic():
            record_agent_candidate_locked(running.id, digest("original"), "candidate")
            raise RuntimeError("analysis failed")
    state.refresh_from_db()
    assert state.content == "original" and state.projection_state == "synced" and state.revisions.count() == 1
    with transaction.atomic():
        revision = record_agent_candidate_locked(running.id, digest("original"), "candidate")
        running.status = "completed"
        running.save(update_fields=["status"], disable_auto_set_user=True)
    state.refresh_from_db()
    assert state.content == "candidate" and state.projection_state == "pending"
    assert projection_decision(state, digest("original")) == "apply"
    assert projection_decision(state, digest("candidate")) == "acknowledge"
    assert acknowledge_projection(state.id, revision.generation, digest("candidate")) is True
    assert acknowledge_projection(state.id, revision.generation, digest("candidate")) is False
    state.refresh_from_db()
    assert projection_decision(state, digest("candidate")) == "synced"
    with transaction.atomic():
        assert record_agent_candidate_locked(running.id, digest("original"), "candidate").id == revision.id
        with pytest.raises(MemoryStateError, match="memory_run_conflict"):
            record_agent_candidate_locked(running.id, digest("original"), "different")
    assert ProjectAgentMemoryRevision.objects.filter(run=running).count() == 1


@pytest.mark.contract
@pytest.mark.django_db
def test_changed_file_or_membership_prevents_silent_memory_commit(workflow, running):
    project, membership = workflow[:2]
    state, _ = bootstrap_memory(project.id, "original", digest("original"))
    membership.is_active = False
    membership.save(update_fields=["is_active"])
    with transaction.atomic(), pytest.raises(MemoryStateError, match="memory_permission_changed"):
        record_agent_candidate_locked(running.id, digest("original"), "candidate")
    state.refresh_from_db()
    assert state.content == "original" and state.revisions.count() == 1
    membership.is_active = True
    membership.save(update_fields=["is_active"])
    with transaction.atomic():
        revision = record_agent_candidate_locked(running.id, digest("original"), "candidate")
    state.refresh_from_db()
    outside = digest("outside edit")
    assert projection_decision(state, outside) == "conflict"
    assert mark_projection_conflict(state.id, revision.generation, outside) is True
    assert mark_projection_conflict(state.id, revision.generation, outside) is False
    with pytest.raises(MemoryStateError, match="memory_projection_conflict"):
        acknowledge_projection(state.id, revision.generation, digest("candidate"))
    revision.refresh_from_db()
    assert revision.observed_sha256 == outside and revision.projection_error == "native_file_changed"


@pytest.mark.contract
@pytest.mark.django_db
def test_administrator_and_agent_share_one_memory_version(workspace, workflow, running, create_user):
    project = workflow[0]
    state, _ = bootstrap_memory(project.id, "original", digest("original"))
    member = User.objects.create(email="memory-member@example.test", username="memory-member")
    WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
    ProjectMember.objects.create(project=project, member=member, role=15)
    with transaction.atomic(), pytest.raises(MemoryStateError, match="memory_permission_changed"):
        record_admin_edit_locked(project.id, member.id, digest("original"), "unauthorized")
    with transaction.atomic():
        edit = record_admin_edit_locked(project.id, create_user.id, digest("original"), "admin edit")
        assert record_admin_edit_locked(project.id, create_user.id, digest("original"), "admin edit").id == edit.id
        with pytest.raises(MemoryStateError, match="memory_projection_pending"):
            record_agent_candidate_locked(running.id, digest("original"), "agent edit")
    assert edit.source == "admin" and edit.actor_id_snapshot == str(create_user.id)
    assert acknowledge_projection(state.id, edit.generation, digest("admin edit"))
    with transaction.atomic(), pytest.raises(MemoryStateError, match="memory_version_changed"):
        record_agent_candidate_locked(running.id, digest("original"), "agent edit")
    with transaction.atomic():
        agent = record_agent_candidate_locked(running.id, digest("admin edit"), "agent edit")
    state.refresh_from_db()
    assert agent.generation == edit.generation + 1
    assert state.content == "agent edit" and state.projection_state == "pending"


@pytest.mark.contract
@pytest.mark.django_db
def test_projection_recovers_after_file_write_acknowledgement_is_lost(workflow, running):
    state, _ = bootstrap_memory(workflow[0].id, "original", digest("original"))
    with transaction.atomic():
        revision = record_agent_candidate_locked(running.id, digest("original"), "candidate")
    native = {"content": "original", "revision": digest("original")}
    writes = []

    def read_native(project_id):
        assert project_id == state.project_id
        return native.copy()

    def write_then_disconnect(project_id, content, base_revision, actor_id):
        assert project_id == state.project_id and base_revision == digest("original")
        assert actor_id == str(running.created_by_id)
        writes.append(content)
        native.update(content=content, revision=digest(content))
        raise TimeoutError("acknowledgement lost")

    with pytest.raises(TimeoutError):
        project_memory_revision(state.id, read_native, write_then_disconnect)
    state.refresh_from_db()
    assert state.projection_state == "pending" and native["content"] == "candidate"
    assert project_memory_revision(state.id, read_native, write_then_disconnect) == "synced"
    assert project_memory_revision(state.id, read_native, write_then_disconnect) == "synced"
    state.refresh_from_db()
    revision.refresh_from_db()
    assert state.projected_sha256 == digest("candidate") and revision.projection_state == "synced"
    assert writes == ["candidate"]


@pytest.mark.contract
@pytest.mark.django_db
def test_projection_does_not_overwrite_unexpected_native_changes(workflow, running):
    state, _ = bootstrap_memory(workflow[0].id, "original", digest("original"))
    with transaction.atomic():
        revision = record_agent_candidate_locked(running.id, digest("original"), "candidate")
    native = {"content": "outside edit", "revision": digest("outside edit")}
    writes = []
    result = project_memory_revision(state.id, lambda _project: native, lambda *args: writes.append(args))
    state.refresh_from_db()
    revision.refresh_from_db()
    assert result == "conflict" and state.projection_state == "conflict" and not writes
    assert revision.observed_sha256 == digest("outside edit") and native["content"] == "outside edit"


@pytest.mark.contract
@pytest.mark.django_db
def test_projection_recovers_against_real_native_file_history(workflow, running, native_service, tmp_path, monkeypatch):
    monkeypatch.setattr(native_service, "ROOT", tmp_path)
    project_id, actor_id = workflow[0].id, str(running.created_by_id)

    def read_native(target):
        with native_service.project_home(str(target)) as home:
            return native_service.handle_settings(home, {"action": "read_file", "kind": "memory"})

    def write_native(target, content, base_revision, actor):
        with native_service.project_home(str(target)) as home:
            return native_service.handle_settings(
                home,
                {
                    "action": "write_file",
                    "kind": "memory",
                    "content": content,
                    "revision": base_revision,
                    "actor_id": actor,
                },
            )

    write_native(project_id, "original", digest(""), actor_id)
    state, _ = bootstrap_memory(project_id, "original", digest("original"))
    with transaction.atomic():
        revision = record_agent_candidate_locked(running.id, digest("original"), "candidate")
    writes = []

    def write_then_disconnect(*args):
        writes.append(args)
        write_native(*args)
        raise TimeoutError("connection lost after native write")

    with pytest.raises(TimeoutError):
        project_memory_revision(state.id, read_native, write_then_disconnect)
    assert read_native(project_id)["content"] == "candidate"
    state.refresh_from_db()
    assert state.projection_state == "pending"
    assert project_memory_revision(state.id, read_native, write_then_disconnect) == "synced"
    state.refresh_from_db()
    revision.refresh_from_db()
    assert state.projection_state == revision.projection_state == "synced" and len(writes) == 1
    with native_service.project_home(str(project_id)) as home:
        history = native_service.handle_settings(home, {"action": "file_history", "kind": "memory"})
    matching = [entry for entry in history["entries"] if entry["revision"] == digest("candidate")]
    assert len(matching) == 1 and matching[0]["actor_id"] == actor_id


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_revocation_and_memory_commit_are_serialized(workflow, running):
    project, membership = workflow[:2]
    state, _ = bootstrap_memory(project.id, "original", digest("original"))
    locked, attempt, release = Event(), Event(), Event()

    def revoke():
        close_old_connections()
        with transaction.atomic():
            member = ProjectMember.objects.select_for_update().get(id=membership.id)
            locked.set()
            assert release.wait(8)
            member.is_active = False
            member.save(update_fields=["is_active"])

    def commit():
        close_old_connections()
        assert locked.wait(8)
        attempt.set()
        with transaction.atomic(), pytest.raises(MemoryStateError, match="memory_permission_changed"):
            record_agent_candidate_locked(running.id, digest("original"), "candidate")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(revoke), pool.submit(commit)
        assert attempt.wait(8)
        release.set()
        first.result(timeout=10)
        second.result(timeout=10)
    state.refresh_from_db()
    assert state.content == "original" and state.projection_state == "synced"
    assert state.revisions.count() == 1 and ProjectAgentMemory.objects.filter(id=state.id).exists()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_authorized_commit_before_revocation_remains_auditable(workflow, running):
    project, membership = workflow[:2]
    state, _ = bootstrap_memory(project.id, "original", digest("original"))
    committed, revoking, release, revoked = Event(), Event(), Event(), Event()

    def commit():
        close_old_connections()
        with transaction.atomic():
            revision = record_agent_candidate_locked(running.id, digest("original"), "candidate")
            committed.set()
            assert release.wait(8)
            return revision.id

    def revoke():
        close_old_connections()
        assert committed.wait(8)
        revoking.set()
        ProjectMember.objects.filter(id=membership.id).update(is_active=False)
        revoked.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(commit), pool.submit(revoke)
        assert revoking.wait(8)
        assert not revoked.wait(0.2)
        release.set()
        revision_id = first.result(timeout=10)
        second.result(timeout=10)
    state.refresh_from_db()
    assert state.content == "candidate" and state.projection_state == "pending"
    assert state.revisions.filter(id=revision_id, actor_id_snapshot=str(running.created_by_id)).exists()
    assert not ProjectMember.objects.get(id=membership.id).is_active


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_duplicate_candidate_submissions_create_one_revision(workflow, running):
    state, _ = bootstrap_memory(workflow[0].id, "original", digest("original"))
    barrier = Barrier(2)

    def submit():
        close_old_connections()
        barrier.wait(timeout=8)
        with transaction.atomic():
            return record_agent_candidate_locked(running.id, digest("original"), "candidate").id

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: submit(), range(2)))
    assert first == second
    assert state.revisions.count() == 2 and ProjectAgentMemoryRevision.objects.filter(run=running).count() == 1
