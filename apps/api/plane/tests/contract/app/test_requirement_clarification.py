# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event
from unittest import mock

import pytest
from django.db import close_old_connections, connection, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import (
    Issue,
    Notification,
    Project,
    ProjectMember,
    RequirementClarification,
    RequirementRecord,
    RequirementWorkflowSettings,
    User,
    WorkspaceMember,
)
from plane.bgtasks.tasks import notify_overdue_clarifications
from plane.tests.contract.app.test_requirement_workflow import confirm_data, confirm_url
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow

_clarification_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)


@pytest.fixture(autouse=True)
def _configure_origin(settings):
    settings.WEB_URL = "http://testserver"
    settings.APP_BASE_URL = "http://testserver"


def req_base(workspace, workflow):
    project, _, _, requirement, _, _ = workflow
    return f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"


def act(client, base, question, action, **values):
    data = {"action": action, "revision": question["revision"], "request_id": str(uuid.uuid4()), **values}
    return client.post(base + f"clarifications/{question['id']}/actions/", data, format="json")


@pytest.mark.contract
@pytest.mark.django_db
def test_questions_need_answer_confirmation_and_updated_draft_before_dispatch(
    session_client, workspace, workflow, create_user
):
    project, _, _, requirement, run, proposal = workflow
    run.open_questions = ["Who defines the contract?"]
    run.save(update_fields=["open_questions"])
    proposal.open_questions = ["Which status is visible?"]
    proposal.save(update_fields=["open_questions"])
    base = req_base(workspace, workflow)

    blocked = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert blocked.status_code == 409 and blocked.data["error"] == "clarifications_unresolved"
    assert RequirementClarification.objects.filter(requirement=requirement).count() == 2
    assert not Issue.objects.filter(project=project).exists()
    initialized = session_client.post(base + f"runs/{run.id}/clarifications/initialize/", {}, format="json")
    assert initialized.status_code == 200 and len(initialized.data["items"]) == 2
    questions = initialized.data["items"]
    overall = next(item for item in questions if item["applies_to_all"])
    feature = next(item for item in questions if not item["applies_to_all"])
    edit_url = base + f"runs/{run.id}/proposals/{proposal.id}/"
    assert (
        session_client.patch(edit_url, {"revision": 1, "open_questions": []}, format="json").data["error"]
        == "tracked_questions_not_editable"
    )

    responder = User.objects.create(email="responder@example.test", username="responder")
    WorkspaceMember.objects.create(workspace=workspace, member=responder, role=15)
    ProjectMember.objects.create(project=project, member=responder, role=15)
    assigned = act(
        session_client,
        base,
        feature,
        "assign",
        assignee_id=str(responder.id),
        applies_to_all=False,
        proposal_ids=[str(proposal.id)],
    )
    assert assigned.status_code == 200, assigned.data
    session_client.force_authenticate(user=responder)
    answer = act(session_client, base, assigned.data, "reply", content="Show completed and pending.")
    assert answer.status_code == 200 and answer.data["status"] == "answered"
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 403
    )
    session_client.force_authenticate(user=create_user)
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").data["error"]
        == "clarifications_unresolved"
    )
    decision = act(
        session_client,
        base,
        answer.data,
        "confirm",
        decision="Show both statuses.",
        needs_changes=True,
        proposal_ids=[str(proposal.id)],
    )
    assert decision.status_code == 200 and decision.data["status"] == "pending_application"
    assert (
        act(session_client, base, decision.data, "apply", expected_revisions={str(proposal.id): 1}).data["error"]
        == "all_impacted_proposals_must_be_updated"
    )
    edited = session_client.patch(edit_url, {"revision": 1, "description": "Show both statuses."}, format="json")
    assert edited.status_code == 200, edited.data
    applied = act(session_client, base, decision.data, "apply", expected_revisions={str(proposal.id): 2})
    assert applied.status_code == 200 and applied.data["status"] == "resolved"
    ignored = act(session_client, base, overall, "not_applicable", reason="The document already defines the contract.")
    assert ignored.status_code == 200
    result = session_client.post(
        confirm_url(workspace, workflow), {"expected_revisions": {str(proposal.id): 2}}, format="json"
    )
    assert result.status_code == 200, result.data
    proposal.refresh_from_db()
    assert "澄清结论" in Issue.objects.get(id=proposal.issue_id).description_html


