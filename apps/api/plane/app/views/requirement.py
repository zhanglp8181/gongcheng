# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import hashlib
import hmac
import json
import os
import re
import uuid
from html import escape
from io import BytesIO
from pathlib import PurePath
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

import requests
from django.core.serializers.json import DjangoJSONEncoder
from django.db import OperationalError, transaction
from django.db.models import Max, Q
from django.http import FileResponse, HttpResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from plane.app.serializers.issue import IssueCommentSerializer, IssueCreateSerializer
from plane.app.services.requirements.clarification import (
    blocking_payload,
    blocking_questions,
    is_reviewer,
    seed_run_questions,
)
from plane.app.services.requirements.document import MAX_ARCHIVE_BYTES, MAX_ARCHIVE_ENTRIES, MAX_FILE_BYTES
from plane.app.services.requirements.agent_memory_io import NativeMemoryError, read_native_memory, write_native_memory
from plane.app.services.requirements.agent_memory_state import (
    MemoryStateError,
    inspect_memory_conflict_locked,
    prepare_project_memory,
    project_memory_revision,
    record_admin_edit_locked,
    resolve_memory_conflict_locked,
)
from plane.app.services.requirements.result import InvalidProposal, validate_result
from plane.app.views.base import BaseAPIView
from plane.bgtasks.issue_activities_task import issue_activity
from plane.bgtasks.issue_description_version_task import issue_description_version_task
from plane.bgtasks.tasks import _still_authorized, parse_requirement_version, run_requirement_analysis
from plane.bgtasks.webhook_task import model_activity
from plane.db.models import (
    Issue,
    IssueAssignee,
    IssueRelation,
    Label,
    Module,
    ModuleIssue,
    Project,
    ProjectMember,
    Requirement,
    RequirementClarification,
    RequirementProposal,
    RequirementRecord,
    RequirementRun,
    RequirementVersion,
    RequirementWorkflowSettings,
    State,
    User,
    WorkspaceMember,
)
from plane.settings.storage import S3Storage
from plane.utils.host import base_host


class RequirementPermission(BasePermission):
    def has_permission(self, request, view):
        if not request.user.is_authenticated or not request.user.is_active:
            return False
        return (
            ProjectMember.objects.filter(
                project_id=view.project_id,
                workspace__slug=view.workspace_slug,
                member=request.user,
                is_active=True,
                role__gte=15,
            ).exists()
            and WorkspaceMember.objects.filter(
                workspace__slug=view.workspace_slug,
                member=request.user,
                is_active=True,
            ).exists()
        )


class RequirementSerializer(serializers.ModelSerializer):
    class Meta:
        model = Requirement
        fields = ["id", "title", "background", "target_date", "status", "created_by", "created_at"]
        read_only_fields = ["id", "status", "created_by", "created_at"]


class VersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = RequirementVersion
        fields = [
            "id",
            "number",
            "filename",
            "sha256",
            "size",
            "parse_status",
            "parse_error",
            "fragments",
            "created_at",
        ]
        read_only_fields = fields


class ProposalSerializer(serializers.ModelSerializer):
    module_id = serializers.UUIDField(allow_null=True, required=False)

    class Meta:
        model = RequirementProposal
        fields = [
            "id",
            "draft_key",
            "title",
            "description",
            "module_id",
            "source_refs",
            "acceptance_criteria",
            "dependency_keys",
            "open_questions",
            "revision",
            "issue_id",
        ]
        read_only_fields = ["id", "revision", "issue_id"]


_DATE_PATTERN = r"(?:\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日|\d{4}[-/]\d{1,2}[-/]\d{1,2})"
_STANDALONE_DATE_PATTERN = re.compile(_DATE_PATTERN)
_CONDITION_PATTERN = re.compile(
    _DATE_PATTERN + r"|\d{1,3}\s*(?:周岁|岁)(?:及以上|以上|以下|以内)?"
    r"|(?:不少于|不低于|不得少于|至少|不超过|不得超过|大于|小于|超过)\s*"
    r"\d[\d,.]*(?:\s*(?:周岁|岁|%|％|人|次|天|日|月|年))?"
)


