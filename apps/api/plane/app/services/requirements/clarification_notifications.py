# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Atomic, in-database notifications for tracked clarification events."""

from plane.app.services.requirements.clarification import reviewer_id
from plane.db.models import Notification, ProjectMember, WorkspaceMember


LABELS = {
    "assign": "分配了澄清问题",
    "reply": "回复了澄清问题",
    "confirm": "确认了澄清结论",
    "apply": "更新了关联功能点",
    "return": "退回了澄清问题",
    "not_applicable": "关闭了澄清问题",
    "reopen": "重新打开了澄清问题",
    "exception": "设置了澄清例外",
    "overdue": "提醒澄清问题已逾期",
}


def notify_clarification(question, event):
    """Persist notices in the same transaction as the event, with stable event IDs."""
    if not question.issue_id or event.kind not in LABELS:
        return 0
    reviewer = reviewer_id(question.requirement)
    recipients = set(question.participants.values_list("id", flat=True))
    if question.assignee_id:
        recipients.add(question.assignee_id)
    if event.kind in {"reply", "overdue"} and reviewer:
        recipients.add(reviewer)
    if event.kind in {"exception", "overdue"} and question.exception_owner_id:
        recipients.add(question.exception_owner_id)
    recipients.discard(event.created_by_id)
    active = set(
        ProjectMember.objects.filter(
            project_id=question.project_id,
            member_id__in=recipients,
            member__is_active=True,
            is_active=True,
            role__gte=15,
        ).values_list("member_id", flat=True)
    )
    active &= set(
        WorkspaceMember.objects.filter(
            workspace_id=question.workspace_id, member_id__in=active, is_active=True
        ).values_list("member_id", flat=True)
    )
    issue = question.issue
    state = issue.state
    sent = 0
    for recipient in sorted(active):
        if Notification.objects.filter(receiver_id=recipient, data__clarification_event_id=str(event.id)).exists():
            continue
        Notification.objects.create(
            workspace_id=question.workspace_id,
            project_id=question.project_id,
            sender="in_app:requirement:clarification",
            triggered_by_id=event.created_by_id,
            receiver_id=recipient,
            entity_identifier=issue.id,
            entity_name="issue",
            title=question.question[:255],
            message=LABELS[event.kind],
            data={
                "clarification_event_id": str(event.id),
                "clarification_id": str(question.id),
                "issue": {
                    "id": str(issue.id),
                    "name": issue.name,
                    "identifier": issue.project.identifier,
                    "sequence_id": issue.sequence_id,
                    "state_name": state.name if state else "",
                    "state_group": state.group if state else "",
                },
                "issue_activity": {
                    "id": str(event.id),
                    "verb": event.kind,
                    "field": "clarification",
                    "actor": str(event.created_by_id) if event.created_by_id else "",
                    "new_value": question.question,
                    "old_value": "",
                },
            },
        )
        sent += 1
    return sent
