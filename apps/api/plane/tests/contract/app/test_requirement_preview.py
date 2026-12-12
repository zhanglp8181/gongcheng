# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
from io import BytesIO
from unittest import mock
from zipfile import ZipFile

import pytest

from plane.db.models import Project, ProjectMember, Requirement, User, WorkspaceMember
from plane.tests.contract.app.test_requirement_workflow import workflow as _shared_workflow

_preview_workflow = pytest.fixture(name="workflow")(_shared_workflow.__wrapped__)


@pytest.mark.contract
@pytest.mark.django_db
def test_preview_validates_original_bytes_and_archive_limits(session_client, workspace, workflow):
    project, _, _, requirement, run, _ = workflow
    version = run.version
    file = BytesIO()
    with ZipFile(file, "w") as archive:
        archive.writestr("word/document.xml", "<document><p>Test</p></document>")
        archive.writestr("word/media/image.png", b"image")
    data = file.getvalue()
    version.filename = "sample.docx"
    version.size = len(data)
    version.sha256 = hashlib.sha256(data).hexdigest()
    version.save(update_fields=["filename", "size", "sha256"])
    url = (
        f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/{requirement.id}/"
        f"versions/{version.id}/preview/"
    )
    with mock.patch("plane.app.views.requirement.S3Storage") as storage:
        storage.return_value.s3_client.get_object.side_effect = lambda **kwargs: {"Body": BytesIO(data)}
        response = session_client.get(url)
        assert response.status_code == 200 and response.content == data
        assert response["Cache-Control"] == "private, no-store"
        downloaded = session_client.get(url.replace("preview/", "download/"))
        assert downloaded.status_code == 200
        assert hashlib.sha256(b"".join(downloaded.streaming_content)).hexdigest() == version.sha256
        assert downloaded["Cache-Control"] == "private, no-store"
        storage.return_value.s3_client.get_object.side_effect = lambda **kwargs: {"Body": BytesIO(b"different")}
        assert session_client.get(url).data["error"] == "document_integrity_error"
        assert session_client.get(url.replace("preview/", "download/")).data["error"] == "document_integrity_error"

        invalid = BytesIO()
        with ZipFile(invalid, "w") as archive:
            for number in range(3001):
                archive.writestr(str(number), b"")
        oversized = invalid.getvalue()
        version.size = len(oversized)
        version.sha256 = hashlib.sha256(oversized).hexdigest()
        version.save(update_fields=["size", "sha256"])
        storage.return_value.s3_client.get_object.side_effect = lambda **kwargs: {"Body": BytesIO(oversized)}
        response = session_client.get(url)
        assert response.status_code == 400 and response.data["error"] == "document_preview_unsafe"


@pytest.mark.contract
@pytest.mark.django_db
def test_preview_and_download_reject_other_projects_and_requirement_versions(
    session_client, workspace, workflow, create_user
):
    project, _, _, requirement, run, _ = workflow
    base = f"/api/workspaces/{workspace.slug}/projects/{project.id}/requirements/"
    other_project = Project.objects.create(name="Other", identifier="OT", workspace=workspace)
    ProjectMember.objects.create(project=other_project, member=create_user, role=20)
    other_requirement = Requirement.objects.create(project=project, title="Other requirement")
    outsider = User.objects.create(email="preview-outsider@example.test", username="preview-outsider")
    WorkspaceMember.objects.create(workspace=workspace, member=outsider, role=15)
    ProjectMember.objects.create(project=other_project, member=outsider, role=15)
    with mock.patch("plane.app.views.requirement.S3Storage") as storage:
        for action in ("preview", "download"):
            wrong_project = (
                f"/api/workspaces/{workspace.slug}/projects/{other_project.id}/requirements/"
                f"{requirement.id}/versions/{run.version_id}/{action}/"
            )
            wrong_requirement = base + f"{other_requirement.id}/versions/{run.version_id}/{action}/"
            assert session_client.get(wrong_project).status_code == 404
            assert session_client.get(wrong_requirement).status_code == 404
            session_client.force_authenticate(user=outsider)
            assert session_client.get(base + f"{requirement.id}/versions/{run.version_id}/{action}/").status_code == 403
            session_client.force_authenticate(user=create_user)
        storage.assert_not_called()
