/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { API_BASE_URL } from "@plane/constants";
import { APIService } from "@/services/api.service";

export type TSourceRef = { locator: string; text: string };
export type TRequirementProposal = {
  id: string;
  draft_key: string;
  title: string;
  description: string;
  module_id: string | null;
  source_refs: TSourceRef[];
  acceptance_criteria: string[];
  dependency_keys: string[];
  open_questions: string[];
  revision: number;
  issue_id: string | null;
};
export type TRequirementVersion = {
  id: string;
  number: number;
  filename: string;
  sha256: string;
  parse_status: string;
  parse_error: string;
  fragments: { locator: string; text: string }[];
};
export type TRequirementRun = {
  id: string;
  version_id: string;
  status: string;
  error_code: string;
  open_questions: string[];
  confirmed_at: string | null;
  runtime_info: {
    engine?: string;
    model?: string;
    limits?: TRuntimeLimits;
    tool_calls_used?: number;
    module_snapshot?: { id: string; name: string; description: string; lead_id: string | null }[];
    source_catalog_revision?: string;
    clarification_snapshot?: {
      id: string;
      revision: number;
      question: string;
      decision: string;
      confirmed_by: string | null;
      confirmed_at: string | null;
    }[];
    source_reads?: (Omit<TSourceSnapshot, "size"> & { start_line: number; end_line: number; total_lines: number })[];
  };
  quality_warnings: { locator: string; text: string; conditions: string[] }[];
  proposals: TRequirementProposal[];
};
export type TRuntimeLimits = { max_iterations: number; max_tool_calls: number; timeout_seconds: number };
export type TRequirementRecord = {
  id: string;
  kind: string;
  issue_id: string | null;
  details: {
    status?: string;
    version?: string;
    repository_url?: string;
    commit?: string;
    test_url?: string;
    notes?: string;
    from?: string;
    to?: string;
    reason?: string;
    assignee_required?: string;
    development_issue_id?: string;
    development_issue_ids?: string[];
    release_target?: string;
  };
  created_at: string;
  created_by_id: string | null;
};
export type TRequirement = {
  id: string;
  title: string;
  background: string;
  status: string;
  versions: TRequirementVersion[];
  runs: TRequirementRun[];
  records: TRequirementRecord[];
  test_progress: Record<string, string>;
};
export type TClarificationEvent = {
  id: string;
  kind: string;
  details: Record<string, unknown>;
  actor_id: string | null;
  created_at: string;
};
export type TClarification = {
  id: string;
  question: string;
  origin: "hermes" | "human";
  status: "pending" | "assigned" | "answered" | "pending_application" | "resolved" | "not_applicable";
  revision: number;
  run_id: string | null;
  version_id: string | null;
  applies_to_all: boolean;
  assignee_id: string | null;
  participant_ids: string[];
  issue_id: string | null;
  decision: string;
  decision_by: string | null;
  decision_at: string | null;
  exception_until: string;
  exception_reason: string;
  exception_owner_id: string | null;
  due_at: string | null;
  impacts: { proposal_id: string | null; proposal_key: string; applied_revision: number | null }[];
  events: TClarificationEvent[];
};
export type TClarificationList = { can_review: boolean; items: TClarification[] };
export type TExecutionCapabilities = {
  version: number;
  capabilities: {
    kind: "development" | "testing";
    adapter: string;
    available: boolean;
    can_start: boolean;
    reason: string;
  }[];
};
export type TNativeFile = { content: string; revision: string };
export type TMemoryConflict = { saved: TNativeFile; native: TNativeFile };
export type TSourceSnapshot = {
  id: string;
  module_id: string;
  path: string;
  origin: string;
  version: string;
  sha256: string;
  size: number;
};
export type TSourceCatalog = { revision: string; entries: TSourceSnapshot[] };
export type TAgentSettings = {
  soul: TNativeFile;
  memory: TNativeFile;
  skills: string[];
  model: string;
  model_base_url: string;
  model_configured: boolean;
  model_revision: string;
  runtime_limits: TRuntimeLimits;
  native_file_max_bytes?: number;
  policy: TToolPolicy;
  policy_revision: string;
  tools: { name: string; description: string; enabled: boolean }[];
};
export type TToolPolicy = {
  version: number;
  tools: Record<string, boolean>;
  disabled_skills: string[];
  history: { actor_id: string; at: string; kind: string; name: string; enabled: boolean }[];
};
export type TPolicyUpdate = { policy: TToolPolicy; policy_revision: string };
export type TSkillFiles = { files: string[] };
export type TNativeFileHistory = {
  current_revision: string;
  entries: { id: string; revision: string; actor_id: string | null; at: string; action: string }[];
};
export type TModelSettings = {
  model: string;
  model_base_url: string;
  model_configured: boolean;
  model_revision: string;
  runtime_limits: TRuntimeLimits;
};
export type TModelProbe = { connected: true; model_revision: string };
export type TWorkflowSettings = {
  revision: number;
  tester_id: string | null;
  release_owner_id: string | null;
  acceptance_owner_id: string | null;
};

class RequirementService extends APIService {
  constructor() {
    super(API_BASE_URL);
  }

  base(workspaceSlug: string, projectId: string) {
    return `/api/workspaces/${workspaceSlug}/projects/${projectId}/requirements/`;
  }

  async executionCapabilities(workspaceSlug: string, projectId: string): Promise<TExecutionCapabilities> {
    return (await this.get(`/api/workspaces/${workspaceSlug}/projects/${projectId}/execution/capabilities/`)).data;
  }

