# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from unittest import mock

import pytest
from django.db import OperationalError, close_old_connections, connection, transaction
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from plane.db.models import (
    Issue,
    IssueAssignee,
    IssueComment,
    IssueRelation,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    Requirement,
    RequirementProposal,
    RequirementRecord,
    RequirementRun,
    RequirementVersion,
    RequirementWorkflowSettings,
    State,
    User,
    WorkspaceMember,
)
from plane.bgtasks.tasks import run_requirement_analysis


@pytest.fixture(autouse=True)
def configured_application_origin(settings, monkeypatch):
    settings.WEB_URL = "http://testserver"
    settings.APP_BASE_URL = "http://testserver"
    # Tests that need project memory explicitly enable it and provide a native
    # file snapshot; other workflow tests do not depend on the Hermes service.
    monkeypatch.setattr("plane.bgtasks.tasks.native_memory_enabled", lambda _project_id: False)


@pytest.fixture
def workflow(db, workspace, create_user):
    project = Project.objects.create(name="Test", identifier="RQ", workspace=workspace)
    membership = ProjectMember.objects.create(project=project, member=create_user, role=20)
    State.objects.create(name="Todo", project=project, group="backlog", default=True)
    module = Module.objects.create(name="Application", project=project, lead=create_user)
    requirement = Requirement(project=project, title="Sample")
    requirement.save(created_by_id=create_user.id)
    version = RequirementVersion.objects.create(
        project=project,
        requirement=requirement,
        number=1,
        filename="sample.md",
        sha256="a" * 64,
        size=1,
        object_key="object",
        parse_status="ready",
        fragments=[{"locator": "line:1", "text": "Show the source."}],
    )
    run = RequirementRun(project=project, requirement=requirement, version=version, status="completed")
    run.save(created_by_id=create_user.id)
    proposal = RequirementProposal.objects.create(
        project=project,
        run=run,
        module=module,
        draft_key="F1",
        title="Show source",
        source_refs=[{"locator": "line:1", "text": "Show the source."}],
        acceptance_criteria=["The source is visible."],
    )
    return project, membership, module, requirement, run, proposal


def confirm_url(workspace, workflow):
    project, _, _, requirement, run, _ = workflow
    return (
        f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/runs/{run.id}/confirm/"
    )


def confirm_data(workflow):
    return {"expected_revisions": {str(workflow[-1].id): workflow[-1].revision}}


@pytest.mark.contract
@pytest.mark.django_db
def test_requirement_search_and_cursor_cover_more_than_200_without_cross_project_results(
    session_client, workspace, workflow, create_user
):
    project, _, _, _, _, _ = workflow
    rows = [
        Requirement(
            project=project,
            workspace=workspace,
            created_by=create_user,
            title="Oldest unique search target" if index == 0 else f"Requirement {index:03d}",
        )
        for index in range(201)
    ]
    Requirement.objects.bulk_create(rows)
    other = Project.objects.create(name="Other", identifier="OTHER", workspace=workspace)
    Requirement.objects.create(
        project=other,
        workspace=workspace,
        created_by=create_user,
        title="Oldest unique search target from another project",
    )
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/"

    seen = []
    cursor = None
    while True:
        query = {"limit": 50}
        if cursor:
            query["cursor"] = cursor
        response = session_client.get(url, query)
        assert response.status_code == 200
        assert response.data["total"] == 202
        seen.extend(item["id"] for item in response.data["items"])
        cursor = response.data["next_cursor"]
        if not cursor:
            break
    assert len(seen) == len(set(seen)) == 202
    assert str(rows[0].id) in seen

    search = session_client.get(url, {"limit": 50, "search": "Oldest unique search target"})
    assert search.status_code == 200
    assert search.data["total"] == 1
    assert [item["id"] for item in search.data["items"]] == [str(rows[0].id)]


@pytest.mark.contract
@pytest.mark.django_db
def test_workflow_roles_are_project_scoped_editable_and_audited(session_client, workspace, workflow, create_user):
    project, _, _, _, _, _ = workflow
    release_owner = User.objects.create(email="release@example.test", username="release")
    WorkspaceMember.objects.create(workspace=workspace, member=release_owner, role=15)
    ProjectMember.objects.create(project=project, member=release_owner, role=15)
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/workflow-settings/"
    assert session_client.get(url).data["revision"] == 0
    data = {
        "revision": 0,
        "tester_id": str(create_user.id),
        "release_owner_id": str(release_owner.id),
        "acceptance_owner_id": str(create_user.id),
    }
    response = session_client.post(url, data, format="json")
    assert response.status_code == 200 and response.data["revision"] == 1
    assert session_client.post(url, data, format="json").data["error"] == "workflow_settings_changed"
    data["revision"] = 1
    data["tester_id"] = None
    assert session_client.post(url, data, format="json").data["revision"] == 2
    saved = RequirementWorkflowSettings.objects.get(project=project)
    assert saved.release_owner == release_owner and saved.acceptance_owner == create_user
    assert len(saved.history) == 2 and saved.history[-1]["actor_id"] == str(create_user.id)
    session_client.force_authenticate(user=release_owner)
    assert session_client.post(url, {**data, "revision": 2}, format="json").status_code == 403


