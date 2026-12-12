/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { lazy, Suspense, useCallback, useDeferredValue, useEffect, useRef, useState } from "react";
import type { CSSProperties } from "react";
import { observer } from "mobx-react";
import { useParams, useSearchParams } from "react-router";
import useSWR from "swr";
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import type { IModule, TProjectMembership } from "@plane/types";
import { ClarificationPanel } from "@/components/requirements/clarification-panel";
import { getModuleColor } from "@/components/modules/module-colors";
import "@/components/modules/module-colors.css";
import { errorLabel, requestErrorCode } from "@/components/requirements/error-label";
import { useMember } from "@/hooks/store/use-member";
import { useUserPermissions } from "@/hooks/store/user";
import { ModuleService } from "@/services/module.service";
import projectMemberService from "@/services/project/project-member.service";
import {
  requirementService,
  type TAgentSettings,
  type TMemoryConflict,
  type TNativeFile,
  type TNativeFileHistory,
  type TRequirement,
  type TRequirementProposal,
  type TRequirementRecord,
  type TRequirementRun,
  type TRequirementVersion,
  type TSourceCatalog,
  type TWorkflowSettings,
} from "@/services/requirement.service";

const moduleService = new ModuleService();
const DocumentDrawer = lazy(() => import("@/components/requirements/document-drawer"));
const inputClass =
  "w-full rounded border border-subtle bg-layer-1 px-3 py-2 text-sm outline-none focus:border-accent-strong";
const buttonClass =
  "rounded border border-subtle px-3 py-2 text-sm font-medium hover:bg-layer-2 disabled:cursor-not-allowed disabled:opacity-50";
const primaryClass =
  "rounded bg-accent-primary px-3 py-2 text-sm font-medium text-on-color hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50";
const panelClass = "rounded-xl border border-subtle bg-layer-1 p-4 shadow-sm sm:p-5";
type Translate = ReturnType<typeof useTranslation>["t"];
type Action = (operation: () => Promise<void>, options?: { readOnly?: boolean }) => Promise<void>;

function statusLabel(value: string, t: Translate): string {
  const workflowStages: Record<string, string> = {
    draft: t("requirements.draft"),
    development: t("requirements.task"),
    testing: t("requirements.testing"),
    release: t("requirements.release"),
    acceptance: `${t("requirements.title")} · ${t("confirm")}`,
  };
  if (workflowStages[value]) return workflowStages[value];
  const names: Record<string, string> = {
    pending: "queued",
    queued: "queued",
    running: "running",
    ready: "ready",
    blocked: "blocked",
    passed: "passed",
    success: "passed",
    failed: "failed",
    rolled_back: "rolled_back",
    completed: "completed",
  };
  return names[value] ? t(`requirements.states.${names[value]}`) : value;
}

function sourceLabel(locator: string, t: Translate): string {
  const [kind, number] = locator.split(":");
  const names: Record<string, string> = { paragraph: "paragraph", line: "line", page: "page" };
  return names[kind] && number ? `${t(`requirements.states.${names[kind]}`)} ${number}` : locator;
}

function recordFeatureTitles(record: TRequirementRecord, proposals: TRequirementProposal[]): string {
  const targets = new Set(record.details.development_issue_ids ?? []);
  if (record.details.development_issue_id) targets.add(record.details.development_issue_id);
  if (record.kind === "development" && record.issue_id) targets.add(record.issue_id);
  return proposals
    .filter((proposal) => proposal.issue_id && targets.has(proposal.issue_id))
    .map((proposal) => proposal.title)
    .join("、");
}

function WorkflowSettingsPanel({
  settings,
  members,
  workspaceSlug,
  projectId,
  busy,
  act,
  onSaved,
  t,
}: {
  settings: TWorkflowSettings;
  members: TProjectMembership[];
  workspaceSlug: string;
  projectId: string;
  busy: boolean;
  act: Action;
  onSaved: () => Promise<unknown>;
  t: Translate;
}) {
  const [tester, setTester] = useState(settings.tester_id ?? "");
  const [publisher, setPublisher] = useState(settings.release_owner_id ?? "");
  const [reviewer, setReviewer] = useState(settings.acceptance_owner_id ?? "");
  return (
    <details className={panelClass}>
      <summary className="cursor-pointer font-semibold">
        {t("settings")} · {t("assignee")}
      </summary>
      <div className="mt-4 grid gap-2 sm:grid-cols-3">
        <MemberSelect
          members={members}
          value={tester}
          onChange={setTester}
          label={`${t("requirements.testing")} · ${t("assignee")}`}
        />
        <MemberSelect
          members={members}
          value={publisher}
          onChange={setPublisher}
          label={`${t("requirements.release")} · ${t("assignee")}`}
        />
        <MemberSelect
          members={members}
          value={reviewer}
          onChange={setReviewer}
          label={`${t("requirements.title")} · ${t("confirm")} · ${t("assignee")}`}
        />
      </div>
      <button
        type="button"
        className={`${buttonClass} mt-3`}
        disabled={busy || !publisher || !reviewer}
        onClick={() =>
          act(async () => {
            await requirementService.saveWorkflowSettings(workspaceSlug, projectId, {
              revision: settings.revision,
              tester_id: tester || null,
              release_owner_id: publisher,
              acceptance_owner_id: reviewer,
            });
            try {
              await onSaved();
            } catch {
              throw { error: "refresh_failed_after_save" };
            }
          })
        }
      >
        {t("save_changes")}
      </button>
    </details>
  );
}

function MemberSelect({
  members,
  value,
  onChange,
  label,
}: {
  members: TProjectMembership[];
  value: string;
  onChange: (id: string) => void;
  label: string;
}) {
  const { getUserDetails } = useMember();
  return (
    <select aria-label={label} className={inputClass} value={value} onChange={(event) => onChange(event.target.value)}>
      <option value="">{label}</option>
      {members
        .filter((member) => Number(member.role) >= 15)
        .map((member) => {
          const user = getUserDetails(member.member);
          return (
            <option key={member.member} value={member.member}>
              {user?.display_name || user?.email || member.member}
            </option>
          );
        })}
    </select>
  );
}

