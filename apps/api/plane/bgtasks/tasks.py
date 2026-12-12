# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Isolated, bounded background work for requirement documents and Hermes."""

import hashlib
import json
import logging
import os
from datetime import timedelta

import requests
from celery import shared_task
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from plane.app.services.requirements.document import DocumentError, MAX_FILE_BYTES, parse_document
from plane.app.services.requirements.agent_memory_io import (
    NativeMemoryError,
    native_memory_enabled,
    read_native_memory,
    write_native_memory,
)
from plane.app.services.requirements.agent_memory_state import (
    MemoryStateError,
    prepare_project_memory,
    project_memory_revision,
    record_agent_candidate_locked,
)
from plane.app.services.requirements.clarification_notifications import notify_clarification
from plane.app.services.requirements.result import InvalidProposal, validate_result
from plane.db.models import (
    Module,
    ProjectAgentMemory,
    ProjectMember,
    Requirement,
    RequirementClarification,
    RequirementClarificationEvent,
    RequirementProposal,
    RequirementRun,
    RequirementVersion,
    User,
    WorkspaceMember,
)
from plane.settings.storage import S3Storage

logger = logging.getLogger(__name__)


@shared_task(queue="requirements", soft_time_limit=90, time_limit=110)
def retry_project_memory_projections():
    """Retry committed file projections; never log project memory or credentials."""
    pending = list(
        ProjectAgentMemory.objects.filter(projection_state="pending")
        .order_by("updated_at")
        .values_list("id", flat=True)[:2]
    )
    for memory_id in pending:
        try:
            project_memory_revision(memory_id, read_native_memory, write_native_memory)
        except (MemoryStateError, NativeMemoryError):
            # The row remains pending; a later beat retries. Conflicts detected
            # by the projector are persisted separately and are not retried.
            # Move an unavailable project to the back of the queue so it
            # cannot starve other pending projects.
            ProjectAgentMemory.objects.filter(id=memory_id, projection_state="pending").update(
                updated_at=timezone.now()
            )
            continue


@shared_task(queue="requirements", soft_time_limit=60, time_limit=75)
def parse_requirement_version(version_id):
    if not RequirementVersion.objects.filter(id=version_id, parse_status="pending").update(
        parse_status="running", updated_at=timezone.now()
    ):
        return
    try:
        version = RequirementVersion.objects.get(id=version_id)
        storage = S3Storage()
        body = storage.s3_client.get_object(Bucket=storage.aws_storage_bucket_name, Key=version.object_key)["Body"]
        try:
            data = body.read(MAX_FILE_BYTES + 1)
        finally:
            body.close()
        if len(data) != version.size or hashlib.sha256(data).hexdigest() != version.sha256:
            raise DocumentError("document_integrity_error")
        fragments = [{"locator": part.locator, "text": part.text} for part in parse_document(version.filename, data)]
        RequirementVersion.objects.filter(id=version_id, parse_status="running").update(
            parse_status="ready", parse_error="", fragments=fragments, updated_at=timezone.now()
        )
    except DocumentError as exc:
        RequirementVersion.objects.filter(id=version_id, parse_status="running").update(
            parse_status="failed", parse_error=str(exc)[:100], updated_at=timezone.now()
        )
    except Exception:
        RequirementVersion.objects.filter(id=version_id, parse_status="running").update(
            parse_status="failed", parse_error="document_processing_failed", updated_at=timezone.now()
        )


def _still_authorized(run, lock=False):
    users = User.objects.filter(id=run.created_by_id, is_active=True)
    workspace_members = WorkspaceMember.objects.filter(
        workspace_id=run.workspace_id, member_id=run.created_by_id, is_active=True
    )
    project_members = ProjectMember.objects.filter(
        project_id=run.project_id, member_id=run.created_by_id, is_active=True, role__gte=15
    )
    if lock:
        users = users.select_for_update(of=("self",), no_key=True)
        workspace_members = workspace_members.select_for_update(of=("self",), no_key=True)
        project_members = project_members.select_for_update(of=("self",), no_key=True)
    return bool(run.created_by_id) and users.exists() and workspace_members.exists() and project_members.exists()