@pytest.mark.contract
@pytest.mark.django_db
def test_release_and_business_acceptance_follow_assigned_roles_and_rejection_returns_to_development(
    session_client, workspace, workflow, create_user
):
    project, _, _, requirement, _, proposal = workflow
    tester = User.objects.create(email="role-tester@example.test", username="role-tester")
    publisher = User.objects.create(email="role-publisher@example.test", username="role-publisher")
    for user in (tester, publisher):
        WorkspaceMember.objects.create(workspace=workspace, member=user, role=15)
        ProjectMember.objects.create(project=project, member=user, role=15)
    done = State.objects.create(name="Done", project=project, group="completed")
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/"
    roles = {
        "revision": 0,
        "tester_id": str(tester.id),
        "release_owner_id": str(publisher.id),
        "acceptance_owner_id": str(create_user.id),
    }
    assert session_client.post(base + "workflow-settings/", roles, format="json").status_code == 200
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    req_base = base + str(requirement.id) + "/"
    records = req_base + "records/"
    handoff = {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}}
    assert session_client.post(records, handoff, format="json").status_code == 201
    test = session_client.post(
        req_base + "testing-task/",
        {"tester_id": str(tester.id), "development_issue_id": str(proposal.issue_id)},
        format="json",
    )
    assert test.status_code == 201, test.data
    passed = {"kind": "test_result", "issue_id": test.data["issue_id"], "details": {"status": "passed"}}
    # Project administrators must also be the assignee when roles are configured.
    assert session_client.post(records, passed, format="json").status_code == 403
    session_client.force_authenticate(user=tester)
    assert session_client.post(records, passed, format="json").status_code == 201
    release_task = RequirementRecord.objects.get(requirement=requirement, kind="release_task").issue
    assert IssueAssignee.objects.filter(issue=release_task, assignee=publisher).exists()
    release = {
        "kind": "release",
        "details": {"status": "success", "version": "v1", "release_target": "test", "request_id": "release-1"},
    }
    session_client.force_authenticate(user=create_user)
    assert session_client.post(records, release, format="json").status_code == 403
    session_client.force_authenticate(user=publisher)
    assert (
        session_client.post(
            records, {"kind": "release", "details": {"status": "success", "version": "v1"}}, format="json"
        ).status_code
        == 400
    )
    assert session_client.post(records, release, format="json").status_code == 201
    assert session_client.post(records, release, format="json").status_code == 200
    assert RequirementRecord.objects.filter(requirement=requirement, kind="release").count() == 1
    changed_release = {**release, "details": {**release["details"], "version": "other"}}
    assert session_client.post(records, changed_release, format="json").data["error"] == "request_id_conflict"
    acceptance_task = RequirementRecord.objects.get(requirement=requirement, kind="acceptance_task").issue
    assert IssueAssignee.objects.filter(issue=acceptance_task, assignee=create_user).exists()
    assert (
        session_client.post(records, {"kind": "acceptance", "details": {"status": "passed"}}, format="json").status_code
        == 403
    )
    session_client.force_authenticate(user=create_user)
    rejected = {
        "kind": "acceptance",
        "details": {
            "status": "failed",
            "development_issue_id": str(proposal.issue_id),
            "notes": "业务结果不符合需求",
            "request_id": "acceptance-1",
        },
    }
    failure = session_client.post(records, rejected, format="json")
    assert failure.status_code == 201, failure.data
    bug = Issue.objects.get(id=failure.data["bug_issue_id"])
    retry = session_client.post(records, rejected, format="json")
    assert retry.status_code == 200 and retry.data["bug_issue_id"] == str(bug.id)
    assert RequirementRecord.objects.filter(requirement=requirement, kind="bug").count() == 1
    assert IssueAssignee.objects.filter(issue=bug, assignee=create_user).exists()
    assert session_client.get(req_base).data["test_progress"][str(proposal.issue_id)] == "failed"
    session_client.force_authenticate(user=publisher)
    new_release = {**release, "details": {**release["details"], "request_id": "release-2"}}
    assert session_client.post(records, new_release, format="json").status_code == 409
    bug.state = done
    bug.save()
    session_client.force_authenticate(user=create_user)
    assert session_client.post(records, handoff, format="json").status_code == 201
    session_client.force_authenticate(user=tester)
    assert session_client.post(records, passed, format="json").status_code == 201
    session_client.force_authenticate(user=publisher)
    release["details"]["version"] = "v2"
    release["details"]["request_id"] = "release-2"
    assert session_client.post(records, release, format="json").status_code == 201
    session_client.force_authenticate(user=create_user)
    assert (
        session_client.post(records, {"kind": "acceptance", "details": {"status": "passed"}}, format="json").status_code
        == 201
    )
    requirement.refresh_from_db()
    assert requirement.status == "completed"


@pytest.mark.contract
@pytest.mark.django_db
def test_confirmation_assigns_module_lead_once(session_client, workspace, workflow, create_user):
    project, _, module, _, _, proposal = workflow
    first = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    second = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert first.status_code == 200, first.data
    assert second.status_code == 200, second.data
    proposal.refresh_from_db()
    assert Issue.objects.filter(project=project).count() == 1
    assert IssueAssignee.objects.filter(issue_id=proposal.issue_id, assignee=create_user).exists()
    assert ModuleIssue.objects.filter(issue_id=proposal.issue_id, module=module).exists()
    assert f"requirement={workflow[3].id}" in Issue.objects.get(id=proposal.issue_id).description_html


