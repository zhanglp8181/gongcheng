# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Project-scoped clarification workflow for requirement reviewers and participants."""

import hashlib
import json
import logging
import uuid
from html import escape
from urllib.parse import quote

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import serializers
from rest_framework.response import Response

from plane.app.serializers.issue import IssueCreateSerializer
from plane.app.services.requirements.clarification import CLOSED, is_reviewer, seed_run_questions
from plane.app.services.requirements.clarification_notifications import notify_clarification
from plane.app.views.base import BaseAPIView
from plane.app.views.requirement import RequirementPermission, _eligible_member, _issue_events
from plane.db.models import (
    IssueAssignee,
    Project,
    Requirement,
    RequirementClarification,
    RequirementClarificationEvent,
    RequirementClarificationImpact,
    RequirementProposal,
    RequirementRun,
)
from plane.utils.host import base_host

logger = logging.getLogger(__name__)


def _payload(question):
    return {
        "id": str(question.id),
        "question": question.question,
        "origin": question.origin,
        "status": question.status,
        "revision": question.revision,
        "run_id": str(question.run_id) if question.run_id else None,
        "version_id": str(question.version_id) if question.version_id else None,
        "applies_to_all": question.applies_to_all,
        "assignee_id": str(question.assignee_id) if question.assignee_id else None,
        "participant_ids": [str(value) for value in question.participants.values_list("id", flat=True)],
        "issue_id": str(question.issue_id) if question.issue_id else None,
        "decision": question.decision,
        "decision_by": str(question.decision_by_id) if question.decision_by_id else None,
        "decision_at": question.decision_at,
        "exception_until": question.exception_until,
        "exception_reason": question.exception_reason,
        "exception_owner_id": str(question.exception_owner_id) if question.exception_owner_id else None,
        "due_at": question.due_at,
        "impacts": [
            {
                "proposal_id": str(item.proposal_id) if item.proposal_id else None,
                "proposal_key": item.proposal_key,
                "applied_revision": item.applied_revision,
            }
            for item in question.impacts.all()
        ],
        "events": [
            {
                "id": str(item.id),
                "kind": item.kind,
                "details": item.details,
                "actor_id": str(item.created_by_id) if item.created_by_id else None,
                "created_at": item.created_at,
            }
            for item in question.events.all()
        ],
    }


def _event(question, user, kind, details):
    event = RequirementClarificationEvent(project=question.project, clarification=question, kind=kind, details=details)
    event.save(created_by_id=user.id)
    count = notify_clarification(question, event)
    event.details = {**event.details, "notifications_created": count}
    event.save(update_fields=["details", "updated_at"], disable_auto_set_user=True)


def _safe_issue_events(*args):
    try:
        _issue_events(*args, notification=False)
    except Exception:
        logger.exception("Failed to enqueue activity for a clarification work item")


def _text(value, limit=10000):
    return value.strip() if isinstance(value, str) and 0 < len(value.strip()) <= limit else None


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _proposals(requirement, values):
    if not isinstance(values, list) or len(values) > 200:
        return None
    ids = [_uuid(value) for value in values]
    if any(value is None for value in ids) or len(ids) != len(set(ids)):
        return None
    proposals = list(RequirementProposal.objects.filter(run__requirement=requirement, id__in=ids))
    return proposals if len(proposals) == len(ids) else None


def _set_impacts(question, proposals):
    wanted = {proposal.id for proposal in proposals}
    RequirementClarificationImpact.objects.filter(clarification=question).exclude(proposal_id__in=wanted).update(
        deleted_at=timezone.now()
    )
    for proposal in proposals:
        item = RequirementClarificationImpact.all_objects.filter(clarification=question, proposal=proposal).first()
        if item:
            item.deleted_at = None
            item.applied_revision = None
            item.save(update_fields=["deleted_at", "applied_revision", "updated_at"])
        else:
            RequirementClarificationImpact.objects.create(
                project=question.project, clarification=question, proposal=proposal, proposal_key=proposal.draft_key
            )