@pytest.mark.contract
@pytest.mark.django_db
def test_exception_allows_dispatch_but_blocks_release_until_resolved(session_client, workspace, workflow, create_user):
    project, _, _, requirement, run, proposal = workflow
    run.open_questions = ["Who owns the shared schema?"]
    run.save(update_fields=["open_questions"])
    base = req_base(workspace, workflow)
    session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    question = session_client.get(base + "clarifications/").data["items"][0]
    denied = act(session_client, base, question, "exception", owner_id=str(create_user.id), until="release", reason="")
    assert denied.status_code == 400
    excepted = act(
        session_client,
        base,
        question,
        "exception",
        owner_id=str(create_user.id),
        until="release",
        reason="Release owner will settle this.",
    )
    assert excepted.status_code == 200 and excepted.data["status"] == "pending"
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    assert "待澄清" in Issue.objects.get(id=proposal.issue_id).description_html
    records = base + "records/"
    assert (
        session_client.post(
            records,
            {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}},
            format="json",
        ).status_code
        == 201
    )
    test = session_client.post(
        base + "testing-task/",
        {"tester_id": str(create_user.id), "development_issue_id": str(proposal.issue_id)},
        format="json",
    )
    assert test.status_code == 201, test.data
    assert (
        session_client.post(
            records,
            {"kind": "test_result", "issue_id": test.data["issue_id"], "details": {"status": "passed"}},
            format="json",
        ).status_code
        == 201
    )
    release = {"kind": "release", "details": {"status": "success", "version": "v1"}}
    blocked = session_client.post(records, release, format="json")
    assert blocked.status_code == 409 and blocked.data["error"] == "clarifications_unresolved"
    assert not RequirementRecord.objects.filter(requirement=requirement, kind="release").exists()
    resolved = act(session_client, base, excepted.data, "not_applicable", reason="No shared schema is needed.")
    assert resolved.status_code == 200
    assert session_client.post(records, release, format="json").status_code == 201


@pytest.mark.contract
@pytest.mark.django_db
def test_business_owner_permissions_retry_and_previous_run_cannot_bypass(
    session_client, workspace, workflow, create_user
):
    project, _, _, requirement, run, _ = workflow
    base = req_base(workspace, workflow)
    create = {"question": "A prior issue", "request_id": str(uuid.uuid4())}
    first = session_client.post(base + "clarifications/", create, format="json")
    assert first.status_code == 201
    assert session_client.post(base + "clarifications/", create, format="json").data["id"] == first.data["id"]
    assert (
        session_client.post(base + "clarifications/", {**create, "question": "Different"}, format="json").status_code
        == 409
    )
    other = User.objects.create(email="other-admin@example.test", username="other-admin")
    WorkspaceMember.objects.create(workspace=workspace, member=other, role=20)
    ProjectMember.objects.create(project=project, member=other, role=20)
    session_client.force_authenticate(user=other)
    assert (
        act(
            session_client, base, first.data, "exception", owner_id=str(other.id), until="test", reason="Try"
        ).status_code
        == 403
    )
    session_client.force_authenticate(user=create_user)
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").data["error"]
        == "clarifications_unresolved"
    )
    assert run.confirmed_at is None


