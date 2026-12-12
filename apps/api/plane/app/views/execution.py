# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Reserved execution contract: no runner is installed or invoked here."""

import uuid

from django.shortcuts import get_object_or_404
from rest_framework.response import Response

from plane.app.views.base import BaseAPIView
from plane.app.views.requirement import RequirementPermission
from plane.db.models import Issue, IssueAssignee, RequirementProposal, RequirementRecord

ADAPTERS = {"codex": "development", "claude-code": "development", "test": "testing"}


class ExecutionCapabilitiesEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def get(self, request, slug, project_id):
        return Response(
            {
                "version": 1,
                "capabilities": [
                    {
                        "kind": kind,
                        "adapter": adapter,
                        "available": False,
                        "can_start": False,
                        "reason": "adapter_not_configured",
                    }
                    for adapter, kind in ADAPTERS.items()
                ],
            }
        )


class ExecutionRunsEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id):
        permitted = {"issue_id", "kind", "adapter", "configuration_version", "idempotency_key"}
        if set(request.data) - permitted:
            return Response({"error": "unexpected_execution_fields"}, status=400)
        kind, adapter = request.data.get("kind"), request.data.get("adapter")
        version, key = request.data.get("configuration_version"), request.data.get("idempotency_key")
        if (
            not isinstance(adapter, str)
            or adapter not in ADAPTERS
            or ADAPTERS.get(adapter) != kind
            or not isinstance(version, str)
            or not version.strip()
            or len(version) > 100
            or not isinstance(key, str)
            or not key.strip()
            or len(key) > 100
        ):
            return Response({"error": "invalid_execution_request"}, status=400)
        try:
            issue_id = uuid.UUID(str(request.data.get("issue_id")))
        except (ValueError, TypeError):
            return Response({"error": "invalid_issue"}, status=400)
        issue = get_object_or_404(Issue, id=issue_id, project_id=project_id, workspace__slug=slug)
        if not IssueAssignee.objects.filter(issue=issue, assignee=request.user).exists():
            return Response({"error": "issue_assignee_required"}, status=403)
        linked = (
            RequirementProposal.objects.filter(issue=issue, run__confirmed_at__isnull=False).exists()
            if kind == "development"
            else RequirementRecord.objects.filter(issue=issue, kind="test_task").exists()
        )
        if not linked:
            return Response({"error": "unsupported_execution_issue"}, status=400)
        return Response(
            {"error": "execution_unavailable", "reason": "adapter_not_configured", "request_id": str(uuid.uuid4())},
            status=409,
        )


class ExecutionRunEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def get(self, request, slug, project_id, run_id, section=None):
        return Response({"error": "execution_not_found"}, status=404)

    def post(self, request, slug, project_id, run_id, section=None):
        if section != "cancel":
            return Response({"error": "execution_not_found"}, status=404)
        return Response({"error": "execution_not_found"}, status=404)
