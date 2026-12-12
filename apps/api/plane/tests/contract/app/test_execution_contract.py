# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import uuid

import pytest

from plane.db.models import Issue, ProjectMember, User, WorkspaceMember
from plane.tests.contract.app.test_requirement_workflow import confirm_data, confirm_url
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow

_execution_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)


@pytest.fixture(autouse=True)
def _configure_origin(settings):
    settings.WEB_URL = "http://testserver"
    settings.APP_BASE_URL = "http://testserver"


@pytest.mark.contract
@pytest.mark.django_db
def test_unconfigured_execution_has_no_fake_runs_or_arbitrary_commands(session_client, workspace, workflow):
    project, _, _, _, _, proposal = workflow
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/execution/"
    response = session_client.get(base + "capabilities/")
    assert response.status_code == 200
    assert {item["adapter"] for item in response.data["capabilities"]} == {"codex", "claude-code", "test"}
    assert all(not item["available"] and not item["can_start"] for item in response.data["capabilities"])
    assert (
        session_client.post(confirm_url(workspace, workflow), confirm_data(workflow), format="json").status_code == 200
    )
    proposal.refresh_from_db()
    count = Issue.objects.filter(project=project).count()
    payload = {
        "issue_id": str(proposal.issue_id),
        "kind": "development",
        "adapter": "codex",
        "configuration_version": "1",
        "idempotency_key": str(uuid.uuid4()),
    }
    for _ in range(2):
        unavailable = session_client.post(base + "runs/", payload, format="json")
        assert unavailable.status_code == 409 and unavailable.data["error"] == "execution_unavailable"
    assert Issue.objects.filter(project=project).count() == count
    assert session_client.post(base + "runs/", {**payload, "command": "unsafe"}, format="json").status_code == 400
    assert session_client.post(base + "runs/", {**payload, "adapter": "simulation"}, format="json").status_code == 400
    assert session_client.get(base + f"runs/{uuid.uuid4()}/").status_code == 404
    assert session_client.post(base + f"runs/{uuid.uuid4()}/cancel/", {}, format="json").status_code == 404
    user = User.objects.create(email="unassigned@example.test", username="unassigned")
    WorkspaceMember.objects.create(workspace=workspace, member=user, role=15)
    ProjectMember.objects.create(project=project, member=user, role=15)
    session_client.force_authenticate(user=user)
    assert session_client.post(base + "runs/", payload, format="json").status_code == 403