@pytest.mark.contract
@pytest.mark.django_db
def test_unquoted_quantitative_condition_is_visible_until_evidence_is_added(session_client, workspace, workflow):
    project, _, _, requirement, run, proposal = workflow
    text = "截至 2026 年 12 月 1 日，统计 60 周岁及以上有多少人。"
    run.version.fragments = [
        *run.version.fragments,
        {"locator": "paragraph:2", "text": text},
        {"locator": "paragraph:3", "text": "1951-01-01"},
    ]
    run.version.save(update_fields=["fragments"])
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    result = session_client.get(base).data["runs"][0]
    assert len(result["quality_warnings"]) == 1
    assert result["quality_warnings"][0]["locator"] == "paragraph:2"
    assert "60 周岁及以上" in result["quality_warnings"][0]["conditions"]
    url = base + f"runs/{run.id}/proposals/{proposal.id}/"
    response = session_client.patch(
        url,
        {
            "revision": proposal.revision,
            "source_refs": [*proposal.source_refs, {"locator": "paragraph:2", "text": text}],
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    # Merely attaching evidence does not prove that the acceptance criteria preserve it.
    assert session_client.get(base).data["runs"][0]["quality_warnings"]
    response = session_client.patch(
        url,
        {
            "revision": response.data["revision"],
            "acceptance_criteria": ["统计日期 2026-12-01，统计 60 周岁及以上人数。"],
        },
        format="json",
    )
    assert response.status_code == 200, response.data
    assert session_client.get(base).data["runs"][0]["quality_warnings"] == []


@pytest.mark.contract
@pytest.mark.django_db
def test_inactive_module_lead_cannot_receive_task(session_client, workspace, workflow):
    project, _, module, _, _, _ = workflow
    lead = User.objects.create(email="inactive-lead@example.test", username="inactive-lead")
    WorkspaceMember.objects.create(workspace=workspace, member=lead, role=15)
    ProjectMember.objects.create(project=project, member=lead, role=15, is_active=False)
    module.lead = lead
    module.save()
    response = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert response.status_code == 400
    assert response.data["error"] == "module_lead_not_project_member"
    assert not Issue.objects.filter(project=project).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_archived_module_cannot_receive_dispatched_work(session_client, workspace, workflow):
    project, _, module, _, _, _ = workflow
    module.archived_at = timezone.now()
    module.save(update_fields=["archived_at"])
    response = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert response.status_code == 409
    assert response.data["error"] == "module_archived"
    assert not Issue.objects.filter(project=project).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_outdated_document_draft_cannot_be_dispatched(session_client, workspace, workflow):
    project, _, _, requirement, run, _ = workflow
    RequirementVersion.objects.create(
        project=project,
        requirement=requirement,
        number=run.version.number + 1,
        filename="updated.md",
        sha256="b" * 64,
        size=1,
        object_key="new-object",
        parse_status="ready",
        fragments=run.version.fragments,
    )
    response = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
    assert response.status_code == 409
    assert response.data["error"] == "requirement_version_outdated"
    assert not Issue.objects.filter(project=project).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_confirmation_rejects_a_stale_review(session_client, workspace, workflow):
    project, _, _, _, _, proposal = workflow
    proposal.revision = 2
    proposal.save(update_fields=["revision"])
    response = session_client.post(
        confirm_url(workspace, workflow), {"expected_revisions": {str(proposal.id): 1}}, format="json"
    )
    assert response.status_code == 409
    assert response.data["error"] == "proposal_changed"
    assert not Issue.objects.filter(project=project).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_same_requirement_cannot_dispatch_two_different_runs(session_client, workspace, workflow, create_user):
    project, _, module, requirement, original, first = workflow
    second_run = RequirementRun(project=project, requirement=requirement, version=original.version, status="completed")
    second_run.save(created_by_id=create_user.id)
    second = RequirementProposal.objects.create(
        project=project,
        run=second_run,
        module=module,
        draft_key="F1",
        title="Same feature",
        source_refs=first.source_refs,
        acceptance_criteria=first.acceptance_criteria,
    )
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    url = (
        f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
        f"runs/{second_run.id}/confirm/"
    )
    result = session_client.post(url, {"expected_revisions": {str(second.id): second.revision}}, format="json")
    assert result.status_code == 409
    assert result.data["error"] == "requirement_already_dispatched"
    assert Issue.objects.filter(project=project).count() == 1


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_parallel_confirmations_for_same_requirement_create_one_set(workspace, workflow, create_user):
    project, _, module, requirement, original, first = workflow
    second_run = RequirementRun(project=project, requirement=requirement, version=original.version, status="completed")
    second_run.save(created_by_id=create_user.id)
    second = RequirementProposal.objects.create(
        project=project,
        run=second_run,
        module=module,
        draft_key="F1",
        title="Same feature",
        source_refs=first.source_refs,
        acceptance_criteria=first.acceptance_criteria,
    )
    barrier = Barrier(2)

    def confirm(run_id, proposal_id, revision):
        close_old_connections()
        client = APIClient()
        client.force_authenticate(user=User.objects.get(id=create_user.id))
        barrier.wait(timeout=10)
        url = (
            f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
            f"runs/{run_id}/confirm/"
        )
        response = client.post(url, {"expected_revisions": {str(proposal_id): revision}}, format="json")
        close_old_connections()
        return response.status_code

    with mock.patch("plane.app.views.requirement._issue_events"):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first_result = pool.submit(confirm, original.id, first.id, first.revision)
            second_result = pool.submit(confirm, second_run.id, second.id, second.revision)
            assert sorted([first_result.result(timeout=20), second_result.result(timeout=20)]) == [200, 409]
    assert Issue.objects.filter(project=project).count() == 1


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_test_task_creation_does_not_deadlock_with_notification_foreign_key_checks(workspace, workflow, create_user):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row lock modes are required")
    project, _, _, requirement, _, proposal = workflow
    tester = User.objects.create(email="lock-tester@example.test", username="lock-tester")
    WorkspaceMember.objects.create(workspace=workspace, member=tester, role=15)
    ProjectMember.objects.create(project=project, member=tester, role=15)
    client = APIClient()
    client.force_authenticate(user=create_user)
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    with mock.patch("plane.app.views.requirement._issue_events"):
        assert client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
        proposal.refresh_from_db()
        assert (
            client.post(
                base + "records/",
                {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}},
                format="json",
            ).status_code
            == 201
        )

    import plane.app.views.requirement as views

    original_eligible = views._eligible_member
    barrier = Barrier(2)

    def synchronized_eligible(*args, **kwargs):
        barrier.wait(timeout=10)
        return original_eligible(*args, **kwargs)

    def create_task():
        close_old_connections()
        try:
            request_client = APIClient()
            request_client.force_authenticate(user=User.objects.get(id=create_user.id))
            return request_client.post(
                base + "testing-task/",
                {"tester_id": str(tester.id), "development_issue_id": str(proposal.issue_id)},
                format="json",
            ).status_code
        finally:
            close_old_connections()

    def notification_foreign_keys():
        close_old_connections()
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '3s'")
                cursor.execute('SELECT id FROM "users" WHERE id = %s FOR KEY SHARE', [tester.id])
                barrier.wait(timeout=10)
                cursor.execute('SELECT id FROM "workspaces" WHERE id = %s FOR KEY SHARE', [workspace.id])
            return True
        finally:
            close_old_connections()

    with mock.patch("plane.app.views.requirement._issue_events"):
        with mock.patch("plane.app.views.requirement._eligible_member", side_effect=synchronized_eligible):
            with ThreadPoolExecutor(max_workers=2) as pool:
                task = pool.submit(create_task)
                notification = pool.submit(notification_foreign_keys)
                assert task.result(timeout=20) == 201
                assert notification.result(timeout=20)


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_eligible_member_lock_still_blocks_concurrent_deactivation(workspace, workflow, create_user):
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL row lock modes are required")
    from plane.app.views.requirement import _eligible_member

    project = workflow[0]
    locked, release = Event(), Event()

    def hold_assignee_lock():
        close_old_connections()
        try:
            with transaction.atomic():
                assert _eligible_member(project.id, workspace.id, create_user.id)
                locked.set()
                assert release.wait(timeout=10)
        finally:
            close_old_connections()

    def deactivate():
        close_old_connections()
        try:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("SET LOCAL lock_timeout = '300ms'")
                User.objects.filter(id=create_user.id).update(is_active=False)
            return "updated"
        except OperationalError:
            return "locked"
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        holding = pool.submit(hold_assignee_lock)
        try:
            assert locked.wait(timeout=10)
            assert pool.submit(deactivate).result(timeout=10) == "locked"
        finally:
            release.set()
        holding.result(timeout=10)
    assert deactivate() == "updated"


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_confirm_stays_successful_if_activity_queue_fails_after_commit(session_client, workspace, workflow):
    project, _, _, _, run, proposal = workflow
    with mock.patch(
        "plane.app.views.requirement._issue_events", side_effect=RuntimeError("queue unavailable")
    ) as enqueue:
        response = session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json")
        assert response.status_code == 200
        proposal.refresh_from_db()
        run.refresh_from_db()
        assert proposal.issue_id and run.confirmed_at
        assert (
            session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code
            == 200
        )
        assert Issue.objects.filter(project=project).count() == 1
        assert enqueue.call_count == 1


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_upload_keeps_original_when_parse_queue_is_unavailable(session_client, workspace, workflow):
    project, _, _, requirement, _, _ = workflow
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/versions/"
    upload = SimpleUploadedFile("sample.txt", "需求原文".encode(), content_type="text/plain")
    with mock.patch("plane.app.views.requirement.S3Storage") as storage:
        with mock.patch(
            "plane.app.views.requirement.parse_requirement_version.delay", side_effect=RuntimeError("queue unavailable")
        ):
            response = session_client.post(url, {"file": upload}, format="multipart")
        assert response.status_code == 201
        assert response.data["parse_status"] == "failed" and response.data["parse_error"] == "queue_unavailable"
        assert RequirementVersion.objects.filter(id=response.data["id"], requirement=requirement).exists()
        storage.return_value.s3_client.put_object.assert_called_once()
        storage.return_value.s3_client.delete_object.assert_not_called()


@pytest.mark.contract
@pytest.mark.django_db
def test_confirmation_creates_work_item_dependency(session_client, workspace, workflow):
    project, _, module, _, run, first = workflow
    second = RequirementProposal.objects.create(
        project=project,
        run=run,
        module=module,
        draft_key="F2",
        title="Dependent feature",
        source_refs=first.source_refs,
        acceptance_criteria=first.acceptance_criteria,
        dependency_keys=[first.draft_key],
    )
    expected = {str(first.id): first.revision, str(second.id): second.revision}
    response = session_client.post(confirm_url(workspace, workflow), {"expected_revisions": expected}, format="json")
    assert response.status_code == 200, response.data
    first.refresh_from_db()
    second.refresh_from_db()
    assert IssueRelation.objects.filter(
        issue_id=second.issue_id, related_issue_id=first.issue_id, relation_type="blocked_by"
    ).exists()


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize(
    "remote_error,expected", [("hermes_timeout", "hermes_timeout"), ("secret detail", "hermes_request_failed")]
)
def test_analysis_records_only_safe_agent_errors(workflow, create_user, remote_error, expected):
    project, _, _, requirement, previous, _ = workflow
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.bgtasks.tasks.requests.post") as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 400
            response.raw.read.return_value = json.dumps({"error": remote_error}).encode()
            run_requirement_analysis(str(run.id))
    run.refresh_from_db()
    assert run.status == "failed" and run.error_code == expected


@pytest.mark.contract
@pytest.mark.django_db
def test_analysis_reads_and_preserves_the_current_module_responsibility(workflow, create_user, monkeypatch):
    project, _, module, requirement, previous, _ = workflow
    module.description = "Handles template-based Excel imports"
    module.save()
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    memory_content = "project memory"
    memory_hash = hashlib.sha256(memory_content.encode()).hexdigest()
    monkeypatch.setattr("plane.bgtasks.tasks.native_memory_enabled", lambda _project_id: True)
    monkeypatch.setattr(
        "plane.bgtasks.tasks.read_native_memory",
        lambda _project_id: {"content": memory_content, "revision": memory_hash},
    )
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
            "engine": "hermes-native",
            "version": "test",
            "limits": {"max_iterations": 12, "max_tool_calls": 18, "timeout_seconds": 90},
            "tool_calls_used": 4,
            "model": "test",
            "project_skill": {"name": "project-requirement-analysis", "sha256": "a" * 64},
            "project_memory": {"sha256": memory_hash, "size": len(memory_content)},
            "native_files": {"before": {"memory": memory_hash}, "after": {"memory": memory_hash}},
        },
    }
    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.bgtasks.tasks.requests.post") as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 200

            def result_after_memory_access(*_args, **_kwargs):
                checked = APIClient().post(
                    "/api/internal/requirements/memory-access/",
                    {"project_id": str(project.id), "run_id": str(run.id), "actions": ["add"]},
                    format="json",
                    HTTP_AUTHORIZATION="Bearer test-token",
                )
                assert checked.status_code == 204
                return json.dumps(result).encode()

            response.raw.read.side_effect = result_after_memory_access
            run_requirement_analysis(str(run.id))
            sent = post.call_args.kwargs["json"]["modules"]
    assert sent[0]["description"] == "Handles template-based Excel imports"
    module.description = "Changed after the run"
    module.save()
    run.refresh_from_db()
    assert run.status == "completed"
    assert run.runtime_info["module_snapshot"][0]["description"] == "Handles template-based Excel imports"
    assert run.runtime_info["project_skill"] == {"name": "project-requirement-analysis", "sha256": "a" * 64}
    assert run.runtime_info["project_memory"] == {"sha256": memory_hash, "size": len(memory_content)}
    assert run.runtime_info["limits"] == {"max_iterations": 12, "max_tool_calls": 18, "timeout_seconds": 90}
    assert run.runtime_info["tool_calls_used"] == 4
    assert run.runtime_info["memory_access_checks"][0]["actions"] == ["add"]