def _source_audit(runtime, checks):
    if not isinstance(checks, list) or len(checks) > 12:
        raise InvalidProposal("invalid_source_audit")
    reads = runtime.get("source_reads", []) if isinstance(runtime, dict) else []
    if not isinstance(reads, list) or len(reads) > 12:
        raise InvalidProposal("invalid_source_audit")
    safe = []
    for item in reads:
        if not isinstance(item, dict):
            raise InvalidProposal("invalid_source_audit")
        start, end, total = item.get("start_line"), item.get("end_line"), item.get("total_lines")
        if (
            any(isinstance(value, bool) or not isinstance(value, int) for value in (start, end, total))
            or start < 1
            or end < start
            or end > total
        ):
            raise InvalidProposal("invalid_source_audit")
        match = any(
            isinstance(check, dict)
            and check.get("source_id") == item.get("id")
            and all(check.get(key) == item.get(key) for key in ("module_id", "path", "origin", "version", "sha256"))
            and check.get("start_line") == start
            and isinstance(check.get("end_line"), int)
            and end <= check["end_line"]
            for check in checks
        )
        if not match:
            raise InvalidProposal("invalid_source_audit")
        safe.append(
            {
                key: item[key]
                for key in (
                    "id",
                    "module_id",
                    "path",
                    "origin",
                    "version",
                    "sha256",
                    "start_line",
                    "end_line",
                    "total_lines",
                )
            }
        )
    return safe