def _normalize_condition(value):
    value = re.sub(r"\s+", "", value)

    def date(match):
        return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"

    value = re.sub(r"(\d{4})年(\d{1,2})月(\d{1,2})日", date, value)
    return re.sub(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", date, value)


class RunSerializer(serializers.ModelSerializer):
    proposals = ProposalSerializer(many=True, read_only=True)
    quality_warnings = serializers.SerializerMethodField()

    def get_quality_warnings(self, run):
        if run.status != "completed" or not run.version_id or not isinstance(run.version.fragments, list):
            return []
        evidence = {}
        for proposal in run.proposals.all():
            criteria = "".join(
                _normalize_condition(value) for value in proposal.acceptance_criteria or [] if isinstance(value, str)
            )
            for ref in proposal.source_refs or []:
                if isinstance(ref, dict) and isinstance(ref.get("locator"), str) and isinstance(ref.get("text"), str):
                    evidence.setdefault(ref["locator"], []).append((_normalize_condition(ref["text"]), criteria))
        warnings = []
        for fragment in run.version.fragments:
            if not isinstance(fragment, dict):
                continue
            locator, text = fragment.get("locator"), fragment.get("text")
            if not isinstance(locator, str) or not isinstance(text, str):
                continue
            # Standalone dates are often table cells (for example, birth dates).
            # Without surrounding context they are not useful requirement warnings.
            if _STANDALONE_DATE_PATTERN.fullmatch(text.strip()):
                continue
            conditions = list(dict.fromkeys(match.group(0) for match in _CONDITION_PATTERN.finditer(text)))
            missing = [
                condition
                for condition in conditions
                if not any(
                    _normalize_condition(condition) in quote and _normalize_condition(condition) in criteria
                    for quote, criteria in evidence.get(locator, [])
                )
            ]
            if missing:
                warnings.append({"locator": locator, "text": text[:350], "conditions": missing[:10]})
                if len(warnings) >= 20:
                    break
        return warnings

    class Meta:
        model = RequirementRun
        fields = [
            "id",
            "version_id",
            "status",
            "started_at",
            "finished_at",
            "error_code",
            "open_questions",
            "runtime_info",
            "quality_warnings",
            "confirmed_at",
            "confirmed_by_id",
            "proposals",
            "created_at",
        ]
        read_only_fields = fields


class RequirementEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def get(self, request, slug, project_id, requirement_id=None):
        base = Requirement.objects.filter(project_id=project_id, workspace__slug=slug)
        if requirement_id is None:
            if any(name in request.query_params for name in ("limit", "cursor", "search", "status")):
                try:
                    limit = int(request.query_params.get("limit", 50))
                except ValueError:
                    return Response({"error": "invalid_page"}, status=400)
                search = request.query_params.get("search", "").strip()
                workflow_status = request.query_params.get("status", "")
                if (
                    limit < 1
                    or limit > 100
                    or len(search) > 255
                    or workflow_status
                    not in {"", "draft", "development", "testing", "release", "acceptance", "completed"}
                ):
                    return Response({"error": "invalid_page"}, status=400)
                if search:
                    base = base.filter(title__icontains=search)
                if workflow_status:
                    base = base.filter(status=workflow_status)
                total = base.count()
                cursor = request.query_params.get("cursor")
                if cursor:
                    try:
                        cursor_id = uuid.UUID(cursor)
                    except (ValueError, TypeError):
                        return Response({"error": "invalid_cursor"}, status=400)
                    anchor = base.filter(id=cursor_id).only("id", "created_at").first()
                    if not anchor:
                        return Response({"error": "invalid_cursor"}, status=400)
                    base = base.filter(
                        Q(created_at__lt=anchor.created_at) | Q(created_at=anchor.created_at, id__lt=anchor.id)
                    )
                rows = list(base.order_by("-created_at", "-id")[: limit + 1])
                items = rows[:limit]
                return Response(
                    {
                        "items": RequirementSerializer(items, many=True).data,
                        "total": total,
                        "next_cursor": str(items[-1].id) if len(rows) > limit else None,
                    }
                )
            return Response(RequirementSerializer(base[:200], many=True).data)
        requirement = get_object_or_404(base, id=requirement_id)
        result = dict(RequirementSerializer(requirement).data)
        result["versions"] = VersionSerializer(requirement.versions.all(), many=True).data
        result["runs"] = RunSerializer(
            requirement.runs.select_related("version").prefetch_related("proposals").all(), many=True
        ).data
        result["records"] = list(
            requirement.records.values("id", "kind", "issue_id", "details", "created_at", "created_by_id")
        )
        assigned_kinds = {"bug", "release_task", "acceptance_task"}
        task_ids = [
            item["issue_id"] for item in result["records"] if item["kind"] in assigned_kinds and item["issue_id"]
        ]
        if task_ids:
            active_project_members = ProjectMember.objects.filter(
                project_id=project_id, is_active=True, role__gte=15
            ).values_list("member_id", flat=True)
            active_workspace_members = WorkspaceMember.objects.filter(
                workspace_id=requirement.workspace_id, is_active=True
            ).values_list("member_id", flat=True)
            assigned_tasks = set(
                IssueAssignee.objects.filter(
                    issue_id__in=task_ids,
                    assignee__is_active=True,
                    assignee_id__in=active_project_members,
                )
                .filter(assignee_id__in=active_workspace_members)
                .values_list("issue_id", flat=True)
            )
            for item in result["records"]:
                if item["kind"] in assigned_kinds and item["issue_id"]:
                    item["details"] = {
                        **item["details"],
                        "assignee_required": "false" if item["issue_id"] in assigned_tasks else "true",
                    }
        result["test_progress"] = _test_progress(requirement, _development_issues(requirement))
        return Response(result)

    def post(self, request, slug, project_id):
        serializer = RequirementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = get_object_or_404(Project, id=project_id, workspace__slug=slug)
        instance = Requirement(project=project, **serializer.validated_data)
        instance.save(created_by_id=request.user.id)
        return Response(RequirementSerializer(instance).data, status=status.HTTP_201_CREATED)


def _may_review(request, requirement):
    return (
        requirement.created_by_id == request.user.id
        or ProjectMember.objects.filter(
            project_id=requirement.project_id,
            member=request.user,
            is_active=True,
            role=20,
        ).exists()
    )


def _project_admin(request, project_id):
    return ProjectMember.objects.filter(project_id=project_id, member=request.user, is_active=True, role=20).exists()


def _eligible_member(project_id, workspace_id, member_id):
    return (
        User.objects.select_for_update(of=("self",), no_key=True).filter(id=member_id, is_active=True).exists()
        and WorkspaceMember.objects.select_for_update(of=("self",), no_key=True)
        .filter(workspace_id=workspace_id, member_id=member_id, is_active=True)
        .exists()
        and ProjectMember.objects.select_for_update(of=("self",), no_key=True)
        .filter(project_id=project_id, member_id=member_id, is_active=True, role__gte=15)
        .exists()
    )


def _workflow_settings_payload(settings):
    return {
        "revision": settings.revision if settings else 0,
        "tester_id": str(settings.tester_id) if settings and settings.tester_id else None,
        "release_owner_id": str(settings.release_owner_id) if settings and settings.release_owner_id else None,
        "acceptance_owner_id": str(settings.acceptance_owner_id) if settings and settings.acceptance_owner_id else None,
    }


class RequirementWorkflowSettingsEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def get(self, request, slug, project_id):
        settings = RequirementWorkflowSettings.objects.filter(project_id=project_id, workspace__slug=slug).first()
        return Response(_workflow_settings_payload(settings))

    def post(self, request, slug, project_id):
        if not _project_admin(request, project_id):
            return Response({"error": "project_admin_required"}, status=403)
        with transaction.atomic():
            project = get_object_or_404(
                Project.objects.select_for_update(of=("self",), no_key=True), id=project_id, workspace__slug=slug
            )
            settings = (
                RequirementWorkflowSettings.objects.select_for_update(of=("self",), no_key=True)
                .filter(project=project)
                .first()
            )
            before = _workflow_settings_payload(settings)
            if request.data.get("revision") != before["revision"]:
                return Response({"error": "workflow_settings_changed"}, status=409)
            values = {}
            for name in ("tester_id", "release_owner_id", "acceptance_owner_id"):
                raw = request.data.get(name)
                if not raw and name == "tester_id":
                    values[name] = None
                    continue
                try:
                    member_id = uuid.UUID(str(raw))
                except (ValueError, TypeError):
                    return Response({"error": "workflow_role_required"}, status=400)
                if not _eligible_member(project_id, project.workspace_id, member_id):
                    return Response({"error": "assignee_not_project_member"}, status=400)
                values[name] = member_id
            if settings is None:
                settings = RequirementWorkflowSettings(project=project, revision=1)
            else:
                settings.revision += 1
            for name, member_id in values.items():
                setattr(settings, name, member_id)
            after = _workflow_settings_payload(settings)
            settings.history = [
                *settings.history,
                {"actor_id": str(request.user.id), "at": timezone.now().isoformat(), "before": before, "after": after},
            ]
            if before["revision"] == 0:
                settings.save(created_by_id=request.user.id)
            else:
                settings.updated_by_id = request.user.id
                settings.save(disable_auto_set_user=True)
            return Response(after)


def _development_issues(requirement):
    return list(
        Issue.objects.filter(
            requirement_proposal__run__requirement=requirement,
            requirement_proposal__run__confirmed_at__isnull=False,
        ).select_related("state")
    )


def _development_ready(requirement, issues):
    if not issues:
        return False
    for issue in issues:
        latest = requirement.records.filter(kind="development", issue=issue).first()
        if latest:
            if latest.details.get("status") != "ready":
                return False
        elif not issue.state or issue.state.group != "completed":
            return False
    return True


def _record_development_ids(record):
    ids = record.details.get("development_issue_ids")
    if isinstance(ids, list) and all(isinstance(item, str) for item in ids):
        return set(ids)
    single = record.details.get("development_issue_id")
    if isinstance(single, str) and single:
        return {single}
    # Historic test results before per-feature testing did not record targets on failure.
    if record.issue_id:
        return {
            str(item)
            for item in IssueRelation.objects.filter(issue_id=record.issue_id).values_list(
                "related_issue_id", flat=True
            )
        }
    return set()


def _feature_bugs_open(requirement, issue_id):
    for record in requirement.records.filter(kind="bug").select_related("issue__state"):
        if record.details.get("development_issue_id") == str(issue_id) and (
            not record.issue or not record.issue.state or record.issue.state.group != "completed"
        ):
            return True
    return False


def _test_progress(requirement, issues):
    results_by_issue = {}
    for record in requirement.records.filter(kind__in=["test_result", "acceptance"]):
        if record.kind == "acceptance" and record.details.get("status") != "failed":
            continue
        for issue_id in _record_development_ids(record):
            results_by_issue.setdefault(issue_id, record)
    handoffs = {}
    for record in requirement.records.filter(kind="development"):
        handoffs.setdefault(str(record.issue_id), record)
    open_bugs = {
        record.details.get("development_issue_id")
        for record in requirement.records.filter(kind="bug").select_related("issue__state")
        if not record.issue or not record.issue.state or record.issue.state.group != "completed"
    }
    progress = {}
    for issue in issues:
        issue_id = str(issue.id)
        latest = results_by_issue.get(issue_id)
        if not latest:
            progress[issue_id] = "queued"
            continue
        state = latest.details.get("status")
        handoff = handoffs.get(issue_id)
        ready = (
            handoff.details.get("status") == "ready"
            if handoff
            else bool(issue.state and issue.state.group == "completed")
        )
        if state == "passed":
            if not ready or issue_id in open_bugs:
                state = "queued"
            elif handoff and handoff.created_at > latest.created_at:
                state = "ready"
        if (
            state == "failed"
            and issue_id not in open_bugs
            and handoff
            and ready
            and handoff.created_at > latest.created_at
        ):
            state = "ready"
        progress[issue_id] = state if state in {"passed", "failed", "blocked", "ready"} else "queued"
    return progress


def _current_test_passed(requirement, issues):
    return bool(issues) and all(value == "passed" for value in _test_progress(requirement, issues).values())


def _failure_is_fixed(requirement, issue, records):
    failure = next(
        (
            record
            for record in records
            if record.details.get("status") == "failed" and str(issue.id) in _record_development_ids(record)
        ),
        None,
    )
    if not failure:
        return True
    handoff = requirement.records.filter(kind="development", issue=issue).first()
    return bool(handoff and handoff.details.get("status") == "ready" and handoff.created_at > failure.created_at)


def _set_testing_state(request, issue, group, slug):
    target = State.objects.filter(project=issue.project, group=group).order_by("sequence").first()
    if not target and group == "unstarted":
        target = State.objects.filter(project=issue.project, group="backlog").order_by("sequence").first()
    if not target or issue.state_id == target.id:
        return
    old = json.dumps({"state_id": str(issue.state_id) if issue.state_id else None})
    data = {"state_id": str(target.id)}
    serializer = IssueCreateSerializer(issue, data=data, partial=True, context={"project_id": issue.project_id})
    serializer.is_valid(raise_exception=True)
    serializer.save()
    origin = base_host(request=request, is_app=True)
    transaction.on_commit(
        lambda: issue_activity.delay(
            type="issue.activity.updated",
            requested_data=json.dumps(data),
            actor_id=str(request.user.id),
            issue_id=str(issue.id),
            project_id=str(issue.project_id),
            current_instance=old,
            epoch=int(timezone.now().timestamp()),
            notification=True,
            origin=origin,
        ),
        robust=True,
    )


def _comment_issue(request, requirement, issue, comment_html):
    comment_data = {"comment_html": comment_html}
    serializer = IssueCommentSerializer(data=comment_data)
    serializer.is_valid(raise_exception=True)
    serializer.save(project_id=requirement.project_id, issue_id=issue.id, actor=request.user)
    comment = serializer.data
    origin = base_host(request=request, is_app=True)
    transaction.on_commit(
        lambda: issue_activity.delay(
            type="comment.activity.created",
            requested_data=json.dumps(comment, cls=DjangoJSONEncoder),
            actor_id=str(request.user.id),
            issue_id=str(issue.id),
            project_id=str(requirement.project_id),
            current_instance=None,
            epoch=int(timezone.now().timestamp()),
            notification=True,
            origin=origin,
        ),
        robust=True,
    )


def _mark_retest_ready(request, requirement, task, development_issue, failure, slug):
    test_issue = task.issue
    if test_issue.state and test_issue.state.group in {"completed", "cancelled"}:
        _set_testing_state(request, test_issue, "unstarted", slug)
    _comment_issue(request, requirement, test_issue, "<p>研发已更新交接，请复测此功能点。</p>")
    marker = RequirementRecord(
        project=requirement.project,
        requirement=requirement,
        issue=test_issue,
        kind="retest_ready",
        details={"development_issue_id": str(development_issue.id), "test_result_id": str(failure.id)},
    )
    marker.save(created_by_id=request.user.id)


def _stage_task(request, requirement, kind, owner_id, related, source, slug):
    """Create or reopen a role-owned task once per tested/released revision."""
    record_kind = f"{kind}_task"
    ready_kind = f"{kind}_ready"
    existing = requirement.records.filter(kind=record_kind).select_related("issue__state").first()
    if existing and requirement.records.filter(kind=ready_kind, details__source=source).exists():
        return existing.issue
    if existing:
        issue = (
            Issue.objects.select_for_update(of=("self",), no_key=True).select_related("state").get(id=existing.issue_id)
        )
        if issue.state and issue.state.group in {"completed", "cancelled"}:
            _set_testing_state(request, issue, "unstarted", slug)
        text = "<p>测试结果已更新，请处理发布。</p>" if kind == "release" else "<p>发布信息已更新，请进行业务验收。</p>"
        _comment_issue(request, requirement, issue, text)
    else:
        owners = (
            [str(owner_id)]
            if owner_id and _eligible_member(requirement.project_id, requirement.workspace_id, owner_id)
            else []
        )
        origin = base_host(request=request, is_app=True).rstrip("/")
        url = (
            f"{origin}/{quote(slug, safe='')}/projects/{requirement.project_id}/requirements"
            f"?requirement={requirement.id}"
        )
        title = "发布" if kind == "release" else "业务验收"
        data = {
            "name": f"{title}: {requirement.title}"[:255],
            "description_html": f'<p><a href="{escape(url, quote=True)}">{escape(requirement.title)}</a></p>',
            "assignee_ids": owners,
        }
        serializer = IssueCreateSerializer(
            data=data,
            context={
                "project_id": requirement.project_id,
                "workspace_id": requirement.workspace_id,
                "default_assignee_id": None,
            },
        )
        serializer.is_valid(raise_exception=True)
        issue = serializer.save()
        saved_owners = set(IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True))
        if saved_owners != {uuid.UUID(owner) for owner in owners}:
            raise serializers.ValidationError({"error": "assignee_not_project_member"})
        record = RequirementRecord(
            project=requirement.project, requirement=requirement, issue=issue, kind=record_kind, details={}
        )
        record.save(created_by_id=request.user.id)
        transaction.on_commit(
            lambda: _issue_events(issue, data, request.user.id, slug, base_host(request=request, is_app=True)),
            robust=True,
        )
    for related_issue in related:
        if related_issue.id != issue.id:
            IssueRelation.objects.get_or_create(
                project=requirement.project,
                issue=issue,
                related_issue=related_issue,
                defaults={"relation_type": "relates_to"},
            )
    marker = RequirementRecord(
        project=requirement.project, requirement=requirement, issue=issue, kind=ready_kind, details={"source": source}
    )
    marker.save(created_by_id=request.user.id)
    return issue