@pytest.mark.contract
@pytest.mark.django_db
def test_memory_access_requires_service_token_active_member_and_current_run(workflow):
    project, membership, _, _, run, _ = workflow
    run.status = "running"
    run.save(update_fields=["status"])
    body = {"project_id": str(project.id), "run_id": str(run.id), "actions": ["add", "patch"]}
    client = APIClient()
    url = "/api/internal/requirements/memory-access/"
    with mock.patch.dict("os.environ", {"PLANE_HERMES_TOKEN": "private-test-token"}):
        assert client.post(url, body, format="json").status_code == 403
        headers = {"HTTP_AUTHORIZATION": "Bearer private-test-token"}
        assert client.post(url, {**body, "project_id": str(uuid.uuid4())}, format="json", **headers).status_code == 403
        assert client.post(url, {**body, "actions": ["execute"]}, format="json", **headers).status_code == 403
        assert client.post(url, {**body, "actions": [{}]}, format="json", **headers).status_code == 403
        assert client.post(url, body, format="json", **headers).status_code == 204
        run.refresh_from_db()
        assert run.runtime_info["memory_access_checks"][0]["actions"] == ["add", "patch"]
        membership.is_active = False
        membership.save(update_fields=["is_active"])
        assert client.post(url, body, format="json", **headers).status_code == 403
        run.refresh_from_db()
        assert len(run.runtime_info["memory_access_checks"]) == 1


