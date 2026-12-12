# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import mock

import pytest
from django.db import close_old_connections
from django.utils import timezone

from plane.app.services.execution_simulation import (
    SimulationError,
    claim_simulation,
    create_simulation,
    finish_simulation,
    heartbeat_simulation,
    mark_simulation_lost,
    request_simulation_cancel,
    start_simulation,
)
from plane.db.models import ExecutionAttempt, ExecutionEvent, ExecutionRun, Issue, ProjectMember, User, WorkspaceMember
from plane.tests.contract.app.test_requirement_workflow import confirm_data, confirm_url
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow

_simulation_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)


@pytest.fixture(autouse=True)
def _configure_origin(settings):
    settings.WEB_URL = "http://testserver"
    settings.APP_BASE_URL = "http://testserver"


@pytest.fixture
def assigned_issue(session_client, workspace, workflow):
    with mock.patch("plane.app.views.requirement._issue_events"):
        assert (
            session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code
            == 200
        )
    proposal = workflow[-1]
    proposal.refresh_from_db()
    return Issue.objects.get(id=proposal.issue_id)


def create(workflow, issue, user, key="request-1", version="config-1"):
    return create_simulation(workflow[0].id, issue.id, user.id, "development", version, key)


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_simulation_concurrent_idempotency_and_conflict(workflow, assigned_issue, create_user):
    def submit():
        close_old_connections()
        run, created = create(workflow, assigned_issue, create_user)
        return run.id, created

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert results[0][0] == results[1][0]
    assert sorted(created for _, created in results) == [False, True]
    assert ExecutionRun.objects.count() == 1 and ExecutionEvent.objects.count() == 1
    with pytest.raises(SimulationError, match="idempotency_conflict"):
        create(workflow, assigned_issue, create_user, version="other-config")
    run = ExecutionRun.objects.get(id=results[0][0])
    assert run.snapshot["environment"] == "isolated-simulation"
    assert run.snapshot["repository"] == {"kind": "virtual", "revision": "0" * 40}
    assert run.snapshot["document_sha256"] == workflow[4].version.sha256


@pytest.mark.contract
@pytest.mark.django_db
def test_simulation_cancel_waits_for_ack_and_deduplicates_events(workflow, assigned_issue, create_user):
    run, _ = create(workflow, assigned_issue, create_user)
    attempt, token = claim_simulation(run.id)
    assert ExecutionRun.objects.get(id=run.id).status == "preparing"
    assert start_simulation(run.id, attempt.id, token) == "running"
    with pytest.raises(SimulationError, match="invalid_lease"):
        heartbeat_simulation(run.id, attempt.id, "not-the-valid-lease-token")
    assert heartbeat_simulation(run.id, attempt.id, token) == "running"
    assert request_simulation_cancel(run.id, create_user.id, "cancel-1") == "cancel_requested"
    assert request_simulation_cancel(run.id, create_user.id, "cancel-1") == "cancel_requested"
    assert finish_simulation(run.id, attempt.id, token, "cancelled", "callback-1") == "cancelled"
    assert finish_simulation(run.id, attempt.id, token, "cancelled", "callback-1") == "cancelled"
    with pytest.raises(SimulationError, match="event_key_conflict"):
        finish_simulation(run.id, attempt.id, token, "completed", "callback-1")
    events = list(ExecutionEvent.objects.filter(run=run).values_list("sequence", "kind"))
    assert events == [(1, "queued"), (2, "preparing"), (3, "running"), (4, "cancel_requested"), (5, "cancelled")]
    assert assigned_issue.state.group == "backlog"


@pytest.mark.contract
@pytest.mark.django_db
def test_simulation_queued_cancel_and_real_finish_after_cancel_request(workflow, assigned_issue, create_user):
    queued, _ = create(workflow, assigned_issue, create_user, key="queued")
    assert request_simulation_cancel(queued.id, create_user.id, "cancel") == "cancelled"
    assert not ExecutionAttempt.objects.filter(run=queued).exists()
    with pytest.raises(SimulationError, match="not_queued"):
        claim_simulation(queued.id)
    running, _ = create(workflow, assigned_issue, create_user, key="running")
    attempt, token = claim_simulation(running.id)
    start_simulation(running.id, attempt.id, token)
    assert request_simulation_cancel(running.id, create_user.id, "cancel") == "cancel_requested"
    assert finish_simulation(running.id, attempt.id, token, "completed", "actual-finish") == "completed"
    with pytest.raises(SimulationError, match="invalid_transition"):
        finish_simulation(running.id, attempt.id, token, "cancelled", "late-ack")
    assert assigned_issue.state.group == "backlog"


