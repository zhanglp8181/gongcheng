/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import type { TTranslationStore } from "@plane/i18n";

type Translate = TTranslationStore["t"];

export function requestErrorCode(value: unknown, mutation = false): string {
  if (!value || typeof value !== "object") return "error";
  const failure = value as {
    code?: string;
    request?: unknown;
    response?: { status?: number; data?: { error?: unknown } };
    error?: unknown;
  };
  const status = failure.response?.status;
  if (status === 401 || status === 403) return "request_permission";
  if (status && status >= 500) return "request_unavailable";
  const code = failure.response?.data?.error ?? failure.error;
  if (typeof code === "string") return code;
  if (status === 409) return "proposal_changed";
  if (!status && (failure.request || failure.code === "ERR_NETWORK" || failure.code === "ECONNABORTED"))
    return mutation ? "request_uncertain" : "request_network";
  return "error";
}

export function errorLabel(code: string, t: Translate): string {
  if (code === "clarifications_unresolved") return t("requirements.clarifications.blocked_notice");
  if (code === "hermes_timeout") return t("requirements.clarifications.agent_timed_out");
  if (code === "refresh_failed_after_save") return t("requirements.clarifications.refresh_failed");
  if (["memory_saved_pending", "memory_projection_pending", "memory_projection_conflict"].includes(code))
    return t(`requirements.clarifications.${code}`);
  if (["request_permission", "request_network", "request_uncertain", "request_unavailable"].includes(code))
    return t(`requirements.clarifications.${code}`);
  if (code === "answer_required") return t("requirements.clarifications.answer_required");
  if (code === "all_impacted_proposals_must_be_updated") return t("requirements.clarifications.application_pending");
  if (code === "exception_stage_already_reached") return t("requirements.clarifications.stage_already_reached");
  if (code === "dispatched_change_requires_new_requirement") return t("requirements.clarifications.dispatched_change");
  if (code === "historical_review_required") return t("requirements.clarifications.historical");
  if (
    [
      "reason_required",
      "reply_required",
      "no_change_reason_required",
      "exception_details_required",
      "decision_and_impact_required",
      "valid_impacts_required",
    ].includes(code)
  )
    return t("common.errors.required");
  if (code === "invalid_due_at") return `${t("due_date")} · ${t("common.errors.required")}`;
  if (code === "bug_fix_required") return `Bug · ${t("requirements.errors.development")}`;
  if (code === "test_task_already_assigned")
    return `${t("requirements.testing")} · ${t("assignee")} · ${t("requirements.transfer")}`;
  if (code === "requirement_already_dispatched") return `${t("duplicate_issues_found")} · ${t("requirements.new")}`;
  if (code === "requirement_version_outdated")
    return `${t("requirements.document")} · ${t("version")} · ${t("requirements.analyze")}`;
  if (code === "module_archived") return `${t("modules")} · ${t("archive")}`;
  if (code === "project_busy") return `${t("requirements.agent")} · ${t("requirements.states.running")}`;
  const names: Record<string, string> = {
    clarification_changed: "changed",
    proposal_changed: "changed",
    module_lead_not_project_member: "member",
    assignee_not_project_member: "member",
    tester_not_project_member: "member",
    development_owner_required: "member",
    valid_assignee_required: "member",
    member_not_in_project: "member",
    invalid_participant: "member",
    module_and_acceptance_required: "required",
    development_tasks_incomplete: "development",
    current_development_tasks_required: "development",
    current_test_pass_required: "prerequisite",
    successful_release_required: "prerequisite",
    bug_handoff_required: "development",
    feature_task_required: "required",
    feature_test_required: "required",
    request_id_conflict: "changed",
    workflow_settings_changed: "changed",
    hermes_unavailable: "hermes",
    hermes_not_configured: "hermes",
    hermes_request_failed: "hermes",
    hermes_native_failed: "hermes",
    model_probe_failed: "hermes",
    model_probe_timeout: "hermes",
    native_file_changed: "native_changed",
    memory_version_changed: "native_changed",
    native_history_conflict: "native_changed",
    source_catalog_changed: "native_changed",
  };
  return names[code] ? t(`requirements.errors.${names[code]}`) : t("common.errors.default.message");
}