@pytest.mark.contract
@pytest.mark.django_db
def test_source_snapshot_access_requires_service_token_active_member_and_current_project(workflow, create_user):
    project, membership, module, _, run, _ = workflow
    run.status = "running"
    run.runtime_info = {"module_snapshot": [{"id": str(module.id)}]}
    run.save(update_fields=["status", "runtime_info"])
    body = {
        "project_id": str(project.id),
        "run_id": str(run.id),
        "module_id": str(module.id),
        "source_id": "a" * 32,
        "sha256": "b" * 64,
        "path": "src/query.py",
        "origin": "snapshot",
        "version": "commit-1",
        "start_line": 1,
        "end_line": 10,
    }
    client = APIClient()
    url = "/api/internal/requirements/source-access/"
    with mock.patch.dict("os.environ", {"PLANE_HERMES_TOKEN": "private-test-token"}):
        assert client.post(url, body, format="json").status_code == 403
        headers = {"HTTP_AUTHORIZATION": "Bearer private-test-token"}
        assert client.post(url, {**body, "project_id": str(uuid.uuid4())}, format="json", **headers).status_code == 403
        assert client.post(url, {**body, "end_line": 150}, format="json", **headers).status_code == 403
        assert client.post(url, body, format="json", **headers).status_code == 204
        run.refresh_from_db()
        assert len(run.runtime_info["source_access_checks"]) == 1
        assert run.runtime_info["source_access_checks"][0]["sha256"] == "b" * 64
        membership.is_active = False
        membership.save(update_fields=["is_active"])
        assert client.post(url, body, format="json", **headers).status_code == 403
        run.refresh_from_db()
        assert len(run.runtime_info["source_access_checks"]) == 1


@pytest.mark.contract
@pytest.mark.django_db
def test_source_snapshot_settings_only_allow_project_admin_and_own_active_modules(session_client, workspace, workflow):
    project, _, module, _, _, _ = workflow
    outsider_project = Project.objects.create(name="Other", identifier="OT", workspace=workspace)
    outsider_module = Module.objects.create(name="Other module", project=outsider_project)
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/agent-settings/"
    body = {
        "action": "source_put",
        "module_id": str(outsider_module.id),
        "path": "app.py",
        "origin": "repository",
        "version": "commit",
        "content": "print('sample')",
        "revision": "0" * 64,
    }
    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.app.views.requirement.requests.post") as post:
            assert session_client.post(url, body, format="json").data["error"] == "invalid_source_module"
            assert not post.called
            body["module_id"] = str(module.id)
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"revision": "1" * 64, "entries": []}
            assert session_client.post(url, body, format="json").status_code == 200
            assert post.call_args.kwargs["json"]["project_id"] == str(project.id)
            assert post.call_args.kwargs["json"]["module_id"] == str(module.id)
    member = User.objects.create(email="source-member@example.test", username="source-member")
    WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
    ProjectMember.objects.create(project=project, member=member, role=15)
    session_client.force_authenticate(user=member)
    assert session_client.post(url, {"action": "source_list"}, format="json").status_code == 403


@pytest.mark.contract
@pytest.mark.django_db
def test_native_history_actions_require_project_admin_and_forward_actor(
    session_client, workspace, workflow, create_user
):
    project, _, _, _, _, _ = workflow
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/agent-settings/"
    payload = {"action": "read_file_history", "kind": "soul", "history_revision": "a" * 64}
    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.app.views.requirement.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"content": "older", "revision": "a" * 64}
            assert session_client.post(url, payload, format="json").status_code == 200
            sent = post.call_args.kwargs["json"]
            assert sent["actor_id"] == str(create_user.id) and sent["project_id"] == str(project.id)
            assert sent["history_revision"] == payload["history_revision"]
            post.return_value.json.return_value = {"connected": True, "model_revision": "b" * 64}
            probe = session_client.post(url, {"action": "test_model", "revision": "b" * 64}, format="json")
            assert probe.status_code == 200 and probe.data == {"connected": True, "model_revision": "b" * 64}
            assert post.call_args.kwargs["timeout"] == (5, 35)
            post.return_value.status_code = 409
            post.return_value.json.return_value = {"error": "native_history_conflict"}
            conflict = session_client.post(url, {"action": "file_history", "kind": "soul"}, format="json")
            assert conflict.status_code == 409 and conflict.data["error"] == "native_history_conflict"
            member = User.objects.create(email="history-member@example.test", username="history-member")
            WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
            ProjectMember.objects.create(project=project, member=member, role=15)
            session_client.force_authenticate(user=member)
            post.reset_mock()
            for action in ("file_history", "read_file_history", "write_file", "test_model"):
                assert session_client.post(url, {**payload, "action": action}, format="json").status_code == 403
            post.assert_not_called()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_agent_settings_and_permission_revocation_are_serialized(workspace, workflow, create_user):
    project, membership, _, _, _, _ = workflow
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/agent-settings/"
    entered, release, revoked = Event(), Event(), Event()

    def remote_settings(*_args, **_kwargs):
        entered.set()
        assert release.wait(5)
        return mock.Mock(status_code=200, json=lambda: {"content": "saved", "revision": "a" * 64})

    def edit():
        close_old_connections()
        client = APIClient()
        client.force_authenticate(user=User.objects.get(id=create_user.id))
        return client.post(url, {"action": "write_file", "kind": "soul"}, format="json").status_code

    def revoke():
        close_old_connections()
        ProjectMember.objects.filter(id=membership.id).update(is_active=False)
        revoked.set()

    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.app.views.requirement.requests.post", side_effect=remote_settings):
            with ThreadPoolExecutor(max_workers=2) as pool:
                editing = pool.submit(edit)
                assert entered.wait(5)
                revoking = pool.submit(revoke)
                try:
                    assert not revoked.wait(0.2)
                finally:
                    release.set()
                assert editing.result(timeout=5) == 200
                revoking.result(timeout=5)
    assert revoked.is_set()


