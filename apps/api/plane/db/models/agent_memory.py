# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Durable project-memory versions and their native-file projection state."""

from django.db import models
from django.db.models import Q

from .project import ProjectBaseModel


class ProjectAgentMemory(ProjectBaseModel):
    project = models.OneToOneField("db.Project", on_delete=models.CASCADE, related_name="agent_memory_state")
    content = models.TextField(blank=True)
    sha256 = models.CharField(max_length=64)
    generation = models.PositiveBigIntegerField(default=1)
    projected_sha256 = models.CharField(max_length=64)
    projection_state = models.CharField(max_length=20, default="synced")

    class Meta:
        db_table = "project_agent_memories"


class ProjectAgentMemoryRevision(ProjectBaseModel):
    memory = models.ForeignKey(ProjectAgentMemory, on_delete=models.CASCADE, related_name="revisions")
    generation = models.PositiveBigIntegerField()
    base_sha256 = models.CharField(max_length=64)
    sha256 = models.CharField(max_length=64)
    content = models.TextField(blank=True)
    source = models.CharField(max_length=20)
    actor_id_snapshot = models.CharField(max_length=36, blank=True)
    run = models.ForeignKey(
        "db.RequirementRun", on_delete=models.PROTECT, null=True, blank=True, related_name="agent_memory_revisions"
    )
    projection_state = models.CharField(max_length=20, default="synced")
    projection_error = models.CharField(max_length=60, blank=True)
    observed_sha256 = models.CharField(max_length=64, blank=True)

    class Meta:
        db_table = "project_agent_memory_revisions"
        ordering = ("generation",)
        constraints = [
            models.UniqueConstraint(fields=["memory", "generation"], name="agent_memory_generation_unique"),
            models.UniqueConstraint(
                fields=["run"],
                condition=Q(run__isnull=False, deleted_at__isnull=True),
                name="agent_memory_run_unique",
            ),
        ]