@pytest.mark.contract
@pytest.mark.django_db
def test_only_configured_business_owner_can_dispatch_even_if_another_user_is_admin(
    session_client, workspace, workflow, create_user
):
    project, _, _, requirement, run, proposal = workflow
    owner = User.objects.create(email="business-owner@example.test", username="business-owner")
    WorkspaceMember.objects.create(workspace=workspace, member=owner, role=15)
    ProjectMember.objects.create(project=project, member=owner, role=15)
    RequirementWorkflowSettings.objects.create(project=project, acceptance_owner=owner)

    denied = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert denied.status_code == 403 and denied.data["error"] == "business_reviewer_required"
    assert not Issue.objects.filter(project=project).exists()
    run.refresh_from_db()
    assert run.confirmed_at is None

    session_client.force_authenticate(user=owner)
    allowed = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert allowed.status_code == 200, allowed.data
    proposal.refresh_from_db()
    assert Issue.objects.filter(id=proposal.issue_id).exists()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_dispatch_waits_for_business_owner_change(workspace, workflow, create_user):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row locking is required")
    project, _, _, _, run, _ = workflow
    successor = User.objects.create(email="new-business-owner@example.test", username="new-business-owner")
    WorkspaceMember.objects.create(workspace=workspace, member=successor, role=15)
    ProjectMember.objects.create(project=project, member=successor, role=15)
    settings = RequirementWorkflowSettings.objects.create(project=project, acceptance_owner=create_user)
    changed = Event()
    release = Event()
    dispatched = Event()

    def change_owner():
        close_old_connections()
        try:
            with transaction.atomic():
                Project.objects.select_for_update(of=("self",), no_key=True).get(id=project.id)
                RequirementWorkflowSettings.objects.filter(id=settings.id).update(acceptance_owner=successor)
                changed.set()
                assert release.wait(10)
        finally:
            close_old_connections()

    def dispatch_as_old_owner():
        close_old_connections()
        try:
            client = APIClient()
            client.force_authenticate(user=User.objects.get(id=create_user.id))
            response = client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
            return response.status_code, response.data.get("error")
        finally:
            dispatched.set()
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        change = pool.submit(change_owner)
        assert changed.wait(10)
        dispatch = pool.submit(dispatch_as_old_owner)
        try:
            assert not dispatched.wait(0.5)
        finally:
            release.set()
        change.result(timeout=20)
        assert dispatch.result(timeout=20) == (403, "business_reviewer_required")
    run.refresh_from_db()
    assert run.confirmed_at is None
    assert not Issue.objects.filter(project=project).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_test_deadline_blocks_handoff_and_cannot_be_set_after_test_task(
    session_client, workspace, workflow, create_user
):
    _, _, _, _, run, proposal = workflow
    run.open_questions = ["What must the test verify?"]
    run.save(update_fields=["open_questions"])
    base = req_base(workspace, workflow)
    session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    question = session_client.get(base + "clarifications/").data["items"][0]
    excepted = act(
        session_client,
        base,
        question,
        "exception",
        owner_id=str(create_user.id),
        until="test",
        reason="Resolve before handoff.",
    )
    assert excepted.status_code == 200
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    handoff = {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}}
    assert session_client.post(base + "records/", handoff, format="json").status_code == 201
    test_request = {"tester_id": str(create_user.id), "development_issue_id": str(proposal.issue_id)}
    assert (
        session_client.post(base + "testing-task/", test_request, format="json").data["error"]
        == "clarifications_unresolved"
    )
    resolved = act(session_client, base, excepted.data, "not_applicable", reason="Already specified in the document.")
    assert resolved.status_code == 200
    assert session_client.post(base + "testing-task/", test_request, format="json").status_code == 201
    added = session_client.post(
        base + "clarifications/", {"question": "New issue", "request_id": str(uuid.uuid4())}, format="json"
    )
    late = act(
        session_client, base, added.data, "exception", owner_id=str(create_user.id), until="test", reason="Too late"
    )
    assert late.status_code == 409 and late.data["error"] == "exception_stage_already_reached"


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_question_created_before_dispatch_commit_cannot_be_missed(workspace, workflow, create_user):
    base = req_base(workspace, workflow)
    saved, release = Event(), Event()
    import plane.app.views.requirement_clarification as views

    original_event = views._event

    def pause_after_insert(*args, **kwargs):
        original_event(*args, **kwargs)
        saved.set()
        assert release.wait(10)

    def create_question():
        close_old_connections()
        try:
            client = APIClient()
            client.force_authenticate(user=User.objects.get(id=create_user.id))
            return client.post(
                base + "clarifications/",
                {"question": "Concurrent question", "request_id": str(uuid.uuid4())},
                format="json",
            ).status_code
        finally:
            close_old_connections()

    def dispatch():
        close_old_connections()
        try:
            client = APIClient()
            client.force_authenticate(user=User.objects.get(id=create_user.id))
            response = client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
            return response.status_code, response.data.get("error")
        finally:
            close_old_connections()

    with mock.patch("plane.app.views.requirement_clarification._event", side_effect=pause_after_insert):
        with ThreadPoolExecutor(max_workers=2) as pool:
            creation = pool.submit(create_question)
            assert saved.wait(10)
            confirmation = pool.submit(dispatch)
            release.set()
            assert creation.result(timeout=20) == 201
            assert confirmation.result(timeout=20) == (409, "clarifications_unresolved")


