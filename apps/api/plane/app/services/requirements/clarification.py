# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Tracked requirement questions and the gates shared by all workflow actions.

Callers must hold the parent requirement row lock before creating, changing or
checking questions. The lock also covers questions inserted concurrently.
"""

from plane.db.models import (
    ProjectMember,
    RequirementClarification,
    RequirementClarificationEvent,
    RequirementClarificationImpact,
    RequirementWorkflowSettings,
    User,
    WorkspaceMember,
)

CLOSED = {"resolved", "not_applicable"}
STAGES = {"dispatch": 0, "test": 1, "release": 2, "acceptance": 3}


def is_reviewer(requirement, user_id):
    """Business decisions belong to the configured owner, not every admin."""
    owner_id = reviewer_id(requirement)
    return bool(owner_id and owner_id == user_id)


def reviewer_id(requirement):
    settings = RequirementWorkflowSettings.objects.filter(project_id=requirement.project_id).first()
    return settings.acceptance_owner_id if settings and settings.acceptance_owner_id else requirement.created_by_id


def seed_run_questions(requirement, run):
    """Adopt only this unconfirmed run, without inventing historical answers."""
    if run.confirmed_at:
        return
    sources = [(f"run:{run.id}:question:{index}", text, None) for index, text in enumerate(run.open_questions)]
    for proposal in run.proposals.all():
        sources.extend(
            (f"run:{run.id}:proposal:{proposal.id}:{index}", text, proposal)
            for index, text in enumerate(proposal.open_questions)
        )
    for key, text, proposal in sources:
        if not isinstance(text, str) or not text.strip():
            continue
        question, created = RequirementClarification.objects.get_or_create(
            requirement=requirement,
            source_key=key,
            defaults={
                "project_id": requirement.project_id,
                "workspace_id": requirement.workspace_id,
                "run": run,
                "version_id": run.version_id,
                "origin": "hermes",
                "question": text,
                "applies_to_all": proposal is None,
            },
        )
        if created:
            RequirementClarificationEvent.objects.create(
                project_id=requirement.project_id,
                workspace_id=requirement.workspace_id,
                clarification=question,
                kind="created",
                details={"origin": "hermes", "run_id": str(run.id)},
            )
            if proposal:
                RequirementClarificationImpact.objects.create(
                    project_id=requirement.project_id,
                    workspace_id=requirement.workspace_id,
                    clarification=question,
                    proposal=proposal,
                    proposal_key=proposal.draft_key,
                )


def _active_exception_owner(requirement, owner_id):
    if not owner_id:
        return False
    return (
        User.objects.select_for_update(of=("self",), no_key=True).filter(id=owner_id, is_active=True).exists()
        and WorkspaceMember.objects.select_for_update(of=("self",), no_key=True)
        .filter(workspace_id=requirement.workspace_id, member_id=owner_id, is_active=True)
        .exists()
        and ProjectMember.objects.select_for_update(of=("self",), no_key=True)
        .filter(project_id=requirement.project_id, member_id=owner_id, is_active=True, role__gte=15)
        .exists()
    )


def blocking_questions(requirement, stage, proposal_ids=None):
    """Return unresolved questions that prevent the requested forward step."""
    proposal_ids = {str(value) for value in proposal_ids} if proposal_ids is not None else None
    questions = list(requirement.clarifications.exclude(status__in=CLOSED).prefetch_related("impacts__proposal"))
    owner_ids = sorted({question.exception_owner_id for question in questions if question.exception_owner_id})
    active_owners = {owner_id: _active_exception_owner(requirement, owner_id) for owner_id in owner_ids}
    blocked = []
    for question in questions:
        impacts = list(question.impacts.all())
        affected = (
            question.applies_to_all
            or not impacts
            or any(impact.proposal_id is None or impact.proposal.deleted_at is not None for impact in impacts)
        )
        if not affected and proposal_ids is not None:
            affected = any(str(impact.proposal_id) in proposal_ids for impact in impacts)
        if proposal_ids is None:
            affected = True
        if not affected:
            continue
        exception_stage = STAGES.get(question.exception_until)
        exception_valid = (
            exception_stage is not None
            and bool(question.exception_reason.strip())
            and active_owners.get(question.exception_owner_id, False)
            and STAGES[stage] < exception_stage
        )
        if not exception_valid:
            blocked.append(question)
    return blocked


def blocking_payload(questions):
    return {
        "error": "clarifications_unresolved",
        "clarifications": [
            {"id": str(item.id), "question": item.question, "status": item.status} for item in questions
        ],
    }