function ProposalCard({
  proposal,
  run,
  requirement,
  workspaceSlug,
  projectId,
  modules,
  members,
  busy,
  act,
  onDirty,
  t,
}: {
  proposal: TRequirementProposal;
  run: TRequirementRun;
  requirement: TRequirement;
  workspaceSlug: string;
  projectId: string;
  modules: IModule[];
  members: TProjectMembership[];
  busy: boolean;
  act: Action;
  onDirty: (id: string, dirty: boolean) => void;
  t: Translate;
}) {
  const [draft, setDraft] = useState(proposal);
  const [assignee, setAssignee] = useState("");
  const [reason, setReason] = useState("");
  const [sourceLocator, setSourceLocator] = useState("");
  const [selectingEvidence, setSelectingEvidence] = useState(false);
  useEffect(() => {
    onDirty(proposal.id, JSON.stringify(draft) !== JSON.stringify(proposal));
    return () => onDirty(proposal.id, false);
  }, [draft, proposal, onDirty]);
  const { getUserDetails } = useMember();
  const selectedModule = modules.find((module) => module.id === draft.module_id);
  const tone = getModuleColor(selectedModule?.id, modules);
  const lead = selectedModule?.lead_id ? getUserDetails(selectedModule.lead_id) : undefined;
  const editable = !run.confirmed_at;
  const version = requirement.versions.find((item) => item.id === run.version_id);
  const selectedFragment = version?.fragments?.find((item) => item.locator === sourceLocator);
  const packet = [
    t("requirements.task_package"),
    `${t("requirements.title")}: ${requirement.title}`,
    `${t("requirements.document")}: ${version?.filename ?? ""} · SHA-256: ${version?.sha256 ?? ""}`,
    `${t("modules")}: ${selectedModule?.name ?? ""}`,
    `\n${draft.title}\n${draft.description}`,
    `\n${t("requirements.criteria")}\n${draft.acceptance_criteria.map((item) => `- ${item}`).join("\n")}`,
    `\n${t("common.dependencies")}\n${draft.dependency_keys.join("\n")}`,
    `\n${t("requirements.questions")}\n${draft.open_questions.join("\n")}`,
    `\n${t("requirements.evidence")}\n${draft.source_refs.map((ref) => `${sourceLabel(ref.locator, t)}: ${ref.text}`).join("\n")}`,
  ].join("\n");
  return (
    <article
      className={`${panelClass} ${tone ? "module-tone-surface" : ""} space-y-3`}
      style={tone ? ({ "--module-surface": tone.surface, "--module-border": tone.border } as CSSProperties) : undefined}
    >
      <div className="text-xs flex flex-wrap items-center justify-between gap-2 text-tertiary">
        <span>{draft.draft_key}</span>
        {selectedModule && tone && (
          <span
            className="rounded-full px-2.5 py-1 font-medium"
            style={{ backgroundColor: tone.badge, color: tone.text }}
          >
            {selectedModule.name} · {lead?.display_name || lead?.email || selectedModule.lead_id || "—"}
          </span>
        )}
        {draft.issue_id && (
          <span>
            {t("requirements.testing")} · {statusLabel(requirement.test_progress?.[draft.issue_id] ?? "queued", t)}
          </span>
        )}
        {draft.issue_id && (
          <a
            className="text-accent-primary underline"
            href={`/${workspaceSlug}/projects/${projectId}/issues/${draft.issue_id}`}
          >
            {t("requirements.task")}
          </a>
        )}
      </div>
      <label className="text-sm block space-y-1">
        <span>{t("title")}</span>
        <input
          className={inputClass}
          value={draft.title}
          disabled={!editable}
          onChange={(event) => setDraft({ ...draft, title: event.target.value })}
        />
      </label>
      <label className="text-sm block space-y-1">
        <span>{t("description")}</span>
        <textarea
          className={inputClass}
          rows={3}
          value={draft.description}
          disabled={!editable}
          onChange={(event) => setDraft({ ...draft, description: event.target.value })}
        />
      </label>
      <label className="text-sm block space-y-1">
        <span>{t("modules")}</span>
        <select
          className={inputClass}
          value={draft.module_id ?? ""}
          disabled={!editable}
          onChange={(event) => setDraft({ ...draft, module_id: event.target.value || null })}
        >
          <option value="">{t("requirements.no_module")}</option>
          {modules.map((module) => (
            <option key={module.id} value={module.id}>
              {module.name}
            </option>
          ))}
        </select>
      </label>
      {selectedModule && (
        <p className="text-xs text-tertiary">
          {t("assignee")}: {lead?.display_name || lead?.email || selectedModule.lead_id || "—"}
        </p>
      )}
      <label className="text-sm block space-y-1">
        <span>{t("requirements.criteria")}</span>
        <textarea
          className={inputClass}
          rows={3}
          value={draft.acceptance_criteria.join("\n")}
          disabled={!editable}
          onChange={(event) => setDraft({ ...draft, acceptance_criteria: event.target.value.split("\n") })}
        />
      </label>
      <label className="text-sm block space-y-1">
        <span>{t("common.dependencies")}</span>
        <textarea
          className={inputClass}
          rows={2}
          value={draft.dependency_keys.join("\n")}
          disabled={!editable}
          onChange={(event) => setDraft({ ...draft, dependency_keys: event.target.value.split("\n") })}
        />
      </label>
      <label className="text-sm block space-y-1">
        <span>{t("requirements.questions")}</span>
        <textarea className={inputClass} rows={2} value={draft.open_questions.join("\n")} readOnly />
      </label>
      <div className="text-sm rounded border-l-2 border-accent-strong bg-surface-1 px-3 py-2">
        <div className="text-xs mb-1 font-medium text-tertiary">{t("requirements.evidence")}</div>
        {draft.source_refs.map((ref, index) => (
          <div key={`${ref.locator}-${ref.text}`} className="flex items-start gap-2">
            <p>
              <span className="font-mono text-xs">{sourceLabel(ref.locator, t)}</span> · {ref.text}
            </p>
            {editable && (
              <button
                type="button"
                className={buttonClass}
                disabled={busy || draft.source_refs.length <= 1}
                onClick={() =>
                  setDraft({ ...draft, source_refs: draft.source_refs.filter((_, position) => position !== index) })
                }
              >
                {t("delete")}
              </button>
            )}
          </div>
        ))}
        {editable && version?.fragments?.length ? (
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              className={buttonClass}
              disabled={busy}
              onClick={() => setSelectingEvidence(!selectingEvidence)}
            >
              {t("add")} · {t("requirements.evidence")}
            </button>
            {selectingEvidence && (
              <>
                <select
                  aria-label={t("requirements.evidence")}
                  className={`${inputClass} min-w-0 flex-1`}
                  value={sourceLocator}
                  onChange={(event) => setSourceLocator(event.target.value)}
                >
                  <option value="">{t("requirements.evidence")}</option>
                  {version.fragments.map((fragment) => (
                    <option key={fragment.locator} value={fragment.locator}>
                      {sourceLabel(fragment.locator, t)} · {Array.from(fragment.text).slice(0, 90).join("")}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className={buttonClass}
                  disabled={busy || !selectedFragment || draft.source_refs.length >= 30}
                  onClick={() => {
                    if (!selectedFragment) return;
                    const text = Array.from(selectedFragment.text).slice(0, 4000).join("");
                    if (
                      !draft.source_refs.some((ref) => ref.locator === selectedFragment.locator && ref.text === text)
                    ) {
                      setDraft({
                        ...draft,
                        source_refs: [...draft.source_refs, { locator: selectedFragment.locator, text }],
                      });
                    }
                    setSourceLocator("");
                    setSelectingEvidence(false);
                  }}
                >
                  {t("add")}
                </button>
              </>
            )}
          </div>
        ) : null}
      </div>
      {editable && (
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className={primaryClass}
            disabled={busy}
            onClick={() =>
              act(() =>
                requirementService.saveProposal(workspaceSlug, projectId, requirement.id, run.id, {
                  ...draft,
                  acceptance_criteria: draft.acceptance_criteria.filter(Boolean),
                  dependency_keys: draft.dependency_keys.filter(Boolean),
                  open_questions: draft.open_questions.filter(Boolean),
                })
              )
            }
          >
            {t("save_changes")}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() =>
              act(() => requirementService.addProposal(workspaceSlug, projectId, requirement.id, run.id, draft))
            }
          >
            {t("add")}
          </button>
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() =>
              act(() => requirementService.deleteProposal(workspaceSlug, projectId, requirement.id, run.id, draft))
            }
          >
            {t("delete")}
          </button>
        </div>
      )}
      {draft.issue_id && (
        <details className="space-y-2">
          <summary className="text-sm cursor-pointer font-medium">{t("requirements.task_package")}</summary>
          <textarea className={inputClass} rows={8} readOnly value={packet} />
          <div className="grid gap-2 sm:grid-cols-2">
            <MemberSelect members={members} value={assignee} onChange={setAssignee} label={t("assignee")} />
            <input
              className={inputClass}
              value={reason}
              placeholder={t("requirements.reason")}
              onChange={(event) => setReason(event.target.value)}
            />
          </div>
          <button
            type="button"
            className={buttonClass}
            disabled={busy || !assignee || !reason.trim()}
            onClick={() =>
              act(() =>
                requirementService.transfer(workspaceSlug, projectId, requirement.id, draft.id, assignee, reason)
              )
            }
          >
            {t("requirements.transfer")}
          </button>
        </details>
      )}
    </article>
  );
}

function AgentPanel({
  workspaceSlug,
  projectId,
  busy,
  act,
  t,
  error,
}: {
  workspaceSlug: string;
  projectId: string;
  busy: boolean;
  act: Action;
  t: Translate;
  error: string;
}) {
  const [settings, setSettings] = useState<TAgentSettings>();
  const [kind, setKind] = useState("soul");
  const [skill, setSkill] = useState("");
  const [newSkill, setNewSkill] = useState("");
  const [nativePath, setNativePath] = useState("");
  const [newReference, setNewReference] = useState("");
  const [references, setReferences] = useState<string[]>([]);
  const [file, setFile] = useState<TNativeFile>();
  const [savedContent, setSavedContent] = useState("");
  const [fileHistory, setFileHistory] = useState<TNativeFileHistory>();
  const [historyFile, setHistoryFile] = useState<TNativeFile>();
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [testedModelRevision, setTestedModelRevision] = useState("");
  const [maxIterations, setMaxIterations] = useState("20");
  const [maxToolCalls, setMaxToolCalls] = useState("32");
  const [timeoutSeconds, setTimeoutSeconds] = useState("300");
  const [toolSearch, setToolSearch] = useState("");
  const [toolSource, setToolSource] = useState<TNativeFile & { name: string }>();
  const [memoryConflict, setMemoryConflict] = useState<TMemoryConflict>();
  const { getUserDetails } = useMember();
  useEffect(() => {
    if (!file || file.content === savedContent) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [file, savedContent]);
  const load = async () => {
    const value = await requirementService.agent(workspaceSlug, projectId, { action: "read" });
    if ("soul" in value) {
      setSettings(value);
      setFile(value.soul);
      setSavedContent(value.soul.content);
      setModel(value.model);
      setBaseUrl(value.model_base_url);
      setMaxIterations(String(value.runtime_limits?.max_iterations ?? 20));
      setMaxToolCalls(String(value.runtime_limits?.max_tool_calls ?? 32));
      setTimeoutSeconds(String(value.runtime_limits?.timeout_seconds ?? 300));
    }
  };
  const validLimits = [
    [maxIterations, 1, 40],
    [maxToolCalls, 1, 100],
    [timeoutSeconds, 10, 300],
  ].every(([value, minimum, maximum]) => {
    const number = Number(value);
    return /^\d{1,3}$/.test(String(value)) && number >= Number(minimum) && number <= Number(maximum);
  });
  const togglePolicy = (targetKind: "tool" | "skill", name: string, enabled: boolean) =>
    act(async () => {
      if (!settings) return;
      const updated = await requirementService.agent(workspaceSlug, projectId, {
        action: "write_policy",
        kind: targetKind,
        name,
        enabled,
        revision: settings.policy_revision,
      });
      if ("policy" in updated) {
        setSettings({
          ...settings,
          policy: updated.policy,
          policy_revision: updated.policy_revision,
          tools: settings.tools.map((tool) => ({ ...tool, enabled: updated.policy.tools[tool.name] ?? false })),
        });
      }
    });
  const toolLabel = (name: string) => {
    if (name === "skills") return t("requirements.clarifications.tool_skills");
    if (name === "project_source_read") return t("requirements.clarifications.tool_source");
    if (name === "memory") return t("requirements.clarifications.tool_memory");
    return name;
  };
  const toolDescription = (name: string) => {
    if (name === "skills") return t("requirements.clarifications.tool_skills_description");
    if (name === "project_source_read") return t("requirements.clarifications.tool_source_description");
    if (name === "memory") return t("requirements.clarifications.tool_memory_description");
    return "";
  };
  const changeFile = async (nextKind: string, nextSkill: string, nextPath = "") => {
    if (file && file.content !== savedContent && !window.confirm(t("requirements.clarifications.unsaved_warning")))
      return;
    const value = await requirementService.agent(workspaceSlug, projectId, {
      action: "read_file",
      kind: nextKind,
      name: nextSkill,
      path: nextPath,
    });
    if ("content" in value) {
      setKind(nextKind);
      setSkill(nextSkill);
      setNativePath(nextPath);
      setFile(value);
      setSavedContent(value.content);
      setFileHistory(undefined);
      setHistoryFile(undefined);
    }
    if (nextKind === "skill" && settings?.skills.includes(nextSkill)) {
      const result = await requirementService.agent(workspaceSlug, projectId, {
        action: "skill_files",
        name: nextSkill,
      });
      if ("files" in result) setReferences(result.files);
    } else {
      setReferences([]);
    }
  };
  const loadHistory = async () => {
    const value = await requirementService.agent(workspaceSlug, projectId, {
      action: "file_history",
      kind,
      name: skill,
      path: nativePath,
    });
    if ("current_revision" in value) setFileHistory(value);
  };
  const nativeFileBytes = file ? new TextEncoder().encode(file.content).byteLength : 0;
  const nativeFileMaxBytes = settings?.native_file_max_bytes ?? 100_000;
  return (
    <details
      className={panelClass}
      onToggle={(event) => {
        if (event.currentTarget.open && !settings) void act(load, { readOnly: true });
      }}
    >
      <summary className="cursor-pointer font-semibold">{t("requirements.agent")}</summary>
      {!settings && error && error !== "memory_projection_conflict" && (
        <div className="mt-4 flex flex-wrap items-center gap-3 text-sm" role="alert">
          <span>{errorLabel(error, t)}</span>
          <button type="button" className={buttonClass} disabled={busy} onClick={() => void act(load, { readOnly: true })}>
            {t("common.retry")}
          </button>
        </div>
      )}
      {(error === "memory_projection_conflict" || memoryConflict) && (
        <section className="mt-4 space-y-3 rounded-lg border border-subtle p-3">
          <p className="text-sm">{t("requirements.clarifications.memory_projection_conflict")}</p>
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() =>
              void act(
                async () => {
                  const value = await requirementService.agent(workspaceSlug, projectId, {
                    action: "inspect_memory_conflict",
                  });
                  if ("saved" in value && "native" in value) setMemoryConflict(value);
                },
                { readOnly: true }
              )
            }
          >
            {t("requirements.clarifications.memory_conflict_view")}
          </button>
          {memoryConflict && (
            <div className="grid gap-3 lg:grid-cols-2">
              {(["saved", "native"] as const).map((choice) => (
                <div className="space-y-2" key={choice}>
                  <h4 className="text-sm font-semibold">
                    {t(`requirements.clarifications.memory_conflict_${choice}`)}
                  </h4>
                  <p className="text-xs break-all text-tertiary">SHA-256 {memoryConflict[choice].revision}</p>
                  <textarea className={inputClass} rows={8} readOnly value={memoryConflict[choice].content} />
                  <button
                    type="button"
                    className={buttonClass}
                    disabled={busy}
                    onClick={() => {
                      if (!window.confirm(t("requirements.clarifications.memory_conflict_confirm"))) return;
                      void act(async () => {
                        try {
                          await requirementService.agent(workspaceSlug, projectId, {
                            action: "resolve_memory_conflict",
                            choice,
                            revision: memoryConflict.saved.revision,
                            native_revision: memoryConflict.native.revision,
                          });
                        } catch (failure) {
                          if (requestErrorCode(failure, true) === "memory_saved_pending") setMemoryConflict(undefined);
                          throw failure;
                        }
                        setMemoryConflict(undefined);
                        try {
                          await load();
                        } catch {
                          throw { error: "refresh_failed_after_save" };
                        }
                      });
                    }}
                  >
                    {t("requirements.clarifications.memory_conflict_choose")}
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>
      )}
      {settings && (
        <div className="mt-4 space-y-4">
          <section className="space-y-3 rounded-lg border border-subtle p-3">
            <h3 className="text-sm font-semibold">
              {t("requirements.model")} · {t("settings")}
            </h3>
            <div className="grid gap-3 sm:grid-cols-3">
              <label className="text-sm">
                {t("requirements.model")}
                <input
                  className={`${inputClass} mt-1`}
                  value={model}
                  onChange={(event) => setModel(event.target.value)}
                />
              </label>
              <label className="text-sm">
                URL
                <input
                  className={`${inputClass} mt-1`}
                  type="url"
                  value={baseUrl}
                  onChange={(event) => setBaseUrl(event.target.value)}
                />
              </label>
              <label className="text-sm">
                API · {t("workspace_settings.settings.webhooks.secret_key.title")}
                <input
                  className={`${inputClass} mt-1`}
                  type="password"
                  value={apiKey}
                  onChange={(event) => setApiKey(event.target.value)}
                />
              </label>
            </div>
            <p className="text-xs text-secondary">{t("requirements.clarifications.agent_key_hint")}</p>
            <div className="grid gap-3 sm:grid-cols-3">
              <label className="text-sm">
                {t("requirements.clarifications.agent_iterations")} (1–40)
                <input
                  className={`${inputClass} mt-1`}
                  type="number"
                  min={1}
                  max={40}
                  value={maxIterations}
                  onChange={(event) => setMaxIterations(event.target.value)}
                />
              </label>
              <label className="text-sm">
                {t("requirements.clarifications.agent_tool_calls")} (1–100)
                <input
                  className={`${inputClass} mt-1`}
                  type="number"
                  min={1}
                  max={100}
                  value={maxToolCalls}
                  onChange={(event) => setMaxToolCalls(event.target.value)}
                />
              </label>
              <label className="text-sm">
                {t("requirements.clarifications.agent_timeout")} (10–300)
                <input
                  className={`${inputClass} mt-1`}
                  type="number"
                  min={10}
                  max={300}
                  value={timeoutSeconds}
                  onChange={(event) => setTimeoutSeconds(event.target.value)}
                />
              </label>
            </div>
            <p className="text-xs text-secondary">{t("requirements.clarifications.agent_limits_hint")}</p>
            <button
              type="button"
              className={buttonClass}
              disabled={busy || !model || !baseUrl || !validLimits || (!apiKey && !settings.model_configured)}
              onClick={() =>
                act(async () => {
                  const updated = await requirementService.agent(workspaceSlug, projectId, {
                    action: "write_model",
                    model,
                    base_url: baseUrl,
                    api_key: apiKey,
                    max_iterations: maxIterations,
                    max_tool_calls: maxToolCalls,
                    timeout_seconds: timeoutSeconds,
                    revision: settings.model_revision,
                  });
                  if ("model_revision" in updated) setSettings({ ...settings, ...updated });
                  setApiKey("");
                })
              }
            >
              {t("save_changes")} · {t("requirements.model")}
            </button>
            <div className="space-y-2">
              <p className="text-xs text-secondary">{t("requirements.clarifications.model_test_hint")}</p>
              <button
                type="button"
                className={buttonClass}
                disabled={
                  busy ||
                  !settings.model_configured ||
                  model !== settings.model ||
                  baseUrl !== settings.model_base_url ||
                  !!apiKey
                }
                onClick={() => {
                  setTestedModelRevision("");
                  void act(
                    async () => {
                      const result = await requirementService.agent(workspaceSlug, projectId, {
                        action: "test_model",
                        revision: settings.model_revision,
                      });
                      if (
                        !("connected" in result) ||
                        result.connected !== true ||
                        result.model_revision !== settings.model_revision
                      )
                        throw { error: "model_probe_failed" };
                      setTestedModelRevision(result.model_revision);
                    },
                    { readOnly: true }
                  );
                }}
              >
                {t("requirements.clarifications.model_test")}
              </button>
              {testedModelRevision === settings.model_revision &&
                model === settings.model &&
                baseUrl === settings.model_base_url &&
                !apiKey && (
                  <p className="text-xs text-success-primary" role="status">
                    {t("requirements.clarifications.model_test_success")}
                  </p>
                )}
            </div>
          </section>
          <section className="space-y-2 rounded-lg border border-subtle p-3">
            <h3 className="text-sm font-semibold">{t("requirements.clarifications.agent_tools")}</h3>
            <p className="text-xs text-secondary">{t("requirements.clarifications.memory_read_only")}</p>
            <input
              className={inputClass}
              aria-label={t("common.search.label")}
              placeholder={t("common.search.placeholder")}
              value={toolSearch}
              onChange={(event) => setToolSearch(event.target.value)}
            />
            {settings.tools
              .filter((tool) =>
                `${tool.name} ${toolLabel(tool.name)}`.toLowerCase().includes(toolSearch.trim().toLowerCase())
              )
              .map((tool) => (
                <div
                  key={tool.name}
                  className="text-sm flex flex-wrap items-center justify-between gap-2 border-t border-subtle py-2"
                >
                  <div>
                    <strong>{toolLabel(tool.name)}</strong>
                    <span className="text-xs ml-2 text-tertiary">
                      {tool.enabled ? t("common.enabled") : t("common.disabled")}
                    </span>
                    <p className="text-xs mt-1 text-secondary">{toolDescription(tool.name)}</p>
                    {tool.name === "skills" && (
                      <p className="text-xs mt-1 break-all text-tertiary">
                        skills_list(category) · skill_view(name, file_path)
                      </p>
                    )}
                    {tool.name === "project_source_read" && (
                      <p className="text-xs mt-1 break-all text-tertiary">
                        project_source_read(source_id, start_line, end_line)
                      </p>
                    )}
                  </div>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy}
                      onClick={() =>
                        void act(
                          async () => {
                            const source = await requirementService.agent(workspaceSlug, projectId, {
                              action: "read_tool",
                              name: tool.name,
                            });
                            if ("content" in source) setToolSource({ ...source, name: tool.name });
                          },
                          { readOnly: true }
                        )
                      }
                    >
                      {t("requirements.clarifications.view_source")}
                    </button>
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy}
                      onClick={() => void togglePolicy("tool", tool.name, !tool.enabled)}
                    >
                      {tool.enabled ? t("common.actions.disable") : t("common.actions.enable")}
                    </button>
                  </div>
                </div>
              ))}
            {toolSource && (
              <details open className="rounded-md bg-surface-1 p-3">
                <summary className="break-all">
                  {toolLabel(toolSource.name)} · SHA-256 {toolSource.revision}
                </summary>
                <pre className="text-xs mt-2 max-h-96 overflow-auto break-words whitespace-pre-wrap">
                  {toolSource.content}
                </pre>
              </details>
            )}
          </section>
          {settings.skills.length > 0 && (
            <section className="space-y-2 rounded-lg border border-subtle p-3">
              <h3 className="text-sm font-semibold">{t("requirements.skill")}</h3>
              {settings.skills.map((name) => {
                const enabled = !settings.policy.disabled_skills.includes(name);
                const effective = enabled && settings.policy.tools.skills;
                return (
                  <div
                    key={name}
                    className="text-sm flex flex-wrap items-center justify-between gap-2 border-t border-subtle py-2"
                  >
                    <span>
                      {name} ·{" "}
                      <span className="text-xs text-tertiary">
                        {effective ? t("common.enabled") : t("common.disabled")}
                      </span>
                    </span>
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy}
                      onClick={() => void togglePolicy("skill", name, !enabled)}
                    >
                      {enabled ? t("common.actions.disable") : t("common.actions.enable")}
                    </button>
                  </div>
                );
              })}
            </section>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className={buttonClass}
              onClick={() => void act(() => changeFile("soul", ""), { readOnly: true })}
            >
              SOUL.md
            </button>
            <button
              type="button"
              className={buttonClass}
              onClick={() => void act(() => changeFile("memory", ""), { readOnly: true })}
            >
              Memory
            </button>
            <select
              className={`${inputClass} max-w-48`}
              value={kind === "skill" ? skill : ""}
              onChange={(event) => {
                if (event.target.value) void act(() => changeFile("skill", event.target.value), { readOnly: true });
              }}
            >
              <option value="">{t("requirements.skill")}</option>
              {settings.skills.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
            <input
              className={`${inputClass} max-w-48`}
              placeholder={t("requirements.skill")}
              value={newSkill}
              onChange={(event) => setNewSkill(event.target.value)}
            />
            <button
              type="button"
              className={buttonClass}
              disabled={!newSkill}
              onClick={() => void act(() => changeFile("skill", newSkill), { readOnly: true })}
            >
              {t("add")}
            </button>
          </div>
          {kind === "skill" && settings.skills.includes(skill) && (
            <div className="flex flex-wrap items-center gap-2">
              <select
                className={`${inputClass} max-w-64`}
                aria-label={t("requirements.clarifications.tool_skills")}
                value={nativePath}
                onChange={(event) => void act(() => changeFile("skill", skill, event.target.value), { readOnly: true })}
              >
                <option value="">SKILL.md</option>
                {nativePath && !references.includes(nativePath) && <option value={nativePath}>{nativePath}</option>}
                {references.map((path) => (
                  <option key={path} value={path}>
                    {path}
                  </option>
                ))}
              </select>
              <input
                className={`${inputClass} max-w-64`}
                placeholder="references/example.md"
                aria-label={t("requirements.clarifications.tool_skills")}
                value={newReference}
                onChange={(event) => setNewReference(event.target.value)}
              />
              <button
                type="button"
                className={buttonClass}
                disabled={!newReference.trim()}
                onClick={() => void act(() => changeFile("skill", skill, newReference.trim()), { readOnly: true })}
              >
                {t("add")}
              </button>
            </div>
          )}
          {file && (
            <>
              <p className="text-xs break-all text-tertiary">
                {t("version")} · SHA-256 {file.revision}
              </p>
              <p className="text-xs text-secondary" role="status">
                {nativeFileBytes.toLocaleString()} / {nativeFileMaxBytes.toLocaleString()} B
              </p>
              <textarea
                className={inputClass}
                rows={10}
                aria-label={kind === "skill" ? skill : kind === "memory" ? "MEMORY.md" : "SOUL.md"}
                value={file.content}
                onChange={(event) => setFile({ ...file, content: event.target.value })}
              />
              {file.content !== savedContent && (
                <p className="text-xs text-secondary">{t("requirements.clarifications.history_unsaved")}</p>
              )}
              <button
                type="button"
                className={primaryClass}
                disabled={busy || nativeFileBytes > nativeFileMaxBytes}
                onClick={() =>
                  act(async () => {
                    const value = await requirementService.agent(workspaceSlug, projectId, {
                      action: "write_file",
                      kind,
                      name: skill,
                      path: nativePath,
                      content: file.content,
                      revision: file.revision,
                    });
                    if ("content" in value) {
                      setFile(value);
                      setSavedContent(value.content);
                    }
                    try {
                      const fresh = await requirementService.agent(workspaceSlug, projectId, { action: "read" });
                      if ("soul" in fresh) setSettings(fresh);
                      if (kind === "skill") {
                        const result = await requirementService.agent(workspaceSlug, projectId, {
                          action: "skill_files",
                          name: skill,
                        });
                        if ("files" in result) setReferences(result.files);
                      }
                      if (fileHistory) await loadHistory();
                    } catch {
                      throw { error: "refresh_failed_after_save" };
                    }
                  })
                }
              >
                {t("save_changes")} · {kind === "skill" ? skill : kind === "memory" ? "MEMORY.md" : "SOUL.md"}
              </button>
              <details
                key={`${kind}:${skill}:${nativePath}`}
                className="rounded-lg border border-subtle p-3"
                onToggle={(event) => {
                  if (event.currentTarget.open) void act(loadHistory, { readOnly: true });
                }}
              >
                <summary className="text-sm cursor-pointer font-medium">{t("history")}</summary>
                {fileHistory && (
                  <div className="mt-3 space-y-2">
                    {fileHistory.entries.length === 0 && (
                      <p className="text-sm text-tertiary">{t("common.no_data_available")}</p>
                    )}
                    {fileHistory.entries.map((entry) => {
                      const actor = entry.actor_id ? getUserDetails(entry.actor_id) : null;
                      return (
                        <button
                          key={entry.id}
                          type="button"
                          className={`${buttonClass} w-full text-left`}
                          onClick={() =>
                            void act(
                              async () => {
                                const value = await requirementService.agent(workspaceSlug, projectId, {
                                  action: "read_file_history",
                                  kind,
                                  name: skill,
                                  path: nativePath,
                                  history_revision: entry.revision,
                                });
                                if ("content" in value) setHistoryFile(value);
                              },
                              { readOnly: true }
                            )
                          }
                        >
                          {new Date(entry.at).toLocaleString()} ·{" "}
                          {actor?.display_name || actor?.email || entry.actor_id || "—"} · {entry.revision.slice(0, 12)}
                        </button>
                      );
                    })}
                    {historyFile && (
                      <div className="space-y-2">
                        <p className="text-xs break-all text-secondary">
                          {t("history")} · SHA-256 {historyFile.revision}
                        </p>
                        <textarea
                          className={inputClass}
                          rows={10}
                          readOnly
                          aria-label={t("history")}
                          value={historyFile.content}
                        />
                        <button
                          type="button"
                          className={buttonClass}
                          onClick={() => {
                            if (
                              file.content !== savedContent &&
                              !window.confirm(t("requirements.clarifications.unsaved_warning"))
                            )
                              return;
                            setFile({ ...file, content: historyFile.content });
                          }}
                        >
                          {t("requirements.clarifications.history_load_restore")}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </details>
            </>
          )}
        </div>
      )}
    </details>
  );
}

function SourceSnapshots({
  workspaceSlug,
  projectId,
  modules,
  busy,
  act,
  t,
}: {
  workspaceSlug: string;
  projectId: string;
  modules: IModule[];
  busy: boolean;
  act: Action;
  t: Translate;
}) {
  const [catalog, setCatalog] = useState<TSourceCatalog>();
  const [moduleId, setModuleId] = useState("");
  const [path, setPath] = useState("");
  const [origin, setOrigin] = useState("");
  const [version, setVersion] = useState("");
  const [file, setFile] = useState<File>();
  const fileInput = useRef<HTMLInputElement>(null);
  const load = async () => {
    const result = await requirementService.agent(workspaceSlug, projectId, { action: "source_list" });
    if ("entries" in result && "revision" in result) setCatalog(result);
  };
  return (
    <details
      className={panelClass}
      onToggle={(event) => {
        if (event.currentTarget.open) void act(load, { readOnly: true });
      }}
    >
      <summary className="cursor-pointer font-semibold">Git · {t("attachments")}</summary>
      {catalog && (
        <div className="mt-4 space-y-3">
          <p className="text-xs text-tertiary">
            Git · {t("attachments")} → {t("requirements.agent")} → {t("requirements.model")}
          </p>
          <div className="grid gap-2 sm:grid-cols-2">
            <select
              aria-label={t("modules")}
              className={inputClass}
              value={moduleId}
              onChange={(event) => setModuleId(event.target.value)}
            >
              <option value="">{t("requirements.no_module")}</option>
              {modules.map((module) => (
                <option key={module.id} value={module.id}>
                  {module.name}
                </option>
              ))}
            </select>
            <input
              aria-label="Git path"
              className={inputClass}
              placeholder="Git path"
              value={path}
              onChange={(event) => setPath(event.target.value)}
            />
            <input
              aria-label={t("description")}
              className={inputClass}
              placeholder={t("description")}
              value={origin}
              onChange={(event) => setOrigin(event.target.value)}
            />
            <input
              aria-label={t("version")}
              className={inputClass}
              placeholder={t("version")}
              value={version}
              onChange={(event) => setVersion(event.target.value)}
            />
          </div>
          <label className="text-sm block">
            {t("file_upload.upload_text")} · 64 KB
            <input
              aria-label={t("file_upload.upload_text")}
              ref={fileInput}
              className={`${inputClass} mt-1`}
              type="file"
              accept=".py,.ts,.tsx,.js,.jsx,.java,.go,.rs,.md,.sql,.proto"
              onChange={(event) => {
                const selected = event.target.files?.[0];
                setFile(selected);
                if (selected && !path) setPath(selected.name);
              }}
            />
          </label>
          <button
            type="button"
            className={buttonClass}
            disabled={
              busy || !file || file.size > 64000 || !moduleId || !path.trim() || !origin.trim() || !version.trim()
            }
            onClick={() =>
              void act(async () => {
                if (!file) return;
                const result = await requirementService.agent(workspaceSlug, projectId, {
                  action: "source_put",
                  module_id: moduleId,
                  path,
                  origin,
                  version,
                  content: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer()),
                  revision: catalog.revision,
                });
                if ("entries" in result && "revision" in result) {
                  setCatalog(result);
                  setFile(undefined);
                  setPath("");
                  if (fileInput.current) fileInput.current.value = "";
                }
              })
            }
          >
            {t("add")}
          </button>
          <div className="space-y-2">
            {catalog.entries.map((entry) => (
              <div key={entry.id} className="text-xs border-t border-subtle pt-2">
                <p className="break-all">
                  {modules.find((module) => module.id === entry.module_id)?.name ?? entry.module_id} · {entry.path}
                </p>
                <p className="break-all">
                  {entry.origin} · {entry.version} · SHA-256: {entry.sha256}
                </p>
                <button
                  type="button"
                  className={`${buttonClass} mt-1`}
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      const result = await requirementService.agent(workspaceSlug, projectId, {
                        action: "source_remove",
                        source_id: entry.id,
                        revision: catalog.revision,
                      });
                      if ("entries" in result && "revision" in result) setCatalog(result);
                    })
                  }
                >
                  {t("archive")}
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </details>
  );
}

function RequirementPage() {
  const { workspaceSlug = "", projectId = "" } = useParams();
  const [searchParams, setSearchParams] = useSearchParams();
  const { t } = useTranslation();
  const { allowPermissions } = useUserPermissions();
  const { getUserDetails } = useMember();
  const isAdmin = allowPermissions([EUserPermissions.ADMIN], EUserPermissionsLevel.PROJECT, workspaceSlug, projectId);
  const [selected, setSelected] = useState<string | undefined>(searchParams.get("requirement") || undefined);
  const [dirtyIds, setDirtyIds] = useState<Set<string>>(() => new Set());
  const markDirty = useCallback((id: string, dirty: boolean) => {
    setDirtyIds((previous) => {
      if (previous.has(id) === dirty) return previous;
      const next = new Set(previous);
      if (dirty) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  const [title, setTitle] = useState("");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const deferredSearch = useDeferredValue(search.trim());
  const [cursors, setCursors] = useState([""]);
  const cursor = cursors[cursors.length - 1];
  const [file, setFile] = useState<File>();
  const [previewVersion, setPreviewVersion] = useState<TRequirementVersion>();
  const [includeDecisions, setIncludeDecisions] = useState(false);
  const closePreview = useCallback(() => setPreviewVersion(undefined), []);
  const [tester, setTester] = useState("");
  const [testFeature, setTestFeature] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [recordKind, setRecordKind] = useState("development");
  const [recordIssue, setRecordIssue] = useState("");
  const [recordStatus, setRecordStatus] = useState("ready");
  const [recordNotes, setRecordNotes] = useState("");
  const [releaseVersion, setReleaseVersion] = useState("");
  const [releaseTarget, setReleaseTarget] = useState("");
  const [repositoryUrl, setRepositoryUrl] = useState("");
  const [commit, setCommit] = useState("");
  const [testUrl, setTestUrl] = useState("");
  const requestId = useRef<string | null>(null);
  const initializedRun = useRef<string | null>(null);
  const [initializationFailed, setInitializationFailed] = useState(false);
  const [initializationAttempt, setInitializationAttempt] = useState(0);
  const {
    data: listPage,
    error: listError,
    isLoading: listLoading,
    mutate: mutateList,
  } = useSWR(
    workspaceSlug && projectId
      ? ["requirements", workspaceSlug, projectId, deferredSearch, cursor, statusFilter]
      : null,
    () => requirementService.listPage(workspaceSlug, projectId, deferredSearch, cursor, statusFilter)
  );
  const requirements = listPage?.items ?? [];
  const {
    data: requirement,
    error: detailError,
    isLoading: detailLoading,
    mutate: mutateDetail,
  } = useSWR(
    selected ? ["requirement", workspaceSlug, projectId, selected] : null,
    () => requirementService.detail(workspaceSlug, projectId, selected!),
    {
      refreshInterval: (value) =>
        value?.versions.some((item) => ["pending", "running"].includes(item.parse_status)) ||
        value?.runs.some((item) => ["queued", "running"].includes(item.status))
          ? 3000
          : 0,
    }
  );
  const {
    data: clarificationData,
    error: clarificationError,
    mutate: mutateClarifications,
  } = useSWR(selected ? ["requirement-clarifications", workspaceSlug, projectId, selected] : null, () =>
    requirementService.clarifications(workspaceSlug, projectId, selected!)
  );
  const { data: modules = [] } = useSWR(
    workspaceSlug && projectId ? ["requirement-modules", workspaceSlug, projectId] : null,
    () => moduleService.getModules(workspaceSlug, projectId)
  );
  const { data: members = [] } = useSWR(
    workspaceSlug && projectId ? ["requirement-members", workspaceSlug, projectId] : null,
    () => projectMemberService.fetchProjectMembers(workspaceSlug, projectId)
  );
  const { data: workflowSettings, mutate: mutateWorkflowSettings } = useSWR(
    workspaceSlug && projectId ? ["requirement-workflow", workspaceSlug, projectId] : null,
    () => requirementService.workflowSettings(workspaceSlug, projectId)
  );
  const {
    data: executionCapabilities,
    error: executionError,
    mutate: retryExecutionCapabilities,
  } = useSWR(workspaceSlug && projectId ? ["execution-capabilities", workspaceSlug, projectId] : null, () =>
    requirementService.executionCapabilities(workspaceSlug, projectId)
  );
  const refreshClarifications = useCallback(async () => {
    if (!selected) return;
    const data = await requirementService.clarifications(workspaceSlug, projectId, selected);
    await mutateClarifications(data, { revalidate: false });
  }, [selected, workspaceSlug, projectId, mutateClarifications]);
  const refreshData = useCallback(async () => {
    const requests: Promise<unknown>[] = [
      requirementService
        .listPage(workspaceSlug, projectId, deferredSearch, cursor, statusFilter)
        .then((data) => mutateList(data, { revalidate: false })),
    ];
    if (selected) {
      requests.push(
        requirementService
          .detail(workspaceSlug, projectId, selected)
          .then((data) => mutateDetail(data, { revalidate: false })),
        refreshClarifications()
      );
    }
    await Promise.all(requests);
  }, [
    workspaceSlug,
    projectId,
    deferredSearch,
    cursor,
    statusFilter,
    selected,
    mutateList,
    mutateDetail,
    refreshClarifications,
  ]);
  const refreshWorkflowSettings = useCallback(async () => {
    const data = await requirementService.workflowSettings(workspaceSlug, projectId);
    await mutateWorkflowSettings(data, { revalidate: false });
  }, [workspaceSlug, projectId, mutateWorkflowSettings]);
  useEffect(() => {
    if (!selected && requirements.length) setSelected(requirements[0].id);
  }, [requirements, selected]);
  useEffect(() => {
    if (!dirtyIds.size) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirtyIds]);
  const selectRequirement = (id: string) => {
    if (id !== selected && dirtyIds.size && !window.confirm(t("requirements.clarifications.unsaved_warning"))) return;
    setSelected(id);
    const updated = new URLSearchParams(searchParams);
    updated.set("requirement", id);
    setSearchParams(updated, { replace: true });
  };
  useEffect(() => {
    setPreviewVersion(undefined);
    setIncludeDecisions(false);
    setInitializationFailed(false);
  }, [selected]);
  const activeRunId = requirement?.runs.find((item) => item.status === "completed" && !item.confirmed_at)?.id;
  const hasConfirmedRun = Boolean(requirement?.runs.some((item) => item.confirmed_at));
  useEffect(() => {
    if (!selected || !activeRunId || !clarificationData?.can_review || initializedRun.current === activeRunId) return;
    if (hasConfirmedRun) return;
    initializedRun.current = activeRunId;
    let active = true;
    void (async () => {
      try {
        await requirementService.initializeClarifications(workspaceSlug, projectId, selected, activeRunId);
      } catch (failure) {
        if (initializedRun.current === activeRunId) initializedRun.current = null;
        if (active) {
          setInitializationFailed(true);
          setError(requestErrorCode(failure, true));
        }
        return;
      }
      try {
        await refreshClarifications();
      } catch {
        if (active) setError("refresh_failed_after_save");
      }
    })();
    return () => {
      active = false;
    };
  }, [
    selected,
    activeRunId,
    clarificationData?.can_review,
    hasConfirmedRun,
    workspaceSlug,
    projectId,
    refreshClarifications,
    initializationAttempt,
  ]);
  const act = useCallback(
    async (operation: () => Promise<void>, options?: { readOnly?: boolean }) => {
      setBusy(true);
      setError("");
      try {
        await operation();
      } catch (value) {
        setError(requestErrorCode(value, !options?.readOnly));
        setBusy(false);
        if (!options?.readOnly) void mutateClarifications();
        return;
      }
      if (options?.readOnly) {
        setBusy(false);
        return;
      }
      try {
        await refreshData();
      } catch {
        setError("refresh_failed_after_save");
      } finally {
        setBusy(false);
      }
    },
    [mutateClarifications, refreshData]
  );
  const proposals = requirement?.runs.flatMap((run) => run.proposals.filter((item) => item.issue_id)) ?? [];
  const testTasks = requirement?.records.filter((item) => item.kind === "test_task" && item.issue_id) ?? [];
  const selectedFeature = proposals.find((item) => item.issue_id === testFeature);
  const selectedTester = tester || workflowSettings?.tester_id || "";
  const recordStatuses: Record<string, string[]> = {
    development: ["ready", "blocked"],
    test_result: ["passed", "failed", "blocked"],
    release: ["success", "failed", "rolled_back"],
    acceptance: ["passed", "failed"],
  };
  return (
    <div className="h-full overflow-y-auto bg-surface-1 p-4 md:p-8">
      <div className="mx-auto max-w-7xl space-y-5">
        <header className="space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="flex min-w-0 items-start gap-3">
              <span
                aria-hidden="true"
                className="text-lg grid size-11 shrink-0 place-items-center rounded-xl bg-accent-subtle font-semibold text-accent-primary"
              >
                {t("requirements.title").slice(0, 1)}
              </span>
              <div>
                <h1 className="text-xl font-semibold tracking-tight">{t("requirements.title")}</h1>
                <p className="text-sm mt-1 max-w-2xl text-secondary">{t("requirements.module_help")}</p>
              </div>
            </div>
            <a
              className={`${buttonClass} text-accent-primary`}
              href={`/${workspaceSlug}/projects/${projectId}/modules`}
            >
              {t("modules")} · {t("settings")}
            </a>
          </div>
          <div className="text-xs flex flex-wrap items-center gap-2 text-secondary">
            {[
              t("requirements.document"),
              t("requirements.draft"),
              t("requirements.task"),
              t("requirements.testing"),
              t("requirements.release"),
            ].map((label, index) => (
              <span
                key={label}
                className="flex items-center gap-2 rounded-full border border-subtle bg-layer-1 px-3 py-1.5"
              >
                <span className="font-mono text-tertiary">{String(index + 1).padStart(2, "0")}</span>
                {label}
              </span>
            ))}
          </div>
        </header>
        {error && (
          <div role="alert" className="border-red-300 bg-red-50 text-sm text-red-800 rounded border p-3">
            {errorLabel(error, t)}
            {initializationFailed && (
              <button
                type="button"
                className="ml-2 underline"
                onClick={() => {
                  setInitializationFailed(false);
                  setError("");
                  setInitializationAttempt((value) => value + 1);
                }}
              >
                {t("common.retry")}
              </button>
            )}
            {error !== "refresh_failed_after_save" && (
              <details className="text-xs mt-1">
                <summary>{t("common.details")}</summary>
                {error}
              </details>
            )}
          </div>
        )}
        <div className="grid items-start gap-5 lg:grid-cols-[260px_minmax(0,1fr)]">
          <aside className={`${panelClass} space-y-3`}>
            <form
              className="space-y-2"
              onSubmit={(event) => {
                event.preventDefault();
                if (dirtyIds.size && !window.confirm(t("requirements.clarifications.unsaved_warning"))) return;
                void act(async () => {
                  const created = await requirementService.create(workspaceSlug, projectId, title);
                  setTitle("");
                  setSearch("");
                  setStatusFilter("");
                  setCursors([""]);
                  setSelected(created.id);
                  const updated = new URLSearchParams(searchParams);
                  updated.set("requirement", created.id);
                  setSearchParams(updated, { replace: true });
                });
              }}
            >
              <label className="text-sm block font-medium" htmlFor="new-requirement">
                {t("requirements.new")}
              </label>
              <input
                id="new-requirement"
                className={inputClass}
                value={title}
                onChange={(event) => setTitle(event.target.value)}
              />
              <button className={primaryClass} disabled={busy || !title.trim()}>
                {t("add")}
              </button>
            </form>
            <div className="space-y-2 border-t border-subtle pt-3">
              <input
                className={inputClass}
                aria-label={t("common.search.label")}
                placeholder={t("common.search.placeholder")}
                value={search}
                onChange={(event) => {
                  setSearch(event.target.value);
                  setCursors([""]);
                }}
              />
              <select
                className={inputClass}
                aria-label={t("common.status")}
                value={statusFilter}
                onChange={(event) => {
                  setStatusFilter(event.target.value);
                  setCursors([""]);
                }}
              >
                <option value="">
                  {t("common.status")} · {t("common.all")}
                </option>
                {["draft", "development", "testing", "release", "acceptance", "completed"].map((value) => (
                  <option key={value} value={value}>
                    {statusLabel(value, t)}
                  </option>
                ))}
              </select>
              {listError && (
                <div role="alert" className="text-sm text-danger-primary">
                  {errorLabel(requestErrorCode(listError), t)}{" "}
                  <button type="button" className="underline" onClick={() => void mutateList()}>
                    {t("common.retry")}
                  </button>
                </div>
              )}
              {listLoading && <p className="text-sm text-tertiary">{t("common.loading")}</p>}
              {!listLoading && !listError && requirements.length === 0 && (
                <p className="text-sm text-tertiary">{t("common.no_data_available")}</p>
              )}
              {requirements.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  className={`text-sm w-full rounded px-3 py-2 text-left ${selected === item.id ? "bg-accent-subtle font-medium text-accent-primary" : "hover:bg-layer-2"}`}
                  onClick={() => selectRequirement(item.id)}
                >
                  {item.title}
                </button>
              ))}
              <div className="text-xs flex items-center justify-between gap-2 pt-2 text-tertiary">
                <span>{listPage?.total ?? 0}</span>
                <div className="flex gap-2">
                  <button
                    type="button"
                    className={buttonClass}
                    disabled={cursors.length <= 1}
                    onClick={() => setCursors((old) => old.slice(0, -1))}
                  >
                    {t("common.back")}
                  </button>
                  <button
                    type="button"
                    className={buttonClass}
                    disabled={!listPage?.next_cursor}
                    onClick={() => {
                      if (listPage?.next_cursor) setCursors((old) => [...old, listPage.next_cursor!]);
                    }}
                  >
                    {t("common.next")}
                  </button>
                </div>
              </div>
            </div>
          </aside>
          <main className="min-w-0 space-y-4">
            {detailLoading && <p className={panelClass}>{t("common.loading")}</p>}
            {detailError && (
              <div role="alert" className={panelClass}>
                {errorLabel(requestErrorCode(detailError), t)}{" "}
                <button type="button" className="underline" onClick={() => void mutateDetail()}>
                  {t("common.retry")}
                </button>
              </div>
            )}
            {requirement && clarificationError && (
              <div role="alert" className={panelClass}>
                {t("requirements.questions")} · {errorLabel(requestErrorCode(clarificationError), t)}{" "}
                <button type="button" className="underline" onClick={() => void mutateClarifications()}>
                  {t("common.retry")}
                </button>
              </div>
            )}
            {requirement && (
              <>
                <section className={`${panelClass} space-y-4`}>
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                      <p className="text-xs font-medium text-tertiary">{t("requirements.title")}</p>
                      <h2 className="text-lg mt-1 font-semibold break-words">{requirement.title}</h2>
                    </div>
                    <span className="text-xs rounded-full bg-accent-subtle px-3 py-1 font-medium text-accent-primary">
                      {statusLabel(requirement.status, t)}
                    </span>
                  </div>
                  <form
                    className="flex flex-wrap items-end gap-2"
                    onSubmit={(event) => {
                      event.preventDefault();
                      if (file)
                        void act(async () => {
                          await requirementService.upload(workspaceSlug, projectId, requirement.id, file);
                          setFile(undefined);
                        });
                    }}
                  >
                    <label className="text-sm min-w-0 flex-1">
                      {t("requirements.document")}
                      <span className={`${inputClass} mt-1 block cursor-pointer truncate border-dashed py-3`}>
                        {file?.name || t("file_upload.upload_text")}
                      </span>
                      <input
                        className="sr-only"
                        type="file"
                        accept=".docx,.pdf,.md,.txt"
                        onChange={(event) => setFile(event.target.files?.[0])}
                      />
                    </label>
                    <button className={primaryClass} disabled={busy || !file}>
                      {t("submit")}
                    </button>
                  </form>
                  {clarificationData?.items.some((item) => item.status === "resolved") && (
                    <label className="text-sm flex items-center gap-2 text-secondary">
                      <input
                        type="checkbox"
                        checked={includeDecisions}
                        onChange={(event) => setIncludeDecisions(event.target.checked)}
                      />
                      {t("requirements.clarifications.include_decisions")}
                    </label>
                  )}
                  <div className="space-y-2">
                    {requirement.versions.map((version) => (
                      <div
                        key={version.id}
                        className="text-sm flex flex-wrap items-center justify-between gap-2 border-t border-subtle pt-2"
                      >
                        <div>
                          <button
                            type="button"
                            className="text-left text-accent-primary underline"
                            onClick={() => setPreviewVersion(version)}
                          >
                            {version.filename}
                          </button>
                          <span className="text-xs text-tertiary">
                            {statusLabel(version.parse_status, t)}
                            {version.parse_error && ` · ${errorLabel(version.parse_error, t)} (${version.parse_error})`}
                          </span>
                          <details className="text-xs mt-1 text-tertiary">
                            <summary className="cursor-pointer">{t("common.details")}</summary>
                            <span className="font-mono break-all">SHA-256 {version.sha256}</span>
                          </details>
                        </div>
                        <button
                          type="button"
                          className={buttonClass}
                          disabled={busy || version.parse_status !== "ready"}
                          onClick={() =>
                            act(() =>
                              requirementService.analyze(
                                workspaceSlug,
                                projectId,
                                requirement.id,
                                version.id,
                                includeDecisions
                                  ? Object.fromEntries(
                                      (clarificationData?.items ?? [])
                                        .filter((item) => item.status === "resolved")
                                        .map((item) => [item.id, item.revision])
                                    )
                                  : {}
                              )
                            )
                          }
                        >
                          {t("requirements.analyze")}
                        </button>
                      </div>
                    ))}
                  </div>
                </section>
                {clarificationData && (
                  <ClarificationPanel
                    workspaceSlug={workspaceSlug}
                    projectId={projectId}
                    requirement={requirement}
                    members={members}
                    clarifications={clarificationData}
                    refresh={refreshData}
                  />
                )}
                {requirement.runs.some((run) => run.confirmed_at) && (
                  <section className={`${panelClass} space-y-2`}>
                    <h3 className="text-sm font-semibold">{t("requirements.clarifications.execution_tools")}</h3>
                    {executionError ? (
                      <div className="text-sm flex flex-wrap items-center gap-3" role="alert">
                        <span>{t("requirements.clarifications.request_unavailable")}</span>
                        <button className={buttonClass} type="button" onClick={() => void retryExecutionCapabilities()}>
                          {t("common.retry")}
                        </button>
                      </div>
                    ) : !executionCapabilities ? (
                      <p className="text-sm text-tertiary">{t("common.loading")}</p>
                    ) : (
                      <div className="flex flex-wrap gap-2">
                        {executionCapabilities.capabilities.map((capability) => (
                          <span
                            key={capability.adapter}
                            className="text-sm rounded-md border border-subtle px-3 py-2 text-secondary"
                          >
                            {capability.adapter === "test"
                              ? t("requirements.testing")
                              : capability.adapter === "claude-code"
                                ? "Claude Code"
                                : "Codex"}
                            {" · "}
                            {capability.available
                              ? t("requirements.states.ready")
                              : t("requirements.clarifications.execution_unavailable")}
                          </span>
                        ))}
                      </div>
                    )}
                  </section>
                )}
                {requirement.runs.map((run) => (
                  <section className="space-y-3" key={run.id}>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="font-semibold">{t("requirements.draft")}</h3>
                        <p className="text-xs text-tertiary">
                          {statusLabel(run.status, t)}
                          {run.error_code && ` · ${errorLabel(run.error_code, t)} (${run.error_code})`}
                        </p>
                      </div>
                      {run.status === "completed" && !run.confirmed_at && (
                        <button
                          type="button"
                          className={primaryClass}
                          disabled={
                            busy ||
                            !clarificationData ||
                            !clarificationData.can_review ||
                            Boolean(clarificationError) ||
                            requirement.runs.some((other) => other.id !== run.id && other.confirmed_at) ||
                            requirement.versions[0]?.id !== run.version_id ||
                            Boolean(
                              clarificationData?.items.some(
                                (item) => !["resolved", "not_applicable"].includes(item.status) && !item.exception_until
                              )
                            ) ||
                            run.proposals.some(
                              (proposal) =>
                                dirtyIds.has(proposal.id) || !proposal.module_id || !proposal.acceptance_criteria.length
                            )
                          }
                          title={
                            clarificationData && !clarificationData.can_review
                              ? t("requirements.clarifications.request_permission")
                              : undefined
                          }
                          onClick={() =>
                            act(() => requirementService.confirm(workspaceSlug, projectId, requirement.id, run))
                          }
                        >
                          {t("requirements.confirm_tasks")}
                        </button>
                      )}
                    </div>
                    {run.runtime_info?.limits && (
                      <p className="text-xs text-tertiary">
                        {t("requirements.clarifications.agent_iterations")} {run.runtime_info.limits.max_iterations} ·{" "}
                        {t("requirements.clarifications.agent_tool_calls")} {run.runtime_info.tool_calls_used ?? 0}/
                        {run.runtime_info.limits.max_tool_calls} · {t("requirements.clarifications.agent_timeout")}{" "}
                        {run.runtime_info.limits.timeout_seconds}s
                      </p>
                    )}
                    {run.status === "completed" &&
                      !run.confirmed_at &&
                      requirement.runs.some((other) => other.id !== run.id && other.confirmed_at) && (
                        <p className="text-sm text-tertiary">{errorLabel("requirement_already_dispatched", t)}</p>
                      )}
                    {run.status === "completed" &&
                      !run.confirmed_at &&
                      requirement.versions[0]?.id !== run.version_id && (
                        <p className="text-sm text-tertiary">{errorLabel("requirement_version_outdated", t)}</p>
                      )}
                    {run.status === "completed" &&
                      !run.confirmed_at &&
                      run.proposals.some((proposal) => !proposal.module_id || !proposal.acceptance_criteria.length) && (
                        <p className="text-sm text-tertiary">
                          {t("required")}: {t("modules")} / {t("requirements.criteria")}
                        </p>
                      )}
                    {run.confirmed_at && run.open_questions.length > 0 && (
                      <div className={panelClass}>
                        <strong>{t("requirements.questions")}</strong>
                        {run.open_questions.map((question) => (
                          <p key={question}>{question}</p>
                        ))}
                      </div>
                    )}
                    {run.runtime_info?.clarification_snapshot?.length ? (
                      <details className={panelClass}>
                        <summary className="text-sm cursor-pointer font-medium">
                          {t("requirements.clarifications.decision")}
                        </summary>
                        {run.runtime_info.clarification_snapshot.map((item) => (
                          <p key={item.id} className="text-sm mt-2">
                            <strong>{item.question}</strong> · {item.decision}{" "}
                            <span className="text-xs text-tertiary">
                              · {t("version")} {item.revision}
                            </span>
                          </p>
                        ))}
                      </details>
                    ) : null}
                    {run.quality_warnings?.length ? (
                      <div className={panelClass}>
                        <strong>
                          {t("requirements.questions")} · {t("requirements.evidence")} / {t("requirements.criteria")}
                        </strong>
                        {run.quality_warnings.map((warning) => (
                          <p key={warning.locator} className="text-sm mt-2">
                            {sourceLabel(warning.locator, t)} · {warning.text} ({warning.conditions.join(" / ")})
                          </p>
                        ))}
                      </div>
                    ) : null}
                    {run.runtime_info?.module_snapshot?.length ? (
                      <details className={panelClass}>
                        <summary className="text-sm cursor-pointer font-medium">{t("modules")}</summary>
                        {run.runtime_info.module_snapshot.map((module) => (
                          <p key={module.id} className="text-sm mt-2 text-secondary">
                            <strong>{module.name}</strong> · {module.description}
                          </p>
                        ))}
                      </details>
                    ) : null}
                    {run.runtime_info?.source_reads?.length ? (
                      <details className={panelClass}>
                        <summary className="text-sm cursor-pointer font-medium">
                          Git · {t("requirements.evidence")}
                        </summary>
                        {run.runtime_info.source_reads.map((source, index) => (
                          <p
                            key={`${source.id}-${source.start_line}-${index}`}
                            className="text-xs mt-2 break-all text-secondary"
                          >
                            {run.runtime_info.module_snapshot?.find((item) => item.id === source.module_id)?.name ??
                              source.module_id}
                            {` · ${source.path}:${source.start_line}-${source.end_line} · ${source.origin} · ${source.version} · SHA-256: ${source.sha256}`}
                          </p>
                        ))}
                      </details>
                    ) : null}
                    {run.proposals.map((proposal) => (
                      <ProposalCard
                        key={`${proposal.id}-${proposal.revision}`}
                        proposal={proposal}
                        run={run}
                        requirement={requirement}
                        workspaceSlug={workspaceSlug}
                        projectId={projectId}
                        modules={modules}
                        members={members}
                        busy={busy}
                        act={act}
                        onDirty={markDirty}
                        t={t}
                      />
                    ))}
                  </section>
                ))}
                {proposals.length > 0 && (
                  <section className={`${panelClass} space-y-3`}>
                    <h3 className="font-semibold">{t("requirements.testing")}</h3>
                    <div className="grid gap-2 sm:grid-cols-2">
                      <select
                        aria-label={t("common.features")}
                        className={inputClass}
                        value={selectedFeature?.issue_id ?? ""}
                        onChange={(event) => setTestFeature(event.target.value)}
                      >
                        <option value="">{t("common.features")}</option>
                        {proposals.map((item) => (
                          <option key={item.id} value={item.issue_id ?? ""}>
                            {item.title}
                          </option>
                        ))}
                      </select>
                      <MemberSelect
                        members={members}
                        value={selectedTester}
                        onChange={setTester}
                        label={t("assignee")}
                      />
                      <button
                        type="button"
                        className={buttonClass}
                        disabled={busy || !selectedTester || !selectedFeature}
                        onClick={() =>
                          act(() =>
                            requirementService.testingTask(
                              workspaceSlug,
                              projectId,
                              requirement.id,
                              selectedTester,
                              testFeature,
                              `${t("requirements.testing")}: ${selectedFeature?.title ?? requirement.title}`
                            )
                          )
                        }
                      >
                        {t("add")}
                      </button>
                    </div>
                    {testTasks.map((item) => (
                      <div key={item.id}>
                        <a
                          className="text-sm text-accent-primary underline"
                          href={`/${workspaceSlug}/projects/${projectId}/issues/${item.issue_id}`}
                        >
                          {t("requirements.testing")} ·{" "}
                          {proposals.find((proposal) => proposal.issue_id === item.details.development_issue_id)
                            ?.title ?? t("requirements.task")}
                        </a>
                      </div>
                    ))}
                  </section>
                )}
                {proposals.length > 0 && (
                  <section className={`${panelClass} space-y-3`}>
                    <h3 className="font-semibold">{t("requirements.records")}</h3>
                    {isAdmin &&
                    workflowSettings?.revision &&
                    (requirement.status === "release" || requirement.status === "acceptance") ? (
                      <button
                        type="button"
                        className={buttonClass}
                        disabled={busy}
                        onClick={() =>
                          act(() =>
                            requirementService.stageTask(
                              workspaceSlug,
                              projectId,
                              requirement.id,
                              requirement.status as "release" | "acceptance"
                            )
                          )
                        }
                      >
                        {t("add")} ·{" "}
                        {requirement.status === "release"
                          ? t("requirements.release")
                          : `${t("requirements.title")} · ${t("confirm")}`}
                      </button>
                    ) : null}
                    <div className="grid gap-2 sm:grid-cols-2">
                      <select
                        aria-label={t("requirements.records")}
                        className={inputClass}
                        value={recordKind}
                        onChange={(event) => {
                          setRecordKind(event.target.value);
                          setRecordStatus(recordStatuses[event.target.value][0]);
                          setRecordIssue("");
                        }}
                      >
                        <option value="development">{t("requirements.task")}</option>
                        <option value="test_result">{t("requirements.testing")}</option>
                        <option value="release">{t("requirements.release")}</option>
                        <option value="acceptance">
                          {t("requirements.title")} · {t("confirm")}
                        </option>
                      </select>
                      <select
                        aria-label={t("common.status")}
                        className={inputClass}
                        value={recordStatus}
                        onChange={(event) => setRecordStatus(event.target.value)}
                      >
                        {recordStatuses[recordKind].map((item) => (
                          <option key={item} value={item}>
                            {statusLabel(item, t)}
                          </option>
                        ))}
                      </select>
                    </div>
                    {recordKind === "development" && (
                      <select
                        className={inputClass}
                        value={proposals.some((item) => item.issue_id === recordIssue) ? recordIssue : ""}
                        onChange={(event) => setRecordIssue(event.target.value)}
                      >
                        <option value="">{t("requirements.task")}</option>
                        {proposals.map((item) => (
                          <option key={item.id} value={item.issue_id ?? ""}>
                            {item.title}
                          </option>
                        ))}
                      </select>
                    )}
                    {recordKind === "test_result" && (
                      <select
                        aria-label={`${t("requirements.testing")} · ${t("common.features")}`}
                        className={inputClass}
                        value={testTasks.some((item) => item.issue_id === recordIssue) ? recordIssue : ""}
                        onChange={(event) => setRecordIssue(event.target.value)}
                      >
                        <option value="">{t("requirements.testing")}</option>
                        {testTasks.map((item) => (
                          <option key={item.id} value={item.issue_id ?? ""}>
                            {proposals.find((proposal) => proposal.issue_id === item.details.development_issue_id)
                              ?.title ?? t("requirements.task")}
                          </option>
                        ))}
                      </select>
                    )}
                    {recordKind === "acceptance" && recordStatus === "failed" && (
                      <select
                        aria-label={t("common.features")}
                        className={inputClass}
                        value={proposals.some((item) => item.issue_id === recordIssue) ? recordIssue : ""}
                        onChange={(event) => setRecordIssue(event.target.value)}
                      >
                        <option value="">{t("common.features")}</option>
                        {proposals.map((item) => (
                          <option key={item.id} value={item.issue_id ?? ""}>
                            {item.title}
                          </option>
                        ))}
                      </select>
                    )}
                    {recordKind === "development" && (
                      <div className="grid gap-2 sm:grid-cols-2">
                        <input
                          className={inputClass}
                          aria-label="Git URL"
                          placeholder={`Git URL · ${t("common.optional")}`}
                          value={repositoryUrl}
                          onChange={(event) => setRepositoryUrl(event.target.value)}
                        />
                        <input
                          className={inputClass}
                          aria-label="Git SHA"
                          placeholder={`Git SHA · ${t("common.optional")}`}
                          value={commit}
                          onChange={(event) => setCommit(event.target.value)}
                        />
                      </div>
                    )}
                    {(recordKind === "development" || recordKind === "test_result") && (
                      <input
                        className={inputClass}
                        aria-label={`${t("requirements.testing")} URL`}
                        placeholder={`${t("requirements.testing")} URL · ${t("common.optional")}`}
                        value={testUrl}
                        onChange={(event) => setTestUrl(event.target.value)}
                      />
                    )}
                    {recordKind === "release" && (
                      <div className="grid gap-2 sm:grid-cols-2">
                        <input
                          className={inputClass}
                          placeholder={t("version")}
                          value={releaseVersion}
                          onChange={(event) => setReleaseVersion(event.target.value)}
                        />
                        <input
                          className={inputClass}
                          aria-label={`${t("requirements.release")} · ${t("common.link")}`}
                          placeholder={`${t("requirements.release")} · ${t("common.link")} · ${t("common.required")}`}
                          value={releaseTarget}
                          onChange={(event) => setReleaseTarget(event.target.value)}
                        />
                      </div>
                    )}
                    <textarea
                      className={inputClass}
                      aria-label={t("description")}
                      placeholder={
                        (recordKind === "test_result" || recordKind === "acceptance") && recordStatus === "failed"
                          ? `Bug · ${t("description")} · ${t("common.required")}`
                          : t("description")
                      }
                      value={recordNotes}
                      onChange={(event) => setRecordNotes(event.target.value)}
                    />
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={
                        busy ||
                        (recordKind === "development" && !proposals.some((item) => item.issue_id === recordIssue)) ||
                        (recordKind === "test_result" && !testTasks.some((item) => item.issue_id === recordIssue)) ||
                        (recordKind === "acceptance" &&
                          recordStatus === "failed" &&
                          !proposals.some((item) => item.issue_id === recordIssue)) ||
                        ((recordKind === "test_result" || recordKind === "acceptance") &&
                          recordStatus === "failed" &&
                          !recordNotes.trim()) ||
                        (recordKind === "release" &&
                          (!releaseVersion.trim() ||
                            (Boolean(workflowSettings?.revision) &&
                              recordStatus === "success" &&
                              !releaseTarget.trim())))
                      }
                      onClick={() =>
                        act(async () => {
                          requestId.current ??= `${Date.now()}-${Math.random().toString(36).slice(2)}`;
                          await requirementService.record(
                            workspaceSlug,
                            projectId,
                            requirement.id,
                            recordKind,
                            recordKind === "development" || recordKind === "test_result" ? recordIssue : null,
                            {
                              status: recordStatus,
                              notes: recordNotes,
                              version: releaseVersion,
                              repository_url: repositoryUrl,
                              commit,
                              test_url: testUrl,
                              release_target: releaseTarget,
                              development_issue_id:
                                recordKind === "acceptance" && recordStatus === "failed" ? recordIssue : "",
                              request_id: requestId.current,
                            }
                          );
                          requestId.current = null;
                        })
                      }
                    >
                      {t("add")}
                    </button>
                    <div className="space-y-1">
                      {requirement.records.map((record) => {
                        const featureTitles = recordFeatureTitles(record, proposals);
                        return (
                          <p className="text-xs border-t border-subtle pt-2" key={record.id}>
                            {record.kind === "bug" ||
                            record.kind === "release_task" ||
                            record.kind === "acceptance_task" ? (
                              <a
                                className="text-accent-primary underline"
                                href={`/${workspaceSlug}/projects/${projectId}/issues/${record.issue_id}`}
                              >
                                {record.kind === "bug"
                                  ? "Bug"
                                  : record.kind === "release_task"
                                    ? t("requirements.release")
                                    : `${t("requirements.title")} · ${t("confirm")}`}
                              </a>
                            ) : record.kind === "test_task" ||
                              record.kind === "test_result" ||
                              record.kind === "retest_ready" ? (
                              t("requirements.testing")
                            ) : record.kind === "development" ? (
                              t("requirements.task")
                            ) : record.kind === "transfer" ? (
                              t("requirements.transfer")
                            ) : record.kind === "release" || record.kind === "release_ready" ? (
                              t("requirements.release")
                            ) : (
                              `${t("requirements.title")} · ${t("confirm")}`
                            )}
                            {featureTitles && ` · ${featureTitles}`}
                            {record.details.status && ` · ${statusLabel(record.details.status, t)}`}
                            {(record.kind === "retest_ready" ||
                              record.kind === "release_ready" ||
                              record.kind === "acceptance_ready") &&
                              ` · ${statusLabel("ready", t)}`}
                            {(record.kind === "bug" ||
                              record.kind === "release_task" ||
                              record.kind === "acceptance_task") &&
                              record.details.assignee_required === "true" &&
                              ` · ${t("assignee")} · ${t("common.required")}`}
                            {record.details.version && ` · ${record.details.version}`}
                            {record.details.release_target && ` · ${record.details.release_target}`}
                            {record.details.repository_url && ` · Git URL: ${record.details.repository_url}`}
                            {record.details.commit && ` · Git SHA: ${record.details.commit}`}
                            {record.details.test_url &&
                              ` · ${t("requirements.testing")} URL: ${record.details.test_url}`}
                            {record.details.notes && ` · ${record.details.notes}`}
                            {record.details.from &&
                              ` · ${getUserDetails(record.details.from)?.display_name || record.details.from}`}
                            {record.details.to &&
                              ` → ${getUserDetails(record.details.to)?.display_name || record.details.to}`}
                            {record.details.reason && ` · ${record.details.reason}`}
                            {record.created_by_id &&
                              ` · ${getUserDetails(record.created_by_id)?.display_name || record.created_by_id}`}
                            {` · ${new Date(record.created_at).toLocaleString()}`}
                          </p>
                        );
                      })}
                    </div>
                  </section>
                )}
              </>
            )}
            {isAdmin && workflowSettings && (
              <WorkflowSettingsPanel
                key={workflowSettings.revision}
                settings={workflowSettings}
                members={members}
                workspaceSlug={workspaceSlug}
                projectId={projectId}
                busy={busy}
                act={act}
                onSaved={refreshWorkflowSettings}
                t={t}
              />
            )}
            {isAdmin && (
              <AgentPanel
                workspaceSlug={workspaceSlug}
                projectId={projectId}
                busy={busy}
                act={act}
                t={t}
                error={error}
              />
            )}
            {isAdmin && (
              <SourceSnapshots
                workspaceSlug={workspaceSlug}
                projectId={projectId}
                modules={modules}
                busy={busy}
                act={act}
                t={t}
              />
            )}
          </main>
        </div>
      </div>
      {previewVersion && requirement && (
        <Suspense
          fallback={
            <div role="status" className="fixed top-0 right-0 z-50 bg-surface-1 p-4">
              {t("common.processing")}
            </div>
          }
        >
          <DocumentDrawer
            version={previewVersion}
            base={`${requirementService.base(workspaceSlug, projectId)}${requirement.id}/versions/`}
            onClose={closePreview}
          />
        </Suspense>
      )}
    </div>
  );
}

export default observer(RequirementPage);
