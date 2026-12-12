# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Transactional memory-version primitives, not yet connected to live runs."""

import hashlib
import re

from django.db import transaction

from plane.db.models import (
    Project,
    ProjectAgentMemory,
    ProjectAgentMemoryRevision,
    ProjectMember,
    RequirementRun,
    User,
    WorkspaceMember,
)


MAX_BYTES = 100_000


class MemoryStateError(Exception):
    pass


def _content_hash(content):
    if not isinstance(content, str):
        raise MemoryStateError("invalid_memory_content")
    try:
        data = content.encode("utf-8")
    except UnicodeError as error:
        raise MemoryStateError("invalid_memory_content") from error
    if len(data) > MAX_BYTES:
        raise MemoryStateError("invalid_memory_content")
    return hashlib.sha256(data).hexdigest()


def _digest(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _validate_state(state):
    if (
        not _digest(state.sha256)
        or not _digest(state.projected_sha256)
        or state.projection_state not in {"synced", "pending", "conflict"}
        or _content_hash(state.content) != state.sha256
    ):
        raise MemoryStateError("memory_state_invalid")


def bootstrap_memory(project_id, content, observed_sha256):
    """Adopt a caller-verified native file once; never replace an existing state."""
    if _content_hash(content) != observed_sha256:
        raise MemoryStateError("memory_source_changed")
    with transaction.atomic():
        project = Project.objects.select_for_update(of=("self",), no_key=True).get(id=project_id)
        state = ProjectAgentMemory.objects.filter(project=project).first()
        if state:
            _validate_state(state)
            if projection_decision(state, observed_sha256) == "conflict":
                raise MemoryStateError("memory_source_changed")
            return state, False
        state = ProjectAgentMemory.objects.create(
            project=project,
            content=content,
            sha256=observed_sha256,
            projected_sha256=observed_sha256,
            projection_state="synced",
        )
        ProjectAgentMemoryRevision.objects.create(
            project=project,
            memory=state,
            generation=1,
            base_sha256=observed_sha256,
            sha256=observed_sha256,
            content=content,
            source="initial",
            projection_state="synced",
        )
        return state, True


def _lock_active_initiator(run):
    if not run.created_by_id:
        return False
    options = {"of": ("self",), "no_key": True}
    return (
        User.objects.select_for_update(**options).filter(id=run.created_by_id, is_active=True).exists()
        and WorkspaceMember.objects.select_for_update(**options)
        .filter(workspace_id=run.workspace_id, member_id=run.created_by_id, is_active=True)
        .exists()
        and ProjectMember.objects.select_for_update(**options)
        .filter(project_id=run.project_id, member_id=run.created_by_id, is_active=True, role__gte=15)
        .exists()
    )


def _record_revision_locked(state, content, digest, source, actor_id, run=None):
    generation = state.generation + 1
    revision = ProjectAgentMemoryRevision.objects.create(
        project=state.project,
        memory=state,
        generation=generation,
        base_sha256=state.sha256,
        sha256=digest,
        content=content,
        source=source,
        actor_id_snapshot=str(actor_id),
        run=run,
        projection_state="pending",
    )
    state.content, state.sha256, state.generation, state.projection_state = content, digest, generation, "pending"
    state.save(update_fields=["content", "sha256", "generation", "projection_state", "updated_at"])
    return revision


def record_agent_candidate_locked(run_id, base_sha256, content):
    """Record a candidate inside the caller's result-validation transaction.

    The caller must validate the model result before calling this function and
    finalize the run in the same outer transaction. A pending projection is a
    durable fact, not a claim that the native file was updated.
    """
    if not transaction.get_connection().in_atomic_block:
        raise MemoryStateError("transaction_required")
    if not _digest(base_sha256):
        raise MemoryStateError("invalid_memory_revision")
    digest = _content_hash(content)
    run = RequirementRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id)
    if not _lock_active_initiator(run):
        raise MemoryStateError("memory_permission_changed")
    previous = ProjectAgentMemoryRevision.objects.filter(run=run).first()
    if previous:
        if previous.base_sha256 != base_sha256 or previous.sha256 != digest or previous.content != content:
            raise MemoryStateError("memory_run_conflict")
        return previous
    if run.status != "running":
        raise MemoryStateError("memory_permission_changed")
    state = (
        ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True)
        .filter(project_id=run.project_id)
        .first()
    )
    if not state:
        raise MemoryStateError("memory_not_initialized")
    _validate_state(state)
    if state.projection_state != "synced" or state.projected_sha256 != state.sha256:
        raise MemoryStateError("memory_projection_pending")
    if state.sha256 != base_sha256:
        raise MemoryStateError("memory_version_changed")
    if digest == base_sha256:
        return None
    return _record_revision_locked(state, content, digest, "agent", run.created_by_id, run)