def _test_result_fingerprint(requirement, issues):
    latest = {}
    for record in requirement.records.filter(kind__in=["test_result", "acceptance"]):
        if record.kind == "acceptance" and record.details.get("status") != "failed":
            continue
        for issue_id in _record_development_ids(record):
            latest.setdefault(issue_id, str(record.id))
    source = [latest.get(str(issue.id), "") for issue in sorted(issues, key=lambda item: str(item.id))]
    return hashlib.sha256(json.dumps(source).encode()).hexdigest()


class RequirementStageTaskEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id):
        kind = request.data.get("kind")
        if kind not in {"release", "acceptance"}:
            return Response({"error": "invalid_stage"}, status=400)
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            if not _may_review(request, requirement):
                return Response({"error": "review_permission_required"}, status=403)
            settings = (
                RequirementWorkflowSettings.objects.select_for_update(of=("self",), no_key=True)
                .filter(project_id=project_id)
                .first()
            )
            if not settings:
                return Response({"error": "workflow_roles_required"}, status=409)
            dev_issues = _development_issues(requirement)
            if not _current_test_passed(requirement, dev_issues):
                return Response({"error": "current_test_pass_required"}, status=409)
            if kind == "release":
                owner, source = settings.release_owner_id, _test_result_fingerprint(requirement, dev_issues)
                test_issues = [
                    task.issue
                    for task in requirement.records.filter(kind="test_task").select_related("issue")
                    if task.issue
                ]
                related = [*dev_issues, *test_issues]
            else:
                release = requirement.records.filter(kind="release").first()
                latest_test = requirement.records.filter(kind="test_result").first()
                if (
                    not release
                    or release.details.get("status") != "success"
                    or not latest_test
                    or latest_test.created_at > release.created_at
                ):
                    return Response({"error": "successful_release_required"}, status=409)
                owner, source = settings.acceptance_owner_id, str(release.id)
                related = [release.issue] if release.issue_id else []
            issue = _stage_task(request, requirement, kind, owner, related, source, slug)
        return Response({"issue_id": str(issue.id)})


def _queue_task(task, object_id, model, error_field, status_field):
    try:
        task.delay(str(object_id))
    except Exception:
        model.objects.filter(
            id=object_id, **{status_field: "pending" if model is RequirementVersion else "queued"}
        ).update(**{status_field: "failed", error_field: "queue_unavailable"})


class RequirementVersionEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id):
        requirement = get_object_or_404(Requirement, id=requirement_id, project_id=project_id, workspace__slug=slug)
        if not _may_review(request, requirement):
            return Response({"error": "review_permission_required"}, status=403)
        uploaded = request.FILES.get("file")
        if not uploaded or not uploaded.size or uploaded.size > MAX_FILE_BYTES:
            return Response({"error": "invalid_file_size"}, status=400)
        filename = PurePath(uploaded.name.replace("\\", "/")).name[:255]
        if PurePath(filename).suffix.lower() not in {".docx", ".pdf", ".md", ".txt"}:
            return Response({"error": "unsupported_file_type"}, status=400)
        data = uploaded.read(MAX_FILE_BYTES + 1)
        if not data or len(data) > MAX_FILE_BYTES or len(data) != uploaded.size:
            return Response({"error": "invalid_file_size"}, status=400)
        key = f"requirements/{requirement.workspace_id}/{project_id}/{requirement.id}/{uuid.uuid4().hex}"
        storage = S3Storage()
        storage.s3_client.put_object(
            Bucket=storage.aws_storage_bucket_name, Key=key, Body=data, ContentType="application/octet-stream"
        )
        try:
            with transaction.atomic():
                locked = Requirement.objects.select_for_update(of=("self",), no_key=True).get(id=requirement.id)
                number = (locked.versions.aggregate(latest=Max("number"))["latest"] or 0) + 1
                version = RequirementVersion(
                    project=locked.project,
                    requirement=locked,
                    number=number,
                    filename=filename,
                    size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    object_key=key,
                )
                version.save(created_by_id=request.user.id)
                transaction.on_commit(
                    lambda: _queue_task(
                        parse_requirement_version, version.id, RequirementVersion, "parse_error", "parse_status"
                    ),
                    robust=True,
                )
        except Exception:
            storage.s3_client.delete_object(Bucket=storage.aws_storage_bucket_name, Key=key)
            raise
        version.refresh_from_db()
        return Response(VersionSerializer(version).data, status=status.HTTP_201_CREATED)

    def get(self, request, slug, project_id, requirement_id, version_id, preview=False):
        version = get_object_or_404(
            RequirementVersion,
            id=version_id,
            requirement_id=requirement_id,
            project_id=project_id,
            workspace__slug=slug,
        )
        storage = S3Storage()
        body = storage.s3_client.get_object(Bucket=storage.aws_storage_bucket_name, Key=version.object_key)["Body"]
        try:
            content = body.read(MAX_FILE_BYTES + 1)
        finally:
            body.close()
        if (
            len(content) > MAX_FILE_BYTES
            or len(content) != version.size
            or hashlib.sha256(content).hexdigest() != version.sha256
        ):
            return Response({"error": "document_integrity_error"}, status=409)
        if preview:
            if PurePath(version.filename).suffix.lower() == ".docx":
                try:
                    with ZipFile(BytesIO(content)) as archive:
                        entries = archive.infolist()
                        if (
                            len(entries) > MAX_ARCHIVE_ENTRIES
                            or sum(entry.file_size for entry in entries) > MAX_ARCHIVE_BYTES
                            or any(entry.flag_bits & 1 for entry in entries)
                        ):
                            return Response({"error": "document_preview_unsafe"}, status=400)
                except (BadZipFile, ValueError):
                    return Response({"error": "document_preview_unsafe"}, status=400)
            response = HttpResponse(content, content_type="application/octet-stream")
            response["Cache-Control"] = "private, no-store"
            response["X-Content-Type-Options"] = "nosniff"
            return response
        response = FileResponse(
            BytesIO(content), as_attachment=True, filename=version.filename, content_type="application/octet-stream"
        )
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response


class RequirementRunEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id):
        selected = request.data.get("clarification_revisions", {})
        if (
            not isinstance(selected, dict)
            or len(selected) > 100
            or any(type(revision) is not int or revision < 1 for revision in selected.values())
        ):
            return Response({"error": "invalid_clarification_selection"}, status=400)
        try:
            selected_ids = [uuid.UUID(value) for value in selected]
        except (ValueError, TypeError, AttributeError):
            return Response({"error": "invalid_clarification_selection"}, status=400)
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            if not _may_review(request, requirement):
                return Response({"error": "review_permission_required"}, status=403)
            version = get_object_or_404(
                RequirementVersion, id=request.data.get("version_id"), requirement=requirement, project_id=project_id
            )
            if version.parse_status != "ready":
                return Response({"error": "document_not_ready"}, status=409)
            decisions = list(
                RequirementClarification.objects.filter(
                    requirement=requirement, id__in=selected_ids, status="resolved"
                ).order_by("id")
            )
            if len(decisions) != len(selected_ids) or any(
                selected.get(str(item.id)) != item.revision or not item.decision.strip() for item in decisions
            ):
                return Response({"error": "clarification_changed"}, status=409)
            if sum(len(item.question) + len(item.decision) for item in decisions) > 50_000:
                return Response({"error": "clarification_selection_too_large"}, status=400)
            snapshot = [
                {
                    "id": str(item.id),
                    "revision": item.revision,
                    "question": item.question,
                    "decision": item.decision,
                    "confirmed_by": str(item.decision_by_id) if item.decision_by_id else None,
                    "confirmed_at": item.decision_at.isoformat() if item.decision_at else None,
                }
                for item in decisions
            ]
            run = RequirementRun(
                project=requirement.project,
                requirement=requirement,
                version=version,
                runtime_info={"clarification_snapshot": snapshot},
            )
            run.save(created_by_id=request.user.id)
        _queue_task(run_requirement_analysis, run.id, RequirementRun, "error_code", "status")
        run.refresh_from_db()
        return Response(RunSerializer(run).data, status=201)


def _as_validation_item(proposal):
    return {
        key: getattr(proposal, key)
        for key in (
            "draft_key",
            "title",
            "description",
            "source_refs",
            "acceptance_criteria",
            "dependency_keys",
            "open_questions",
        )
    } | {"module_id": str(proposal.module_id) if proposal.module_id else None}


class RequirementProposalEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id, run_id):
        return self._change(request, slug, project_id, requirement_id, run_id, None)

    def patch(self, request, slug, project_id, requirement_id, run_id, proposal_id):
        return self._change(request, slug, project_id, requirement_id, run_id, proposal_id)

    def delete(self, request, slug, project_id, requirement_id, run_id, proposal_id):
        return self._change(request, slug, project_id, requirement_id, run_id, proposal_id, deleting=True)

    def _change(self, request, slug, project_id, requirement_id, run_id, proposal_id, deleting=False):
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            run = get_object_or_404(
                RequirementRun.objects.select_for_update(of=("self",), no_key=True).select_related(
                    "requirement", "version"
                ),
                id=run_id,
                requirement_id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            if not _may_review(request, run.requirement):
                return Response({"error": "review_permission_required"}, status=403)
            if run.status != "completed" or run.confirmed_at:
                return Response({"error": "run_not_editable"}, status=409)
            seed_run_questions(requirement, run)
            existing = list(run.proposals.all())
            selected = next((item for item in existing if str(item.id) == str(proposal_id)), None)
            if proposal_id and selected is None:
                return Response({"error": "proposal_not_found"}, status=404)
            if selected and request.data.get("revision") != selected.revision:
                return Response({"error": "proposal_changed"}, status=409)
            if (
                selected
                and "open_questions" in request.data
                and request.data["open_questions"] != selected.open_questions
            ):
                return Response({"error": "tracked_questions_not_editable"}, status=409)
            values = [_as_validation_item(item) for item in existing if not selected or item.id != selected.id]
            if not deleting:
                serializer = ProposalSerializer(selected, data=request.data, partial=bool(selected))
                serializer.is_valid(raise_exception=True)
                item = (
                    _as_validation_item(selected)
                    if selected
                    else {
                        "description": "",
                        "module_id": None,
                        "source_refs": [],
                        "acceptance_criteria": [],
                        "dependency_keys": [],
                        "open_questions": [],
                    }
                )
                item.update(serializer.validated_data)
                if item.get("module_id") is not None:
                    item["module_id"] = str(item["module_id"])
                values.append(item)
            try:
                checked, _ = validate_result(
                    {"items": values, "open_questions": run.open_questions},
                    run.version.fragments,
                    Module.objects.filter(project_id=project_id).values_list("id", flat=True),
                )
            except InvalidProposal as exc:
                return Response({"error": str(exc)}, status=400)
            if deleting:
                selected.delete()
                return Response(status=204)
            proposal = selected or RequirementProposal(run=run, project=run.project)
            for key, value in checked[-1].items():
                setattr(proposal, key, value)
            if selected:
                proposal.revision += 1
            proposal.save(created_by_id=request.user.id if not selected else None)
            seed_run_questions(requirement, run)
            return Response(ProposalSerializer(proposal).data, status=200 if selected else 201)


def _issue_events(issue, request_data, actor_id, slug, origin, notification=True):
    encoded = json.dumps(request_data, cls=DjangoJSONEncoder)
    issue_activity.delay(
        type="issue.activity.created",
        requested_data=encoded,
        actor_id=str(actor_id),
        issue_id=str(issue.id),
        project_id=str(issue.project_id),
        current_instance=None,
        epoch=int(timezone.now().timestamp()),
        notification=notification,
        origin=origin,
    )
    model_activity.delay(
        model_name="issue",
        model_id=str(issue.id),
        requested_data=request_data,
        current_instance=None,
        actor_id=actor_id,
        slug=slug,
        origin=origin,
    )
    issue_description_version_task.delay(
        updated_issue=encoded, issue_id=str(issue.id), user_id=actor_id, is_creating=True
    )


class RequirementConfirmEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id, run_id):
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            run = get_object_or_404(
                RequirementRun.objects.select_for_update(of=("self",), no_key=True).select_related(
                    "requirement", "project", "version"
                ),
                id=run_id,
                requirement_id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            # Workflow role updates lock this same project row. Hold it until
            # dispatch commits so an old reviewer cannot race a role change.
            Project.objects.select_for_update(of=("self",), no_key=True).get(id=project_id)
            if not is_reviewer(run.requirement, request.user.id):
                return Response({"error": "business_reviewer_required"}, status=403)
            if run.confirmed_at:
                return Response(RunSerializer(run).data)
            prior = requirement.runs.filter(confirmed_at__isnull=False).exclude(id=run.id).first()
            if prior:
                return Response(
                    {"error": "requirement_already_dispatched", "confirmed_run_id": str(prior.id)}, status=409
                )
            if run.status != "completed":
                return Response({"error": "run_not_ready"}, status=409)
            latest_version = requirement.versions.order_by("-number").only("id").first()
            if not latest_version or latest_version.id != run.version_id:
                return Response({"error": "requirement_version_outdated"}, status=409)
            seed_run_questions(requirement, run)
            blocked = blocking_questions(requirement, "dispatch")
            if blocked:
                return Response(blocking_payload(blocked), status=409)
            proposals = list(run.proposals.select_for_update(of=("self",), no_key=True).select_related("module"))
            expected = request.data.get("expected_revisions")
            current = {str(item.id): item.revision for item in proposals}
            if not isinstance(expected, dict) or expected != current:
                return Response({"error": "proposal_changed"}, status=409)
            if not proposals or any(not item.module_id or not item.acceptance_criteria for item in proposals):
                return Response({"error": "module_and_acceptance_required"}, status=400)
            module_ids = {item.module_id for item in proposals}
            modules = {
                module.id: module
                for module in Module.objects.select_for_update(of=("self",), no_key=True)
                .filter(project_id=project_id, id__in=module_ids)
                .order_by("id")
            }
            for item in proposals:
                module = modules.get(item.module_id)
                if not module or module.archived_at:
                    return Response({"error": "module_archived", "proposal_id": str(item.id)}, status=409)
                item.module = module
            eligible_owners = {
                owner_id: _eligible_member(project_id, run.workspace_id, owner_id)
                for owner_id in sorted({module.lead_id for module in modules.values() if module.lead_id})
            }
            for item in proposals:
                if not item.module.lead_id or not eligible_owners.get(item.module.lead_id):
                    return Response(
                        {"error": "module_lead_not_project_member", "proposal_id": str(item.id)}, status=400
                    )
            try:
                validate_result(
                    {"items": [_as_validation_item(item) for item in proposals], "open_questions": run.open_questions},
                    run.version.fragments,
                    module_ids,
                )
            except InvalidProposal as exc:
                return Response({"error": str(exc)}, status=400)
            for item in proposals:
                evidence = "<br>".join(escape(ref["locator"] + ": " + ref["text"]) for ref in item.source_refs)
                criteria = "".join(f"<li>{escape(value)}</li>" for value in item.acceptance_criteria)
                clarifications = requirement.clarifications.prefetch_related("impacts")
                clarification_lines = []
                for question in clarifications:
                    impacts = list(question.impacts.all())
                    if not (question.applies_to_all or not impacts or any(x.proposal_id == item.id for x in impacts)):
                        continue
                    if question.status == "resolved":
                        text = f"澄清结论（{question.id} / 版本 {question.revision}）：{question.decision}"
                    elif question.status != "not_applicable":
                        text = (
                            f"待澄清（{question.id}）：{question.question}；"
                            f"责任人：{question.exception_owner_id}；最晚节点：{question.exception_until}"
                        )
                    else:
                        continue
                    clarification_lines.append(f"<li>{escape(text)}</li>")
                requirement_url = (
                    f"{base_host(request=request, is_app=True).rstrip('/')}/{quote(slug, safe='')}/projects/"
                    f"{project_id}/requirements?requirement={run.requirement_id}"
                )
                description = (
                    f'<p>{escape(item.description)}</p><p><a href="{escape(requirement_url, quote=True)}">'
                    f"{escape(run.requirement.title)}</a> / "
                    f"SHA-256: {run.version.sha256}</p><p>{evidence}</p><ul>{criteria}</ul>"
                    + (f"<h3>澄清与例外</h3><ul>{''.join(clarification_lines)}</ul>" if clarification_lines else "")
                )
                data = {"name": item.title, "description_html": description, "assignee_ids": [str(item.module.lead_id)]}
                serializer = IssueCreateSerializer(
                    data=data,
                    context={
                        "project_id": project_id,
                        "workspace_id": run.workspace_id,
                        "default_assignee_id": run.project.default_assignee_id,
                    },
                )
                serializer.is_valid(raise_exception=True)
                issue = serializer.save()
                if not IssueAssignee.objects.filter(issue=issue, assignee_id=item.module.lead_id).exists():
                    raise serializers.ValidationError({"error": "module_lead_not_project_member"})
                ModuleIssue.objects.create(project=run.project, module=item.module, issue=issue)
                item.issue = issue
                item.save(update_fields=["issue", "updated_at"])
                transaction.on_commit(
                    lambda issue=issue, data=data: _issue_events(
                        issue, data, request.user.id, slug, base_host(request=request, is_app=True)
                    ),
                    robust=True,
                )
            issues_by_key = {item.draft_key: item.issue for item in proposals}
            for item in proposals:
                for dependency in item.dependency_keys:
                    IssueRelation.objects.create(
                        project=run.project,
                        issue=item.issue,
                        related_issue=issues_by_key[dependency],
                        relation_type="blocked_by",
                    )
            run.confirmed_at = timezone.now()
            run.confirmed_by = request.user
            run.requirement.status = "development"
            run.requirement.save(update_fields=["status", "updated_at"])
            run.save(update_fields=["confirmed_at", "confirmed_by", "updated_at"])
        return Response(RunSerializer(run).data)


class RequirementAgentSettingsEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id):
        try:
            with transaction.atomic():
                lock_options = {"of": ("self",), "no_key": True, "nowait": True}
                authorized = (
                    User.objects.select_for_update(**lock_options).filter(id=request.user.id, is_active=True).exists()
                    and WorkspaceMember.objects.select_for_update(**lock_options)
                    .filter(workspace__slug=slug, member_id=request.user.id, is_active=True)
                    .exists()
                    and ProjectMember.objects.select_for_update(**lock_options)
                    .filter(project_id=project_id, member_id=request.user.id, is_active=True, role=20)
                    .exists()
                )
                if not authorized:
                    return Response({"error": "project_admin_required"}, status=403)
                result = self._post_locked(request, slug, project_id)
            pending = result.data.get("_memory_projection") if isinstance(result.data, dict) else None
            if pending:
                try:
                    state = project_memory_revision(pending["id"], read_native_memory, write_native_memory)
                except (MemoryStateError, NativeMemoryError):
                    state = "pending"
                if state != "synced":
                    return Response(
                        {"error": "memory_projection_conflict" if state == "conflict" else "memory_saved_pending"},
                        status=409,
                    )
                return Response({"content": pending["content"], "revision": pending["revision"]})
            return result
        except OperationalError as exc:
            cause = exc.__cause__
            if getattr(cause, "sqlstate", None) == "55P03" or getattr(cause, "pgcode", None) == "55P03":
                return Response({"error": "project_busy"}, status=409)
            raise

    def _post_locked(self, request, slug, project_id):
        action = request.data.get("action")
        if action not in {
            "read",
            "read_file",
            "write_file",
            "file_history",
            "read_file_history",
            "write_model",
            "test_model",
            "read_tool",
            "skill_files",
            "write_policy",
            "source_list",
            "source_put",
            "source_remove",
            "inspect_memory_conflict",
            "resolve_memory_conflict",
        }:
            return Response({"error": "invalid_settings_action"}, status=400)
        if action in {"inspect_memory_conflict", "resolve_memory_conflict"}:
            try:
                if action == "inspect_memory_conflict":
                    return Response(inspect_memory_conflict_locked(project_id, read_native_memory))
                memory_state, revision = resolve_memory_conflict_locked(
                    project_id,
                    request.user.id,
                    request.data.get("revision"),
                    request.data.get("native_revision"),
                    request.data.get("choice"),
                    read_native_memory,
                )
                if revision.projection_state == "synced":
                    return Response({"content": revision.content, "revision": revision.sha256})
                return Response(
                    {
                        "_memory_projection": {
                            "id": str(memory_state.id),
                            "content": revision.content,
                            "revision": revision.sha256,
                        }
                    }
                )
            except NativeMemoryError as exc:
                return Response({"error": str(exc)}, status=409 if str(exc) == "project_busy" else 503)
            except MemoryStateError as exc:
                return Response({"error": str(exc)}, status=409)
        if action == "source_put":
            try:
                module_id = uuid.UUID(str(request.data.get("module_id")))
            except (ValueError, TypeError, AttributeError):
                return Response({"error": "invalid_source_module"}, status=400)
            if not Module.objects.filter(id=module_id, project_id=project_id, archived_at__isnull=True).exists():
                return Response({"error": "invalid_source_module"}, status=400)
        memory_action = request.data.get("kind") == "memory" and action in {
            "read_file",
            "write_file",
            "file_history",
            "read_file_history",
        }
        memory_state = None
        if action == "read" or memory_action:
            try:
                memory_state, state = prepare_project_memory(project_id, read_native_memory)
                if state != "synced":
                    return Response({"error": "memory_projection_" + state}, status=409)
                if memory_action and action == "write_file":
                    revision = record_admin_edit_locked(
                        project_id, request.user.id, request.data.get("revision"), request.data.get("content")
                    )
                    if revision is None:
                        return Response({"content": memory_state.content, "revision": memory_state.sha256})
                    return Response(
                        {
                            "_memory_projection": {
                                "id": str(memory_state.id),
                                "content": revision.content,
                                "revision": revision.sha256,
                            }
                        }
                    )
            except NativeMemoryError as exc:
                return Response({"error": str(exc)}, status=409 if str(exc) == "project_busy" else 503)
            except MemoryStateError as exc:
                return Response({"error": str(exc)}, status=409)
        url, token = os.environ.get("PLANE_HERMES_URL", ""), os.environ.get("PLANE_HERMES_TOKEN", "")
        if not url or not token:
            return Response({"error": "hermes_not_configured"}, status=503)
        payload = {
            key: request.data[key]
            for key in (
                "action",
                "kind",
                "name",
                "content",
                "revision",
                "history_revision",
                "model",
                "base_url",
                "api_key",
                "max_iterations",
                "max_tool_calls",
                "timeout_seconds",
                "module_id",
                "path",
                "origin",
                "version",
                "source_id",
                "enabled",
            )
            if key in request.data
        }
        payload["project_id"] = str(project_id)
        payload["actor_id"] = str(request.user.id)
        try:
            response = requests.post(
                url.rstrip("/") + "/settings",
                headers={"Authorization": "Bearer " + token},
                json=payload,
                timeout=(5, 35 if action == "test_model" else 15),
                allow_redirects=False,
            )
            if response.status_code != 200:
                code = response.json().get("error")
                safe_codes = {
                    "native_file_changed",
                    "invalid_native_file",
                    "invalid_native_content",
                    "native_history_invalid",
                    "native_history_not_found",
                    "native_history_full",
                    "native_history_conflict",
                    "invalid_model_configuration",
                    "model_probe_failed",
                    "model_probe_timeout",
                    "native_file_too_large",
                    "source_catalog_changed",
                    "source_catalog_invalid",
                    "source_catalog_full",
                    "source_archive_full",
                    "source_storage_invalid",
                    "source_blob_changed",
                    "source_not_found",
                    "invalid_source_path",
                    "invalid_source_metadata",
                    "invalid_source_module",
                    "invalid_source_content",
                    "project_busy",
                    "invalid_tool_policy",
                    "invalid_tool",
                }
                return Response(
                    {"error": code if code in safe_codes else "native_settings_failed"},
                    status=409
                    if code
                    in {"native_file_changed", "native_history_conflict", "source_catalog_changed", "project_busy"}
                    else 400,
                )
            data = response.json()
            if action == "read" or (memory_action and action == "read_file"):
                native = data.get("memory") if action == "read" and isinstance(data, dict) else data
                try:
                    _, state = prepare_project_memory(project_id, read_native_memory, native=native)
                except MemoryStateError as exc:
                    return Response({"error": str(exc)}, status=409)
                if state != "synced":
                    return Response({"error": "memory_projection_" + state}, status=409)
            if (
                memory_action
                and action == "file_history"
                and (not isinstance(data, dict) or data.get("current_revision") != memory_state.sha256)
            ):
                # The file changed after the preflight read. Recheck without
                # ever claiming that the stale history is the current state.
                _, state = prepare_project_memory(project_id, read_native_memory)
                return Response(
                    {"error": "memory_projection_" + ("conflict" if state == "conflict" else "pending")}, status=409
                )
            return Response(data)
        except NativeMemoryError as exc:
            return Response({"error": str(exc)}, status=409 if str(exc) == "project_busy" else 503)
        except MemoryStateError as exc:
            return Response({"error": str(exc)}, status=409)
        except (requests.RequestException, ValueError):
            return Response({"error": "hermes_unavailable"}, status=503)