def _crossed(requirement, stage, question):
    if stage == "test":
        records = requirement.records.filter(kind="test_task")
        impacts = list(question.impacts.all())
        if not question.applies_to_all and impacts and all(item.proposal_id for item in impacts):
            issue_ids = [
                str(value)
                for value in RequirementProposal.objects.filter(
                    id__in=[item.proposal_id for item in impacts], issue_id__isnull=False
                ).values_list("issue_id", flat=True)
            ]
            records = records.filter(details__development_issue_id__in=issue_ids)
        return records.exists()
    kind, state = ("release", "success") if stage == "release" else ("acceptance", "passed")
    return requirement.records.filter(kind=kind, details__status=state).exists()


class RequirementClarificationEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def get(self, request, slug, project_id, requirement_id):
        requirement = get_object_or_404(Requirement, id=requirement_id, project_id=project_id, workspace__slug=slug)
        return Response(
            {
                "can_review": is_reviewer(requirement, request.user.id),
                "items": [_payload(question) for question in requirement.clarifications.all()],
            }
        )

    def post(self, request, slug, project_id, requirement_id):
        content, request_id = _text(request.data.get("question")), _uuid(request.data.get("request_id"))
        if not content or not request_id:
            return Response({"error": "question_and_request_id_required"}, status=400)
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            if not _eligible_member(project_id, requirement.workspace_id, request.user.id):
                return Response({"error": "member_not_in_project"}, status=403)
            key = f"human:{request_id}"
            existing = requirement.clarifications.filter(source_key=key).first()
            if existing:
                if existing.question != content or existing.created_by_id != request.user.id:
                    return Response({"error": "request_id_conflict"}, status=409)
                return Response(_payload(existing))
            question = RequirementClarification(
                project=requirement.project,
                requirement=requirement,
                question=content,
                source_key=key,
                origin="human",
                applies_to_all=True,
            )
            question.save(created_by_id=request.user.id)
            _event(question, request.user, "created", {"origin": "human", "request_id": str(request_id)})
            return Response(_payload(question), status=201)


class RequirementClarificationInitializeEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id, run_id):
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            Project.objects.select_for_update(of=("self",), no_key=True).get(id=project_id)
            if not is_reviewer(requirement, request.user.id):
                return Response({"error": "business_reviewer_required"}, status=403)
            if not _eligible_member(project_id, requirement.workspace_id, request.user.id):
                return Response({"error": "member_not_in_project"}, status=403)
            run = get_object_or_404(RequirementRun, id=run_id, requirement=requirement)
            if run.confirmed_at:
                return Response({"error": "historical_review_required"}, status=409)
            if run.status != "completed":
                return Response({"error": "run_not_ready"}, status=409)
            seed_run_questions(requirement, run)
            return Response({"items": [_payload(question) for question in requirement.clarifications.all()]})