def _lock_project_admin(project_id, actor_id):
    project = Project.objects.get(id=project_id)
    options = {"of": ("self",), "no_key": True}
    allowed = (
        User.objects.select_for_update(**options).filter(id=actor_id, is_active=True).exists()
        and WorkspaceMember.objects.select_for_update(**options)
        .filter(workspace_id=project.workspace_id, member_id=actor_id, is_active=True)
        .exists()
        and ProjectMember.objects.select_for_update(**options)
        .filter(project_id=project.id, member_id=actor_id, is_active=True, role=20)
        .exists()
    )
    if not allowed:
        raise MemoryStateError("memory_permission_changed")
    return project


def record_admin_edit_locked(project_id, actor_id, base_sha256, content):
    """Record an administrator edit against the same authority as agent writes."""
    if not transaction.get_connection().in_atomic_block:
        raise MemoryStateError("transaction_required")
    if not _digest(base_sha256):
        raise MemoryStateError("invalid_memory_revision")
    digest = _content_hash(content)
    project = _lock_project_admin(project_id, actor_id)
    state = ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).filter(project=project).first()
    if not state:
        raise MemoryStateError("memory_not_initialized")
    _validate_state(state)
    latest = state.revisions.filter(generation=state.generation).first()
    if (
        latest
        and latest.source == "admin"
        and latest.actor_id_snapshot == str(actor_id)
        and latest.base_sha256 == base_sha256
        and latest.sha256 == digest
        and latest.content == content
        and state.sha256 == digest
    ):
        return latest
    if state.projection_state != "synced" or state.projected_sha256 != state.sha256:
        raise MemoryStateError("memory_projection_pending")
    if state.sha256 != base_sha256:
        raise MemoryStateError("memory_version_changed")
    if digest == base_sha256:
        return None
    return _record_revision_locked(state, content, digest, "admin", actor_id)


def projection_decision(state, observed_sha256):
    """Tell a projector whether to apply, acknowledge, or stop on conflict."""
    if not _digest(observed_sha256):
        raise MemoryStateError("invalid_memory_revision")
    _validate_state(state)
    if state.projection_state == "synced":
        return "synced" if observed_sha256 == state.sha256 == state.projected_sha256 else "conflict"
    if state.projection_state != "pending":
        return "conflict"
    if observed_sha256 == state.sha256:
        return "acknowledge"
    if observed_sha256 == state.projected_sha256:
        return "apply"
    return "conflict"


def acknowledge_projection(memory_id, generation, observed_sha256):
    """Acknowledge only a verified target; repeated acknowledgements are safe."""
    with transaction.atomic():
        state = ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).get(id=memory_id)
        _validate_state(state)
        if state.generation != generation or observed_sha256 != state.sha256:
            raise MemoryStateError("memory_version_changed")
        if state.projection_state == "synced" and state.projected_sha256 == observed_sha256:
            return False
        if state.projection_state != "pending":
            raise MemoryStateError("memory_projection_conflict")
        revision = state.revisions.get(generation=generation)
        if revision.sha256 != state.sha256 or _content_hash(revision.content) != revision.sha256:
            raise MemoryStateError("memory_state_invalid")
        state.projected_sha256, state.projection_state = observed_sha256, "synced"
        state.save(update_fields=["projected_sha256", "projection_state", "updated_at"])
        revision.projection_state = "synced"
        revision.save(update_fields=["projection_state", "updated_at"])
        return True


def mark_projection_conflict(memory_id, generation, observed_sha256):
    with transaction.atomic():
        state = ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).get(id=memory_id)
        if state.generation != generation:
            raise MemoryStateError("memory_version_changed")
        if projection_decision(state, observed_sha256) != "conflict":
            raise MemoryStateError("memory_projection_not_conflicted")
        if state.projection_state == "conflict":
            return False
        revision = state.revisions.get(generation=generation)
        state.projection_state = "conflict"
        state.save(update_fields=["projection_state", "updated_at"])
        revision.projection_state, revision.projection_error = "conflict", "native_file_changed"
        revision.observed_sha256 = observed_sha256
        revision.save(update_fields=["projection_state", "projection_error", "observed_sha256", "updated_at"])
        return True