class RequirementSourceAccessEndpoint(BaseAPIView):
    """Private service-to-service permission check and durable access-attempt audit."""

    authentication_classes = []
    permission_classes = []
    # Only the private Hermes service calls this endpoint; the gateway blocks it.
    # Its per-run read limit is enforced below rather than anonymous browser throttles.
    throttle_classes = []

    def post(self, request):
        expected = os.environ.get("PLANE_HERMES_TOKEN", "")
        supplied = request.headers.get("Authorization", "")
        if not expected or not hmac.compare_digest(supplied, "Bearer " + expected):
            return Response(status=403)
        data = request.data
        try:
            project_id = uuid.UUID(str(data.get("project_id")))
            run_id = uuid.UUID(str(data.get("run_id")))
            module_id = uuid.UUID(str(data.get("module_id")))
        except (ValueError, TypeError, AttributeError):
            return Response(status=403)
        source_id, digest = data.get("source_id"), data.get("sha256")
        path, origin, version = data.get("path"), data.get("origin"), data.get("version")
        start, end = data.get("start_line"), data.get("end_line")
        if (
            not isinstance(source_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", source_id)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not all(isinstance(value, str) and value and len(value) <= 300 for value in (path, origin, version))
            or any(any(ord(char) < 32 for char in value) for value in (path, origin, version))
            or isinstance(start, bool)
            or isinstance(end, bool)
            or not isinstance(start, int)
            or not isinstance(end, int)
            or start < 1
            or end < start
            or end - start + 1 > 120
        ):
            return Response(status=403)
        with transaction.atomic():
            run = (
                RequirementRun.objects.select_for_update(of=("self",), no_key=True)
                .filter(id=run_id, project_id=project_id, status="running")
                .first()
            )
            if not run or not _still_authorized(run, lock=True):
                return Response(status=403)
            info = run.runtime_info if isinstance(run.runtime_info, dict) else {}
            modules = info.get("module_snapshot", [])
            if (
                not isinstance(modules, list)
                or not any(isinstance(item, dict) and item.get("id") == str(module_id) for item in modules)
                or not Module.objects.filter(id=module_id, project_id=project_id, archived_at__isnull=True).exists()
            ):
                return Response(status=403)
            checks = info.get("source_access_checks", [])
            if not isinstance(checks, list) or len(checks) >= 12:
                return Response(status=403)
            checks = [
                *checks,
                {
                    "source_id": source_id,
                    "module_id": str(module_id),
                    "path": path,
                    "origin": origin,
                    "version": version,
                    "sha256": digest,
                    "start_line": start,
                    "end_line": end,
                    "checked_at": timezone.now().isoformat(),
                },
            ]
            RequirementRun.objects.filter(id=run.id).update(runtime_info={**info, "source_access_checks": checks})
        return Response(status=204)


class RequirementMemoryAccessEndpoint(BaseAPIView):
    """Recheck the run initiator before a native project-memory operation."""

    authentication_classes = []
    permission_classes = []
    throttle_classes = []

    def post(self, request):
        expected = os.environ.get("PLANE_HERMES_TOKEN", "")
        supplied = request.headers.get("Authorization", "")
        if not expected or not hmac.compare_digest(supplied, "Bearer " + expected):
            return Response(status=403)
        try:
            project_id = uuid.UUID(str(request.data.get("project_id")))
            run_id = uuid.UUID(str(request.data.get("run_id")))
        except (ValueError, TypeError, AttributeError):
            return Response(status=403)
        actions = request.data.get("actions")
        if (
            not isinstance(actions, list)
            or not 1 <= len(actions) <= 20
            or any(not isinstance(action, str) or action not in {"add", "patch", "remove"} for action in actions)
        ):
            return Response(status=403)
        with transaction.atomic():
            run = (
                RequirementRun.objects.select_for_update(of=("self",), no_key=True)
                .filter(id=run_id, project_id=project_id, status="running")
                .first()
            )
            if not run or not _still_authorized(run, lock=True):
                return Response(status=403)
            info = run.runtime_info if isinstance(run.runtime_info, dict) else {}
            checks = info.get("memory_access_checks", [])
            if not isinstance(checks, list) or len(checks) >= 20:
                return Response(status=403)
            checks = [*checks, {"actions": actions, "checked_at": timezone.now().isoformat()}]
            RequirementRun.objects.filter(id=run.id).update(runtime_info={**info, "memory_access_checks": checks})
        return Response(status=204)


class RequirementTestingTaskEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id):
        tester_id = request.data.get("tester_id")
        if not tester_id:
            return Response({"error": "tester_required"}, status=400)
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            try:
                tester_id = uuid.UUID(str(tester_id))
            except (ValueError, TypeError):
                return Response({"error": "invalid_tester"}, status=400)
            if not _eligible_member(project_id, requirement.workspace_id, tester_id):
                return Response({"error": "tester_not_project_member"}, status=400)
            dev_issues = _development_issues(requirement)
            if not dev_issues:
                return Response({"error": "development_tasks_required"}, status=409)
            requested = request.data.get("development_issue_id")
            if not requested and len(dev_issues) == 1:
                requested = str(dev_issues[0].id)
            target = next((item for item in dev_issues if str(item.id) == str(requested)), None)
            if not target:
                return Response({"error": "feature_task_required"}, status=400)
            if (
                not _may_review(request, requirement)
                and not IssueAssignee.objects.filter(issue=target, assignee=request.user).exists()
            ):
                return Response({"error": "issue_assignee_required"}, status=403)
            if not _development_ready(requirement, [target]):
                return Response({"error": "development_tasks_incomplete"}, status=409)
            proposal_ids = list(RequirementProposal.objects.filter(issue=target).values_list("id", flat=True))
            blocked = blocking_questions(requirement, "test", proposal_ids)
            if blocked:
                return Response(blocking_payload(blocked), status=409)
            existing = None
            for candidate in requirement.records.filter(kind="test_task").select_related("issue"):
                if candidate.details.get("development_issue_id") == str(target.id):
                    existing = candidate
                    break
                if not candidate.details.get("development_issue_id"):
                    related = set(
                        IssueRelation.objects.filter(issue=candidate.issue).values_list("related_issue_id", flat=True)
                    )
                    if related == {target.id}:
                        existing = candidate
                        break
            if existing:
                if not IssueAssignee.objects.filter(issue=existing.issue, assignee_id=tester_id).exists():
                    return Response({"error": "test_task_already_assigned"}, status=409)
                return Response({"issue_id": str(existing.issue_id), "created": False})
            title = str(request.data.get("title") or ("Test: " + requirement.title))[:255]
            description_parts = [f"<p>{escape(requirement.title)}</p>"]
            for proposal in RequirementProposal.objects.filter(issue=target, run__requirement=requirement):
                description_parts.append(f"<h3>{escape(proposal.title)}</h3>")
                description_parts.append(
                    "<ul>" + "".join(f"<li>{escape(item)}</li>" for item in proposal.acceptance_criteria) + "</ul>"
                )
                handoff = requirement.records.filter(kind="development", issue_id=proposal.issue_id).first()
                if handoff:
                    for label, key in (
                        ("Git URL", "repository_url"),
                        ("Git SHA", "commit"),
                        ("Test URL", "test_url"),
                        ("Notes", "notes"),
                    ):
                        value = handoff.details.get(key)
                        if isinstance(value, str) and value.strip():
                            description_parts.append(f"<p>{label}: {escape(value)}</p>")
            data = {
                "name": title,
                "description_html": "".join(description_parts),
                "assignee_ids": [str(tester_id)],
            }
            serializer = IssueCreateSerializer(
                data=data,
                context={
                    "project_id": project_id,
                    "workspace_id": requirement.workspace_id,
                    "default_assignee_id": requirement.project.default_assignee_id,
                },
            )
            serializer.is_valid(raise_exception=True)
            issue = serializer.save()
            if not IssueAssignee.objects.filter(issue=issue, assignee_id=tester_id).exists():
                raise serializers.ValidationError({"error": "tester_not_project_member"})
            IssueRelation.objects.create(
                project=requirement.project, issue=issue, related_issue=target, relation_type="relates_to"
            )
            record = RequirementRecord(
                project=requirement.project,
                requirement=requirement,
                issue=issue,
                kind="test_task",
                details={"development_issue_id": str(target.id)},
            )
            record.save(created_by_id=request.user.id)
            transaction.on_commit(
                lambda: _issue_events(issue, data, request.user.id, slug, base_host(request=request, is_app=True)),
                robust=True,
            )
        return Response({"issue_id": str(issue.id), "created": True}, status=201)