  async list(workspaceSlug: string, projectId: string): Promise<TRequirement[]> {
    return (await this.get(this.base(workspaceSlug, projectId))).data;
  }

  async listPage(
    workspaceSlug: string,
    projectId: string,
    search: string,
    cursor: string,
    status: string
  ): Promise<{ items: TRequirement[]; total: number; next_cursor: string | null }> {
    const query = new URLSearchParams({ limit: "50", search });
    if (cursor) query.set("cursor", cursor);
    if (status) query.set("status", status);
    return (await this.get(`${this.base(workspaceSlug, projectId)}?${query}`)).data;
  }

  async detail(workspaceSlug: string, projectId: string, id: string): Promise<TRequirement> {
    return (await this.get(`${this.base(workspaceSlug, projectId)}${id}/`)).data;
  }

  async create(workspaceSlug: string, projectId: string, title: string): Promise<TRequirement> {
    return (await this.post(this.base(workspaceSlug, projectId), { title })).data;
  }

  async upload(workspaceSlug: string, projectId: string, id: string, file: File): Promise<void> {
    const data = new FormData();
    data.append("file", file);
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/versions/`, data);
  }

  async analyze(
    workspaceSlug: string,
    projectId: string,
    id: string,
    versionId: string,
    clarificationRevisions: Record<string, number> = {}
  ): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/runs/`, {
      version_id: versionId,
      clarification_revisions: clarificationRevisions,
    });
  }

  async saveProposal(
    workspaceSlug: string,
    projectId: string,
    id: string,
    runId: string,
    proposal: TRequirementProposal
  ): Promise<void> {
    await this.patch(`${this.base(workspaceSlug, projectId)}${id}/runs/${runId}/proposals/${proposal.id}/`, proposal);
  }

  async addProposal(
    workspaceSlug: string,
    projectId: string,
    id: string,
    runId: string,
    proposal: TRequirementProposal
  ): Promise<void> {
    const draft = { ...proposal, draft_key: `${proposal.draft_key.slice(0, 65)}-${Date.now()}` };
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/runs/${runId}/proposals/`, draft);
  }

  async deleteProposal(
    workspaceSlug: string,
    projectId: string,
    id: string,
    runId: string,
    proposal: TRequirementProposal
  ): Promise<void> {
    await this.delete(`${this.base(workspaceSlug, projectId)}${id}/runs/${runId}/proposals/${proposal.id}/`, {
      revision: proposal.revision,
    });
  }

  async confirm(workspaceSlug: string, projectId: string, id: string, run: TRequirementRun): Promise<void> {
    const expected_revisions = Object.fromEntries(run.proposals.map((item) => [item.id, item.revision]));
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/runs/${run.id}/confirm/`, { expected_revisions });
  }

  async clarifications(workspaceSlug: string, projectId: string, id: string): Promise<TClarificationList> {
    return (await this.get(`${this.base(workspaceSlug, projectId)}${id}/clarifications/`)).data;
  }

  async initializeClarifications(workspaceSlug: string, projectId: string, id: string, runId: string): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/runs/${runId}/clarifications/initialize/`, {});
  }

  async createClarification(
    workspaceSlug: string,
    projectId: string,
    id: string,
    question: string,
    requestId: string
  ): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/clarifications/`, { question, request_id: requestId });
  }

  async clarificationAction(
    workspaceSlug: string,
    projectId: string,
    id: string,
    question: TClarification,
    action: string,
    requestId: string,
    values: Record<string, unknown>
  ): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/clarifications/${question.id}/actions/`, {
      action,
      revision: question.revision,
      request_id: requestId,
      ...values,
    });
  }

  async transfer(
    workspaceSlug: string,
    projectId: string,
    id: string,
    proposalId: string,
    assigneeId: string,
    reason: string
  ): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/proposals/${proposalId}/transfer/`, {
      assignee_id: assigneeId,
      reason,
    });
  }

  async testingTask(
    workspaceSlug: string,
    projectId: string,
    id: string,
    testerId: string,
    developmentIssueId: string,
    title: string
  ): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/testing-task/`, {
      tester_id: testerId,
      development_issue_id: developmentIssueId,
      title,
    });
  }

  async workflowSettings(workspaceSlug: string, projectId: string): Promise<TWorkflowSettings> {
    return (await this.get(`${this.base(workspaceSlug, projectId)}workflow-settings/`)).data;
  }

  async saveWorkflowSettings(workspaceSlug: string, projectId: string, data: TWorkflowSettings): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}workflow-settings/`, data);
  }

  async stageTask(workspaceSlug: string, projectId: string, id: string, kind: "release" | "acceptance"): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/stage-task/`, { kind });
  }

  async record(
    workspaceSlug: string,
    projectId: string,
    id: string,
    kind: string,
    issueId: string | null,
    details: Record<string, string>
  ): Promise<void> {
    await this.post(`${this.base(workspaceSlug, projectId)}${id}/records/`, { kind, issue_id: issueId, details });
  }

  async agent(
    workspaceSlug: string,
    projectId: string,
    data: Record<string, string | boolean>
  ): Promise<
    | TAgentSettings
    | TNativeFile
    | TModelSettings
    | TModelProbe
    | TSourceCatalog
    | TPolicyUpdate
    | TSkillFiles
    | TNativeFileHistory
    | TMemoryConflict
  > {
    return (await this.post(`${this.base(workspaceSlug, projectId)}agent-settings/`, data)).data;
  }
}

export const requirementService = new RequirementService();