def project_memory_revision(memory_id, read_native, write_native):
    """Project one committed version; a lost acknowledgement can be retried.

    The injected writer must use a compare-and-swap against the supplied native
    base revision and preserve native history. This primitive is not scheduled
    or exposed to live traffic until all memory writers share the same state.
    """
    with transaction.atomic():
        state = ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).get(id=memory_id)
        _validate_state(state)
        native = read_native(state.project_id)
        if not isinstance(native, dict) or _content_hash(native.get("content")) != native.get("revision"):
            raise MemoryStateError("invalid_native_memory")
        decision = projection_decision(state, native["revision"])
        if decision == "conflict":
            mark_projection_conflict(state.id, state.generation, native["revision"])
            return "conflict"
        if decision == "synced":
            return "synced"
        if decision == "apply":
            revision = state.revisions.get(generation=state.generation)
            if (
                revision.sha256 != state.sha256
                or revision.base_sha256 != state.projected_sha256
                or _content_hash(revision.content) != state.sha256
                or not revision.actor_id_snapshot
            ):
                raise MemoryStateError("memory_state_invalid")
            native = write_native(state.project_id, state.content, state.projected_sha256, revision.actor_id_snapshot)
            if (
                not isinstance(native, dict)
                or _content_hash(native.get("content")) != state.sha256
                or native.get("revision") != state.sha256
            ):
                raise MemoryStateError("invalid_native_memory")
        acknowledge_projection(state.id, state.generation, native["revision"])
        return "synced"


def prepare_project_memory(project_id, read_native, native=None):
    """Adopt or verify memory while serializing all first-use project writers.

    The caller must already hold its authorization locks and be in an atomic
    transaction. A conflict is returned, not raised, so its audit state can
    commit. Pending writes are never represented as a successful file read.
    """
    if not transaction.get_connection().in_atomic_block:
        raise MemoryStateError("transaction_required")
    Project.objects.select_for_update(of=("self",), no_key=True).get(id=project_id)
    state = (
        ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).filter(project_id=project_id).first()
    )
    if native is None:
        native = read_native(project_id)
    if not isinstance(native, dict) or _content_hash(native.get("content")) != native.get("revision"):
        raise MemoryStateError("invalid_native_memory")
    if not state:
        state, _ = bootstrap_memory(project_id, native["content"], native["revision"])
        return state, "synced"
    decision = projection_decision(state, native["revision"])
    if decision == "conflict":
        mark_projection_conflict(state.id, state.generation, native["revision"])
        return state, "conflict"
    if decision == "acknowledge":
        acknowledge_projection(state.id, state.generation, native["revision"])
        state.refresh_from_db()
        return state, "synced"
    return state, "pending" if decision == "apply" else "synced"


def inspect_memory_conflict_locked(project_id, read_native):
    """Return both versions to an already authorized project administrator."""
    if not transaction.get_connection().in_atomic_block:
        raise MemoryStateError("transaction_required")
    Project.objects.select_for_update(of=("self",), no_key=True).get(id=project_id)
    state = (
        ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).filter(project_id=project_id).first()
    )
    if not state or state.projection_state != "conflict":
        raise MemoryStateError("memory_conflict_not_found")
    _validate_state(state)
    native = read_native(project_id)
    if not isinstance(native, dict) or _content_hash(native.get("content")) != native.get("revision"):
        raise MemoryStateError("invalid_native_memory")
    return {"saved": {"content": state.content, "revision": state.sha256}, "native": native}


def resolve_memory_conflict_locked(project_id, actor_id, saved_sha256, native_sha256, choice, read_native):
    """Resolve explicitly against the two versions the administrator reviewed."""
    if not transaction.get_connection().in_atomic_block:
        raise MemoryStateError("transaction_required")
    if not _digest(saved_sha256) or not _digest(native_sha256) or choice not in {"saved", "native"}:
        raise MemoryStateError("invalid_memory_resolution")
    project = _lock_project_admin(project_id, actor_id)
    Project.objects.select_for_update(of=("self",), no_key=True).get(id=project.id)
    state = ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).filter(project=project).first()
    if not state or state.projection_state != "conflict":
        raise MemoryStateError("memory_conflict_not_found")
    _validate_state(state)
    native = read_native(project.id)
    if not isinstance(native, dict) or _content_hash(native.get("content")) != native.get("revision"):
        raise MemoryStateError("invalid_native_memory")
    if state.sha256 != saved_sha256 or native["revision"] != native_sha256:
        raise MemoryStateError("memory_version_changed")
    generation = state.generation + 1
    content = native["content"] if choice == "native" else state.content
    digest = native_sha256 if choice == "native" else state.sha256
    projection_state = "synced" if choice == "native" or digest == native_sha256 else "pending"
    revision = ProjectAgentMemoryRevision.objects.create(
        project=project,
        memory=state,
        generation=generation,
        base_sha256=state.sha256 if choice == "native" else native_sha256,
        sha256=digest,
        content=content,
        source="resolve_" + choice,
        actor_id_snapshot=str(actor_id),
        projection_state=projection_state,
    )
    state.content, state.sha256, state.generation = content, digest, generation
    state.projected_sha256, state.projection_state = native_sha256, projection_state
    state.save(update_fields=["content", "sha256", "generation", "projected_sha256", "projection_state", "updated_at"])
    return state, revision