def _create_test_bug(request, slug, project_id, requirement, test_issue, development_issue, test_record, owners):
    proposal = RequirementProposal.objects.get(issue=development_issue, run__requirement=requirement)
    notes = test_record.details["notes"].strip()
    label, _ = Label.objects.get_or_create(project=requirement.project, name="Bug", defaults={"color": "#dc2626"})
    source_label = "验收" if test_record.kind == "acceptance" else "测试"
    data = {
        "name": ("Bug: " + proposal.title)[:255],
        "parent_id": str(development_issue.id),
        "description_html": (
            f"<p>{escape(requirement.title)}</p><p>{escape(proposal.title)}</p>"
            f"<p>{escape(notes).replace(chr(10), '<br>')}</p>"
            f"<p>{source_label}: {escape(str(test_issue.id))}</p>"
        ),
        "assignee_ids": [str(owner) for owner in owners],
        "label_ids": [str(label.id)],
    }
    serializer = IssueCreateSerializer(
        data=data,
        context={"project_id": project_id, "workspace_id": requirement.workspace_id, "default_assignee_id": None},
    )
    serializer.is_valid(raise_exception=True)
    bug = serializer.save()
    if set(IssueAssignee.objects.filter(issue=bug).values_list("assignee_id", flat=True)) != set(owners):
        raise serializers.ValidationError({"error": "development_owner_required"})
    IssueRelation.objects.create(
        project=requirement.project, issue=bug, related_issue=test_issue, relation_type="relates_to"
    )
    if proposal.module_id:
        ModuleIssue.objects.get_or_create(project=requirement.project, module_id=proposal.module_id, issue=bug)
    record = RequirementRecord(
        project=requirement.project,
        requirement=requirement,
        issue=bug,
        kind="bug",
        details={
            "development_issue_id": str(development_issue.id),
            "test_issue_id": str(test_issue.id),
            "test_result_id": str(test_record.id),
            "assignee_required": "false" if owners else "true",
        },
    )
    record.save(created_by_id=request.user.id)
    transaction.on_commit(
        lambda: _issue_events(bug, data, request.user.id, slug, base_host(request=request, is_app=True)),
        robust=True,
    )
    return bug


class RequirementRecordEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id):
        kind = request.data.get("kind")
        details = request.data.get("details")
        if (
            not isinstance(kind, str)
            or kind not in {"development", "test_result", "release", "acceptance"}
            or not isinstance(details, dict)
        ):
            return Response({"error": "invalid_record"}, status=400)
        if len(json.dumps(details, ensure_ascii=False)) > 20_000:
            return Response({"error": "record_too_large"}, status=400)
        # These fields are derived from current test results, never from the caller.
        details = {
            key: value for key, value in details.items() if key not in {"test_fingerprint", "development_issue_ids"}
        }
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            issue_id = request.data.get("issue_id")
            issue = None
            settings = (
                RequirementWorkflowSettings.objects.select_for_update(of=("self",), no_key=True)
                .filter(project_id=project_id)
                .first()
            )
            if kind in {"development", "test_result"}:
                try:
                    issue_id = uuid.UUID(str(issue_id))
                except (ValueError, TypeError):
                    return Response({"error": "invalid_issue"}, status=400)
                issue = get_object_or_404(Issue, id=issue_id, project_id=project_id)
                linked = (
                    RequirementProposal.objects.filter(
                        run__requirement=requirement, issue=issue, run__confirmed_at__isnull=False
                    ).exists()
                    if kind == "development"
                    else requirement.records.filter(kind="test_task", issue=issue).exists()
                )
                if not linked:
                    return Response({"error": "issue_not_in_requirement"}, status=400)
                is_assignee = IssueAssignee.objects.filter(issue=issue, assignee=request.user).exists()
                if not is_assignee and (settings or not _project_admin(request, project_id)):
                    return Response({"error": "issue_assignee_required"}, status=403)
            elif settings:
                stage = requirement.records.filter(kind=f"{kind}_task").select_related("issue").first()
                if not stage or not stage.issue_id:
                    return Response({"error": "stage_task_required"}, status=409)
                issue = stage.issue
                if not IssueAssignee.objects.filter(issue=issue, assignee=request.user).exists():
                    return Response({"error": "issue_assignee_required"}, status=403)
            elif not _may_review(request, requirement):
                return Response({"error": "review_permission_required"}, status=403)
            state = details.get("status")
            allowed = {
                "development": {"ready", "blocked"},
                "test_result": {"passed", "failed", "blocked"},
                "release": {"success", "failed", "rolled_back"},
                "acceptance": {"passed", "failed"},
            }
            if not isinstance(state, str) or state not in allowed[kind]:
                return Response({"error": "invalid_record_status"}, status=400)
            gate_stage = None
            if kind == "test_result" and state == "passed":
                gate_stage = "test"
            elif kind == "release" and state == "success":
                gate_stage = "release"
            elif kind == "acceptance" and state == "passed":
                gate_stage = "acceptance"
            if gate_stage:
                proposal_ids = None
                if kind == "test_result":
                    test_task = requirement.records.filter(kind="test_task", issue=issue).first()
                    dev_id = test_task.details.get("development_issue_id") if test_task else None
                    if dev_id:
                        proposal_ids = list(
                            RequirementProposal.objects.filter(issue_id=dev_id).values_list("id", flat=True)
                        )
                blocked = blocking_questions(requirement, gate_stage, proposal_ids)
                if blocked:
                    return Response(blocking_payload(blocked), status=409)
            request_id = details.get("request_id")
            if request_id is not None:
                if not isinstance(request_id, str) or not request_id or len(request_id) > 100:
                    return Response({"error": "request_id_required"}, status=400)
                duplicate = requirement.records.filter(kind__in=allowed, details__request_id=request_id).first()
                if duplicate:
                    if (
                        duplicate.kind != kind
                        or duplicate.issue_id != (issue.id if issue else None)
                        or duplicate.created_by_id != request.user.id
                        or any(duplicate.details.get(key) != value for key, value in details.items())
                    ):
                        return Response({"error": "request_id_conflict"}, status=409)
                    bug = requirement.records.filter(kind="bug", details__test_result_id=str(duplicate.id)).first()
                    response = {"id": str(duplicate.id), "status": requirement.status}
                    if bug:
                        response["bug_issue_id"] = str(bug.issue_id)
                    return Response(response)
            dev_issues = _development_issues(requirement)
            if kind == "development" and state == "ready" and _feature_bugs_open(requirement, issue.id):
                return Response({"error": "bug_fix_required"}, status=409)
            targets = []
            owners = []
            if kind == "test_result":
                linked_ids = set(IssueRelation.objects.filter(issue=issue).values_list("related_issue_id", flat=True))
                test_task = requirement.records.filter(kind="test_task", issue=issue).first()
                selected = test_task.details.get("development_issue_id") if test_task else None
                targets = [
                    item for item in dev_issues if item.id in linked_ids and (not selected or str(item.id) == selected)
                ]
                if not targets or (selected and len(targets) != 1):
                    return Response({"error": "current_development_tasks_required"}, status=409)
                details = {**details, "development_issue_ids": [str(item.id) for item in targets]}
                if state in {"passed", "failed"} and not _development_ready(requirement, targets):
                    return Response({"error": "current_development_tasks_required"}, status=409)
                if state == "passed":
                    if any(_feature_bugs_open(requirement, item.id) for item in targets):
                        return Response({"error": "bug_fix_required"}, status=409)
                    previous = list(requirement.records.filter(kind__in=["test_result", "acceptance"]))
                    if any(not _failure_is_fixed(requirement, item, previous) for item in targets):
                        return Response({"error": "bug_handoff_required"}, status=409)
                if state == "failed":
                    if len(targets) != 1:
                        return Response({"error": "feature_test_required"}, status=400)
                    notes, request_id = details.get("notes"), details.get("request_id")
                    if not isinstance(notes, str) or not notes.strip():
                        return Response({"error": "bug_description_required"}, status=400)
                    if not isinstance(request_id, str) or not request_id or len(request_id) > 100:
                        return Response({"error": "request_id_required"}, status=400)
                    current_owners = list(
                        IssueAssignee.objects.filter(issue=targets[0])
                        .order_by("assignee_id")
                        .values_list("assignee_id", flat=True)
                    )
                    owners = [
                        owner
                        for owner in current_owners
                        if _eligible_member(project_id, requirement.workspace_id, owner)
                    ]
            if kind == "release":
                if not _current_test_passed(requirement, dev_issues):
                    return Response({"error": "current_test_pass_required"}, status=409)
                if not isinstance(details.get("version"), str) or not details["version"].strip():
                    return Response({"error": "release_version_required"}, status=400)
                if (
                    settings
                    and state == "success"
                    and (not isinstance(details.get("release_target"), str) or not details["release_target"].strip())
                ):
                    return Response({"error": "release_target_required"}, status=400)
                if settings and state == "success":
                    details = {**details, "test_fingerprint": _test_result_fingerprint(requirement, dev_issues)}
            if kind == "acceptance":
                if state == "failed":
                    if not settings or not issue:
                        return Response({"error": "stage_task_required"}, status=409)
                    notes, request_id = details.get("notes"), details.get("request_id")
                    if not isinstance(notes, str) or not notes.strip():
                        return Response({"error": "bug_description_required"}, status=400)
                    if not isinstance(request_id, str) or not request_id or len(request_id) > 100:
                        return Response({"error": "request_id_required"}, status=400)
                latest_release = requirement.records.filter(kind="release").first()
                latest_test = requirement.records.filter(kind="test_result").first()
                if (
                    not latest_release
                    or latest_release.details.get("status") != "success"
                    or not _current_test_passed(requirement, dev_issues)
                    or not latest_test
                    or latest_test.created_at > latest_release.created_at
                    or (
                        settings
                        and latest_release.details.get("test_fingerprint")
                        != _test_result_fingerprint(requirement, dev_issues)
                    )
                ):
                    return Response({"error": "successful_release_required"}, status=409)
                if state == "failed":
                    target_id = details.get("development_issue_id")
                    targets = [item for item in dev_issues if str(item.id) == str(target_id)]
                    if len(targets) != 1:
                        return Response({"error": "feature_task_required"}, status=400)
                    current_owners = (
                        IssueAssignee.objects.filter(issue=targets[0])
                        .order_by("assignee_id")
                        .values_list("assignee_id", flat=True)
                    )
                    owners = [
                        owner
                        for owner in current_owners
                        if _eligible_member(project_id, requirement.workspace_id, owner)
                    ]
            record = RequirementRecord(
                project=requirement.project, requirement=requirement, issue=issue, kind=kind, details=details
            )
            record.save(created_by_id=request.user.id)
            bug = None
            if kind == "test_result" and state == "failed":
                bug = _create_test_bug(request, slug, project_id, requirement, issue, targets[0], record, owners)
            if kind == "acceptance" and state == "failed":
                bug = _create_test_bug(request, slug, project_id, requirement, issue, targets[0], record, owners)
            if kind == "test_result" and state == "passed":
                _set_testing_state(request, issue, "completed", slug)
                if settings and _current_test_passed(requirement, dev_issues):
                    test_issues = [
                        task.issue
                        for task in requirement.records.filter(kind="test_task").select_related("issue")
                        if task.issue
                    ]
                    _stage_task(
                        request,
                        requirement,
                        "release",
                        settings.release_owner_id,
                        [*dev_issues, *test_issues],
                        _test_result_fingerprint(requirement, dev_issues),
                        slug,
                    )
            if kind == "development" and state == "ready":
                results = list(requirement.records.filter(kind__in=["test_result", "acceptance"]))
                latest = next((item for item in results if str(issue.id) in _record_development_ids(item)), None)
                if latest and latest.details.get("status") in {"passed", "failed", "blocked"}:
                    for task in requirement.records.filter(kind="test_task").select_related("issue__state"):
                        if (
                            task.issue
                            and str(issue.id) in _record_development_ids(task)
                            and not any(
                                marker.details.get("test_result_id") == str(latest.id)
                                for marker in requirement.records.filter(kind="retest_ready", issue=task.issue)
                            )
                        ):
                            _mark_retest_ready(request, requirement, task, issue, latest, slug)
            if kind == "test_result":
                requirement.status = (
                    "release"
                    if _current_test_passed(requirement, dev_issues)
                    else "development"
                    if state == "failed"
                    else "testing"
                )
            elif kind == "release":
                requirement.status = "acceptance" if state == "success" else "release"
                if settings and state == "success":
                    _set_testing_state(request, issue, "completed", slug)
                    _stage_task(
                        request, requirement, "acceptance", settings.acceptance_owner_id, [issue], str(record.id), slug
                    )
            elif kind == "acceptance":
                requirement.status = "completed" if state == "passed" else "development"
                if settings and state == "passed":
                    _set_testing_state(request, issue, "completed", slug)
            elif kind == "development":
                requirement.status = "testing" if _development_ready(requirement, dev_issues) else "development"
            requirement.save(update_fields=["status", "updated_at"])
        response = {"id": str(record.id), "status": requirement.status}
        if bug:
            response["bug_issue_id"] = str(bug.id)
        return Response(response, status=201)


class RequirementTransferEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id, proposal_id):
        try:
            target = uuid.UUID(str(request.data.get("assignee_id")))
        except (ValueError, TypeError):
            return Response({"error": "invalid_assignee"}, status=400)
        reason = request.data.get("reason")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            return Response({"error": "transfer_reason_required"}, status=400)
        with transaction.atomic():
            proposal = get_object_or_404(
                RequirementProposal.objects.select_for_update(of=("self",), no_key=True).select_related(
                    "run__requirement"
                ),
                id=proposal_id,
                run__requirement_id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            if not proposal.issue_id:
                return Response({"error": "issue_not_dispatched"}, status=409)
            issue = Issue.objects.select_for_update(of=("self",), no_key=True).get(
                id=proposal.issue_id, project_id=project_id
            )
            current = list(IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True))
            if request.user.id not in current:
                return Response({"error": "issue_assignee_required"}, status=403)
            if target == request.user.id or not _eligible_member(project_id, proposal.workspace_id, target):
                return Response({"error": "assignee_not_project_member"}, status=400)
            new_ids = list(dict.fromkeys([str(item) for item in current if item != request.user.id] + [str(target)]))
            data = {"assignee_ids": new_ids}
            serializer = IssueCreateSerializer(issue, data=data, partial=True, context={"project_id": project_id})
            serializer.is_valid(raise_exception=True)
            serializer.save()
            saved_ids = {
                str(item) for item in IssueAssignee.objects.filter(issue=issue).values_list("assignee_id", flat=True)
            }
            if saved_ids != set(new_ids):
                raise serializers.ValidationError({"error": "assignee_not_project_member"})
            record = RequirementRecord(
                project=proposal.project,
                requirement=proposal.run.requirement,
                issue=issue,
                kind="transfer",
                details={"from": str(request.user.id), "to": str(target), "reason": reason.strip()},
            )
            record.save(created_by_id=request.user.id)
            old = json.dumps({"assignee_ids": [str(item) for item in current]})
            transaction.on_commit(
                lambda: issue_activity.delay(
                    type="issue.activity.updated",
                    requested_data=json.dumps(data),
                    actor_id=str(request.user.id),
                    issue_id=str(issue.id),
                    project_id=str(project_id),
                    current_instance=old,
                    epoch=int(timezone.now().timestamp()),
                    notification=True,
                    origin=base_host(request=request, is_app=True),
                ),
                robust=True,
            )
        return Response({"issue_id": str(issue.id), "assignee_ids": new_ids})
