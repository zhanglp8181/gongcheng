# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.db.models import (
    Issue,
    IssueAssignee,
    IssueRelation,
    ProjectMember,
    RequirementRecord,
    State,
    User,
    WorkspaceMember,
)
from plane.tests.contract.app.test_requirement_clarification import act, req_base
from plane.tests.contract.app.test_requirement_workflow import confirm_data, confirm_url
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow

workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)


@pytest.fixture(autouse=True)
def configured_application_origin(settings):
    settings.WEB_URL = "http://testserver"
    settings.APP_BASE_URL = "http://testserver"


@pytest.mark.contract
@pytest.mark.django_db
def test_clarification_through_bug_retest_release_and_business_acceptance(
    session_client, workspace, workflow, create_user
):
    project, _, module, requirement, run, proposal = workflow
    developer = User.objects.create(email="lifecycle-developer@example.test", username="lifecycle-developer")
    tester = User.objects.create(email="lifecycle-tester@example.test", username="lifecycle-tester")
    publisher = User.objects.create(email="lifecycle-publisher@example.test", username="lifecycle-publisher")
    for user in (developer, tester, publisher):
        WorkspaceMember.objects.create(workspace=workspace, member=user, role=15)
        ProjectMember.objects.create(project=project, member=user, role=15)
    module.lead = developer
    module.save(update_fields=["lead"])
    done = State.objects.create(name="Done", project=project, group="completed")
    State.objects.create(name="Unstarted", project=project, group="unstarted")
    proposal.open_questions = ["Which source status must be shown?"]
    proposal.save(update_fields=["open_questions"])

    project_base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/"
    settings = {
        "revision": 0,
        "tester_id": str(tester.id),
        "release_owner_id": str(publisher.id),
        "acceptance_owner_id": str(create_user.id),
    }
    assert session_client.post(project_base + "workflow-settings/", settings, format="json").status_code == 200
    base = req_base(workspace, workflow)
    records = base + "records/"

    # An unresolved question blocks dispatch; an answer alone is not a decision.
    blocked = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert blocked.status_code == 409 and blocked.data["error"] == "clarifications_unresolved"
    question = session_client.get(base + "clarifications/").data["items"][0]
    assigned = act(
        session_client,
        base,
        question,
        "assign",
        assignee_id=str(developer.id),
        applies_to_all=False,
        proposal_ids=[str(proposal.id)],
    )
    assert assigned.status_code == 200, assigned.data
    session_client.force_authenticate(user=developer)
    answer = act(session_client, base, assigned.data, "reply", content="Show both completed and pending sources.")
    assert answer.status_code == 200 and answer.data["status"] == "answered"
    session_client.force_authenticate(user=create_user)
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 409
    )
    decision = act(
        session_client,
        base,
        answer.data,
        "confirm",
        decision="Show both completed and pending sources.",
        needs_changes=True,
        proposal_ids=[str(proposal.id)],
    )
    assert decision.status_code == 200 and decision.data["status"] == "pending_application"
    assert act(session_client, base, decision.data, "apply", expected_revisions={str(proposal.id): 1}).data[
        "error"
    ] == ("all_impacted_proposals_must_be_updated")
    edit_url = base + f"runs/{run.id}/proposals/{proposal.id}/"
    edited = session_client.patch(
        edit_url, {"revision": 1, "description": "Show completed and pending sources."}, format="json"
    )
    assert edited.status_code == 200, edited.data
    applied = act(session_client, base, decision.data, "apply", expected_revisions={str(proposal.id): 2})
    assert applied.status_code == 200 and applied.data["status"] == "resolved"
    dispatched = session_client.post(
        confirm_url(workspace, workflow), {"expected_revisions": {str(proposal.id): 2}}, format="json"
    )
    assert dispatched.status_code == 200, dispatched.data
    proposal.refresh_from_db()
    assert IssueAssignee.objects.filter(issue_id=proposal.issue_id, assignee=developer).exists()

    # A failed feature test creates a linked Bug for the module developer.
    handoff = {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}}
    session_client.force_authenticate(user=developer)
    assert session_client.post(records, handoff, format="json").status_code == 201
    task = session_client.post(
        base + "testing-task/",
        {"tester_id": str(tester.id), "development_issue_id": str(proposal.issue_id)},
        format="json",
    )
    assert task.status_code == 201, task.data
    test_issue_id = task.data["issue_id"]
    session_client.force_authenticate(user=tester)
    failure = {
        "kind": "test_result",
        "issue_id": test_issue_id,
        "details": {"status": "failed", "notes": "The pending source is missing.", "request_id": "round-1"},
    }
    failed = session_client.post(records, failure, format="json")
    assert failed.status_code == 201, failed.data
    bug = Issue.objects.get(id=failed.data["bug_issue_id"])
    assert bug.parent_id == proposal.issue_id
    assert IssueAssignee.objects.filter(issue=bug, assignee=developer).exists()
    assert IssueRelation.objects.filter(issue=bug, related_issue_id=test_issue_id).exists()
    retry = session_client.post(records, failure, format="json")
    assert retry.status_code == 200 and retry.data["bug_issue_id"] == str(bug.id)
    assert RequirementRecord.objects.filter(requirement=requirement, kind="bug").count() == 1
    release = {
        "kind": "release",
        "details": {"status": "success", "version": "demo-v1", "release_target": "isolated-test"},
    }
    session_client.force_authenticate(user=publisher)
    premature_release = session_client.post(records, release, format="json")
    assert premature_release.status_code == 409 and premature_release.data["error"] == "stage_task_required"
    assert not RequirementRecord.objects.filter(requirement=requirement, kind="release").exists()
    session_client.force_authenticate(user=tester)
    passed = {"kind": "test_result", "issue_id": test_issue_id, "details": {"status": "passed"}}
    assert session_client.post(records, passed, format="json").data["error"] == "bug_fix_required"

    # Mark the synthetic Bug fixed, then require a new handoff and test result.
    bug.state = done
    bug.save()
    assert session_client.post(records, passed, format="json").data["error"] == "bug_handoff_required"
    session_client.force_authenticate(user=developer)
    assert session_client.post(records, handoff, format="json").status_code == 201
    session_client.force_authenticate(user=tester)
    assert session_client.post(records, passed, format="json").status_code == 201

    # Only the configured publisher and requirement owner complete the final stages.
    assert session_client.post(records, release, format="json").status_code == 403
    session_client.force_authenticate(user=publisher)
    published = session_client.post(records, release, format="json")
    assert published.status_code == 201, published.data
    acceptance = {"kind": "acceptance", "details": {"status": "passed"}}
    assert session_client.post(records, acceptance, format="json").status_code == 403
    session_client.force_authenticate(user=create_user)
    accepted = session_client.post(records, acceptance, format="json")
    assert accepted.status_code == 201, accepted.data
    requirement.refresh_from_db()
    assert requirement.status == "completed"