@pytest.mark.contract
@pytest.mark.django_db(transaction=True)
def test_agent_settings_fail_closed_when_revocation_is_in_progress(workspace, workflow, create_user):
    project, membership, _, _, _, _ = workflow
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/agent-settings/"
    locked, release = Event(), Event()

    def revoke():
        close_old_connections()
        with transaction.atomic():
            ProjectMember.objects.filter(id=membership.id).update(is_active=False)
            locked.set()
            assert release.wait(5)

    client = APIClient()
    client.force_authenticate(user=create_user)
    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.app.views.requirement.requests.post") as post:
            with ThreadPoolExecutor(max_workers=1) as pool:
                revoking = pool.submit(revoke)
                assert locked.wait(5)
                try:
                    response = client.post(url, {"action": "write_file", "kind": "soul"}, format="json")
                    assert response.status_code == 409 and response.data["error"] == "project_busy"
                    post.assert_not_called()
                finally:
                    release.set()
                revoking.result(timeout=5)
            assert client.post(url, {"action": "read"}, format="json").status_code == 403


@pytest.mark.contract
@pytest.mark.django_db
def test_analysis_preserves_successful_source_read_audit(workflow, create_user):
    project, _, module, requirement, previous, _ = workflow
    run = RequirementRun(project=project, requirement=requirement, version=previous.version)
    run.save(created_by_id=create_user.id)
    source = {
        "id": "a" * 32,
        "module_id": str(module.id),
        "path": "src/query.py",
        "origin": "snapshot",
        "version": "commit-1",
        "sha256": "b" * 64,
        "start_line": 1,
        "end_line": 3,
        "total_lines": 3,
    }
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
        "runtime": {"engine": "hermes-native", "source_catalog_revision": "c" * 64, "source_reads": [source]},
    }

    def response_body(*_args, **_kwargs):
        check = {
            **{
                key: source[key]
                for key in ("module_id", "path", "origin", "version", "sha256", "start_line", "end_line")
            },
            "source_id": source["id"],
            "project_id": str(project.id),
            "run_id": str(run.id),
        }
        response = APIClient().post(
            "/api/internal/requirements/source-access/",
            check,
            format="json",
            HTTP_AUTHORIZATION="Bearer private-test-token",
        )
        assert response.status_code == 204
        return json.dumps(result).encode()

    with mock.patch.dict(
        "os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "private-test-token"}
    ):
        with mock.patch("plane.bgtasks.tasks.requests.post") as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 200
            response.raw.read.side_effect = response_body
            run_requirement_analysis(str(run.id))
    run.refresh_from_db()
    assert run.status == "completed"
    assert len(run.runtime_info["source_access_checks"]) == 1
    assert run.runtime_info["source_reads"] == [source]
    assert run.runtime_info["source_catalog_revision"] == "c" * 64


@pytest.mark.contract
@pytest.mark.django_db
@pytest.mark.parametrize("deactivate_during_call", [False, True])
def test_analysis_does_not_save_results_after_requester_is_deactivated(workflow, create_user, deactivate_during_call):
    project, _, module, requirement, previous, _ = workflow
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
    }

    def read_response(*args, **kwargs):
        User.objects.filter(id=create_user.id).update(is_active=False)
        return json.dumps(result).encode()

    if not deactivate_during_call:
        User.objects.filter(id=create_user.id).update(is_active=False)
    with mock.patch.dict("os.environ", {"PLANE_HERMES_URL": "http://hermes", "PLANE_HERMES_TOKEN": "test-token"}):
        with mock.patch("plane.bgtasks.tasks.requests.post") as post:
            response = post.return_value.__enter__.return_value
            response.status_code = 200
            response.raw.read.side_effect = read_response
            run_requirement_analysis(str(run.id))
            assert post.called is deactivate_during_call
    run.refresh_from_db()
    assert run.status == "failed" and run.error_code == "permission_changed"
    assert not run.proposals.exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_cross_project_requirement_is_not_accessible(session_client, workspace, workflow, create_user):
    _, _, _, requirement, _, _ = workflow
    other = Project.objects.create(name="Other", identifier="OT", workspace=workspace)
    ProjectMember.objects.create(project=other, member=create_user, role=20)
    response = session_client.get(
        f"/api/workspaces/{workspace.slug}/projects/{other.id}/requirements/{requirement.id}/"
    )
    assert response.status_code == 404


@pytest.mark.contract
@pytest.mark.django_db
def test_record_rejects_non_string_status(session_client, workspace, workflow):
    project, _, _, requirement, _, _ = workflow
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/records/"
    response = session_client.post(url, {"kind": "release", "details": {"status": []}}, format="json")
    assert response.status_code == 400


