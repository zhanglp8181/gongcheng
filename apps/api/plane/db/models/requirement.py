# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from django.db import models

from .project import ProjectBaseModel


class RequirementWorkflowSettings(ProjectBaseModel):
    project = models.OneToOneField("db.Project", on_delete=models.CASCADE, related_name="requirement_workflow_settings")
    tester = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, related_name="requirement_testing_defaults"
    )
    release_owner = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, related_name="requirement_release_defaults"
    )
    acceptance_owner = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, related_name="requirement_acceptance_defaults"
    )
    revision = models.PositiveIntegerField(default=1)
    history = models.JSONField(default=list)

    class Meta:
        db_table = "requirement_workflow_settings"


class Requirement(ProjectBaseModel):
    title = models.CharField(max_length=255)
    background = models.TextField(blank=True)
    target_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=32, default="draft")

    class Meta:
        db_table = "requirements"
        ordering = ("-created_at",)


class RequirementVersion(ProjectBaseModel):
    requirement = models.ForeignKey(Requirement, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    filename = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    size = models.PositiveIntegerField()
    object_key = models.CharField(max_length=512)
    parse_status = models.CharField(max_length=20, default="pending")
    parse_error = models.CharField(max_length=100, blank=True)
    fragments = models.JSONField(default=list)

    class Meta:
        db_table = "requirement_versions"
        ordering = ("-number",)
        constraints = [
            models.UniqueConstraint(fields=["requirement", "number"], name="requirement_version_number_unique")
        ]


class RequirementRun(ProjectBaseModel):
    requirement = models.ForeignKey(Requirement, on_delete=models.CASCADE, related_name="runs")
    version = models.ForeignKey(RequirementVersion, on_delete=models.PROTECT, related_name="runs")
    status = models.CharField(max_length=20, default="queued")
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=100, blank=True)
    open_questions = models.JSONField(default=list)
    runtime_info = models.JSONField(default=dict)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, related_name="confirmed_requirement_runs"
    )

    class Meta:
        db_table = "requirement_runs"
        ordering = ("-created_at",)


class RequirementProposal(ProjectBaseModel):
    run = models.ForeignKey(RequirementRun, on_delete=models.CASCADE, related_name="proposals")
    draft_key = models.CharField(max_length=100)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    module = models.ForeignKey(
        "db.Module", on_delete=models.PROTECT, null=True, blank=True, related_name="requirement_proposals"
    )
    source_refs = models.JSONField(default=list)
    acceptance_criteria = models.JSONField(default=list)
    dependency_keys = models.JSONField(default=list)
    open_questions = models.JSONField(default=list)
    revision = models.PositiveIntegerField(default=1)
    issue = models.OneToOneField(
        "db.Issue", on_delete=models.PROTECT, null=True, blank=True, related_name="requirement_proposal"
    )

    class Meta:
        db_table = "requirement_proposals"
        ordering = ("created_at", "id")
        constraints = [models.UniqueConstraint(fields=["run", "draft_key"], name="requirement_run_draft_key_unique")]


class RequirementRecord(ProjectBaseModel):
    requirement = models.ForeignKey(Requirement, on_delete=models.CASCADE, related_name="records")
    issue = models.ForeignKey(
        "db.Issue", on_delete=models.PROTECT, null=True, blank=True, related_name="requirement_records"
    )
    kind = models.CharField(max_length=30)
    details = models.JSONField(default=dict)

    class Meta:
        db_table = "requirement_records"
        ordering = ("-created_at",)


class RequirementClarification(ProjectBaseModel):
    """A tracked question whose history is independent of editable AI output."""

    requirement = models.ForeignKey(Requirement, on_delete=models.CASCADE, related_name="clarifications")
    run = models.ForeignKey(RequirementRun, on_delete=models.PROTECT, null=True, blank=True, related_name="clarifications")
    version = models.ForeignKey(
        RequirementVersion, on_delete=models.PROTECT, null=True, blank=True, related_name="clarifications"
    )
    source_key = models.CharField(max_length=200)
    origin = models.CharField(max_length=20, default="human")
    question = models.TextField()
    status = models.CharField(max_length=30, default="pending")
    applies_to_all = models.BooleanField(default=True)
    assignee = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="assigned_requirement_clarifications"
    )
    participants = models.ManyToManyField("db.User", blank=True, related_name="participating_requirement_clarifications")
    issue = models.ForeignKey(
        "db.Issue", on_delete=models.PROTECT, null=True, blank=True, related_name="requirement_clarifications"
    )
    decision = models.TextField(blank=True)
    decision_by = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="confirmed_requirement_clarifications"
    )
    decision_at = models.DateTimeField(null=True, blank=True)
    exception_until = models.CharField(max_length=20, blank=True)
    exception_reason = models.TextField(blank=True)
    exception_owner = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="deferred_requirement_clarifications"
    )
    due_at = models.DateTimeField(null=True, blank=True)
    last_reminder_due_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)

    class Meta:
        db_table = "requirement_clarifications"
        ordering = ("created_at", "id")
        constraints = [
            models.UniqueConstraint(fields=["requirement", "source_key"], name="requirement_clarification_source_unique")
        ]


class RequirementClarificationImpact(ProjectBaseModel):
    clarification = models.ForeignKey(RequirementClarification, on_delete=models.CASCADE, related_name="impacts")
    proposal = models.ForeignKey(
        RequirementProposal, on_delete=models.SET_NULL, null=True, blank=True, related_name="clarification_impacts"
    )
    proposal_key = models.CharField(max_length=100)
    applied_revision = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = "requirement_clarification_impacts"
        constraints = [
            models.UniqueConstraint(fields=["clarification", "proposal"], name="clarification_proposal_unique")
        ]


class RequirementClarificationEvent(ProjectBaseModel):
    clarification = models.ForeignKey(RequirementClarification, on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=30)
    details = models.JSONField(default=dict)

    class Meta:
        db_table = "requirement_clarification_events"
        ordering = ("created_at", "id")
