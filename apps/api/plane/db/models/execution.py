# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Records reserved for controlled development and testing execution."""

from django.db import models
from django.db.models import Q

from .project import ProjectBaseModel


class ExecutionRun(ProjectBaseModel):
    issue = models.ForeignKey("db.Issue", on_delete=models.PROTECT, related_name="execution_runs")
    requested_by = models.ForeignKey(
        "db.User", on_delete=models.SET_NULL, null=True, related_name="requested_executions"
    )
    requester_id_snapshot = models.CharField(max_length=36)
    kind = models.CharField(max_length=20)
    adapter = models.CharField(max_length=40)
    configuration_version = models.CharField(max_length=100)
    idempotency_key = models.CharField(max_length=100)
    request_digest = models.CharField(max_length=64)
    snapshot = models.JSONField(default=dict)
    status = models.CharField(max_length=30, default="queued")
    revision = models.PositiveIntegerField(default=1)
    last_event_sequence = models.PositiveBigIntegerField(default=0)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "execution_runs"
        constraints = [
            models.UniqueConstraint(
                fields=["project", "requester_id_snapshot", "kind", "idempotency_key"],
                condition=Q(deleted_at__isnull=True),
                name="execution_idempotency_unique",
            )
        ]


class ExecutionAttempt(ProjectBaseModel):
    run = models.ForeignKey(ExecutionRun, on_delete=models.CASCADE, related_name="attempts")
    ordinal = models.PositiveIntegerField()
    status = models.CharField(max_length=30, default="preparing")
    lease_token_hash = models.CharField(max_length=64)
    lease_expires_at = models.DateTimeField()
    heartbeat_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "execution_attempts"
        constraints = [models.UniqueConstraint(fields=["run", "ordinal"], name="execution_attempt_ordinal_unique")]


class ExecutionEvent(ProjectBaseModel):
    run = models.ForeignKey(ExecutionRun, on_delete=models.CASCADE, related_name="events")
    attempt = models.ForeignKey(
        ExecutionAttempt, on_delete=models.CASCADE, null=True, blank=True, related_name="events"
    )
    sequence = models.PositiveBigIntegerField()
    deduplication_key = models.CharField(max_length=100)
    kind = models.CharField(max_length=40)
    details = models.JSONField(default=dict)

    class Meta:
        db_table = "execution_events"
        ordering = ("sequence",)
        constraints = [
            models.UniqueConstraint(fields=["run", "sequence"], name="execution_event_sequence_unique"),
            models.UniqueConstraint(fields=["run", "deduplication_key"], name="execution_event_dedup_unique"),
        ]


class ExecutionArtifact(ProjectBaseModel):
    run = models.ForeignKey(ExecutionRun, on_delete=models.CASCADE, related_name="artifacts")
    attempt = models.ForeignKey(ExecutionAttempt, on_delete=models.CASCADE, related_name="artifacts")
    kind = models.CharField(max_length=40)
    filename = models.CharField(max_length=255)
    object_key = models.CharField(max_length=512)
    sha256 = models.CharField(max_length=64)
    size = models.PositiveBigIntegerField()
    metadata = models.JSONField(default=dict)

    class Meta:
        db_table = "execution_artifacts"