@pytest.mark.contract
@pytest.mark.django_db
def test_simulation_expired_lease_becomes_lost_without_automatic_retry(workflow, assigned_issue, create_user):
    run, _ = create(workflow, assigned_issue, create_user)
    attempt, token = claim_simulation(run.id)
    start_simulation(run.id, attempt.id, token)
    ExecutionAttempt.objects.filter(id=attempt.id).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    with pytest.raises(SimulationError, match="lease_expired"):
        heartbeat_simulation(run.id, attempt.id, token)
    assert mark_simulation_lost(run.id) is True
    assert mark_simulation_lost(run.id) is False
    run.refresh_from_db()
    assert run.status == "lost" and run.attempts.count() == 1
    with pytest.raises(SimulationError, match="not_queued"):
        claim_simulation(run.id)


@pytest.mark.contract
@pytest.mark.django_db
def test_simulation_confirmed_timeout_is_distinct_from_lost(workflow, assigned_issue, create_user):
    run, _ = create(workflow, assigned_issue, create_user)
    attempt, token = claim_simulation(run.id)
    start_simulation(run.id, attempt.id, token)
    assert finish_simulation(run.id, attempt.id, token, "timed_out", "timeout-ack") == "timed_out"
    run.refresh_from_db()
    assert run.status == "timed_out" and run.finished_at is not None
    assert mark_simulation_lost(run.id) is False


@pytest.mark.contract
@pytest.mark.django_db
def test_testing_simulation_keeps_human_test_result_separate(
    session_client, workspace, workflow, assigned_issue, create_user
):
    project, _, _, requirement, _, _ = workflow
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    with mock.patch("plane.app.views.requirement._issue_events"):
        handoff = session_client.post(
            base + "records/",
            {"kind": "development", "issue_id": str(assigned_issue.id), "details": {"status": "ready"}},
            format="json",
        )
        assert handoff.status_code == 201, handoff.data
        task = session_client.post(
            base + "testing-task/",
            {"tester_id": str(create_user.id), "development_issue_id": str(assigned_issue.id)},
            format="json",
        )
        assert task.status_code == 201, task.data
    test_issue = Issue.objects.get(id=task.data["issue_id"])
    run, created = create_simulation(project.id, test_issue.id, create_user.id, "testing", "config-1", "test-run")
    assert created and run.snapshot["proposal_id"] == str(workflow[-1].id)
    attempt, token = claim_simulation(run.id)
    start_simulation(run.id, attempt.id, token)
    assert finish_simulation(run.id, attempt.id, token, "completed", "finished") == "completed"
    assert not requirement.records.filter(kind="test_result").exists()
    assert test_issue.state.group == "backlog"


@pytest.mark.contract
@pytest.mark.django_db
def test_simulation_requires_active_assignee_and_respects_revocation(workspace, workflow, assigned_issue, create_user):
    project, membership, _, _, _, _ = workflow
    other = User.objects.create(email="simulation-unassigned@example.test", username="simulation-unassigned")
    WorkspaceMember.objects.create(workspace=workspace, member=other, role=15)
    ProjectMember.objects.create(project=project, member=other, role=15)
    with pytest.raises(SimulationError, match="permission_denied"):
        create(workflow, assigned_issue, other)
    run, _ = create(workflow, assigned_issue, create_user)
    attempt, token = claim_simulation(run.id)
    start_simulation(run.id, attempt.id, token)
    membership.is_active = False
    membership.save(update_fields=["is_active"])
    with pytest.raises(SimulationError, match="permission_denied"):
        request_simulation_cancel(run.id, create_user.id, "cancel")
    with pytest.raises(SimulationError, match="invalid_lease"):
        heartbeat_simulation(run.id, attempt.id, "not-the-valid-lease-token")
    run.refresh_from_db()
    assert run.status == "running"
    assert heartbeat_simulation(run.id, attempt.id, token) == "permission_revoked"
    assert heartbeat_simulation(run.id, attempt.id, token) == "permission_revoked"
    run.refresh_from_db()
    assert run.status == "cancel_requested"
    assert ExecutionEvent.objects.filter(run=run, deduplication_key="permission-revoked").count() == 1
    assert finish_simulation(run.id, attempt.id, token, "cancelled", "revoke-ack") == "cancelled"


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize("stage", ["queued", "preparing"])
def test_revocation_prevents_a_simulation_from_starting(workflow, assigned_issue, create_user, stage):
    membership = workflow[1]
    run, _ = create(workflow, assigned_issue, create_user)
    if stage == "preparing":
        attempt, token = claim_simulation(run.id)
    membership.is_active = False
    membership.save(update_fields=["is_active"])
    with pytest.raises(SimulationError, match="permission_denied"):
        if stage == "queued":
            claim_simulation(run.id)
        else:
            start_simulation(run.id, attempt.id, token)
    run.refresh_from_db()
    assert run.status == "cancelled" and run.finished_at is not None
    assert not ExecutionEvent.objects.filter(run=run, kind="running").exists()
    assert ExecutionEvent.objects.filter(run=run, details__reason="permission_revoked").exists()
