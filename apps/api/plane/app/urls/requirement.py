# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.urls import path

from plane.app.views.execution import ExecutionCapabilitiesEndpoint, ExecutionRunEndpoint, ExecutionRunsEndpoint
from plane.app.views.requirement import (
    RequirementAgentSettingsEndpoint,
    RequirementConfirmEndpoint,
    RequirementEndpoint,
    RequirementMemoryAccessEndpoint,
    RequirementProposalEndpoint,
    RequirementRecordEndpoint,
    RequirementRunEndpoint,
    RequirementSourceAccessEndpoint,
    RequirementStageTaskEndpoint,
    RequirementTestingTaskEndpoint,
    RequirementTransferEndpoint,
    RequirementVersionEndpoint,
    RequirementWorkflowSettingsEndpoint,
)
from plane.app.views.requirement_clarification import (
    RequirementClarificationActionEndpoint,
    RequirementClarificationEndpoint,
    RequirementClarificationInitializeEndpoint,
)


base = "workspaces/<str:slug>/projects/<uuid:project_id>/requirements/"
execution_base = "workspaces/<str:slug>/projects/<uuid:project_id>/execution/"
urlpatterns = [
    path(execution_base + "capabilities/", ExecutionCapabilitiesEndpoint.as_view()),
    path(execution_base + "runs/", ExecutionRunsEndpoint.as_view()),
    path(execution_base + "runs/<uuid:run_id>/", ExecutionRunEndpoint.as_view()),
    path(execution_base + "runs/<uuid:run_id>/<str:section>/", ExecutionRunEndpoint.as_view()),
    path("internal/requirements/source-access/", RequirementSourceAccessEndpoint.as_view()),
    path("internal/requirements/memory-access/", RequirementMemoryAccessEndpoint.as_view()),
    path(base + "agent-settings/", RequirementAgentSettingsEndpoint.as_view()),
    path(base + "workflow-settings/", RequirementWorkflowSettingsEndpoint.as_view()),
    path(base, RequirementEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/", RequirementEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/versions/", RequirementVersionEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/versions/<uuid:version_id>/download/", RequirementVersionEndpoint.as_view()),
    path(
        base + "<uuid:requirement_id>/versions/<uuid:version_id>/preview/",
        RequirementVersionEndpoint.as_view(),
        {"preview": True},
    ),
    path(base + "<uuid:requirement_id>/runs/", RequirementRunEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/runs/<uuid:run_id>/proposals/", RequirementProposalEndpoint.as_view()),
    path(
        base + "<uuid:requirement_id>/runs/<uuid:run_id>/proposals/<uuid:proposal_id>/",
        RequirementProposalEndpoint.as_view(),
    ),
    path(base + "<uuid:requirement_id>/runs/<uuid:run_id>/confirm/", RequirementConfirmEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/clarifications/", RequirementClarificationEndpoint.as_view()),
    path(
        base + "<uuid:requirement_id>/clarifications/<uuid:clarification_id>/actions/",
        RequirementClarificationActionEndpoint.as_view(),
    ),
    path(
        base + "<uuid:requirement_id>/runs/<uuid:run_id>/clarifications/initialize/",
        RequirementClarificationInitializeEndpoint.as_view(),
    ),
    path(base + "<uuid:requirement_id>/testing-task/", RequirementTestingTaskEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/stage-task/", RequirementStageTaskEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/records/", RequirementRecordEndpoint.as_view()),
    path(base + "<uuid:requirement_id>/proposals/<uuid:proposal_id>/transfer/", RequirementTransferEndpoint.as_view()),
]
