# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.db.models import Project, Requirement
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow

_listing_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)


@pytest.mark.contract
@pytest.mark.django_db
def test_listing_searches_past_200_and_pages_without_duplicates(session_client, workspace, workflow, create_user):
    project, _, _, _, _, _ = workflow
    Requirement.objects.bulk_create(
        [
            Requirement(project=project, workspace=workspace, title=f"Requirement {index:03d}", created_by=create_user)
            for index in range(201)
        ]
    )
    url = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/"
    result = session_client.get(url, {"search": "Requirement 000", "limit": 50})
    assert result.status_code == 200 and result.data["total"] == 1
    assert result.data["items"][0]["title"] == "Requirement 000"
    Requirement.objects.filter(project=project, title="Requirement 000").update(status="completed")
    filtered = session_client.get(url, {"status": "completed", "limit": 50})
    assert filtered.status_code == 200 and filtered.data["total"] == 1
    assert filtered.data["items"][0]["title"] == "Requirement 000"
    ids, cursor = [], None
    while True:
        query = {"limit": 50}
        if cursor:
            query["cursor"] = cursor
        result = session_client.get(url, query)
        assert result.status_code == 200 and result.data["total"] == 202
        ids.extend(item["id"] for item in result.data["items"])
        cursor = result.data["next_cursor"]
        if not cursor:
            break
    assert len(ids) == len(set(ids)) == 202
    other = Project.objects.create(name="Other", identifier="NO", workspace=workspace)
    forbidden = f"/api/workspaces/{workspace.slug}/projects/{other.id}/requirements/"
    assert session_client.get(forbidden, {"search": "Requirement", "limit": 50}).status_code == 403
