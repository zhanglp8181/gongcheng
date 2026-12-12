# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Isolated execution contract exercise. This module is not exposed by the API.

It never starts a process, accesses a repository, or invokes a real tool. The
public capability endpoint keeps all adapters unavailable until a separately
configured and authorized executor exists.
"""

import hashlib
import hmac
import json
import re
import secrets
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from plane.db.models import (
    ExecutionAttempt,
    ExecutionEvent,
    ExecutionRun,
    Issue,
    IssueAssignee,
    Project,
    ProjectMember,
    RequirementProposal,
    RequirementRecord,
    User,
    WorkspaceMember,
)


class SimulationError(Exception):
    pass


def _authorized(project_id, issue_id, actor_id):
    project = Project.objects.select_for_update(of=("self",), no_key=True).filter(id=project_id).first()
    if not project:
        raise SimulationError("not_found")
    lock = {"of": ("self",), "no_key": True, "nowait": True}
    user = User.objects.select_for_update(**lock).filter(id=actor_id, is_active=True).first()
    workspace_member = (
        WorkspaceMember.objects.select_for_update(**lock)
        .filter(workspace_id=project.workspace_id, member_id=actor_id, is_active=True)
        .first()
    )
    project_member = (
        ProjectMember.objects.select_for_update(**lock)
        .filter(project_id=project_id, member_id=actor_id, is_active=True, role__gte=15)
        .first()
    )
    issue = Issue.objects.select_for_update(**lock).filter(id=issue_id, project_id=project_id).first()
    assignee = IssueAssignee.objects.select_for_update(**lock).filter(issue=issue, assignee_id=actor_id).first()
    if not user or not workspace_member or not project_member or not issue or not assignee:
        raise SimulationError("permission_denied")
    return project, issue, user


def _append_event(run, attempt, key, kind, details):
    existing = ExecutionEvent.objects.filter(run=run, deduplication_key=key).first()
    if existing:
        if (
            existing.kind != kind
            or existing.attempt_id != (attempt.id if attempt else None)
            or existing.details != details
        ):
            raise SimulationError("event_key_conflict")
        return existing, False
    run.last_event_sequence += 1
    run.save(update_fields=["last_event_sequence", "updated_at"])
    event = ExecutionEvent.objects.create(
        project=run.project,
        run=run,
        attempt=attempt,
        sequence=run.last_event_sequence,
        deduplication_key=key,
        kind=kind,
        details=details,
    )
    return event, True


def create_simulation(project_id, issue_id, actor_id, kind, configuration_version, idempotency_key):
    if (
        kind not in {"development", "testing"}
        or not isinstance(configuration_version, str)
        or not configuration_version.strip()
        or len(configuration_version) > 100
        or not isinstance(idempotency_key, str)
        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,100}", idempotency_key)
    ):
        raise SimulationError("invalid_request")
    request = {
        "issue_id": str(issue_id),
        "kind": kind,
        "adapter": "simulation",
        "configuration_version": configuration_version,
    }
    digest = hashlib.sha256(json.dumps(request, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with transaction.atomic():
        project, issue, actor = _authorized(project_id, issue_id, actor_id)
        previous = ExecutionRun.objects.filter(
            project=project, requester_id_snapshot=str(actor.id), kind=kind, idempotency_key=idempotency_key
        ).first()
        if previous:
            if previous.request_digest != digest:
                raise SimulationError("idempotency_conflict")
            return previous, False
        proposal = (
            RequirementProposal.objects.filter(issue=issue, project=project, run__confirmed_at__isnull=False)
            .select_related("run__version")
            .first()
        )
        if kind == "testing":
            test_record = RequirementRecord.objects.filter(issue=issue, project=project, kind="test_task").first()
            if not test_record:
                raise SimulationError("unsupported_issue")
            development_issue = (
                test_record.details.get("development_issue_id") if isinstance(test_record.details, dict) else None
            )
            try:
                development_issue = uuid.UUID(str(development_issue))
            except (ValueError, TypeError, AttributeError):
                raise SimulationError("unsupported_issue") from None
            proposal = (
                RequirementProposal.objects.filter(
                    issue_id=development_issue,
                    project=project,
                    run__requirement_id=test_record.requirement_id,
                    run__confirmed_at__isnull=False,
                )
                .select_related("run__version")
                .first()
            )
        if not proposal:
            raise SimulationError("unsupported_issue")
        snapshot = {
            **request,
            "project_id": str(project.id),
            "requester_id": str(actor.id),
            "requirement_id": str(proposal.run.requirement_id),
            "document_version_id": str(proposal.run.version_id),
            "document_sha256": proposal.run.version.sha256,
            "proposal_id": str(proposal.id),
            "proposal_revision": proposal.revision,
            "module_id": str(proposal.module_id) if proposal.module_id else None,
            "environment": "isolated-simulation",
            "repository": {"kind": "virtual", "revision": "0" * 40},
            "limits": {"timeout_seconds": 30, "max_output_bytes": 65536},
        }
        run = ExecutionRun.objects.create(
            project=project,
            issue=issue,
            requested_by=actor,
            requester_id_snapshot=str(actor.id),
            kind=kind,
            adapter="simulation",
            configuration_version=configuration_version,
            idempotency_key=idempotency_key,
            request_digest=digest,
            snapshot=snapshot,
        )
        _append_event(run, None, "created", "queued", {"simulation": True})
        return run, True


def _token_hash(token):
    if not isinstance(token, str) or not 16 <= len(token) <= 200:
        raise SimulationError("invalid_lease")
    return hashlib.sha256(token.encode()).hexdigest()


def _authorize_initiator(run_id):
    current = ExecutionRun.objects.filter(id=run_id, adapter="simulation").first()
    if not current:
        raise SimulationError("not_found")
    try:
        _authorized(current.project_id, current.issue_id, current.requester_id_snapshot)
        return True
    except SimulationError as error:
        if str(error) != "permission_denied":
            raise
        return False


def claim_simulation(run_id):
    with transaction.atomic():
        authorized = _authorize_initiator(run_id)
        run = ExecutionRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id, adapter="simulation")
        if run.status != "queued":
            raise SimulationError("not_queued")
        if not authorized:
            run.status, run.finished_at, run.revision = "cancelled", timezone.now(), run.revision + 1
            run.save(update_fields=["status", "finished_at", "revision", "updated_at"])
            _append_event(
                run, None, "permission-revoked", "cancelled", {"reason": "permission_revoked", "never_started": True}
            )
        else:
            now = timezone.now()
            token = secrets.token_urlsafe(32)
            attempt = ExecutionAttempt.objects.create(
                project=run.project,
                run=run,
                ordinal=1,
                status="preparing",
                lease_token_hash=_token_hash(token),
                heartbeat_at=now,
                lease_expires_at=now + timedelta(seconds=30),
            )
            run.status = "preparing"
            run.revision += 1
            run.save(update_fields=["status", "revision", "updated_at"])
            _append_event(run, attempt, "attempt-1-preparing", "preparing", {"simulation": True})
    if not authorized:
        raise SimulationError("permission_denied")
    return attempt, token


def _attempt_for_update(run, attempt_id, token):
    attempt = (
        ExecutionAttempt.objects.select_for_update(of=("self",), no_key=True).filter(id=attempt_id, run=run).first()
    )
    if not attempt or not hmac.compare_digest(attempt.lease_token_hash, _token_hash(token)):
        raise SimulationError("invalid_lease")
    return attempt


def start_simulation(run_id, attempt_id, token):
    with transaction.atomic():
        authorized = _authorize_initiator(run_id)
        run = ExecutionRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id, adapter="simulation")
        attempt = _attempt_for_update(run, attempt_id, token)
        if run.status != "preparing" or attempt.status != "preparing" or attempt.lease_expires_at <= timezone.now():
            raise SimulationError("invalid_transition")
        if not authorized:
            now = timezone.now()
            attempt.status, attempt.finished_at = "cancelled", now
            attempt.save(update_fields=["status", "finished_at", "updated_at"])
            run.status, run.finished_at, run.revision = "cancelled", now, run.revision + 1
            run.save(update_fields=["status", "finished_at", "revision", "updated_at"])
            _append_event(
                run, attempt, "permission-revoked", "cancelled", {"reason": "permission_revoked", "never_started": True}
            )
        else:
            attempt.status = "running"
            attempt.save(update_fields=["status", "updated_at"])
            run.status, run.revision = "running", run.revision + 1
            run.save(update_fields=["status", "revision", "updated_at"])
            _append_event(run, attempt, "attempt-1-started", "running", {"simulation": True})
    if not authorized:
        raise SimulationError("permission_denied")
    return run.status


def heartbeat_simulation(run_id, attempt_id, token):
    with transaction.atomic():
        authorized = _authorize_initiator(run_id)
        run = ExecutionRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id, adapter="simulation")
        attempt = _attempt_for_update(run, attempt_id, token)
        now = timezone.now()
        if run.status not in {"preparing", "running", "cancel_requested"} or attempt.lease_expires_at <= now:
            raise SimulationError("lease_expired")
        if not authorized:
            if run.status != "cancel_requested":
                run.status, run.revision = "cancel_requested", run.revision + 1
                run.save(update_fields=["status", "revision", "updated_at"])
                _append_event(run, attempt, "permission-revoked", "cancel_requested", {"reason": "permission_revoked"})
            return "permission_revoked"
        attempt.heartbeat_at, attempt.lease_expires_at = now, now + timedelta(seconds=30)
        attempt.save(update_fields=["heartbeat_at", "lease_expires_at", "updated_at"])
        return run.status


def request_simulation_cancel(run_id, actor_id, request_key):
    if not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,90}", request_key):
        raise SimulationError("invalid_request")
    with transaction.atomic():
        current = ExecutionRun.objects.filter(id=run_id, adapter="simulation").first()
        if not current:
            raise SimulationError("not_found")
        _authorized(current.project_id, current.issue_id, actor_id)
        run = ExecutionRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id, adapter="simulation")
        key = "cancel:" + request_key
        existing = ExecutionEvent.objects.filter(run=run, deduplication_key=key).first()
        if existing:
            if existing.kind != "cancel_requested" or existing.details != {"actor_id": str(actor_id)}:
                raise SimulationError("event_key_conflict")
            return run.status
        if run.status not in {"queued", "preparing", "running", "cancel_requested"}:
            raise SimulationError("cannot_cancel")
        was_queued = run.status == "queued"
        if run.status != "cancel_requested":
            run.status = "cancel_requested"
            run.revision += 1
            run.save(update_fields=["status", "revision", "updated_at"])
        _append_event(run, None, key, "cancel_requested", {"actor_id": str(actor_id)})
        if was_queued:
            run.status, run.finished_at, run.revision = "cancelled", timezone.now(), run.revision + 1
            run.save(update_fields=["status", "finished_at", "revision", "updated_at"])
            _append_event(run, None, "queue-cancelled", "cancelled", {"simulation": True, "never_started": True})
        return run.status


def finish_simulation(run_id, attempt_id, token, outcome, event_key):
    if (
        outcome not in {"completed", "failed", "cancelled", "timed_out"}
        or not isinstance(event_key, str)
        or not re.fullmatch(r"[A-Za-z0-9._:-]{1,90}", event_key)
    ):
        raise SimulationError("invalid_request")
    with transaction.atomic():
        run = ExecutionRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id, adapter="simulation")
        attempt = _attempt_for_update(run, attempt_id, token)
        key = "finish:" + event_key
        details = {"outcome": outcome, "simulation": True}
        previous = ExecutionEvent.objects.filter(run=run, deduplication_key=key).first()
        if previous:
            if previous.attempt_id != attempt.id or previous.details != details:
                raise SimulationError("event_key_conflict")
            return run.status
        if run.status not in {"preparing", "running", "cancel_requested"} or attempt.lease_expires_at <= timezone.now():
            raise SimulationError("invalid_transition")
        if outcome == "cancelled" and run.status != "cancel_requested":
            raise SimulationError("cancel_not_requested")
        if outcome == "completed" and attempt.status != "running":
            raise SimulationError("invalid_transition")
        now = timezone.now()
        attempt.status, attempt.finished_at = outcome, now
        attempt.save(update_fields=["status", "finished_at", "updated_at"])
        run.status, run.finished_at, run.revision = outcome, now, run.revision + 1
        run.save(update_fields=["status", "finished_at", "revision", "updated_at"])
        _append_event(run, attempt, key, outcome, details)
        return run.status


def mark_simulation_lost(run_id):
    with transaction.atomic():
        run = ExecutionRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id, adapter="simulation")
        attempt = (
            run.attempts.select_for_update(of=("self",), no_key=True)
            .filter(status__in=["preparing", "running"])
            .first()
        )
        if (
            run.status not in {"preparing", "running", "cancel_requested"}
            or not attempt
            or attempt.lease_expires_at > timezone.now()
        ):
            return False
        attempt.status = "lost"
        attempt.save(update_fields=["status", "updated_at"])
        run.status, run.revision = "lost", run.revision + 1
        run.save(update_fields=["status", "revision", "updated_at"])
        _append_event(run, attempt, "attempt-1-lost", "lost", {"simulation": True})
        return True