class RequirementClarificationActionEndpoint(BaseAPIView):
    permission_classes = [RequirementPermission]

    def post(self, request, slug, project_id, requirement_id, clarification_id):
        action, request_id = request.data.get("action"), _uuid(request.data.get("request_id"))
        if not isinstance(action, str) or not request_id:
            return Response({"error": "action_and_request_id_required"}, status=400)
        try:
            digest = hashlib.sha256(json.dumps(request.data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        except (TypeError, ValueError):
            return Response({"error": "invalid_request"}, status=400)
        with transaction.atomic():
            requirement = get_object_or_404(
                Requirement.objects.select_for_update(of=("self",), no_key=True),
                id=requirement_id,
                project_id=project_id,
                workspace__slug=slug,
            )
            Project.objects.select_for_update(of=("self",), no_key=True).get(id=project_id)
            if not _eligible_member(project_id, requirement.workspace_id, request.user.id):
                return Response({"error": "member_not_in_project"}, status=403)
            question = get_object_or_404(RequirementClarification, id=clarification_id, requirement=requirement)
            duplicate = question.events.filter(details__request_id=str(request_id)).first()
            if duplicate:
                if duplicate.created_by_id != request.user.id or duplicate.details.get("request_hash") != digest:
                    return Response({"error": "request_id_conflict"}, status=409)
                return Response(_payload(question))
            if request.data.get("revision") != question.revision:
                return Response({"error": "clarification_changed"}, status=409)
            reviewer = is_reviewer(requirement, request.user.id)
            if action != "reply" and not reviewer:
                return Response({"error": "business_reviewer_required"}, status=403)
            if action == "reply":
                if question.status in CLOSED:
                    return Response({"error": "clarification_closed"}, status=409)
                if (
                    not reviewer
                    and question.assignee_id != request.user.id
                    and not question.participants.filter(id=request.user.id).exists()
                ):
                    return Response({"error": "clarification_participant_required"}, status=403)
                content = _text(request.data.get("content"))
                if not content:
                    return Response({"error": "reply_required"}, status=400)
                question.status = "answered"
                details = {"content": content}
            elif action == "assign":
                if question.status in CLOSED:
                    return Response({"error": "clarification_closed"}, status=409)
                assignee_id = _uuid(request.data.get("assignee_id"))
                raw_participants = request.data.get("participant_ids", [])
                if not assignee_id or not isinstance(raw_participants, list) or len(raw_participants) > 50:
                    return Response({"error": "valid_assignee_required"}, status=400)
                participants = [_uuid(value) for value in raw_participants]
                if any(value is None for value in participants):
                    return Response({"error": "invalid_participant"}, status=400)
                if not all(
                    _eligible_member(project_id, requirement.workspace_id, member)
                    for member in sorted(set([assignee_id, *participants]))
                ):
                    return Response({"error": "member_not_in_project"}, status=400)
                proposals = _proposals(requirement, request.data.get("proposal_ids", []))
                applies_to_all = request.data.get("applies_to_all", True)
                if proposals is None or not isinstance(applies_to_all, bool) or (not applies_to_all and not proposals):
                    return Response({"error": "valid_impacts_required"}, status=400)
                due = request.data.get("due_at")
                parsed_due = parse_datetime(due) if isinstance(due, str) else None
                if due and (not parsed_due or timezone.is_naive(parsed_due)):
                    return Response({"error": "invalid_due_at"}, status=400)
                _set_impacts(question, proposals)
                question.applies_to_all = applies_to_all
                question.assignee_id = assignee_id
                question.due_at = parsed_due
                question.last_reminder_due_at = None
                question.participants.set(participants)
                if question.status != "pending_application":
                    question.status = "assigned"
                if not question.issue_id:
                    requirement_url = (
                        f"{base_host(request=request, is_app=True).rstrip('/')}/{quote(slug, safe='')}/projects/"
                        f"{project_id}/requirements?requirement={requirement.id}"
                    )
                    data = {
                        "name": ("澄清：" + question.question)[:255],
                        "description_html": (
                            f'<p>{escape(question.question)}</p><p><a href="{escape(requirement_url, quote=True)}">'
                            f"{escape(requirement.title)}</a></p>"
                        ),
                        "assignee_ids": [str(assignee_id)],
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
                    if not IssueAssignee.objects.filter(issue=issue, assignee_id=assignee_id).exists():
                        raise serializers.ValidationError({"error": "member_not_in_project"})
                    question.issue = issue
                    transaction.on_commit(
                        lambda: _safe_issue_events(
                            issue, data, request.user.id, slug, base_host(request=request, is_app=True)
                        )
                    )
                else:
                    IssueAssignee.objects.filter(issue_id=question.issue_id).exclude(assignee_id=assignee_id).delete()
                    IssueAssignee.objects.get_or_create(
                        project=requirement.project, issue_id=question.issue_id, assignee_id=assignee_id
                    )
                details = {
                    "assignee_id": str(assignee_id),
                    "participant_ids": [str(x) for x in participants],
                    "proposal_ids": [str(x.id) for x in proposals],
                    "applies_to_all": applies_to_all,
                    "due_at": parsed_due.isoformat() if parsed_due else None,
                }
            elif action == "confirm":
                if question.status != "answered":
                    return Response({"error": "answer_required"}, status=409)
                decision = _text(request.data.get("decision"))
                needs_changes = request.data.get("needs_changes")
                if not decision or not isinstance(needs_changes, bool):
                    return Response({"error": "decision_and_impact_required"}, status=400)
                proposals = _proposals(requirement, request.data.get("proposal_ids", []))
                if proposals is None or (needs_changes and not proposals):
                    return Response({"error": "valid_impacts_required"}, status=400)
                no_change_reason = _text(request.data.get("no_change_reason"))
                if not needs_changes and not no_change_reason:
                    return Response({"error": "no_change_reason_required"}, status=400)
                _set_impacts(question, proposals)
                question.decision = decision
                question.decision_by = request.user
                question.decision_at = timezone.now()
                question.status = "pending_application" if needs_changes else "resolved"
                details = {
                    "decision": decision,
                    "needs_changes": needs_changes,
                    "no_change_reason": no_change_reason,
                    "baseline_revisions": {str(item.id): item.revision for item in proposals},
                }
            elif action == "apply":
                if question.status != "pending_application":
                    return Response({"error": "application_not_pending"}, status=409)
                latest = question.events.filter(kind="confirm").last()
                baseline = latest.details.get("baseline_revisions", {}) if latest else {}
                impacts = list(question.impacts.select_related("proposal"))
                current = {
                    str(item.proposal_id): item.proposal.revision
                    for item in impacts
                    if item.proposal_id and item.proposal.deleted_at is None
                }
                if not baseline or set(current) != set(baseline) or request.data.get("expected_revisions") != current:
                    return Response({"error": "proposal_changed"}, status=409)
                if any(current[key] <= value for key, value in baseline.items()):
                    return Response({"error": "all_impacted_proposals_must_be_updated"}, status=409)
                if any(item.proposal.run.confirmed_at for item in impacts):
                    return Response({"error": "dispatched_change_requires_new_requirement"}, status=409)
                for item in impacts:
                    item.applied_revision = current[str(item.proposal_id)]
                    item.save(update_fields=["applied_revision", "updated_at"])
                question.status = "resolved"
                details = {"applied_revisions": current}
            elif action == "exception":
                if question.status in CLOSED:
                    return Response({"error": "clarification_closed"}, status=409)
                reason, owner, stage = (
                    _text(request.data.get("reason")),
                    _uuid(request.data.get("owner_id")),
                    request.data.get("until"),
                )
                if not reason or not owner or stage not in {"test", "release", "acceptance"}:
                    return Response({"error": "exception_details_required"}, status=400)
                if not _eligible_member(project_id, requirement.workspace_id, owner):
                    return Response({"error": "member_not_in_project"}, status=400)
                if _crossed(requirement, stage, question):
                    return Response({"error": "exception_stage_already_reached"}, status=409)
                question.exception_reason, question.exception_owner_id, question.exception_until = reason, owner, stage
                details = {"reason": reason, "owner_id": str(owner), "until": stage}
            elif action in {"return", "not_applicable", "reopen"}:
                reason = _text(request.data.get("reason"))
                if not reason:
                    return Response({"error": "reason_required"}, status=400)
                if action == "return":
                    if question.status not in {"answered", "pending_application"}:
                        return Response({"error": "answer_required"}, status=409)
                    question.status, question.decision, question.decision_by, question.decision_at = (
                        "assigned",
                        "",
                        None,
                        None,
                    )
                elif action == "not_applicable":
                    if question.status in CLOSED:
                        return Response({"error": "clarification_closed"}, status=409)
                    question.status, question.decision, question.decision_by, question.decision_at = (
                        "not_applicable",
                        reason,
                        request.user,
                        timezone.now(),
                    )
                else:
                    if question.status not in CLOSED:
                        return Response({"error": "clarification_not_closed"}, status=409)
                    question.status = "assigned" if question.assignee_id else "pending"
                    question.exception_until, question.exception_reason, question.exception_owner = "", "", None
                details = {"reason": reason}
            else:
                return Response({"error": "unknown_action"}, status=400)
            question.revision += 1
            question.save()
            details.update({"request_id": str(request_id), "request_hash": digest})
            _event(question, request.user, action, details)
            return Response(_payload(question))