@pytest.mark.contract
@pytest.mark.django_db
def test_testing_and_release_require_current_handoff(session_client, workspace, workflow, create_user):
    project, _, _, requirement, _, proposal = workflow
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    test_task_url = base + "testing-task/"
    record_url = base + "records/"
    assert session_client.post(test_task_url, {"tester_id": str(create_user.id)}, format="json").status_code == 409
    assert (
        session_client.post(
            record_url, {"kind": "release", "details": {"status": "success", "version": "v1"}}, format="json"
        ).status_code
        == 409
    )
    response = session_client.post(
        record_url,
        {
            "kind": "development",
            "issue_id": str(proposal.issue_id),
            "details": {"status": "ready", "commit": "abc123", "test_url": "https://example.test/test"},
        },
        format="json",
    )
    assert response.status_code == 201, response.data
    response = session_client.post(test_task_url, {"tester_id": str(create_user.id)}, format="json")
    assert response.status_code == 201, response.data
    test_issue_id = response.data["issue_id"]
    test_description = Issue.objects.get(id=test_issue_id).description_html
    assert "abc123" in test_description and "https://example.test/test" in test_description
    assert "The source is visible." in test_description
    assert (
        session_client.post(test_task_url, {"tester_id": str(create_user.id)}, format="json").data["issue_id"]
        == test_issue_id
    )
    response = session_client.post(
        record_url, {"kind": "test_result", "issue_id": test_issue_id, "details": {"status": "passed"}}, format="json"
    )
    assert response.status_code == 201, response.data
    response = session_client.post(
        record_url, {"kind": "release", "details": {"status": "success", "version": "v1"}}, format="json"
    )
    assert response.status_code == 201, response.data
    assert (
        session_client.post(
            record_url, {"kind": "acceptance", "details": {"status": "passed"}}, format="json"
        ).status_code
        == 201
    )
    requirement.refresh_from_db()
    assert requirement.status == "completed"
    assert RequirementRecord.objects.filter(requirement=requirement, kind="test_task").count() == 1
    # A new handoff invalidates the prior test evidence.
    assert (
        session_client.post(
            record_url,
            {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}},
            format="json",
        ).status_code
        == 201
    )
    assert (
        session_client.post(
            record_url, {"kind": "release", "details": {"status": "success", "version": "v2"}}, format="json"
        ).status_code
        == 409
    )


@pytest.mark.contract
@pytest.mark.django_db
def test_feature_failure_creates_bug_and_requires_fix_handoff_and_retest(
    session_client, workspace, workflow, create_user
):
    project, _, module, requirement, _, proposal = workflow
    tester = User.objects.create(email="tester@example.test", username="tester")
    WorkspaceMember.objects.create(workspace=workspace, member=tester, role=15)
    ProjectMember.objects.create(project=project, member=tester, role=15)
    done = State.objects.create(name="Done", project=project, group="completed")
    todo = State.objects.create(name="Unstarted", project=project, group="unstarted")
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    record_url = base + "records/"
    handoff = {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}}
    assert session_client.post(record_url, handoff, format="json").status_code == 201
    created = session_client.post(
        base + "testing-task/",
        {"tester_id": str(tester.id), "development_issue_id": str(proposal.issue_id)},
        format="json",
    )
    assert created.status_code == 201, created.data
    test_issue_id = created.data["issue_id"]
    session_client.force_authenticate(user=tester)
    failure = {
        "kind": "test_result",
        "issue_id": test_issue_id,
        "details": {"status": "failed", "notes": "Expected source; actual result is empty", "request_id": "round-1"},
    }
    first = session_client.post(record_url, failure, format="json")
    assert first.status_code == 201, first.data
    bug = Issue.objects.get(id=first.data["bug_issue_id"])
    assert bug.parent_id == proposal.issue_id
    assert IssueAssignee.objects.filter(issue=bug, assignee=create_user).exists()
    assert bug.labels.filter(name="Bug", project=project).exists()
    assert IssueAssignee.objects.filter(issue_id=test_issue_id, assignee=tester).exists()
    assert IssueRelation.objects.filter(issue=bug, related_issue_id=test_issue_id).exists()
    assert ModuleIssue.objects.filter(issue=bug, module=module).exists()
    second = session_client.post(record_url, failure, format="json")
    assert second.status_code == 200 and second.data["bug_issue_id"] == str(bug.id)
    assert RequirementRecord.objects.filter(requirement=requirement, kind="bug").count() == 1
    passed = {"kind": "test_result", "issue_id": test_issue_id, "details": {"status": "passed"}}
    assert session_client.post(record_url, passed, format="json").data["error"] == "bug_fix_required"
    test_issue = Issue.objects.get(id=test_issue_id)
    test_issue.state = done
    test_issue.save()
    session_client.force_authenticate(user=create_user)
    assert session_client.post(record_url, handoff, format="json").data["error"] == "bug_fix_required"
    bug.state = done
    bug.save()
    session_client.force_authenticate(user=tester)
    assert session_client.post(record_url, passed, format="json").data["error"] == "bug_handoff_required"
    session_client.force_authenticate(user=create_user)
    assert session_client.post(record_url, handoff, format="json").status_code == 201
    test_issue.refresh_from_db()
    assert test_issue.state == todo
    assert IssueComment.objects.filter(issue=test_issue, actor=create_user, comment_html__contains="复测").exists()
    assert session_client.post(record_url, handoff, format="json").status_code == 201
    assert IssueComment.objects.filter(issue=test_issue, actor=create_user, comment_html__contains="复测").count() == 1
    session_client.force_authenticate(user=tester)
    assert session_client.get(base).data["test_progress"][str(proposal.issue_id)] == "ready"
    assert session_client.post(record_url, passed, format="json").status_code == 201
    test_issue.refresh_from_db()
    assert test_issue.state == done
    detail = session_client.get(base).data
    assert detail["test_progress"][str(proposal.issue_id)] == "passed"
    session_client.force_authenticate(user=create_user)
    assert session_client.post(record_url, handoff, format="json").status_code == 201
    test_issue.refresh_from_db()
    assert test_issue.state == todo
    assert session_client.get(base).data["test_progress"][str(proposal.issue_id)] == "ready"