@pytest.mark.contract
@pytest.mark.django_db
def test_deactivated_exception_owner_stops_dispatch(session_client, workspace, workflow):
    project, _, _, _, run, _ = workflow
    owner = User.objects.create(email="exception-owner@example.test", username="exception-owner")
    WorkspaceMember.objects.create(workspace=workspace, member=owner, role=15)
    ProjectMember.objects.create(project=project, member=owner, role=15)
    run.open_questions = ["Clarify this later"]
    run.save(update_fields=["open_questions"])
    base = req_base(workspace, workflow)
    session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    question = session_client.get(base + "clarifications/").data["items"][0]
    assert (
        act(
            session_client, base, question, "exception", owner_id=str(owner.id), until="test", reason="Later"
        ).status_code
        == 200
    )
    owner.is_active = False
    owner.save(update_fields=["is_active"])
    blocked = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert blocked.status_code == 409 and blocked.data["error"] == "clarifications_unresolved"


@pytest.mark.contract
@pytest.mark.django_db
def test_clarification_notices_and_overdue_reminders_are_idempotent(session_client, workspace, workflow, create_user):
    project, _, _, _, _, _ = workflow
    responder = User.objects.create(email="reminder-responder@example.test", username="reminder-responder")
    WorkspaceMember.objects.create(workspace=workspace, member=responder, role=15)
    ProjectMember.objects.create(project=project, member=responder, role=15)
    base = req_base(workspace, workflow)
    created = session_client.post(
        base + "clarifications/", {"question": "A question", "request_id": str(uuid.uuid4())}, format="json"
    )
    action_url = base + f"clarifications/{created.data['id']}/actions/"
    assign = {
        "action": "assign",
        "revision": 1,
        "request_id": str(uuid.uuid4()),
        "assignee_id": str(responder.id),
        "participant_ids": [],
        "applies_to_all": True,
        "proposal_ids": [],
        "due_at": (timezone.now() - timedelta(hours=1)).isoformat(),
    }
    first = session_client.post(action_url, assign, format="json")
    assert first.status_code == 200, first.data
    assert session_client.post(action_url, assign, format="json").status_code == 200
    assert Notification.objects.filter(receiver=responder, sender="in_app:requirement:clarification").count() == 1
    session_client.force_authenticate(user=responder)
    reply = act(session_client, base, first.data, "reply", content="Here is the answer.")
    assert reply.status_code == 200
    assert Notification.objects.filter(receiver=create_user, sender="in_app:requirement:clarification").count() == 1
    notify_overdue_clarifications()
    notify_overdue_clarifications()
    question = RequirementClarification.objects.get(id=created.data["id"])
    assert question.events.filter(kind="overdue").count() == 1
    overdue = question.events.get(kind="overdue")
    assert overdue.details["notifications_created"] == 2
    assert Notification.objects.filter(data__clarification_event_id=str(overdue.id)).count() == 2


@pytest.mark.contract
@pytest.mark.django_db
def test_reanalysis_snapshots_only_explicitly_selected_confirmed_clarifications(session_client, workspace, workflow):
    _, _, _, _, run, _ = workflow
    base = req_base(workspace, workflow)
    created = session_client.post(
        base + "clarifications/", {"question": "Who owns the contract?", "request_id": str(uuid.uuid4())}, format="json"
    )
    replied = act(session_client, base, created.data, "reply", content="The project owns it.")
    resolved = act(
        session_client,
        base,
        replied.data,
        "confirm",
        decision="The project owns it.",
        needs_changes=False,
        no_change_reason="No draft change.",
        proposal_ids=[],
    )
    assert resolved.status_code == 200
    selection = {resolved.data["id"]: resolved.data["revision"]}
    with mock.patch("plane.app.views.requirement._queue_task"):
        result = session_client.post(
            base + "runs/", {"version_id": str(run.version_id), "clarification_revisions": selection}, format="json"
        )
    assert result.status_code == 201, result.data
    snapshot = result.data["runtime_info"]["clarification_snapshot"]
    assert len(snapshot) == 1 and snapshot[0]["decision"] == "The project owns it."
    reopened = act(session_client, base, resolved.data, "reopen", reason="The contract changed.")
    assert reopened.status_code == 200
    stale = session_client.post(
        base + "runs/", {"version_id": str(run.version_id), "clarification_revisions": selection}, format="json"
    )
    assert stale.status_code == 409 and stale.data["error"] == "clarification_changed"