@shared_task(queue="requirements", soft_time_limit=330, time_limit=350)
def run_requirement_analysis(run_id):
    if not RequirementRun.objects.filter(id=run_id, status="queued").update(
        status="running", started_at=timezone.now()
    ):
        return
    error = "analysis_failed"
    try:
        run = RequirementRun.objects.select_related("version").get(id=run_id)
        if not _still_authorized(run):
            raise InvalidProposal("permission_changed")
        if run.version.parse_status != "ready":
            raise InvalidProposal("document_not_ready")
        memory_enabled = native_memory_enabled(run.project_id)
        allow_memory_write = memory_enabled and os.environ.get("PLANE_AGENT_MEMORY_WRITES_ENABLED") == "1"
        memory_revision = None
        with transaction.atomic():
            initial_run = RequirementRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id)
            if initial_run.status != "running" or not _still_authorized(initial_run, lock=True):
                raise InvalidProposal("permission_changed")
            if memory_enabled:
                memory_state, projection = prepare_project_memory(run.project_id, read_native_memory)
                memory_revision = memory_state.sha256
        if memory_enabled and projection != "synced":
            raise InvalidProposal("memory_projection_" + projection)
        fragments = run.version.fragments
        if sum(len(item["text"]) for item in fragments) > 300_000:
            raise InvalidProposal("document_too_long_for_analysis")
        modules = list(
            Module.objects.filter(project_id=run.project_id, archived_at__isnull=True).values(
                "id", "name", "description", "lead_id"
            )
        )
        if not modules:
            raise InvalidProposal("project_has_no_modules")
        module_snapshot = [
            {
                "id": str(module["id"]),
                "name": module["name"],
                "description": module["description"],
                "lead_id": str(module["lead_id"]) if module["lead_id"] else None,
            }
            for module in modules
        ]
        initial_info = run.runtime_info if isinstance(run.runtime_info, dict) else {}
        RequirementRun.objects.filter(id=run_id, status="running").update(
            runtime_info={**initial_info, "module_snapshot": module_snapshot}
        )
        url = os.environ.get("PLANE_HERMES_URL", "")
        token = os.environ.get("PLANE_HERMES_TOKEN", "")
        if not url or not token:
            raise InvalidProposal("hermes_not_configured")
        payload = {
            "project_id": str(run.project_id),
            "run_id": str(run.id),
            "expected_memory_enabled": memory_enabled,
            "expected_memory_sha256": memory_revision,
            "allow_memory_write": allow_memory_write,
            "source_sha256": run.version.sha256,
            "fragments": fragments,
            "modules": [{key: module[key] for key in ("id", "name", "description")} for module in module_snapshot],
            "confirmed_clarifications": initial_info.get("clarification_snapshot", []),
        }
        with requests.post(
            url.rstrip("/") + "/analyze",
            headers={"Authorization": "Bearer " + token},
            json=payload,
            timeout=(5, 310),
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                error_code = "hermes_request_failed"
                try:
                    failure = json.loads(response.raw.read(4097, decode_content=True))
                    safe_errors = {
                        "hermes_timeout",
                        "hermes_native_failed",
                        "hermes_runtime_invalid",
                        "invalid_model_configuration",
                        "native_history_conflict",
                        "native_history_invalid",
                        "native_file_changed",
                        "project_busy",
                    }
                    if isinstance(failure, dict) and failure.get("error") in safe_errors:
                        error_code = failure["error"]
                except (ValueError, TypeError):
                    pass
                raise InvalidProposal(error_code)
            raw = response.raw.read(1_000_001, decode_content=True)
            if len(raw) > 1_000_000:
                raise InvalidProposal("hermes_output_too_large")
        result = json.loads(raw)
        proposals, questions = validate_result(result.get("result"), fragments, [module["id"] for module in modules])
        if not _still_authorized(run):
            raise InvalidProposal("permission_changed")
        runtime = result.get("runtime", {})
        runtime_info = (
            {key: value[:200] for key in ("engine", "version", "model") if isinstance((value := runtime.get(key)), str)}
            if isinstance(runtime, dict)
            else {}
        )
        runtime_info["module_snapshot"] = module_snapshot
        if isinstance(runtime, dict) and isinstance(runtime.get("native_files"), dict):
            runtime_info["native_files"] = runtime["native_files"]
        memory = runtime.get("project_memory") if isinstance(runtime, dict) else None
        if memory_enabled != (memory is not None):
            raise InvalidProposal("invalid_memory_snapshot")
        candidate = runtime.get("memory_candidate") if isinstance(runtime, dict) else None
        if not allow_memory_write and candidate is not None:
            raise InvalidProposal("invalid_memory_candidate")
        if allow_memory_write:
            if (
                not isinstance(candidate, dict)
                or set(candidate) != {"content", "base_sha256", "sha256", "changed"}
                or not isinstance(candidate.get("content"), str)
                or type(candidate.get("changed")) is not bool
                or candidate.get("base_sha256") != memory_revision
            ):
                raise InvalidProposal("invalid_memory_candidate")
            raw_memory = candidate["content"].encode("utf-8")
            if (
                len(raw_memory) > 100_000
                or hashlib.sha256(raw_memory).hexdigest() != candidate["sha256"]
                or candidate["changed"] != (candidate["sha256"] != memory_revision)
            ):
                raise InvalidProposal("invalid_memory_candidate")
        if memory is not None:
            before = runtime_info.get("native_files", {}).get("before", {})
            if (
                not isinstance(memory, dict)
                or not isinstance(memory.get("sha256"), str)
                or len(memory["sha256"]) != 64
                or any(char not in "0123456789abcdef" for char in memory["sha256"])
                or type(memory.get("size")) is not int
                or not 0 <= memory["size"] <= 100_000
                or not isinstance(before, dict)
                or before.get("memory") != memory["sha256"]
            ):
                raise InvalidProposal("invalid_memory_snapshot")
            runtime_info["project_memory"] = {"sha256": memory["sha256"], "size": memory["size"]}
        limits = runtime.get("limits") if isinstance(runtime, dict) else None
        if limits is not None:
            bounds = {"max_iterations": (1, 40), "max_tool_calls": (1, 100), "timeout_seconds": (10, 300)}
            used = runtime.get("tool_calls_used")
            if (
                not isinstance(limits, dict)
                or set(limits) != set(bounds)
                or any(
                    type(limits[key]) is not int or not low <= limits[key] <= high
                    for key, (low, high) in bounds.items()
                )
                or type(used) is not int
                or not 0 <= used <= limits["max_tool_calls"]
            ):
                raise InvalidProposal("invalid_runtime_limits")
            runtime_info["limits"] = limits
            runtime_info["tool_calls_used"] = used
        tool_policy = runtime.get("tool_policy") if isinstance(runtime, dict) else None
        if (
            isinstance(tool_policy, dict)
            and isinstance(tool_policy.get("revision"), str)
            and len(tool_policy["revision"]) == 64
            and all(char in "0123456789abcdef" for char in tool_policy["revision"])
            and isinstance(tool_policy.get("tools"), dict)
            and set(tool_policy["tools"]) == {"skills", "project_source_read", "memory"}
            and all(isinstance(enabled, bool) for enabled in tool_policy["tools"].values())
            and isinstance(tool_policy.get("disabled_skills"), list)
            and all(isinstance(name, str) and len(name) <= 64 for name in tool_policy["disabled_skills"])
        ):
            runtime_info["tool_policy"] = tool_policy
        project_skill = runtime.get("project_skill") if isinstance(runtime, dict) else None
        if (
            isinstance(project_skill, dict)
            and project_skill.get("name") == "project-requirement-analysis"
            and isinstance(project_skill.get("sha256"), str)
            and len(project_skill["sha256"]) == 64
            and all(c in "0123456789abcdef" for c in project_skill["sha256"])
        ):
            runtime_info["project_skill"] = {"name": project_skill["name"], "sha256": project_skill["sha256"]}
        with transaction.atomic():
            current = RequirementRun.objects.select_for_update(of=("self",), no_key=True).get(id=run_id)
            if current.status != "running":
                return
            if not _still_authorized(current, lock=True):
                raise InvalidProposal("permission_changed")
            if memory is not None:
                current_memory = ProjectAgentMemory.objects.select_for_update(of=("self",), no_key=True).get(
                    project_id=current.project_id
                )
                if (
                    current_memory.projection_state != "synced"
                    or current_memory.sha256 != memory_revision
                    or current_memory.projected_sha256 != memory_revision
                    or memory["sha256"] != memory_revision
                ):
                    raise InvalidProposal("memory_version_changed")
            existing_info = current.runtime_info if isinstance(current.runtime_info, dict) else {}
            checks = existing_info.get("source_access_checks", [])
            runtime_info["source_access_checks"] = checks
            runtime_info["clarification_snapshot"] = existing_info.get("clarification_snapshot", [])
            runtime_info["memory_access_checks"] = existing_info.get("memory_access_checks", [])
            if candidate and candidate["changed"]:
                memory_checks = runtime_info["memory_access_checks"]
                if not isinstance(memory_checks, list) or not memory_checks:
                    raise InvalidProposal("invalid_memory_candidate")
                revision = record_agent_candidate_locked(run_id, memory_revision, candidate["content"])
                runtime_info["memory_update"] = {
                    "revision_id": str(revision.id),
                    "base_sha256": revision.base_sha256,
                    "sha256": revision.sha256,
                }
                transaction.on_commit(lambda: retry_project_memory_projections.delay(), robust=True)
            runtime_info["source_reads"] = _source_audit(runtime, checks)
            catalog_revision = runtime.get("source_catalog_revision") if isinstance(runtime, dict) else None
            if (
                isinstance(catalog_revision, str)
                and len(catalog_revision) == 64
                and all(char in "0123456789abcdef" for char in catalog_revision)
            ):
                runtime_info["source_catalog_revision"] = catalog_revision
            RequirementProposal.objects.bulk_create(
                [
                    RequirementProposal(
                        run=current, project_id=current.project_id, workspace_id=current.workspace_id, **proposal
                    )
                    for proposal in proposals
                ]
            )
            current.open_questions = questions
            current.runtime_info = runtime_info
            current.status = "completed"
            current.finished_at = timezone.now()
            current.save(update_fields=["open_questions", "runtime_info", "status", "finished_at", "updated_at"])
    except InvalidProposal as exc:
        error = str(exc)[:100]
    except (MemoryStateError, NativeMemoryError) as exc:
        error = str(exc)[:100]
    except (ValueError, TypeError, KeyError):
        error = "invalid_hermes_response"
    except requests.Timeout:
        error = "hermes_timeout"
    except requests.RequestException:
        error = "hermes_unavailable"
    except Exception:
        error = "analysis_failed"
    RequirementRun.objects.filter(id=run_id, status="running").update(
        status="failed", error_code=error, finished_at=timezone.now()
    )


@shared_task
def expire_stalled_requirement_jobs():
    cutoff = timezone.now() - timedelta(minutes=10)
    RequirementVersion.objects.filter(parse_status__in=["pending", "running"], updated_at__lt=cutoff).update(
        parse_status="failed", parse_error="document_processing_timeout", updated_at=timezone.now()
    )
    RequirementRun.objects.filter(status="queued", created_at__lt=cutoff).update(
        status="failed", error_code="analysis_timeout", finished_at=timezone.now()
    )
    RequirementRun.objects.filter(status="running", started_at__lt=cutoff).update(
        status="failed", error_code="analysis_timeout", finished_at=timezone.now()
    )


@shared_task(queue="requirements")
def notify_overdue_clarifications():
    """Create a single, durable reminder for each due date; failures retry on the next beat."""
    candidates = list(
        RequirementClarification.objects.filter(due_at__lte=timezone.now(), issue_id__isnull=False)
        .exclude(status__in=["resolved", "not_applicable"])
        .filter(Q(last_reminder_due_at__isnull=True) | ~Q(last_reminder_due_at=F("due_at")))
        .order_by("due_at", "id")
        .values_list("requirement_id", "id")[:200]
    )
    for requirement_id, question_id in candidates:
        try:
            with transaction.atomic():
                requirement = Requirement.objects.select_for_update(of=("self",), no_key=True).get(id=requirement_id)
                question = RequirementClarification.objects.filter(id=question_id, requirement=requirement).first()
                if (
                    not question
                    or not question.due_at
                    or question.due_at > timezone.now()
                    or question.status in {"resolved", "not_applicable"}
                    or question.last_reminder_due_at == question.due_at
                    or not question.issue_id
                ):
                    continue
                event = RequirementClarificationEvent(
                    project=question.project,
                    clarification=question,
                    kind="overdue",
                    details={"due_at": question.due_at.isoformat()},
                )
                event.save(disable_auto_set_user=True)
                count = notify_clarification(question, event)
                event.details = {**event.details, "notifications_created": count}
                event.save(update_fields=["details", "updated_at"], disable_auto_set_user=True)
                question.last_reminder_due_at = question.due_at
                question.save(update_fields=["last_reminder_due_at", "updated_at"], disable_auto_set_user=True)
        except Exception:
            logger.exception("Failed to create an overdue clarification reminder")