@pytest.mark.contract
@pytest.mark.django_db
def test_failure_is_preserved_if_developer_becomes_inactive(session_client, workspace, workflow, create_user):
    project, _, _, requirement, _, proposal = workflow
    tester = User.objects.create(email="tester-inactive-owner@example.test", username="tester-inactive-owner")
    WorkspaceMember.objects.create(workspace=workspace, member=tester, role=15)
    ProjectMember.objects.create(project=project, member=tester, role=15)
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    assert (
        session_client.post(
            base + "records/",
            {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}},
            format="json",
        ).status_code
        == 201
    )
    test_task = session_client.post(
        base + "testing-task/",
        {"tester_id": str(tester.id), "development_issue_id": str(proposal.issue_id)},
        format="json",
    ).data["issue_id"]
    create_user.is_active = False
    create_user.save(update_fields=["is_active"])
    session_client.force_authenticate(user=tester)
    failure = session_client.post(
        base + "records/",
        {
            "kind": "test_result",
            "issue_id": test_task,
            "details": {"status": "failed", "notes": "Incorrect result", "request_id": "inactive-owner"},
        },
        format="json",
    )
    assert failure.status_code == 201, failure.data
    bug_id = failure.data["bug_issue_id"]
    assert not IssueAssignee.objects.filter(issue_id=bug_id).exists()
    detail = session_client.get(base).data
    bug_record = next(item for item in detail["records"] if item["kind"] == "bug")
    assert bug_record["details"]["assignee_required"] == "true"
    IssueAssignee.objects.create(issue_id=bug_id, project=project, assignee=tester)
    detail = session_client.get(base).data
    bug_record = next(item for item in detail["records"] if item["kind"] == "bug")
    assert bug_record["details"]["assignee_required"] == "false"


@pytest.mark.contract
@pytest.mark.django_db
def test_assigned_developer_can_create_own_feature_test_task(session_client, workspace, workflow):
    project, _, module, requirement, _, proposal = workflow
    developer = User.objects.create(email="developer-test-task@example.test", username="developer-test-task")
    outsider = User.objects.create(email="other-test-task@example.test", username="other-test-task")
    for member in (developer, outsider):
        WorkspaceMember.objects.create(workspace=workspace, member=member, role=15)
        ProjectMember.objects.create(project=project, member=member, role=15)
    module.lead = developer
    module.save()
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    session_client.force_authenticate(user=developer)
    assert (
        session_client.post(
            base + "records/",
            {"kind": "development", "issue_id": str(proposal.issue_id), "details": {"status": "ready"}},
            format="json",
        ).status_code
        == 201
    )
    data = {"tester_id": str(outsider.id), "development_issue_id": str(proposal.issue_id)}
    session_client.force_authenticate(user=outsider)
    assert session_client.post(base + "testing-task/", data, format="json").status_code == 403
    session_client.force_authenticate(user=developer)
    response = session_client.post(base + "testing-task/", data, format="json")
    assert response.status_code == 201, response.data
    assert IssueAssignee.objects.filter(issue_id=response.data["issue_id"], assignee=outsider).exists()


@pytest.mark.contract
@pytest.mark.django_db
def test_features_test_independently_and_all_must_pass_before_release(session_client, workspace, workflow, create_user):
    project, _, module, requirement, run, first = workflow
    second = RequirementProposal.objects.create(
        project=project,
        run=run,
        module=module,
        draft_key="F2",
        title="Other feature",
        source_refs=first.source_refs,
        acceptance_criteria=["Other feature works"],
    )
    confirm = {"expected_revisions": {str(first.id): first.revision, str(second.id): second.revision}}
    assert session_client.post(confirm_url(workspace, workflow), confirm, format="json").status_code == 200
    first.refresh_from_db()
    second.refresh_from_db()
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
    records = base + "records/"
    testing = base + "testing-task/"
    assert (
        session_client.post(
            records,
            {"kind": "development", "issue_id": str(first.issue_id), "details": {"status": "ready"}},
            format="json",
        ).status_code
        == 201
    )
    task = session_client.post(
        testing, {"tester_id": str(create_user.id), "development_issue_id": str(first.issue_id)}, format="json"
    )
    assert task.status_code == 201, task.data
    test_id = task.data["issue_id"]
    blocked = {"kind": "test_result", "issue_id": test_id, "details": {"status": "blocked"}}
    assert session_client.post(records, blocked, format="json").status_code == 201
    assert not RequirementRecord.objects.filter(requirement=requirement, kind="bug").exists()
    assert session_client.get(base).data["test_progress"][str(first.issue_id)] == "blocked"
    assert (
        session_client.post(
            records, {"kind": "test_result", "issue_id": test_id, "details": {"status": "passed"}}, format="json"
        ).status_code
        == 201
    )
    release = {"kind": "release", "details": {"status": "success", "version": "v1"}}
    assert session_client.post(records, release, format="json").status_code == 409
    assert (
        session_client.post(
            records,
            {"kind": "development", "issue_id": str(second.issue_id), "details": {"status": "ready"}},
            format="json",
        ).status_code
        == 201
    )
    task2 = session_client.post(
        testing, {"tester_id": str(create_user.id), "development_issue_id": str(second.issue_id)}, format="json"
    )
    assert task2.status_code == 201 and task2.data["issue_id"] != test_id
    assert (
        session_client.post(
            records,
            {"kind": "test_result", "issue_id": task2.data["issue_id"], "details": {"status": "passed"}},
            format="json",
        ).status_code
        == 201
    )
    assert session_client.post(records, release, format="json").status_code == 201


@pytest.mark.contract
@pytest.mark.django_db
def test_current_assignee_can_transfer_with_audit(session_client, workspace, workflow, create_user):
    project, _, module, requirement, _, proposal = workflow
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    target = User.objects.create(email="target@example.test", username="target")
    WorkspaceMember.objects.create(workspace=workspace, member=target, role=15)
    ProjectMember.objects.create(project=project, member=target, role=15)
    url = (
        f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
        f"proposals/{proposal.id}/transfer/"
    )
    response = session_client.post(url, {"assignee_id": str(target.id), "reason": "Wrong assignment"}, format="json")
    assert response.status_code == 200, response.data
    assert IssueAssignee.objects.filter(issue_id=proposal.issue_id, assignee=target).exists()
    assert not IssueAssignee.objects.filter(issue_id=proposal.issue_id, assignee=create_user).exists()
    assert RequirementRecord.objects.filter(
        requirement=requirement, kind="transfer", details__to=str(target.id)
    ).exists()
    module.refresh_from_db()
    assert module.lead_id == create_user.id
